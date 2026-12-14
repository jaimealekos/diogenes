"""Panel izquierdo: colecciones y discos, añadir disco, trabajos en curso y Diógenes."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (QInputDialog, QMenu, QMessageBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget, QAbstractItemView)

from ..core.backup_status import disk_backup_status
from ..core.util import fmt_hours, fmt_int, fmt_size
from . import skin as S
from .backup_dialogs import backups_by_disk
from .common import button, head
from .lamina import PlatePanel
from .disk_tasks import task_view

ROLE_KIND = Qt.ItemDataRole.UserRole + 1
ROLE_ID = Qt.ItemDataRole.UserRole + 2


class CollectionTree(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.setIndentation(8)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setExpandsOnDoubleClick(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.setColumnWidth(0, max(80, self.viewport().width() - 66))
        self.setColumnWidth(1, 64)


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
        lay.setContentsMargins(26, 16, 22, 10)
        lay.setSpacing(6)
        # libro: la lámina es el frontispicio, arriba; el índice de colecciones debajo
        self.mascot = PlatePanel(lambda: self.jobs.jobs, lambda: not state.lib.disks())
        lay.addWidget(self.mascot, 5)
        lay.addWidget(head("colecciones"))
        self.tree = CollectionTree()
        self.tree.itemClicked.connect(self._clicked)
        self.tree.itemDoubleClicked.connect(self._dbl)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.tree, 2)
        self.add_btn = button("+ añadir disco", cb=self.add_disk_requested.emit)
        self.add_btn.setToolTip("Busca discos externos conectados y los añade al catálogo")
        lay.addWidget(self.add_btn)
        state.catalog_changed.connect(self.reload)
        state.connected_changed.connect(self.reload)
        self.reload()

    # ------------------------------------------------------------------
    def reload(self):
        sk = S.current()
        sel = self.tree.currentItem()
        sel_key = (sel.data(0, ROLE_KIND), sel.data(0, ROLE_ID)) if sel else None
        self.tree.clear()
        lib = self.state.lib
        allit = QTreeWidgetItem(["toda la biblioteca", ""])
        allit.setToolTip(0, "Toda la biblioteca")
        allit.setData(0, ROLE_KIND, "all")
        allit.setForeground(0, QBrush(sk.c("dim")))
        self.tree.addTopLevelItem(allit)
        backups = backups_by_disk(lib)
        now = datetime.now()
        for c in lib.collections():
            ci = QTreeWidgetItem([c['name'], ""])
            ci.setData(0, ROLE_KIND, "col")
            ci.setData(0, ROLE_ID, c["id"])
            ci.setForeground(0, QBrush(sk.c("accent")))
            f = ci.font(0)
            f.setCapitalization(f.Capitalization.SmallCaps)
            f.setLetterSpacing(f.SpacingType.PercentageSpacing, 112)
            ci.setFont(0, f)
            self.tree.addTopLevelItem(ci)
            disks = lib.disks(c["id"])
            for d in disks:
                on = d["id"] in self.state.connected
                via = self.state.via_backup(d["id"])
                closed = bool(d["closed"])
                status = disk_backup_status(d, backups.get(d["id"], []), now)
                text = f"   {d['name']}"
                di = QTreeWidgetItem([text, f"{status.glyph} {self._cap(d)}"])
                di.setData(0, ROLE_KIND, "disk")
                di.setData(0, ROLE_ID, d["id"])
                di.setForeground(0, QBrush(sk.c("fg") if (on or via) else sk.c("dim")))
                if via:
                    font = di.font(0)
                    font.setItalic(True)
                    di.setFont(0, font)
                warn = self._stale_days(d)
                marks = {"none": "dim", "ok": "accent", "stale": "accent2", "error": "danger"}
                col1 = sk.c("accent2") if status.mark == "none" and warn and warn > 730 and not on \
                    else sk.c(marks.get(status.mark, "dim"))
                di.setForeground(1, QBrush(col1))
                di.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                tip = [d["name"], f"etiqueta: {d['label'] or '—'} · {d['fs'] or ''}",
                       f"{fmt_int(d['file_count'])} ficheros · {fmt_size(d['total_size'])} · {fmt_hours(d['media_seconds'])}",
                       f"conectado en {self.state.letter(d['id'])}" if on else f"visto por última vez: {d['last_seen'] or '—'}"]
                tip.append(status.text)
                if warn and warn > 730 and not on:
                    tip.append(f"⚠ lleva {warn // 365} años sin conectarse")
                if via:
                    root = self.state.source_root(d["id"]) or ""
                    tip.append(f"accesible desde su copia en {root[:2]}")
                if closed:
                    tip.append("disco completado")
                di.setToolTip(0, "\n".join(tip))
                ci.addChild(di)
            ci.setExpanded(c["id"] not in self.state.settings["collapsed_collections"])
        for s in lib.saved()[:0]:
            pass
        if sel_key:
            it = self._find(sel_key)
            if it:
                self.tree.setCurrentItem(it)

    def _cap(self, d):
        tb = (d["total_bytes"] or 0) / 1e12
        return f"{tb:.1f}T".replace(".", ",") if tb else ""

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
        lib = self.state.lib
        m = QMenu(self)
        if it is None or it.data(0, ROLE_KIND) == "all":
            m.addAction("nueva colección…", self._new_collection)
        elif it.data(0, ROLE_KIND) == "col":
            cid = it.data(0, ROLE_ID)
            m.addAction("nueva colección…", self._new_collection)
            m.addAction("renombrar colección…", lambda: self._rename_collection(cid))
            m.addAction("borrar colección (vacía)", lambda: self._delete_collection(cid))
        else:
            did = it.data(0, ROLE_ID)
            on = did in self.state.connected
            m.addAction("ficha del disco…", lambda: self.disk_sheet_requested.emit(did))
            m.addAction("explorar carpetas", lambda: self.disk_selected.emit(did))
            m.addAction("renombrar…", lambda: self._rename_disk(did))
            mv = m.addMenu("mover a colección")
            for c in lib.collections():
                mv.addAction(c["name"], lambda cid=c["id"]: self._move_disk(did, cid))
            m.addSeparator()
            a = m.addAction("re-escanear cambios", lambda: self.rescan_requested.emit(did))
            scan = task_view("scan", lib.disk_pending(did), on, did, self.jobs.jobs)
            a.setEnabled(scan.action is not None)
            m.addSeparator()
            m.addAction("copia de seguridad…", lambda: self.backup_requested.emit(did))
            if lib.disk(did)["closed"]:
                m.addAction("marcar como no completado", lambda: self._set_closed(did, False))
            else:
                m.addAction("marcar como completado", lambda: self._set_closed(did, True))
            if lib.disk(did)["backup_offsite"]:
                m.addAction("quitar marca de copia fuera de casa", lambda: self._set_offsite(did, False))
            else:
                m.addAction("marcar copia fuera de casa", lambda: self._set_offsite(did, True))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _new_collection(self):
        name, ok = QInputDialog.getText(self, "Nueva colección", "Nombre de la colección:")
        if ok and name.strip():
            self.state.lib.add_collection(name)
            self.state.catalog_changed.emit()

    def _rename_collection(self, cid):
        cur = next((c["name"] for c in self.state.lib.collections() if c["id"] == cid), "")
        name, ok = QInputDialog.getText(self, "Renombrar colección", "Nuevo nombre:", text=cur)
        if ok and name.strip():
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
