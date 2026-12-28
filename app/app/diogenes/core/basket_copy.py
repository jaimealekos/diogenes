"""Copia de cestas a una carpeta de trabajo, sin Qt.

Reglas para no dañar nunca el destino: no se abre para escribir ningún fichero existente, se
escribe primero en un `.parcial` con creación exclusiva, se comprueba el tamaño y se renombra
sin sobrescribir. Los ficheros que ya están en el destino con el mismo tamaño y fecha se omiten;
los que difieren se copian con « (2)», « (3)»… Los auxiliares van junto a su clip.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .util import fmt_size

CHUNK = 8 * 1024 * 1024          # bytes por lectura
MTIME_TOLERANCE = 2.0            # segundos (FAT/exFAT redondea a 2 s)
LONG_PREFIX = "\\\\?\\"
PARTIAL_SUFFIX = ".parcial"
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{i}" for i in range(1, 10)),
                   *(f"LPT{i}" for i in range(1, 10))}


@dataclass(frozen=True)
class Item:
    """Un fichero de la cesta: ruta absoluta de origen, disco y ruta relativa dentro del disco."""
    src: str
    disk: str
    rel: str
    root: str = ""               # raíz del disco/volumen de origen (para rechazar destinos dentro)


@dataclass(frozen=True)
class Task:
    src: str
    dst: str
    size: int
    mtime: float
    action: str                  # copy | skip | error
    renamed: bool = False
    error: str = ""


@dataclass
class Plan:
    dest: str
    tasks: list[Task]
    total_bytes: int

    @property
    def skipped(self) -> int:
        return sum(1 for t in self.tasks if t.action == "skip")

    @property
    def renamed(self) -> int:
        return sum(1 for t in self.tasks if t.action == "copy" and t.renamed)


@dataclass
class Report:
    copied: int = 0
    skipped: int = 0
    renamed: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False


def long_path(path: str) -> str:
    """Añade el prefijo \\\\?\\ de Windows a toda ruta absoluta (también las cortas)."""
    if os.name != "nt" or not os.path.isabs(path):
        return path
    if path.startswith(LONG_PREFIX):
        return path
    if path.startswith("\\\\"):
        return LONG_PREFIX + "UNC" + path[1:]
    return LONG_PREFIX + path


def sanitize_name(name: str) -> str:
    """Nombre de carpeta válido en Windows para conservar el nombre del disco."""
    text = _INVALID_CHARS.sub("_", (name or "").strip())
    text = text.rstrip(" .")
    if not text:
        text = "disco"
    if text.split(".", 1)[0].upper() in _RESERVED_NAMES:
        text = "_" + text
    return text


def _is_within(path: str, root: str) -> bool:
    if not root:
        return False
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root)).rstrip("\\/") + os.sep
    return p == r.rstrip("\\/") or p.startswith(r)


def _safe_rel(rel: str) -> str:
    rel = (rel or "").replace("/", os.sep).replace("\\", os.sep)
    if os.path.isabs(rel) or os.path.splitdrive(rel)[0]:
        raise ValueError(f"Ruta relativa no válida en la cesta: {rel}")
    parts = [p for p in rel.split(os.sep) if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Ruta relativa no válida en la cesta: {rel}")
    return os.path.join(*parts)


def _next_free(target: str, reserved: set[str]) -> str:
    """Siguiente nombre libre « (2)», « (3)»… sin tocar ningún existente."""
    stem, ext = os.path.splitext(target)
    n = 2
    while True:
        candidate = f"{stem} ({n}){ext}"
        if os.path.normcase(candidate) not in reserved and not os.path.lexists(long_path(candidate)):
            return candidate
        n += 1


def _same_file(src_size: int, src_mtime: float, st: os.stat_result) -> bool:
    return st.st_size == src_size and abs(st.st_mtime - src_mtime) <= MTIME_TOLERANCE


def _earlier_copy(target: str, size: int, mtime: float, reserved: set[str]) -> str | None:
    """« (2)», « (3)»… que ya sea este mismo fichero: repetir una copia no crea más duplicados."""
    stem, ext = os.path.splitext(target)
    n = 2
    while os.path.lexists(long_path(candidate := f"{stem} ({n}){ext}")):
        if os.path.normcase(candidate) not in reserved and _same_file(
                size, mtime, os.stat(long_path(candidate), follow_symlinks=False)):
            return candidate
        n += 1
    return None


def plan(items: Iterable[Item], dest: str) -> Plan:
    """Decide qué hacer con cada fichero sin escribir nada. Rechaza un destino dentro del origen."""
    dest_abs = os.path.abspath(dest)
    items = list(items)
    for item in items:
        if _is_within(dest_abs, item.root or os.path.dirname(os.path.abspath(item.src))):
            raise ValueError(
                f"El destino «{dest}» está dentro de un disco de origen de la cesta. "
                f"Elige una carpeta en otro disco.")
    tasks: list[Task] = []
    reserved: set[str] = set()
    total = 0
    for item in items:
        src, disk, rel = item.src, item.disk, item.rel
        disk_dir = os.path.join(dest_abs, sanitize_name(disk))
        try:
            rel_path = _safe_rel(rel) if rel else os.path.basename(src)
        except ValueError as ex:
            tasks.append(Task(src, "", 0, 0.0, "error", error=str(ex)))
            continue
        target = os.path.abspath(os.path.join(disk_dir, rel_path))
        key = os.path.normcase(target)
        try:
            src_st = os.stat(long_path(src))
        except OSError as ex:
            tasks.append(Task(src, target, 0, 0.0, "error",
                              error=f"No se pudo leer el origen: {ex}"))
            continue
        if key in reserved:
            dst = _next_free(target, reserved)
            reserved.add(os.path.normcase(dst))
            tasks.append(Task(src, dst, src_st.st_size, src_st.st_mtime, "copy", renamed=True))
            total += src_st.st_size
            continue
        if os.path.lexists(long_path(target)):
            try:
                dst_st = os.stat(long_path(target))
                same = _same_file(src_st.st_size, src_st.st_mtime, dst_st)
            except OSError:
                same = False
            if same:
                tasks.append(Task(src, target, src_st.st_size, src_st.st_mtime, "skip"))
                continue
            previous = _earlier_copy(target, src_st.st_size, src_st.st_mtime, reserved)
            if previous is not None:
                reserved.add(os.path.normcase(previous))
                tasks.append(Task(src, previous, src_st.st_size, src_st.st_mtime, "skip"))
                continue
            dst = _next_free(target, reserved)
            reserved.add(os.path.normcase(dst))
            tasks.append(Task(src, dst, src_st.st_size, src_st.st_mtime, "copy", renamed=True))
            total += src_st.st_size
            continue
        reserved.add(key)
        tasks.append(Task(src, target, src_st.st_size, src_st.st_mtime, "copy"))
        total += src_st.st_size
    return Plan(dest_abs, tasks, total)


def _open_exclusive(path: str):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    return os.open(long_path(path), flags, 0o666)


def _partial_path(dst: str) -> str:
    base = dst + PARTIAL_SUFFIX
    candidate = base
    n = 2
    while os.path.lexists(long_path(candidate)):
        candidate = f"{base}.{n}"
        n += 1
    return candidate


def _remove_partial(path: str, fd: int | None = None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        os.remove(long_path(path))
    except FileNotFoundError:
        pass
    except PermissionError:
        os.chmod(long_path(path), stat.S_IWRITE)
        os.remove(long_path(path))


def _rename_no_overwrite(src: str, dst: str) -> None:
    if os.path.lexists(long_path(dst)):
        raise FileExistsError(dst)
    if os.name == "nt":
        os.rename(long_path(src), long_path(dst))
    else:
        os.link(long_path(src), long_path(dst))
        os.remove(long_path(src))


def _is_disk_full(ex: OSError) -> bool:
    return getattr(ex, "errno", None) == errno.ENOSPC or getattr(ex, "winerror", None) in (39, 112)


def _free_bytes(path: str) -> int:
    return shutil.disk_usage(long_path(path)).free


def run(plan: Plan, progress: Callable[..., None] | None = None,
        cancelled: Callable[[], bool] | None = None) -> Report:
    """Ejecuta el plan. Ningún fichero existente se abre para escribir ni se sobrescribe."""
    report = Report()
    notify = progress or (lambda *_a: None)
    is_cancelled = cancelled or (lambda: False)
    total = plan.total_bytes
    done = 0
    try:
        os.makedirs(long_path(plan.dest), exist_ok=True)
        free = _free_bytes(plan.dest)
    except OSError as ex:
        report.failed.append((plan.dest, f"No se pudo preparar el destino: {ex}"))
        return report
    if total > free:
        report.failed.append((plan.dest, f"No hay espacio en el destino: hacen falta {fmt_size(total)} "
                                          f"y hay {fmt_size(free)} libres."))
        return report
    stop = False
    for task in plan.tasks:
        if stop:
            break
        if is_cancelled():
            report.cancelled = True
            break
        if task.action == "skip":
            report.skipped += 1
            continue
        if task.action == "error":
            report.failed.append((task.src, task.error or "No se pudo leer el origen."))
            continue
        dst = task.dst
        renamed = task.renamed
        if os.path.lexists(long_path(dst)):
            try:
                st = os.stat(long_path(dst))
                if _same_file(task.size, task.mtime, st):
                    report.skipped += 1
                    continue
            except OSError:
                pass
            dst = _next_free(dst, set())
            renamed = True
        partial = _partial_path(dst)
        fd = None
        try:
            parent = os.path.dirname(dst)
            os.makedirs(long_path(parent), exist_ok=True)
            fd = _open_exclusive(partial)
            notify(done, total, os.path.basename(task.src))
            with open(long_path(task.src), "rb") as fi:
                while True:
                    if is_cancelled():
                        report.cancelled = True
                        break
                    chunk = fi.read(CHUNK)
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    while view:
                        written = os.write(fd, view)
                        view = view[written:]
                    done += len(chunk)
                    notify(done, total, os.path.basename(task.src))
            if report.cancelled:
                break
            os.close(fd)
            fd = None
            if os.path.getsize(long_path(partial)) != task.size:
                actual = os.path.getsize(long_path(partial))
                _remove_partial(partial)
                report.failed.append((task.src, f"El tamaño copiado no coincide: {actual} de {task.size} bytes."))
                continue
            shutil.copystat(long_path(task.src), long_path(partial))
            while True:
                try:
                    _rename_no_overwrite(partial, dst)
                    break
                except FileExistsError:
                    dst = _next_free(dst, set())
                    renamed = True
        except OSError as ex:
            _remove_partial(partial, fd)
            fd = None
            if _is_disk_full(ex):
                report.failed.append((task.src, f"Disco lleno al copiar {os.path.basename(task.src)}: {ex}"))
                stop = True
                break
            report.failed.append((task.src, str(ex)))
            continue
        finally:
            if fd is not None:
                _remove_partial(partial, fd)
        if report.cancelled:
            break
        if renamed:
            report.renamed += 1
        else:
            report.copied += 1
    return report
