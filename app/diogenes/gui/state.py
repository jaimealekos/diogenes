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
    backup_pair_ready = Signal(int, int)      # disk_id, backup_id

    def __init__(self):
        super().__init__()
        self.lib = Library()
        self.settings = Settings()
        self.connected: dict[int, drives.Volume] = {}   # disk_id -> volumen montado
        self.backups_connected: dict[int, drives.Volume] = {}   # backup_id -> volumen de copia
        self.volumes: list[drives.Volume] = []
        self._ready_pairs: set[tuple[int, int]] = set()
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
        new_backups: dict[int, drives.Volume] = {}
        backup_disks: dict[int, int] = {}
        for v in vols:
            b = self.lib.backup_by_uuid(v.uuid) if v.uuid else None
            if b is not None:
                new_backups[b["id"]] = v
                backup_disks[b["id"]] = b["disk_id"]
                self.lib.touch_backup(b["id"], v)
                continue
            if v.copy_of is not None:
                continue  # copia de otro catálogo o desasignada: ni disco ni volumen nuevo
            d = self.lib.find_disk_for_volume(v)
            if d is not None:
                new_conn[d["id"]] = v
            if not self._first and v.letter not in old_letters and not v.is_system:
                self.volume_appeared.emit(v, d)
        prev = self.connected
        prev_backups = self.backups_connected
        self.connected = new_conn
        self.backups_connected = new_backups
        self._first = False
        if set(prev) != set(new_conn) or set(prev_backups) != set(new_backups) or force:
            self.connected_changed.emit()
        # El par se avisa solo la primera vez que están A y B conectados juntos.
        pairs = {(did, bid) for bid, did in backup_disks.items() if did in new_conn}
        for did, bid in pairs - self._ready_pairs:
            self.backup_pair_ready.emit(did, bid)
        self._ready_pairs = pairs

    def letter(self, disk_id: int) -> str | None:
        v = self.connected.get(disk_id)
        return v.letter if v else None

    def backup_root(self, bid: int) -> str | None:
        v = self.backups_connected.get(bid)
        return v.root if v else None

    def source_root(self, disk_id: int) -> str | None:
        v = self.connected.get(disk_id)
        if v is not None:
            return v.root
        for b in self.lib.backups(disk_id):
            vol = self.backups_connected.get(b["id"])
            if vol is not None and b["state"] == "ok":
                return vol.root + (b["mirror_dir"] or "")
        return None

    def via_backup(self, disk_id: int) -> bool:
        return disk_id not in self.connected and self.source_root(disk_id) is not None

    def unknown_volumes(self) -> list[drives.Volume]:
        result = []
        for v in self.volumes:
            if not v.external or v.is_system:
                continue
            if v.uuid and self.lib.backup_by_uuid(v.uuid):
                continue
            if v.copy_of is not None:
                continue
            if self.lib.find_disk_for_volume(v) is not None:
                continue
            result.append(v)
        return result

    def abs_path(self, row) -> str | None:
        root = self.source_root(row["disk_id"])
        if not root:
            return None
        return root + row["path"]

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
            root = self.source_root(folder_row["disk_id"])
            if root:
                p = root + folder_row["path"]
                if os.path.exists(p):
                    os.startfile(p)
                    return True
        return False
