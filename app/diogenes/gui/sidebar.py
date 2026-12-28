"""Panel izquierdo: colecciones y discos, añadir disco, trabajos en curso y Diógenes."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QIcon, QPen
from PySide6.QtWidgets import (QHBoxLayout, QInputDialog, QMenu, QMessageBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget, QAbstractItemView)

from ..core.backup_status import disk_backup_status
from ..core.util import fmt_hours, fmt_int, fmt_size, norm
from . import skin as S
from .backup_dialogs import backups_by_disk
from .common import button, head
from .lamina import PlatePanel
from .disk_tasks import task_view

ROLE_KIND = Qt.ItemDataRole.UserRole + 1
ROLE_ID = Qt.ItemDataRole.UserRole + 2
SIZE_COL_W = 84                # icono de la copia y capacidad («24 TB»)
SIDE_MARGIN = 16               # la lista llega a este margen; su texto y el resto, 8 px más adentro
INSET = 8
MIN_PLATE_PANEL_H = 260        # nombre, un trozo de lámina y su pie
MIN_TREE_SHARE = 0.45          # parte de la columna que la lámina deja siempre a la lista
STATUS_ICON = {"none": "minus", "ok": "ok", "stale": "warning", "error": "error"}   # copia de cada disco


def capacity_tenths(disk) -> int:
    """Capacidad en décimas de TB, tal como se enseña: así el total cuadra con las cifras de la lista."""
    return round((disk["total_bytes"] or 0) / 1e11)


def fmt_tenths(tenths: int) -> str:
    return f"{tenths / 10:.1f}".removesuffix(".0").replace(".", ",") + " TB" if tenths else ""


class CollectionTree(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("DiskTree")
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.setIndentation(16)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setExpandsOnDoubleClick(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.setColumnWidth(0, max(80, self.viewport().width() - SIZE_COL_W))
        self.setColumnWidth(1, SIZE_COL_W)

    def drawRow(self, p, option, index):
        """Sobre el total, una raya de lado a lado, como en una suma en papel."""
        super().drawRow(p, option, index)
        if index.siblingAtColumn(0).data(ROLE_KIND) == "total":
            p.setPen(QPen(S.current().c("text-secondary"), 0))   # 0: un píxel de pantalla, sea cual sea la escala
            y = option.rect.top()
            p.drawLine(INSET, y, self.viewport().width() - INSET, y)

    def content_height(self) -> int:
        """Alto de todas las filas a la vista, sin desplazar."""
        rows = sum(1 + (it.childCount() if it.isExpanded() else 0)
                   for it in map(self.topLevelItem, range(self.topLevelItemCount())))
        return rows * max(1, self.sizeHintForRow(0)) + 2


class Sidebar(QWidget):
    disk_selected = Signal(int)
    collection_selected = Signal(int)
    all_selected = Signal()
    add_disk_requested = Signal()
    disk_sheet_requested = Signal(int)
    rescan_requested = Signal(int)
    backup_requested = Signal(int)

    def __init__(self, state, jobs, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.setObjectName("SidePane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SIDE_MARGIN, INSET, SIDE_MARGIN, SIDE_MARGIN)
        lay.setSpacing(0)
        # la lámina del guion, arriba; el índice de colecciones, debajo
        self.mascot = PlatePanel(lambda: self.jobs.jobs, lambda: not state.lib.disks())
        plate_row = QHBoxLayout()
        plate_row.setContentsMargins(INSET, 0, INSET, 0)
        plate_row.addWidget(self.mascot)
        lay.addLayout(plate_row)
        self.add_btn = button("Añadir disco", "plus", "Flat", cb=self.add_disk_requested.emit)
        self.add_btn.setToolTip("Busca discos externos conectados y los añade al catálogo")
        title_row = QHBoxLayout()
        title_row.setContentsMargins(INSET, INSET, 0, 4)
        title_row.addWidget(head("Colecciones"), 1)
        title_row.addWidget(self.add_btn)
        lay.addLayout(title_row)
        self.tree = CollectionTree()
        self.tree.itemClicked.connect(self._clicked)
        self.tree.itemDoubleClicked.connect(self._dbl)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemExpanded.connect(lambda *_: self._fit())
        self.tree.itemCollapsed.connect(lambda *_: self._fit())
        lay.addWidget(self.tree, 1)
        state.catalog_changed.connect(self.reload)
        state.connected_changed.connect(self.reload)
        self.reload()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        """Reparte el alto: la lista entera si cabe y el resto para la lámina, sin pasar de su tamaño."""
        chrome = self.add_btn.sizeHint().height() + INSET + 4 + INSET + SIDE_MARGIN
        free = self.height() - chrome
        tree_h = min(self.tree.content_height(), int(free * MIN_TREE_SHARE))
        natural = self.mascot.natural_height(self.width() - 2 * (SIDE_MARGIN + INSET))
        self.mascot.setFixedHeight(max(MIN_PLATE_PANEL_H, min(natural, free - tree_h)))

    # ------------------------------------------------------------------
    def reload(self):
        sk = S.current()
        sel = self.tree.currentItem()
        sel_key = (sel.data(0, ROLE_KIND), sel.data(0, ROLE_ID)) if sel else None
        self.tree.clear()
        lib = self.state.lib
        allit = QTreeWidgetItem(["Toda la biblioteca", ""])
        allit.setToolTip(0, "Toda la biblioteca")
        allit.setData(0, ROLE_KIND, "all")
        self.tree.addTopLevelItem(allit)
        backups = backups_by_disk(lib)
        now = datetime.now()
        for c in lib.collections():
            ci = QTreeWidgetItem([c['name'], ""])
            ci.setData(0, ROLE_KIND, "col")
            ci.setData(0, ROLE_ID, c["id"])
            ci.setFont(0, sk.font(2, "medium"))
            self.tree.addTopLevelItem(ci)
            disks = lib.disks(c["id"])
            for d in disks:
                on = d["id"] in self.state.connected
                via = self.state.via_backup(d["id"])
                closed = bool(d["closed"])
                status = disk_backup_status(d, backups.get(d["id"], []), now)
                di = QTreeWidgetItem([d["name"], fmt_tenths(capacity_tenths(d))])
                di.setData(0, ROLE_KIND, "disk")
                di.setData(0, ROLE_ID, d["id"])
                di.setForeground(0, QBrush(sk.c("accent-text") if (on or via) else sk.c("text")))
                if on or via:
                    di.setFont(0, sk.font(2, "medium"))
                warn = self._stale_days(d)
                marks = {"none": "text-secondary", "ok": "text-tertiary", "stale": "warning-text", "error": "error-text"}
                role = "warning-text" if status.mark == "none" and warn and warn > 730 and not on \
                    else marks[status.mark]
                di.setForeground(1, QBrush(sk.c("text-secondary")))
                di.setIcon(1, QIcon(sk.pixmap(STATUS_ICON[status.mark], sk.hex(role), 16)))
                di.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                tip = [d["name"], f"etiqueta: {d['label'] or '—'} · {d['fs'] or ''}",
                       f"{fmt_int(d['file_count'])} ficheros · {fmt_size(d['total_size'])} · {fmt_hours(d['media_seconds'])}",
                       f"conectado en {self.state.letter(d['id'])}" if on else f"visto por última vez: {d['last_seen'] or '—'}"]
                tip.append(status.text)
                if warn and warn > 730 and not on:
                    tip.append(f"lleva {warn // 365} años sin conectarse")
                if via:
                    root = self.state.source_root(d["id"]) or ""
                    tip.append(f"accesible desde su copia en {root[:2]}")
                if closed:
                    tip.append("disco completado")
                di.setToolTip(0, "\n".join(tip))
                ci.addChild(di)
            self._add_total(ci, c["id"], disks)
            ci.setExpanded(c["id"] not in self.state.settings["collapsed_collections"])
        if sel_key:
            it = self._find(sel_key)
            if it:
                self.tree.setCurrentItem(it)
        self._fit()

    def _add_total(self, parent, cid, disks):
        """Última fila de la colección, con la suma de capacidades; con un solo disco no hay nada que sumar."""
        tenths = [t for t in map(capacity_tenths, disks) if t]
        if len(tenths) < 2:
            return
        sk = S.current()
        it = QTreeWidgetItem(["Total", fmt_tenths(sum(tenths))])
        it.setData(0, ROLE_KIND, "total")
        it.setData(0, ROLE_ID, cid)
        it.setFlags(Qt.ItemFlag.NoItemFlags)   # ni se elige ni se resalta
        it.setForeground(0, QBrush(sk.c("text-secondary")))
        it.setForeground(1, QBrush(sk.c("text")))
        it.setFont(1, sk.font(2, "bold"))
        it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        parent.addChild(it)

    def _stale_days(self, d):
        try:
            return (datetime.now() - datetime.strptime(d["last_seen"][:10], "%Y-%m-%d")).days
        except Exception:
            return None

    def _find(self, key):
        for i in range(self.tree.topLevelItemCount()):
            t = self.tree.topLevelItem(i)
            if (t.data(0, ROLE_KIND), t.data(0, ROLE_ID)) == key:
                return t
            for j in range(t.childCount()):
                c = t.child(j)
                if (c.data(0, ROLE_KIND), c.data(0, ROLE_ID)) == key:
                    return c
        return None

    def select_disk(self, did):
        it = self._find(("disk", did))
        if it:
            self.tree.setCurrentItem(it)

    def clear_selection(self):
        self.tree.clearSelection()
        self.tree.setCurrentItem(None)

    def _clicked(self, it, col):
        k = it.data(0, ROLE_KIND)
        if k == "disk":
            if col == 1:
                self.backup_requested.emit(it.data(0, ROLE_ID))
                return
            self.disk_selected.emit(it.data(0, ROLE_ID))
        elif k == "col":
            self._toggle(it)
            self.collection_selected.emit(it.data(0, ROLE_ID))
        elif k == "all":
            self.all_selected.emit()

    def _toggle(self, it):
        """Clic en el nombre de una colección: pliega o despliega sus discos (se recuerda)."""
        it.setExpanded(not it.isExpanded())
        cid = it.data(0, ROLE_ID)
        collapsed = [c for c in self.state.settings["collapsed_collections"] if c != cid]
        if not it.isExpanded():
            collapsed.append(cid)
        self.state.settings["collapsed_collections"] = collapsed

    def _dbl(self, it, col):
        if it.data(0, ROLE_KIND) == "disk":
            self.disk_sheet_requested.emit(it.data(0, ROLE_ID))

    def _menu(self, pos):
        it = self.tree.itemAt(pos)
        if it is not None and it.data(0, ROLE_KIND) == "total":
            it = it.parent()
        lib = self.state.lib
        m = QMenu(self)
        if it is None or it.data(0, ROLE_KIND) == "all":
            m.addAction("Nueva colección…", self._new_collection)
        elif it.data(0, ROLE_KIND) == "col":
            cid = it.data(0, ROLE_ID)
            m.addAction("Nueva colección…", self._new_collection)
            m.addAction("Renombrar colección…", lambda: self._rename_collection(cid))
            m.addAction("Borrar colección (vacía)", lambda: self._delete_collection(cid))
        else:
            did = it.data(0, ROLE_ID)
            on = did in self.state.connected
            m.addAction("Ficha del disco…", lambda: self.disk_sheet_requested.emit(did))
            m.addAction("Explorar carpetas", lambda: self.disk_selected.emit(did))
            m.addAction("Renombrar…", lambda: self._rename_disk(did))
            mv = m.addMenu("Mover a colección")
            for c in lib.collections():
                mv.addAction(c["name"], lambda cid=c["id"]: self._move_disk(did, cid))
            m.addSeparator()
            a = m.addAction("Re-escanear cambios", lambda: self.rescan_requested.emit(did))
            scan = task_view("scan", lib.disk_pending(did), on, did, self.jobs.jobs)
            a.setEnabled(scan.action is not None)
            m.addSeparator()
            m.addAction("Copia de seguridad…", lambda: self.backup_requested.emit(did))
            if lib.disk(did)["closed"]:
                m.addAction("Marcar como no completado", lambda: self._set_closed(did, False))
            else:
                m.addAction("Marcar como completado", lambda: self._set_closed(did, True))
            if lib.disk(did)["backup_offsite"]:
                m.addAction("Quitar marca de copia fuera de casa", lambda: self._set_offsite(did, False))
            else:
                m.addAction("Marcar copia fuera de casa", lambda: self._set_offsite(did, True))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _collection_name_taken(self, name, exclude_id=None):
        key = norm(name)
        return any(norm(c["name"]) == key and c["id"] != exclude_id for c in self.state.lib.collections())

    def _new_collection(self):
        name, ok = QInputDialog.getText(self, "Nueva colección", "Nombre de la colección:")
        if not (ok and name.strip()):
            return
        name = name.strip()
        if self._collection_name_taken(name):
            QMessageBox.warning(self, "Colección", f"Ya existe una colección llamada «{name}».")
            return
        self.state.lib.add_collection(name)
        self.state.catalog_changed.emit()

    def _rename_collection(self, cid):
        cur = next((c["name"] for c in self.state.lib.collections() if c["id"] == cid), "")
        name, ok = QInputDialog.getText(self, "Renombrar colección", "Nuevo nombre:", text=cur)
        if not (ok and name.strip()):
            return
        name = name.strip()
        if self._collection_name_taken(name, exclude_id=cid):
            QMessageBox.warning(self, "Colección", f"Ya existe una colección llamada «{name}».")
            return
        self.state.lib.rename_collection(cid, name)
        self.state.catalog_changed.emit()

    def _delete_collection(self, cid):
        if not self.state.lib.delete_collection(cid):
            QMessageBox.information(self, "Colección", "La colección tiene discos. Muévelos antes de borrarla.")
        self.state.catalog_changed.emit()

    def _rename_disk(self, did):
        d = self.state.lib.disk(did)
        name, ok = QInputDialog.getText(self, "Renombrar disco", f"Nombre para {d['label'] or d['name']}:",
                                        text=d["name"])
        if ok and name.strip():
            self.state.lib.update_disk(did, name=name.strip())
            self.state.catalog_changed.emit()

    def _move_disk(self, did, cid):
        self.state.lib.update_disk(did, collection_id=cid)
        self.state.catalog_changed.emit()

    def _set_closed(self, did, closed):
        self.state.lib.set_closed(did, closed)
        self.state.catalog_changed.emit()

    def _set_offsite(self, did, on):
        self.state.lib.set_backup_offsite(did, on)
        self.state.catalog_changed.emit()
