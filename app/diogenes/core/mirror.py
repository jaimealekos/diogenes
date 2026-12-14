"""Espejo de un disco en otro: comparar, copiar y verificar sin borrar nada del destino.

Lo que sobra o cambia en el destino se mueve a una papelera («retirados»). El origen nunca se escribe.
Python puro (os, shutil, hashlib, ctypes), sin Qt ni base de datos.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import stat
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:  # solo para anotar; no se importa en tiempo de ejecución
    from .scanner import Control

MTIME_TOLERANCE = 2.0          # segundos (exFAT redondea a 2 s)
CHUNK = 8 * 1024 * 1024        # bytes por lectura al copiar y verificar
SPACE_MARGIN = 256 * 1024**2   # bytes que se dejan libres en dst
PARTIAL_SUFFIX = ".diogenes_parcial"

EXCLUDED_DIRS = {"$recycle.bin", "system volume information"}
EXCLUDED_ROOT_DIRS = {".diogenes_backup"}
EXCLUDED_ROOT_FILES = {".diogenes_id"}
LONG_PREFIX = "\\\\?\\"
LONG_THRESHOLD = 240

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
PROGRESS_EVERY = 0.5          # segundos entre avisos de progreso
SCAN_EVERY = 500              # ficheros entre avisos del recorrido


@dataclass(frozen=True)
class Roots:
    """Raíces de volumen de cada lado (para las exclusiones de la raíz)."""

    src_volume: str
    dst_volume: str


@dataclass(frozen=True)
class Entry:
    """Un fichero del árbol: ruta relativa, tamaño y fecha de modificación."""

    rel: str
    size: int
    mtime: float


@dataclass
class Plan:
    missing: list[Entry]      # en src y no en dst (Entry de src)
    changed: list[Entry]      # en los dos pero distintos (Entry de src)
    extra: list[Entry]        # en dst y no en src (Entry de dst)
    dirs_missing: list[str]   # carpetas de src que faltan en dst (rel, de padre a hijo)
    same: int                 # ficheros iguales
    same_bytes: int
    src_files: int            # total de ficheros en src
    src_bytes: int
    unreadable: list[str]     # ficheros o carpetas que no se pudieron leer (rel), con prefijo "A:" o "B:"
    stopped: bool = False     # el recorrido se interrumpió: el plan no es fiable

    @property
    def copy_bytes(self) -> int:
        """Bytes que hay que copiar (lo que falta y lo que cambió)."""
        return sum(e.size for e in self.missing) + sum(e.size for e in self.changed)

    @property
    def ok(self) -> bool:
        """True si el destino ya es un espejo del origen."""
        return not (self.missing or self.changed or self.extra or self.dirs_missing)


@dataclass
class ApplyResult:
    copied: int
    copied_bytes: int
    retired: int                       # ficheros movidos a la papelera (changed + extra)
    failed: list[tuple[str, str]]      # (rel, mensaje del error) de ficheros que no se pudieron copiar o mover
    stopped: bool                      # se paró por ctl.stop antes de acabar


@dataclass
class VerifyResult:
    checked: int
    checked_bytes: int
    repaired: list[str]                # rel de ficheros cuyo contenido no coincidía y se recopiaron
    failed: list[tuple[str, str]]
    stopped: bool


class NotEnoughSpace(Exception):
    def __init__(self, needed: int, free: int):
        self.needed = needed
        self.free = free
        super().__init__(f"Falta espacio en la copia: hacen falta {needed} y hay {free} libres.")


class DiskLost(Exception):
    def __init__(self, side: str):
        self.side = side
        super().__init__(f"Se ha desconectado el disco {side}.")


class _Stopped(Exception):
    """La parada pedida cortó la operación en curso."""


def _with_slash(path: str) -> str:
    if path and not path.endswith("\\"):
        return path + "\\"
    return path


def long_path(p: str) -> str:
    """Añade el prefijo \\\\?\\ de Windows a rutas absolutas de más de 240 caracteres."""
    if os.name != "nt" or len(p) <= LONG_THRESHOLD or not os.path.isabs(p):
        return p
    if p.startswith(LONG_PREFIX):
        return p
    if p.startswith("\\\\"):
        return LONG_PREFIX + "UNC" + p[1:]
    return LONG_PREFIX + p


def free_bytes(path: str) -> int:
    """Espacio libre en el volumen de esa ruta."""
    return shutil.disk_usage(long_path(path)).free


def _volume_alive(path: str) -> bool:
    try:
        return os.path.isdir(long_path(path))
    except OSError:
        return False


def _lost(roots: Roots) -> None:
    """Lanza DiskLost si alguna de las raíces de volumen ha desaparecido."""
    if not _volume_alive(roots.src_volume):
        raise DiskLost("A")
    if not _volume_alive(roots.dst_volume):
        raise DiskLost("B")


def _require_disks(src: str, dst: str) -> None:
    if not os.path.isdir(long_path(src)):
        raise FileNotFoundError(f"No se encuentra el disco A en {src}. ¿Está conectado?")
    if not os.path.isdir(long_path(dst)):
        raise FileNotFoundError(f"No se encuentra el disco B en {dst}. ¿Está conectado?")


def _is_volume_root(path: str, volume_root: str) -> bool:
    return (os.path.normcase(os.path.abspath(path))
            == os.path.normcase(os.path.abspath(volume_root)))


def _delete_partial(path: str) -> bool:
    try:
        os.remove(long_path(path))
        return True
    except FileNotFoundError:
        return False


def _make_writable(path: str) -> None:
    """Quita el atributo de solo lectura para poder mover o borrar."""
    os.chmod(path, stat.S_IWRITE)


def _remove_tree(path: str) -> None:
    """Borra un fichero o una carpeta sin seguir enlaces; quita el solo lectura si hace falta."""
    if _is_link(path):
        try:
            os.remove(path)          # enlace a fichero
        except (IsADirectoryError, PermissionError):
            os.rmdir(path)           # enlace o unión a carpeta: se quita el enlace
        return
    if os.path.isdir(path):
        shutil.rmtree(path, onexc=_force_writable)
    else:
        _make_writable(path)
        os.remove(path)


def _is_link(path: str) -> bool:
    """Enlace simbólico o unión de carpetas (junction): se quita el enlace, nunca su destino."""
    return os.path.islink(path) or os.path.isjunction(path)


def _force_writable(func: Callable, path: str, _exc: BaseException) -> None:
    """Quita el solo lectura y reintenta el borrado (manejador de shutil.rmtree)."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _free_target(target: str) -> str:
    """Ruta libre en la papelera: si ya existe, « (2)», « (3)»… antes de la extensión."""
    if not os.path.exists(long_path(target)):
        return target
    stem, ext = os.path.splitext(target)
    n = 2
    while True:
        candidate = f"{stem} ({n}){ext}"
        if not os.path.exists(long_path(candidate)):
            return candidate
        n += 1


def _under(rel: str, hidden: set[str]) -> bool:
    """True si rel es o está dentro de algo ilegible (fichero o carpeta)."""
    if "" in hidden:
        return True
    key = rel.casefold()
    return any(key == h or key.startswith(h + "\\") for h in hidden)


def _by_rel(entry: Entry) -> str:
    return entry.rel.casefold()


def _prevent_sleep(on: bool) -> None:
    """Evita que Windows suspenda el equipo durante la operación; si ctypes falla, se sigue."""
    if os.name != "nt":
        return
    try:
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except (AttributeError, OSError):
        pass


class _Progress:
    """Emite progreso como mucho cada PROGRESS_EVERY segundos, con el avance del fichero en curso."""

    def __init__(self, emit: Callable[[dict], None], total: int):
        self.emit = emit
        self.total = total
        self.done = 0
        self.current = ""
        self.cur_done = 0
        self.cur_total = 0
        self.t0 = time.time()
        self.last = 0.0

    def add(self, n: int, rel: str, cur_total: int) -> None:
        if rel != self.current:  # fichero nuevo: el avance dentro de él vuelve a 0
            self.current = rel
            self.cur_done = 0
        self.cur_total = cur_total
        self.cur_done += n
        self.done += n
        now = time.time()
        if now - self.last < PROGRESS_EVERY:
            return
        self.last = now
        elapsed = now - self.t0
        rate = self.done / elapsed if elapsed > 0 else 0
        self.emit({
            "ev": "progress",
            "done": self.done,
            "total": self.total,
            "mbps": self.done / elapsed / 1e6 if elapsed > 0 else 0,
            "eta": (self.total - self.done) / rate if rate > 0 else None,
            "current": rel,
            "cur_done": self.cur_done,
            "cur_total": self.cur_total,
        })


def scan_tree(root: str, volume_root: str, emit: Callable[[dict], None], ctl: Control, side: str
              ) -> tuple[dict[str, Entry], dict[str, str], list[str]]:
    """Recorre un árbol y devuelve (ficheros, carpetas, ilegibles).

    Las claves son `rel.casefold()` (Windows no distingue mayúsculas). Si side es "B" se
    borran los `*.diogenes_parcial` que encuentre: son temporales propios de una copia cortada.
    """
    root = _with_slash(root)
    files: dict[str, Entry] = {}
    dirs: dict[str, str] = {}
    unreadable: list[str] = []
    removed = 0
    seen = 0
    stack = [""]
    while stack:
        if ctl.stop:
            break
        ctl.wait()
        rel_dir = stack.pop()
        abs_dir = root + rel_dir
        at_root = _is_volume_root(abs_dir, volume_root)
        subdirs: list[str] = []
        try:
            with os.scandir(long_path(abs_dir)) as it:
                for e in it:
                    if ctl.stop:
                        break
                    name = e.name
                    rel = rel_dir + "\\" + name if rel_dir else name
                    try:
                        key = name.casefold()
                        if e.is_dir(follow_symlinks=False):
                            if key in EXCLUDED_DIRS or (at_root and key in EXCLUDED_ROOT_DIRS):
                                continue
                            dirs[rel.casefold()] = rel
                            subdirs.append(rel)
                        elif e.is_file(follow_symlinks=False):
                            if key.endswith(PARTIAL_SUFFIX):
                                if side == "B" and _delete_partial(abs_dir + "\\" + name):
                                    removed += 1
                                continue
                            if at_root and key in EXCLUDED_ROOT_FILES:
                                continue
                            st = e.stat()
                            files[rel.casefold()] = Entry(rel, st.st_size, st.st_mtime)
                            seen += 1
                            if seen % SCAN_EVERY == 0:
                                emit({"ev": "progress", "files": seen, "current": rel})
                    except OSError:
                        if not _volume_alive(volume_root):
                            raise DiskLost(side)
                        # Ni se cuenta ni se echa en falta: no sabemos qué hay ahí.
                        unreadable.append(f"{side}:{rel}")
                        continue
        except OSError:
            if not _volume_alive(volume_root):
                raise DiskLost(side)
            unreadable.append(f"{side}:{rel_dir}")
        stack.extend(reversed(subdirs))
    if removed:
        emit({"ev": "log", "msg": f"se han borrado {removed} temporales de una copia cortada en el disco {side}"})
    return files, dirs, unreadable


def _scan_both(src: str, dst: str, emit: Callable[[dict], None], ctl: Control, roots: Roots):
    emit({"ev": "phase", "phase": 1, "label": "comparando: leyendo el disco A", "total": 0})
    src_files, src_dirs, src_bad = scan_tree(src, roots.src_volume, emit, ctl, "A")
    emit({"ev": "phase", "phase": 2, "label": "leyendo la copia", "total": 0})
    dst_files, dst_dirs, dst_bad = scan_tree(dst, roots.dst_volume, emit, ctl, "B")
    return src_files, src_dirs, src_bad, dst_files, dst_dirs, dst_bad


def _empty_plan() -> Plan:
    return Plan([], [], [], [], 0, 0, 0, 0, [], stopped=True)


def compare(src: str, dst: str, emit: Callable[[dict], None], ctl: Control,
            roots: Roots | None = None) -> Plan:
    """Compara los dos árboles y devuelve el plan; no escribe nada (salvo borrar parciales en dst)."""
    src = _with_slash(src)
    dst = _with_slash(dst)
    if roots is None:
        roots = Roots(src[:3], dst[:3])
    _require_disks(src, dst)
    src_files, src_dirs, src_bad, dst_files, dst_dirs, dst_bad = _scan_both(src, dst, emit, ctl, roots)
    if ctl.stop:
        return _empty_plan()
    src_hidden = {u[2:].casefold() for u in src_bad}
    dst_hidden = {u[2:].casefold() for u in dst_bad}

    missing: list[Entry] = []
    changed: list[Entry] = []
    extra: list[Entry] = []
    same = 0
    same_bytes = 0
    for key, se in src_files.items():
        de = dst_files.get(key)
        if de is None:
            if not _under(se.rel, dst_hidden):
                missing.append(se)
            continue
        if se.size == de.size and abs(se.mtime - de.mtime) <= MTIME_TOLERANCE:
            same += 1
            same_bytes += se.size
        else:
            changed.append(se)
    for key, de in dst_files.items():
        if key in src_files or _under(de.rel, src_hidden):
            continue
        extra.append(de)

    dirs_missing = [rel for key, rel in src_dirs.items()
                    if key not in dst_dirs and not _under(rel, dst_hidden)]
    missing.sort(key=_by_rel)
    changed.sort(key=_by_rel)
    extra.sort(key=_by_rel)
    dirs_missing.sort(key=lambda r: (r.count("\\"), r.casefold()))
    return Plan(missing, changed, extra, dirs_missing, same, same_bytes,
                len(src_files), sum(e.size for e in src_files.values()),
                src_bad + dst_bad)


def _make_dirs(dst: str, rels: list[str], emit: Callable[[dict], None], roots: Roots,
               ctl: Control) -> None:
    for rel in rels:
        ctl.wait()
        if ctl.stop:
            return
        try:
            os.makedirs(long_path(dst + rel), exist_ok=True)
        except OSError as ex:
            _lost(roots)
            emit({"ev": "log", "msg": f"no se pudo crear la carpeta {rel}: {ex}"})


def _retire(entries: list[Entry], dst: str, trash: str, roots: Roots, ctl: Control
            ) -> tuple[int, list[tuple[str, str]]]:
    """Mueve a la papelera los ficheros indicados; devuelve (movidos, fallos)."""
    moved = 0
    failed: list[tuple[str, str]] = []
    for e in entries:
        ctl.wait()
        if ctl.stop:
            break
        try:
            source = long_path(dst + e.rel)
            target = _free_target(trash + e.rel)
            os.makedirs(long_path(os.path.dirname(target)), exist_ok=True)
            readonly = not os.access(source, os.W_OK)
            try:
                os.replace(source, long_path(target))
            except PermissionError:
                _make_writable(source)
                os.replace(source, long_path(target))
                if readonly:
                    os.chmod(long_path(target), stat.S_IREAD)  # se conserva en la papelera
            moved += 1
        except OSError as ex:
            _lost(roots)
            failed.append((e.rel, str(ex)))
    return moved, failed


def _walk_dirs(root: str, volume_root: str, ctl: Control) -> list[str]:
    """Carpetas del árbol (rel), sin las excluidas; nunca la raíz."""
    out: list[str] = []
    stack = [""]
    while stack:
        ctl.wait()
        if ctl.stop:
            break
        rel_dir = stack.pop()
        at_root = _is_volume_root(root + rel_dir, volume_root)
        try:
            with os.scandir(long_path(root + rel_dir)) as it:
                for e in it:
                    try:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        if not _volume_alive(volume_root):
                            raise DiskLost("B")
                        continue
                    key = e.name.casefold()
                    if key in EXCLUDED_DIRS or (at_root and key in EXCLUDED_ROOT_DIRS):
                        continue
                    sub = rel_dir + "\\" + e.name if rel_dir else e.name
                    out.append(sub)
                    stack.append(sub)
        except OSError:
            if not _volume_alive(volume_root):
                raise DiskLost("B")
            continue
    return out


def _prune_empty(dst: str, src: str, volume_root: str, ctl: Control) -> None:
    """Borra las carpetas de dst que quedaron vacías y no existen en src (ni la raíz ni la papelera)."""
    for rel in sorted(_walk_dirs(dst, volume_root, ctl),
                      key=lambda r: (r.count("\\"), r.casefold()), reverse=True):
        ctl.wait()
        if ctl.stop:
            return
        if os.path.isdir(long_path(src + rel)):
            continue
        try:
            if os.listdir(long_path(dst + rel)):
                continue
            os.rmdir(long_path(dst + rel))
        except OSError:
            if not _volume_alive(volume_root):
                raise DiskLost("B")
            continue  # no está vacía o no se puede borrar: se deja como está


def _copy_file(src_abs: str, dst_abs: str, ctl: Control, progress: _Progress | None,
               rel: str, size: int) -> None:
    """Copia un fichero por bloques con parcial y renombrado final; deja el origen intacto."""
    partial = dst_abs + PARTIAL_SUFFIX
    written = 0
    try:
        if os.path.exists(long_path(dst_abs)):
            raise OSError(f"ya existe {rel} en la copia; no se sobrescribe sin retirarlo antes")
        os.makedirs(long_path(os.path.dirname(dst_abs)), exist_ok=True)
        with open(long_path(src_abs), "rb") as fi, open(long_path(partial), "wb") as fo:
            while True:
                ctl.wait()
                if ctl.stop:
                    raise _Stopped
                data = fi.read(CHUNK)
                if not data:
                    break
                fo.write(data)
                written += len(data)
                if progress is not None:
                    progress.add(len(data), rel, size)
            fo.flush()
            os.fsync(fo.fileno())
        if written != size:
            raise OSError(f"tamaño copiado distinto del original: {written} != {size}")
        shutil.copystat(long_path(src_abs), long_path(partial))
        os.replace(long_path(partial), long_path(dst_abs))
    except (_Stopped, OSError):
        try:
            os.remove(long_path(partial))
        except FileNotFoundError:
            pass  # el parcial no llegó a crearse
        raise


def _copy_entry(entry: Entry, src: str, dst: str, ctl: Control, progress: _Progress | None,
                roots: Roots, result: ApplyResult | VerifyResult) -> bool:
    """Copia una entrada anotando fallo o parada en result; True si se copió."""
    try:
        _copy_file(src + entry.rel, dst + entry.rel, ctl, progress, entry.rel, entry.size)
    except _Stopped:
        result.stopped = True
        return False
    except OSError as ex:
        _lost(roots)
        result.failed.append((entry.rel, str(ex)))
        return False
    return True


def apply(plan: Plan, src: str, dst: str, trash: str, emit: Callable[[dict], None],
          ctl: Control, roots: Roots | None = None) -> ApplyResult:
    """Hace que dst sea espejo de src: crea carpetas, retira lo que sobra y copia lo que falta."""
    if plan.stopped:
        return ApplyResult(0, 0, 0, [], True)
    src = _with_slash(src)
    dst = _with_slash(dst)
    trash = _with_slash(trash)
    if roots is None:
        roots = Roots(src[:3], dst[:3])
    _require_disks(src, dst)
    needed = plan.copy_bytes
    free = free_bytes(dst)
    if needed > free - SPACE_MARGIN:
        raise NotEnoughSpace(needed, free)
    result = ApplyResult(0, 0, 0, [], False)
    _prevent_sleep(True)
    try:
        _make_dirs(dst, plan.dirs_missing, emit, roots, ctl)
        moved, failed = _retire(sorted(plan.changed + plan.extra, key=_by_rel), dst, trash, roots, ctl)
        result.retired = moved
        result.failed.extend(failed)
        _prune_empty(dst, src, roots.dst_volume, ctl)
        if ctl.stop:
            result.stopped = True
            return result
        # Un changed que no se pudo retirar no se copia: pisaría la versión vieja de B.
        stuck = {rel.casefold() for rel, _msg in failed}
        order = (sorted(plan.missing, key=_by_rel)
                 + sorted((e for e in plan.changed if e.rel.casefold() not in stuck), key=_by_rel))
        emit({"ev": "phase", "phase": 3, "label": "copiando", "total": needed})
        progress = _Progress(emit, needed)
        for e in order:
            ctl.wait()
            if ctl.stop:
                result.stopped = True
                break
            if not _copy_entry(e, src, dst, ctl, progress, roots, result):
                if result.stopped:
                    break
                continue
            result.copied += 1
            result.copied_bytes += e.size
    finally:
        _prevent_sleep(False)
    return result


def _hash_file(path: str, rel: str, size: int, ctl: Control, progress: _Progress | None) -> str:
    h = hashlib.blake2b(digest_size=32)
    with open(long_path(path), "rb") as f:
        while True:
            ctl.wait()
            if ctl.stop:
                raise _Stopped
            data = f.read(CHUNK)
            if not data:
                break
            h.update(data)
            if progress is not None:
                progress.add(len(data), rel, size)
    return h.hexdigest()


def verify(src: str, dst: str, trash: str, emit: Callable[[dict], None], ctl: Control,
           roots: Roots | None = None) -> VerifyResult:
    """Verifica el contenido de los ficheros que parecen iguales y recopia los que no coinciden."""
    src = _with_slash(src)
    dst = _with_slash(dst)
    trash = _with_slash(trash)
    if roots is None:
        roots = Roots(src[:3], dst[:3])
    _require_disks(src, dst)
    src_files, _src_dirs, src_bad, dst_files, _dst_dirs, dst_bad = _scan_both(src, dst, emit, ctl, roots)
    if ctl.stop:
        return VerifyResult(0, 0, [], [], True)
    src_hidden = {u[2:].casefold() for u in src_bad}
    dst_hidden = {u[2:].casefold() for u in dst_bad}
    same = [se for key, se in src_files.items()
            if key in dst_files
            and not _under(se.rel, dst_hidden)
            and not _under(se.rel, src_hidden)
            and dst_files[key].size == se.size
            and abs(dst_files[key].mtime - se.mtime) <= MTIME_TOLERANCE]
    same.sort(key=_by_rel)
    total = sum(e.size for e in same)
    progress = _Progress(emit, total)
    result = VerifyResult(0, 0, [], [], False)
    _prevent_sleep(True)
    try:
        for e in same:
            ctl.wait()
            if ctl.stop:
                result.stopped = True
                break
            try:
                h_src = _hash_file(src + e.rel, e.rel, e.size, ctl, progress)
                h_dst = _hash_file(dst + e.rel, e.rel, e.size, ctl, None)
            except _Stopped:
                result.stopped = True
                break
            except OSError as ex:
                _lost(roots)
                result.failed.append((e.rel, str(ex)))
                continue
            result.checked += 1
            result.checked_bytes += e.size
            if h_src == h_dst:
                continue
            _moved, failed = _retire([e], dst, trash, roots, ctl)
            if failed:
                result.failed.extend(failed)
                continue
            if ctl.stop:
                result.stopped = True
                break
            if not _copy_entry(e, src, dst, ctl, None, roots, result):
                if result.stopped:
                    break
                continue
            result.repaired.append(e.rel)
    finally:
        _prevent_sleep(False)
    return result


def empty_dir(path: str) -> int:
    """Borra el contenido de una carpeta (la papelera) y devuelve los bytes liberados; 0 si no existe."""
    path = _with_slash(path)
    base = long_path(path)
    if not os.path.isdir(base):
        return 0
    freed = 0
    for root, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if not _is_link(os.path.join(root, d))]
        for name in names:
            freed += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
    for name in os.listdir(base):
        _remove_tree(os.path.join(base, name))
    return freed


def _first_names(abs_dir: str, volume_root: str) -> set[str]:
    """Nombres (casefold) del primer nivel, sin excluidos."""
    names: set[str] = set()
    at_root = _is_volume_root(abs_dir, volume_root)
    with os.scandir(long_path(abs_dir)) as it:
        for e in it:
            key = e.name.casefold()
            if e.is_dir(follow_symlinks=False):
                if key in EXCLUDED_DIRS or (at_root and key in EXCLUDED_ROOT_DIRS):
                    continue
            else:
                if key.endswith(PARTIAL_SUFFIX) or (at_root and key in EXCLUDED_ROOT_FILES):
                    continue
            names.add(key)
    return names


def _first_dirs(path: str) -> list[str]:
    """Carpetas de primer nivel, sin las excluidas de la raíz del volumen."""
    out: list[str] = []
    with os.scandir(long_path(path)) as it:
        for e in it:
            if not e.is_dir(follow_symlinks=False):
                continue
            key = e.name.casefold()
            if key in EXCLUDED_DIRS or key in EXCLUDED_ROOT_DIRS:
                continue
            out.append(e.name)
    return out


def first_level_match(src: str, dst_volume: str) -> list[tuple[str, int, int]]:
    """Candidatos a mirror_dir: (rel_carpeta, coincidencias, total_src), de más a menos coincidencias."""
    src = _with_slash(src)
    dst_volume = _with_slash(dst_volume)
    if not os.path.isdir(long_path(src)):
        raise FileNotFoundError(f"No se encuentra el disco A en {src}. ¿Está conectado?")
    names = _first_names(src, src[:3])
    total = len(names)
    # La raíz de B no se protege: si el disco se fue, el error tiene que subir.
    found = len(names & _first_names(dst_volume, dst_volume))
    out: list[tuple[str, int, int]] = [("", found, total)]
    for name in sorted(_first_dirs(dst_volume)):
        try:
            matched = len(names & _first_names(dst_volume + name, dst_volume))
        except OSError:
            continue  # subcarpeta ilegible: no se propone
        out.append((name + "\\", matched, total))
    out.sort(key=lambda c: c[1], reverse=True)
    return out
