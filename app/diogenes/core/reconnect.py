"""Tolerancia a desconexiones: puertos USB flojos que sueltan el disco un instante.

Si el disco desaparece a mitad de trabajo, esperamos a que vuelva (aunque sea con otra letra,
lo reconocemos por su fichero .diogenes_id o su número de serie) y seguimos donde estábamos.
"""
from __future__ import annotations

import os
import time

from . import drives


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
            if self.uuid:
                u = drives.read_id_file(self.root)
                return u is None or u == self.uuid
            return True
        except OSError:
            return False

    def _find(self) -> str | None:
        try:
            for v in drives.list_volumes(with_bus=False):
                if (self.uuid and v.uuid == self.uuid) or (not self.uuid and self.serial and v.serial == self.serial):
                    return v.root
        except Exception:
            pass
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
