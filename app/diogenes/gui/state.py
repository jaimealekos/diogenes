"""Estado compartido de la interfaz: biblioteca, preferencias, discos conectados."""
from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import QObject, QTimer, Signal

from ..core import drives
from ..core.library import Library
from ..core.settings import Settings


class AppState(QObject):
    connected_changed = Signal()
    catalog_changed = Signal()            # discos/colecciones cambiaron
    files_changed = Signal(list)          # metadatos de ficheros cambiaron (etiquetas, notas...)
    search_requested = Signal(str)        # cualquier parte pide una búsqueda
    open_folder_requested = Signal(int)   # abrir carpeta en el explorador interno
    volume_appeared = Signal(object, object)  # Volume, disk_row|None

    def __init__(self):
        super().__init__()
        self.lib = Library()
        self.settings = Settings()
        self.connected: dict[int, drives.Volume] = {}   # disk_id -> volumen montado
        self.volumes: list[drives.Volume] = []
        self._sig = None
        self._first = True
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(2500)

    def poll(self, force: bool = False):
        sig = drives.quick_signature()
        if sig == self._sig and not force:
            return
        self._sig = sig
        try:
            vols = drives.list_volumes(with_bus=True)
        except Exception:
            return
        old_letters = {v.letter for v in self.volumes}
        self.volumes = vols
        new_conn: dict[int, drives.Volume] = {}
        for v in vols:
            d = self.lib.find_disk_for_volume(v)
            if d is not None:
                new_conn[d["id"]] = v
            if not self._first and v.letter not in old_letters and not v.is_system:
                self.volume_appeared.emit(v, d)
        # registrar última vez visto
        for did, v in new_conn.items():
            if did not in self.connected:
                pass
        prev = self.connected
        self.connected = new_conn
        self._first = False
        if set(prev) != set(new_conn) or force:
            self.connected_changed.emit()

    def letter(self, disk_id: int) -> str | None:
        v = self.connected.get(disk_id)
        return v.letter if v else None

    def abs_path(self, row) -> str | None:
        l = self.letter(row["disk_id"])
        if not l:
            return None
        return l + "\\" + row["path"]

    def open_file(self, row) -> bool:
        p = self.abs_path(row)
        if p and os.path.exists(p):
            os.startfile(p)
            return True
        return False

    def reveal(self, row=None, folder_row=None, disk_id=None) -> bool:
        if row is not None:
            p = self.abs_path(row)
            if p and os.path.exists(p):
                subprocess.Popen(["explorer", "/select,", p])
                return True
            return False
        if folder_row is not None:
            l = self.letter(folder_row["disk_id"])
            if l:
                p = l + "\\" + folder_row["path"]
                if os.path.exists(p):
                    os.startfile(p)
                    return True
        return False
