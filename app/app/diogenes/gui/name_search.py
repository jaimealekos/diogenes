"""Diálogo de búsqueda rápida por nombre de carpeta o fichero."""
from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from . import skin as S
from .common import head, label

DEBOUNCE_MS = 120


def _parent_path(path: str, name: str) -> str:
    """Ruta de la carpeta contenedora a partir de la ruta del fichero."""
    if name and path.endswith(name):
        return path[:-len(name)].rstrip("\\/")
    for sep in ("\\", "/"):
        if sep in path:
            return path.rsplit(sep, 1)[0]
    return ""


class NameSearchDialog(QDialog):
    """Ventana modal para localizar carpetas y ficheros por su nombre."""

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setModal(True)
        self.setWindowTitle("Buscar por nombre")
        self.resize(620, 460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        lay.addWidget(head("Buscar por nombre"))
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Nombre de fichero o carpeta…")
        lay.addWidget(self.edit)
        self.listw = QListWidget()
        lay.addWidget(self.listw, 1)
        self.status = label("")
        lay.addWidget(self.status)
        self.hint = label("Doble clic o Enter para abrir · Esc para cerrar", "Dim")
        lay.addWidget(self.hint)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(DEBOUNCE_MS)
        self.timer.timeout.connect(self.refresh)
        self.edit.textChanged.connect(lambda *_: self.timer.start())
        self.edit.returnPressed.connect(self._activate_current)
        self.listw.itemActivated.connect(self._activate)
        self.refresh()

    def refresh(self) -> None:
        """Repite la búsqueda con el texto actual de la caja."""
        self.timer.stop()
        self.status.setText("")
        self.listw.clear()
        text = self.edit.text()
        if not text.strip():
            return
        try:
            folders = self.lib.find_folders_by_name(text)
            files = self.lib.find_files_by_name(text)
        except Exception as ex:
            self.status.setText(f"Error al buscar: {ex}")
            return
        if not folders and not files:
            item = QListWidgetItem("Sin coincidencias")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setForeground(QBrush(S.current().c("text-secondary")))
            self.listw.addItem(item)
            return
        if folders:
            self._add_section(f"Carpetas ({len(folders)})")
            for row in folders:
                n = row["file_count"] or 0
                extra = f" · {n} ficheros" if n else ""
                item = QListWidgetItem(S.current().icon("folder"), f"{row['name']} · {row['disk_name']}{extra}")
                item.setToolTip(row["path"] or "")
                item.setData(Qt.ItemDataRole.UserRole, ("folder", row))
                self.listw.addItem(item)
        if files:
            self._add_section(f"Ficheros ({len(files)})")
            for row in files:
                parent = _parent_path(row["path"] or "", row["name"] or "")
                item = QListWidgetItem(f"{row['name']} · {row['disk_name']} · {parent}")
                item.setData(Qt.ItemDataRole.UserRole, ("file", row))
                self.listw.addItem(item)
        first = self._first_result_item()
        if first is not None:
            self.listw.setCurrentItem(first)

    def _add_section(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setForeground(QBrush(S.current().c("text")))
        self.listw.addItem(item)

    def _first_result_item(self) -> QListWidgetItem | None:
        for i in range(self.listw.count()):
            item = self.listw.item(i)
            if item.data(Qt.ItemDataRole.UserRole):
                return item
        return None

    def _activate_current(self) -> None:
        item = self.listw.currentItem()
        if item is None or not item.data(Qt.ItemDataRole.UserRole):
            item = self._first_result_item()
        if item is not None:
            self._activate(item)

    def _activate(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, row = data
        if kind == "folder":
            self.state.open_folder_requested.emit(row["id"])
            self.accept()
            return
        if kind == "file":
            if self.state.open_file(row):
                self.accept()
            elif self.state.source_root(row["disk_id"]) is not None:
                self.status.setText("El fichero ya no está en su sitio: puede que se haya movido o renombrado.")
            else:
                self.status.setText(f"«{row['disk_name']}» no está conectado.")
