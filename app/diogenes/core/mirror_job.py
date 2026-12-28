"""Trabajo de espejo entre dos discos, en un proceso aparte (ver workers/run.py).

Comprueba, completa la copia, verifica a fondo y vacía la papelera de retirados de un par
A → B; guarda el resultado en la tabla `backups`, deja en B el registro y la copia del
catálogo y aguanta desconexiones del USB.
"""
from __future__ import annotations

import ctypes
import os
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import drives, mirror
from .backup import backup
from .library import Library
from .reconnect import DiskRoot
from .util import fmt_int, fmt_missing, fmt_size, now_iso

KINDS = ("check", "copy", "verify", "empty-trash")
BACKUP_DIR = ".diogenes_backup"
TRASH_DIR = BACKUP_DIR + "\\retirados"
CATALOG_DIR = BACKUP_DIR + "\\catalogo"
LOG_FILE = BACKUP_DIR + "\\registro.txt"
CATALOG_KEEP = 3
MAX_RESTARTS = 5

LABELS = {"check": "comprobar", "copy": "completar copia", "verify": "verificar",
          "empty-trash": "vaciar retirados"}


def find_backup_root(backup_row, volumes) -> str | None:
    """Raíz del volumen cuyo uuid es el de la copia; None si no está conectado."""
    vol = _find_volume(backup_row, volumes)
    return vol.root if vol is not None else None


def _find_volume(backup_row, volumes):
    for vol in volumes:
        if getattr(vol, "uuid", None) and vol.uuid == backup_row["uuid"]:
            return vol
    return None


def trash_bytes(b_root: str) -> int:
    """Tamaño total de la papelera de retirados de B; 0 si no existe.

    Si B se ha desconectado a mitad del recorrido se propaga como DiskLost("B").
    """
    total = 0
    try:
        for root, dirs, names in os.walk(mirror.long_path(mirror._with_slash(b_root) + TRASH_DIR)):
            dirs[:] = [d for d in dirs if not mirror._is_link(os.path.join(root, d))]
            for name in names:
                total += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
    except OSError:
        if not mirror._volume_alive(b_root):
            raise mirror.DiskLost("B")
        raise
    return total


def _ensure_backup_dir(b_root: str, emit: Callable[[dict], None]) -> None:
    """Crea la carpeta interna de B y la marca oculta; si no se puede marcar, avisa y sigue."""
    path = mirror._with_slash(b_root) + BACKUP_DIR
    try:
        os.makedirs(mirror.long_path(path), exist_ok=True)
    except OSError as ex:
        if not mirror._volume_alive(b_root):
            raise mirror.DiskLost("B") from ex
        raise
    try:
        hidden = ctypes.windll.kernel32.SetFileAttributesW(mirror.long_path(path), 0x02)  # FILE_ATTRIBUTE_HIDDEN
    except (AttributeError, OSError) as ex:
        emit({"ev": "log", "msg": f"no se pudo ocultar {path}: {ex}"})
        return
    if not hidden:
        emit({"ev": "log", "msg": f"no se pudo ocultar {path}"})


def _check_disk_a(root_a: str, a, emit: Callable[[dict], None]) -> bool:
    """Comprueba que la unidad es el disco A (existe y su .diogenes_id coincide)."""
    want = a["uuid"]
    if not root_a or not os.path.isdir(root_a) or (want and drives.read_id_file(root_a) != want):
        emit({"ev": "error", "msg": f"La unidad {root_a} no es el disco {a['name']}."})
        return False
    return True


def _same_root(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _root_is_backup(b_root: str, b) -> bool:
    """True si la raíz es de la copia: su .diogenes_id, si existe, lleva el uuid de la copia."""
    found = drives.read_id_file(b_root)
    return found is None or found == b["uuid"]


def _relocate(side: str, dr: DiskRoot, a, b) -> str | None:
    """Busca de nuevo el disco perdido por su uuid (o serie si no tiene .diogenes_id)."""
    volumes = drives.list_volumes(False)
    if side == "B":
        root = find_backup_root(b, volumes)
        if root is not None:
            return root
        for vol in volumes:
            if not getattr(vol, "uuid", None) and dr.serial and vol.serial == dr.serial:
                return vol.root
        return None
    if not a["uuid"]:
        return dr.root
    for vol in volumes:
        if vol.uuid == a["uuid"]:
            return vol.root
    for vol in volumes:
        if not getattr(vol, "uuid", None) and dr.serial and vol.serial == dr.serial:
            return vol.root
    return None


def _wait_disk(side: str, job: _Job, a, b, emit, ctl) -> bool:
    """Espera a que vuelva el disco perdido y lo localiza por uuid (puede cambiar de letra)."""
    if side == "A":
        dr = DiskRoot(job.a_root, a, emit, ctl)
    else:
        dr = DiskRoot(job.b_root, {"uuid": b["uuid"], "serial": b["serial"]}, emit, ctl)
    if not dr.wait():
        return False
    root = _relocate(side, dr, a, b)
    if root is None:
        return False
    if side == "A":
        job.a_root = mirror._with_slash(root)
    else:
        job.b_root = mirror._with_slash(root)
    return True


class _Job:
    """Operación concreta sobre el par A → B, con las rutas ya resueltas."""

    def __init__(self, kind: str, b, a, lib, emit, ctl, a_root: str, b_root: str, roots):
        self.kind = kind
        self.b = b
        self.a = a
        self.bid = b["id"]
        self.lib = lib
        self.emit = emit
        self.ctl = ctl
        self.a_root = a_root
        self.b_root = b_root
        self.roots = roots
        self.fixed_roots = roots is not None

    @property
    def src(self) -> str:
        return mirror._with_slash(self.a_root)

    @property
    def dst(self) -> str:
        return self.b_root + (self.b["mirror_dir"] or "")

    @property
    def trash(self) -> str:
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        return self.b_root + TRASH_DIR + "\\" + stamp + "\\"

    def execute(self) -> int:
        if self.kind == "check":
            return self.check()
        if self.kind == "copy":
            return self.copy()
        if self.kind == "verify":
            return self.verify()
        return self.empty_trash()

    def _save(self, **fields) -> None:
        self.lib.update_backup(self.bid, **fields)

    def _finish(self, stopped: bool = False) -> int:
        if stopped or self.ctl.stop:
            self.emit({"ev": "stopped"})
            return 2
        self.emit({"ev": "done"})
        return 0

    def lost(self, side: str) -> int:
        name = "A" if side == "A" else "de copia"
        self._save(state="error", message=f"Se desconectó el disco {name} y no volvió.")
        return 1

    def check(self) -> int:
        plan = mirror.compare(self.src, self.dst, self.emit, self.ctl, self.roots)
        if plan.stopped:
            return self._finish(stopped=True)
        clean = plan.ok and not plan.unreadable
        state = "ok" if clean else "pending"
        fields = {
            "last_check": now_iso(),
            "missing_files": len(plan.missing) + len(plan.changed),
            "missing_bytes": plan.copy_bytes,
            "extra_files": len(plan.extra),
            "trash_bytes": trash_bytes(self.b_root),
            "state": state,
            "message": (f"{len(plan.unreadable)} carpetas no se pudieron leer" if plan.unreadable else ""),
        }
        if clean:
            fields["last_sync"] = now_iso()
        self._save(**fields)
        self.emit({"ev": "mirror", "kind": "check", "state": state,
                   "missing_files": fields["missing_files"], "missing_bytes": fields["missing_bytes"],
                   "extra_files": fields["extra_files"]})
        if clean:
            self.catalog_copy()
        self.log(self._check_summary(plan))
        return self._finish()

    def copy(self) -> int:
        plan = mirror.compare(self.src, self.dst, self.emit, self.ctl, self.roots)
        if plan.stopped:
            return self._finish(stopped=True)
        self._save(state="pending")
        try:
            res = mirror.apply(plan, self.src, self.dst, self.trash, self.emit, self.ctl, self.roots)
        except mirror.NotEnoughSpace as ex:
            message = (f"Falta espacio en la copia: hacen falta {fmt_size(ex.needed)} "
                       f"y hay {fmt_size(ex.free)} libres.")
            self._save(state="pending", message=message, last_check=now_iso(),
                       missing_files=len(plan.missing) + len(plan.changed),
                       missing_bytes=plan.copy_bytes, extra_files=len(plan.extra))
            self.emit({"ev": "error", "msg": message})
            return 1
        ok = not res.failed and not res.stopped and not plan.unreadable
        fields = {"last_check": now_iso(), "extra_files": 0, "trash_bytes": trash_bytes(self.b_root)}
        if ok:
            fields.update(state="ok", last_sync=now_iso(), missing_files=0, missing_bytes=0, message="")
        else:
            if res.stopped:
                message = "copia parada a medias"
            elif res.failed:
                message = f"{len(res.failed)} ficheros no se pudieron copiar: {res.failed[0][0]}…"
            else:
                message = f"{len(plan.unreadable)} carpetas no se pudieron leer"
            fields.update(state="pending",
                          missing_files=len(plan.missing) + len(plan.changed) - res.copied,
                          missing_bytes=plan.copy_bytes - res.copied_bytes, message=message)
        self._save(**fields)
        self.emit({"ev": "mirror", "kind": "copy", "state": fields["state"], "copied": res.copied,
                   "copied_bytes": res.copied_bytes, "retired": res.retired,
                   "failed": len(res.failed)})
        for rel, msg in res.failed:
            self.emit({"ev": "log", "msg": f"{rel}: {msg}"})
        if not (res.stopped or self.ctl.stop):
            self.catalog_copy()
        self.log(self._copy_summary(res))
        return self._finish(stopped=res.stopped)

    def verify(self) -> int:
        res = mirror.verify(self.src, self.dst, self.trash, self.emit, self.ctl, self.roots)
        diffs = res.missing + res.changed + res.extra
        if res.failed or res.unreadable or diffs:
            state = "pending"
        elif res.stopped:
            state = self.b["state"]  # parada sin hallazgos: no dice nada nuevo de la copia
        else:
            state = "ok"
        message = (f"verificación a fondo: {fmt_int(res.checked)} ficheros comprobados, "
                   f"{fmt_int(len(res.repaired))} reparados")
        if res.failed:
            message += f", {len(res.failed)} fallos"
        if diffs:
            message += f", {fmt_int(diffs)} diferencias"
        if res.unreadable:
            message += f", {len(res.unreadable)} sin leer"
        if res.stopped:
            message += ", parada a medias"
        self._save(last_check=now_iso(), state=state, message=message)
        self.emit({"ev": "mirror", "kind": "verify", "state": state, "checked": res.checked,
                   "checked_bytes": res.checked_bytes, "repaired": len(res.repaired),
                   "failed": len(res.failed)})
        for rel, msg in res.failed:
            self.emit({"ev": "log", "msg": f"{rel}: {msg}"})
        self.log(f"{fmt_int(res.checked)} ficheros comprobados, {fmt_int(len(res.repaired))} reparados")
        return self._finish(stopped=res.stopped)

    def empty_trash(self) -> int:
        freed = mirror.empty_dir(self.b_root + TRASH_DIR)
        self._save(trash_bytes=0)
        self.emit({"ev": "mirror", "kind": "empty-trash", "freed": freed})
        self.log(f"{fmt_size(freed)} liberados")
        return self._finish()

    def catalog_copy(self) -> None:
        try:
            backup(Path(self.b_root) / CATALOG_DIR, keep=CATALOG_KEEP)
        except Exception as ex:
            self.emit({"ev": "log", "msg": f"no se pudo copiar el catálogo en la copia: {ex}"})

    def log(self, summary: str) -> None:
        line = f"{now_iso()} · {LABELS[self.kind]} · {self.a['name']} · {summary}\n"
        try:
            with open(mirror.long_path(self.b_root + LOG_FILE), "a", encoding="utf-8") as f:
                f.write(line)
        except OSError as ex:
            self.emit({"ev": "log", "msg": f"no se pudo escribir el registro de la copia: {ex}"})

    @staticmethod
    def _check_summary(plan) -> str:
        if plan.ok:
            return "al día"
        parts = [fmt_missing(len(plan.missing) + len(plan.changed), plan.copy_bytes)]
        if plan.extra:
            parts.append(f"sobran {fmt_int(len(plan.extra))} ficheros")
        if plan.unreadable:
            parts.append(f"{len(plan.unreadable)} sin leer")
        return ", ".join(parts)

    @staticmethod
    def _copy_summary(res) -> str:
        parts = [f"copiados {fmt_int(res.copied)} ficheros ({fmt_size(res.copied_bytes)})",
                 f"retirados {fmt_int(res.retired)}"]
        if res.failed:
            parts.append(f"{len(res.failed)} fallos")
        return ", ".join(parts)


def run(kind: str, backup_id: int, root_a: str, emit: Callable[[dict], None], ctl,
        lib=None, volumes=None, _roots: mirror.Roots | None = None) -> int:
    """Ejecuta la operación y devuelve 0 si terminó, 1 si no pudo o falló y 2 si se paró.

    `_roots` solo existe para las pruebas: sustituye a las raíces de volumen calculadas
    a partir de las letras de unidad.
    """
    if kind not in KINDS:
        emit({"ev": "error", "msg": f"operación de espejo desconocida: {kind}"})
        return 1
    lib = Library() if lib is None else lib
    volumes = drives.list_volumes(False) if volumes is None else volumes
    b = lib.backup(backup_id)
    if b is None:
        emit({"ev": "error", "msg": "Esa copia no está en el catálogo."})
        return 1
    a = lib.disk(b["disk_id"])
    if a is None:
        emit({"ev": "error", "msg": "El disco del que es copia no está en el catálogo."})
        return 1
    vol = _find_volume(b, volumes)
    if vol is None:
        emit({"ev": "error", "msg": f"No se encuentra el disco de copia ({b['label']}). Comprueba que está conectado."})
        return 1
    if kind != "empty-trash" and _same_root(root_a, vol.root):
        emit({"ev": "error", "msg": "El disco de origen y el de copia no pueden ser el mismo."})
        return 1
    lib.touch_backup(backup_id, vol)
    if kind != "empty-trash" and not _check_disk_a(root_a, a, emit):
        return 1

    job = _Job(kind, b, a, lib, emit, ctl, root_a, mirror._with_slash(vol.root), _roots)
    restarts = 0
    while True:
        if ctl.stop:
            emit({"ev": "stopped"})
            return 2
        if not job.fixed_roots:
            job.roots = mirror.Roots(job.src[:3], job.b_root[:3])
        try:
            if not _root_is_backup(job.b_root, b):
                return job.lost("B")
            _ensure_backup_dir(job.b_root, emit)
            return job.execute()
        except mirror.DiskLost as ex:
            if restarts >= MAX_RESTARTS or not _wait_disk(ex.side, job, a, b, emit, ctl):
                if ctl.stop:
                    emit({"ev": "stopped"})
                    return 2
                return job.lost(ex.side)
            restarts += 1
        except Exception as ex:
            lib.update_backup(backup_id, state="error", message=str(ex))
            raise
