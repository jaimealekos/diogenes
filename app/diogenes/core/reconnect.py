"""Tolerancia a desconexiones: puertos USB flojos que sueltan el disco un instante.

Si el disco desaparece a mitad de trabajo, esperamos a que vuelva (aunque sea con otra letra,
lo reconocemos por su fichero .diogenes_id o su número de serie) y seguimos donde estábamos.
"""
from __future__ import annotations

import os
import time

from . import drives


def _volume_serial(root: str) -> str | None:
    """Número de serie del volumen montado en root; None si no se encuentra."""
    target = os.path.normcase(os.path.abspath(root)).rstrip("\\")
    for v in drives.list_volumes(with_bus=False):
        if os.path.normcase(os.path.abspath(v.root)).rstrip("\\") == target:
            return v.serial
    return None


class DiskRoot:
    def __init__(self, root: str, disk_row, emit, ctl, max_wait: float = 1800):
        self.root = root if root.endswith("\\") else root + "\\"
        self.uuid = disk_row["uuid"] if disk_row is not None else None
        self.serial = disk_row["serial"] if disk_row is not None else None
        self.emit = emit
        self.ctl = ctl
        self.max_wait = max_wait
        self.reconnects = 0

    def ok(self) -> bool:
        try:
            if not os.path.isdir(self.root):
                return False
            found = drives.read_id_file(self.root)
            if self.uuid and found is not None:
                return found == self.uuid
            if self.serial:
                current = _volume_serial(self.root)
                return (current or "").upper() == str(self.serial).upper()
            return not self.uuid
        except OSError as ex:
            self.emit({"ev": "log", "msg": f"no se pudo comprobar el disco {self.root}: {ex}"})
            return False

    def _find(self) -> str | None:
        try:
            for v in drives.list_volumes(with_bus=False):
                if self.uuid and v.uuid:
                    matches = v.uuid == self.uuid
                else:
                    matches = bool(self.serial) and v.serial == self.serial
                if matches:
                    return v.root
        except OSError as ex:
            self.emit({"ev": "log", "msg": f"no se pudieron listar los discos: {ex}"})
        return None

    def wait(self) -> bool:
        """Devuelve True cuando el disco está disponible (puede haber cambiado de letra)."""
        if self.ok():
            return True
        self.emit({"ev": "waiting", "msg": "disco desconectado · esperando a que vuelva…"})
        t0 = time.time()
        while time.time() - t0 < self.max_wait and not self.ctl.stop:
            time.sleep(1.0)
            r = self._find()
            if r:
                if r != self.root:
                    self.emit({"ev": "log", "msg": f"el disco ha vuelto como {r}"})
                    self.root = r
                time.sleep(1.5)  # dejar que Windows termine de montarlo
                if self.ok():
                    self.reconnects += 1
                    self.emit({"ev": "reconnected", "root": self.root})
                    return True
        return False
