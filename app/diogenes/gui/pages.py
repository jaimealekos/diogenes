"""Páginas secundarias: Jornadas, Cestas, Etiquetas y Trabajos."""
from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import date, timedelta

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QProgressDialog, QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QToolTip,
                               QVBoxLayout, QWidget)

from ..core.util import fmt_date, fmt_dur, fmt_int, fmt_size
from . import skin as S
from .common import FlowLayout, ascii_bar, button, head, html_escape, label
from .disk_tasks import ACTION_LABEL, LINK_LABEL, PENDING_LABEL, disk_task_views, listed, task_view
from .job_detail import current_name, job_detail_lines
from .results import ListView, ResultsModel

MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


# ============================================================================ JORNADAS
class Heatmap(QWidget):
    day_clicked = Signal(str)
    CELL = 11
    GAP = 2

    def __init__(self):
        super().__init__()
        self.days: dict[str, tuple[int, float]] = {}
        self.years: list[int] = []
        self.sel = None
        self.setMouseTracking(True)

    def set_days(self, days):
        self.days = days
        ys = sorted({int(d[:4]) for d in days if d and d[:4].isdigit()})
        self.years = ys
        self.max = max([c for c, _ in days.values()] or [1])
        h = 30 + len(ys) * (7 * (self.CELL + self.GAP) + 26)
        self.setMinimumHeight(h)
        self.setMinimumWidth(60 + 54 * (self.CELL + self.GAP))
        self.update()

    def _level(self, c):
        if c <= 0:
            return 0
        f = c / max(1, self.max)
        if f < 0.08:
            return 1
        if f < 0.25:
            return 2
        if f < 0.6:
            return 3
        return 4

    def _geom(self, y_idx, d: date):
        jan1 = date(d.year, 1, 1)
        week = (d - jan1).days + jan1.weekday()
        col, row = week // 7, d.weekday()
        top = 30 + y_idx * (7 * (self.CELL + self.GAP) + 26)
        return QRect(56 + col * (self.CELL + self.GAP), top + row * (self.CELL + self.GAP), self.CELL, self.CELL)

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setFont(sk.font(-2))
        lv = [sk.c("heat0"), sk.c("heat1"), sk.c("heat2"), sk.c("heat3"), sk.c("heat4")]
        if not self.years:
            p.setPen(sk.c("dim"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Todavía no hay material con fecha.")
            return
        # meses
        p.setPen(sk.c("dim"))
        for m in range(12):
            r = self._geom(0, date(self.years[0], m + 1, 1))
            p.drawText(r.left(), 20, MESES[m])
        for yi, y in enumerate(self.years):
            top = 30 + yi * (7 * (self.CELL + self.GAP) + 26)
            tot = sum(c for d, (c, _) in self.days.items() if d.startswith(str(y)))
            p.setPen(sk.c("accent2"))
            p.drawText(QRect(0, top, 50, 14), Qt.AlignmentFlag.AlignRight, str(y))
            p.setPen(sk.c("dim"))
            p.drawText(QRect(0, top + 14, 50, 14), Qt.AlignmentFlag.AlignRight, fmt_int(tot))
            d = date(y, 1, 1)
            while d.year == y:
                k = d.isoformat()
                c = self.days.get(k, (0, 0))[0]
                r = self._geom(yi, d)
                p.fillRect(r, lv[self._level(c)])
                if k == self.sel:
                    p.setPen(sk.c("fg_strong"))
                    p.drawRect(r.adjusted(-1, -1, 0, 0))
                d += timedelta(days=1)
        p.end()

    def _day_at(self, pos):
        for yi, y in enumerate(self.years):
            top = 30 + yi * (7 * (self.CELL + self.GAP) + 26)
            if top <= pos.y() < top + 7 * (self.CELL + self.GAP):
                row = int((pos.y() - top) // (self.CELL + self.GAP))
                col = int((pos.x() - 56) // (self.CELL + self.GAP))
                if col < 0 or row > 6:
                    return None
                jan1 = date(y, 1, 1)
                try:
                    d = jan1 + timedelta(days=col * 7 + row - jan1.weekday())
                except OverflowError:
                    return None
                if d.year != y:
                    return None
                return d.isoformat()
        return None

    def mouseMoveEvent(self, e):
        d = self._day_at(e.position().toPoint())
        if d:
            c, s = self.days.get(d, (0, 0))
            dd = date.fromisoformat(d)
            dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
            QToolTip.showText(e.globalPosition().toPoint(),
                              f"{dias[dd.weekday()]} {fmt_date(d)}\n" +
                              (f"{c} ficheros · {fmt_dur(s, True)}" if c else "sin rodaje"), self)
        else:
            QToolTip.hideText()

    def mousePressEvent(self, e):
        d = self._day_at(e.position().toPoint())
        if d:
            self.sel = d
            self.update()
            self.day_clicked.emit(d)


class JornadasPage(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setObjectName("Pane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        top = QHBoxLayout()
        top.addWidget(head("jornadas de rodaje"), 1)
        self.coll = QComboBox()
        self.coll.currentIndexChanged.connect(self.reload)
        top.addWidget(label("colección:", "Dim"))
        top.addWidget(self.coll)
        lay.addLayout(top)
        sp = QSplitter(Qt.Orientation.Horizontal)
        self.hsplit = sp
        self.user_sized = False
        left = QSplitter(Qt.Orientation.Vertical)
        self.heat = Heatmap()
        self.heat.day_clicked.connect(self.show_day)
        sc = QScrollArea()
        sc.setWidget(self.heat)
        sc.setWidgetResizable(True)
        left.addWidget(sc)
        jw = QWidget()
        jl = QVBoxLayout(jw)
        jl.setContentsMargins(0, 6, 0, 0)
        hl = QHBoxLayout()
        jl_lab = label("carpetas de jornada (con fecha en el nombre)", "Dim", wrap=True)
        jl_lab.setMinimumWidth(10)
        hl.addWidget(jl_lab, 1)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("filtrar…")
        self.filter.setMinimumWidth(60)
        self.filter.textChanged.connect(self._filter)
        hl.addWidget(self.filter)
        jl.addLayout(hl)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["fecha", "jornada", "disco", "ficheros", "material"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(self._open_row)
        jl.addWidget(self.table)
        left.addWidget(jw)
        left.setSizes([420, 300])
        self.left = left
        left.splitterMoved.connect(lambda *_: setattr(self, "user_sized", True))
        sp.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(10, 0, 0, 0)
        self.day_head = head("elige un día")
        rl.addWidget(self.day_head)
        self.day_list = QListWidget()
        self.day_list.itemDoubleClicked.connect(self._open_day_item)
        rl.addWidget(self.day_list, 1)
        self.day_btn = button("ver en biblioteca", "search", cb=self._day_search)
        self.day_btn.setToolTip("Ver todo lo grabado ese día en la biblioteca")
        right.setMinimumWidth(140)
        self.day_btn.setEnabled(False)
        rl.addWidget(self.day_btn)
        sp.addWidget(right)
        sp.setSizes([900, 320])
        lay.addWidget(sp, 1)
        self.day = None
        state.catalog_changed.connect(self._reload_colls)
        self._reload_colls()

    def _reload_colls(self):
        cur = self.coll.currentData()
        self.coll.blockSignals(True)
        self.coll.clear()
        self.coll.addItem("todas", None)
        for c in self.lib.collections():
            self.coll.addItem(c["name"], c["id"])
        i = self.coll.findData(cur)
        self.coll.setCurrentIndex(max(0, i))
        self.coll.blockSignals(False)
        self.reload()

    def reload(self):
        cid = self.coll.currentData()
        self.heat.set_days(self.lib.days(collection_id=cid))
        if not self.user_sized:  # solo se autoajusta si el usuario no ha movido la barra
            tot = sum(self.left.sizes()) or 800
            hh = min(self.heat.minimumHeight() + 24, int(tot * 0.65))
            self.left.setSizes([hh, max(200, tot - hh)])
        rows = self.lib.jornadas(collection_id=cid)
        self.table.setRowCount(len(rows))
        sk = S.current()
        for i, r in enumerate(rows):
            vals = [fmt_date(r["date_hint"]), r["name"], r["disk_name"], fmt_int(r["file_count"]),
                    fmt_dur(r["media_seconds"], True) if r["media_seconds"] else ""]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, r["id"])
                    it.setForeground(QBrush(sk.c("accent2")))
                if c in (2, 4):
                    it.setForeground(QBrush(sk.c("dim")))
                self.table.setItem(i, c, it)
        self.table.resizeColumnToContents(0)
        self.table.setColumnWidth(2, 140)
        self._filter(self.filter.text())

    def _filter(self, t):
        from ..core.util import norm
        n = norm(t)
        for i in range(self.table.rowCount()):
            txt = norm(self.table.item(i, 1).text() + " " + self.table.item(i, 2).text())
            self.table.setRowHidden(i, bool(n) and n not in txt)

    def _open_row(self, row, col):
        fid = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.state.open_folder_requested.emit(fid)

    def show_day(self, d):
        sk = S.current()
        self.day = d
        self.day_btn.setEnabled(True)
        self.day_head.setText(f'<span style="color:{sk.hex("dd")}">┌─ </span><span style="color:{sk.hex("accent2")}">'
                              f'{fmt_date(d)}</span>')
        self.day_list.clear()
        for r in self.lib.day_detail(d):
            it = QListWidgetItem(f"{r['name'] or '/'}\n   {r['disk_name']} · {r['c']} ficheros · "
                                 f"{fmt_dur(r['s'], True) if r['s'] else ''} · {r['cams'] or ''}")
            it.setData(Qt.ItemDataRole.UserRole, r["folder_id"])
            it.setToolTip(r["path"])
            self.day_list.addItem(it)
        if not self.day_list.count():
            self.day_list.addItem("(sin material ese día)")

    def _open_day_item(self, it):
        fid = it.data(Qt.ItemDataRole.UserRole)
        if fid:
            self.state.open_folder_requested.emit(fid)

    def _day_search(self):
        if self.day:
            self.state.search_requested.emit(f"--fecha {self.day} --orden +fecha")


# ============================================================================ CESTAS
class BasketsPage(QWidget):
    def __init__(self, state, export_cb, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.export_cb = export_cb
        self.setObjectName("Pane")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        left = QVBoxLayout()
        left.addWidget(head("cestas de proyecto"))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._pick)
        left.addWidget(self.list, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        bl.addWidget(button("+ nueva", cb=self._new))
        bl.addWidget(button("renombrar", cb=self._rename))
        bl.addWidget(button("borrar", obj="Danger", cb=self._delete))
        left.addWidget(blw)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(160)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(lw)
        lay.addWidget(self.split)
        right = QVBoxLayout()
        self.title = head("—")
        right.addWidget(self.title)
        self.disks = QLabel()
        self.disks.setTextFormat(Qt.TextFormat.RichText)
        self.disks.setWordWrap(True)
        self.disks.setMinimumWidth(10)
        right.addWidget(self.disks)
        self.model = ResultsModel(self.lib, self)
        self.view = ListView()
        self.view.setModel(self.model)
        self.view.activated_entry.connect(self._play)
        right.addWidget(self.view, 1)
        abw = QWidget()
        ab = FlowLayout(abw)
        ab.addWidget(button("copiar a carpeta…", "copy", cb=self._copy,
                            tip="Copia los clips (y sus auxiliares) de los discos conectados a una carpeta de trabajo"))
        ab.addWidget(button("exportar CSV", "export", cb=lambda: self._export("csv")))
        ab.addWidget(button("Excel", "export", cb=lambda: self._export("xlsx")))
        ab.addWidget(button("PDF", "print", cb=lambda: self._export("pdf")))
        ab.addWidget(button("ver en biblioteca", "search", cb=self._to_library))
        ab.addWidget(button("quitar seleccionados", obj="Danger", cb=self._remove))
        right.addWidget(abw)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(200)
        self.split.addWidget(rw)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([280, 700])
        state.connected_changed.connect(self._render_disks)
        self.bid = None
        self.reload()

    def reload(self):
        cur = self.bid
        self.list.blockSignals(True)
        self.list.clear()
        for b in self.lib.baskets():
            it = QListWidgetItem(f"{b['name']}   ({b['n']})")
            it.setData(Qt.ItemDataRole.UserRole, b["id"])
            self.list.addItem(it)
        self.list.blockSignals(False)
        row = 0
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.ItemDataRole.UserRole) == cur:
                row = i
        if self.list.count():
            self.list.setCurrentRow(row)
            self._pick(row)
        else:
            self.bid = None
            self.model.set_files([])
            sk = S.current()
            self.title.setText(f'<span style="color:{sk.hex("dd")}">┌─ </span><span style="color:{sk.hex("accent2")}">'
                               f'sin cestas</span>')
            self.disks.setText(f'<span style="color:{sk.hex("dim")}">Crea una cesta para reunir clips de varios discos '
                               f'(p. ej. para un documental). Desde la biblioteca: clic derecho → añadir a cesta.</span>')

    def _pick(self, row):
        it = self.list.item(row)
        if not it:
            return
        sk = S.current()
        self.bid = it.data(Qt.ItemDataRole.UserRole)
        name = it.text().rsplit("   (", 1)[0]
        self.name = name
        self.title.setText(f'<span style="color:{sk.hex("dd")}">┌─ </span><span style="color:{sk.hex("accent2")}">'
                           f'{html_escape(name)}</span>')
        self.model.connected = set(self.state.connected)
        self.model.set_files(self.lib.basket_files(self.bid))
        self._render_disks()

    def _render_disks(self):
        if self.bid is None:
            return
        sk = S.current()
        self.model.connected = set(self.state.connected)
        parts = []
        need = 0
        for d in self.lib.basket_disks(self.bid):
            on = d["id"] in self.state.connected
            if not on:
                need += 1
            parts.append(f'<span style="color:{sk.hex("accent") if on else sk.hex("fg")}">{"●" if on else "○"} '
                         f'{html_escape(d["name"])}</span> <span style="color:{sk.hex("dim")}">'
                         f'({d["n"]} · {fmt_size(d["s"])})</span>')
        head_txt = (f'<span style="color:{sk.hex("accent2")}">Necesitas conectar {need} disco(s):</span> ' if need
                    else f'<span style="color:{sk.hex("accent")}">Todos los discos necesarios están conectados.</span> ')
        self.disks.setText(head_txt + " &nbsp; ".join(parts) if parts else "")
        self.view.viewport().update()

    def _new(self):
        name, ok = QInputDialog.getText(self, "Nueva cesta", "Nombre (p. ej. el proyecto):")
        if ok and name.strip():
            self.bid = self.lib.add_basket(name)
            self.reload()

    def _rename(self):
        if self.bid is None:
            return
        name, ok = QInputDialog.getText(self, "Renombrar cesta", "Nombre:", text=self.name)
        if ok and name.strip():
            self.lib.rename_basket(self.bid, name)
            self.reload()

    def _delete(self):
        if self.bid is None:
            return
        if QMessageBox.question(self, "Borrar cesta", f"¿Borrar la cesta «{self.name}»? (los clips no se tocan)") \
                == QMessageBox.StandardButton.Yes:
            self.lib.delete_basket(self.bid)
            self.bid = None
            self.reload()

    def _selected(self):
        rows = sorted({i.row() for i in self.view.selectionModel().selectedIndexes()})
        return [self.model.entry(r)[1] for r in rows if self.model.entry(r)]

    def _remove(self):
        ids = self._selected()
        if ids and self.bid:
            self.lib.basket_remove(self.bid, ids)
            self.reload()

    def _play(self, row):
        r = self.model.file_row(row)
        if r:
            self.state.open_file(r)

    def _export(self, fmt):
        ids = self._selected() or self.model.file_ids()
        if ids:
            self.export_cb(fmt, ids, getattr(self, "name", "cesta"))

    def _to_library(self):
        if self.bid:
            self.state.search_requested.emit(f'--cesta "{self.name}" --orden +fecha')

    def _copy(self):
        ids = self._selected() or self.model.file_ids()
        if not ids:
            return
        rows = self.lib.rows(ids)
        todo, missing = [], set()
        for i in ids:
            r = rows.get(i)
            if not r:
                continue
            l = self.state.source_root(r["disk_id"])
            if not l:
                missing.add(r["disk_name"])
                continue
            todo.append((l + r["path"], r))
            for s in self.lib.sidecars(i):
                todo.append((l + s["path"], None))
        if not todo:
            QMessageBox.information(self, "Copiar", "Conecta los discos de la cesta para poder copiar los clips.")
            return
        dest = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not dest:
            return
        total = sum(os.path.getsize(p) for p, _ in todo if os.path.exists(p))
        free = shutil.disk_usage(dest).free
        if total > free:
            QMessageBox.warning(self, "Sin espacio", f"Hacen falta {fmt_size(total)} y hay {fmt_size(free)} libres.")
            return
        dlg = QProgressDialog("Copiando…", "cancelar", 0, 1000, self)
        dlg.setWindowTitle("Copiar cesta")
        dlg.setMinimumDuration(0)
        prog = {"done": 0, "cur": "", "cancel": False, "end": False, "err": []}

        def work():
            buf = 8 * 1024 * 1024
            for src, r in todo:
                if prog["cancel"]:
                    break
                try:
                    sub = (r["disk_name"] if r else "") or ""
                    out_dir = os.path.join(dest, sub) if sub else dest
                    if r is None:
                        out_dir = os.path.join(dest, os.path.basename(os.path.dirname(src)))
                    os.makedirs(out_dir, exist_ok=True)
                    dst = os.path.join(out_dir, os.path.basename(src))
                    prog["cur"] = os.path.basename(src)
                    with open(src, "rb") as fi, open(dst, "wb") as fo:
                        while True:
                            if prog["cancel"]:
                                break
                            b = fi.read(buf)
                            if not b:
                                break
                            fo.write(b)
                            prog["done"] += len(b)
                    shutil.copystat(src, dst)
                except Exception as ex:
                    prog["err"].append(f"{src}: {ex}")
            prog["end"] = True

        t = threading.Thread(target=work, daemon=True)
        t.start()
        timer = QTimer(self)

        def tick():
            dlg.setValue(int(prog["done"] / max(1, total) * 1000))
            dlg.setLabelText(f"{prog['cur']}\n{fmt_size(prog['done'])} / {fmt_size(total)}")
            if dlg.wasCanceled():
                prog["cancel"] = True
            if prog["end"]:
                timer.stop()
                dlg.close()
                msg = f"Copiados {fmt_size(prog['done'])} en {dest}."
                if missing:
                    msg += f"\nNo conectados (no copiados): {', '.join(sorted(missing))}"
                if prog["err"]:
                    msg += "\nErrores:\n" + "\n".join(prog["err"][:8])
                QMessageBox.information(self, "Copia terminada", msg)

        timer.timeout.connect(tick)
        timer.start(200)


# ============================================================================ ETIQUETAS
class TagsPage(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setObjectName("Pane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        lay.addWidget(head("etiquetas"))
        tip = label("Doble clic para buscar. Renombrar con el nombre de otra etiqueta las fusiona.", "Dim", wrap=True)
        tip.setMinimumWidth(10)
        lay.addWidget(tip)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._search)
        lay.addWidget(self.list, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        bl.addWidget(button("buscar", "search", cb=lambda: self._search(self.list.currentItem())))
        bl.addWidget(button("renombrar / fusionar", "edit", cb=self._rename))
        bl.addWidget(button("borrar", "trash", obj="Danger", cb=self._delete))
        lay.addWidget(blw)
        state.files_changed.connect(lambda *_: self.reload())
        self.reload()

    def reload(self):
        self.list.clear()
        for t in self.lib.tags():
            it = QListWidgetItem(f"#{t['name']}   ·  {t['n']}")
            it.setData(Qt.ItemDataRole.UserRole, (t["id"], t["name"]))
            self.list.addItem(it)
        if not self.list.count():
            self.list.addItem("(todavía no hay etiquetas — añádelas desde el panel de información)")

    def _cur(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _search(self, it):
        if it and it.data(Qt.ItemDataRole.UserRole):
            self.state.search_requested.emit("#" + it.data(Qt.ItemDataRole.UserRole)[1])

    def _rename(self):
        c = self._cur()
        if not c:
            return
        name, ok = QInputDialog.getText(self, "Renombrar etiqueta", "Nuevo nombre:", text=c[1])
        if ok and name.strip():
            self.lib.rename_tag(c[0], name)
            self.reload()
            self.state.catalog_changed.emit()

    def _delete(self):
        c = self._cur()
        if c and QMessageBox.question(self, "Borrar etiqueta", f"¿Borrar #{c[1]} de todos los elementos?") \
                == QMessageBox.StandardButton.Yes:
            self.lib.delete_tag(c[0])
            self.reload()


# ============================================================================ TRABAJOS
class JobsPage(QWidget):
    def __init__(self, state, jobs, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = jobs
        self.setObjectName("Pane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        lay.addWidget(head("trabajos en segundo plano"))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["trabajo", "estado", "progreso", "detalle", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 260)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 260)
        self.table.itemSelectionChanged.connect(self._show_log)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemSelectionChanged.connect(self._render_detail)
        lay.addWidget(self.table, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        self.b_pause = button("pausar", "pause", cb=lambda: self._do("pause"))
        self.b_resume = button("reanudar", "play", cb=lambda: self._do("resume"))
        self.b_stop = button("parar", "stop", obj="Danger", cb=lambda: self._do("stop"))
        self.b_clear = button("limpiar terminados", cb=self.jobs.clear_finished)
        for b in (self.b_pause, self.b_resume, self.b_stop, self.b_clear):
            bl.addWidget(b)
        lay.addWidget(blw)
        lay.addWidget(label("── detalle ──", "Dim"))
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setMinimumWidth(10)
        lay.addWidget(self.detail)
        lay.addWidget(label("── pendiente por disco ──", "Dim"))
        self.pend = QLabel()
        self.pend.setTextFormat(Qt.TextFormat.RichText)
        self.pend.setWordWrap(True)
        self.pend.setMinimumWidth(10)
        self.pend.linkActivated.connect(self._pend_link)
        lay.addWidget(self.pend)
        lay.addWidget(label("── registro ──", "Dim"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(150)
        lay.addWidget(self.log)
        self.jobs.changed.connect(lambda j: self._dirty())
        self.state.connected_changed.connect(self._render_pending)
        self._pending_render = False
        self._t = QTimer(self)
        self._t.timeout.connect(self._render)
        self._t.start(700)
        self._update_buttons()
        self._render_detail()
        self._render_pending()

    def _dirty(self):
        self._pending_render = True

    def _render(self):
        if not self._pending_render or not self.isVisible():
            return
        self._pending_render = False
        sk = S.current()
        sel = self._sel_job()
        jobs = list(reversed(self.jobs.jobs))
        self.table.setRowCount(len(jobs))
        for i, j in enumerate(jobs):
            vals = [j.title, j.state,
                    (f"[{ascii_bar(j.frac, 18)}] {int(j.frac * 100)}%" if j.total else
                     (f"{fmt_int(j.files_seen)} ficheros" if j.files_seen else "")),
                    self._detail_text(j), ""]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, j.id)
                if c == 1:
                    it.setForeground(QBrush(sk.c({"activo": "accent", "error": "danger", "pausado": "accent2"}.get(
                        j.state, "dim"))))
                if c == 2:
                    it.setForeground(QBrush(sk.c("accent")))
                self.table.setItem(i, c, it)
            if sel is not None and j.id == sel.id:
                self.table.selectRow(i)
        self._update_buttons()
        self._render_detail()
        self._render_pending()

    @staticmethod
    def _detail_text(j) -> str:
        """Columna «detalle»: fichero en curso (solo el nombre) y lo que ya se mostraba."""
        text = (j.label + (f" · faltan {fmt_dur(j.eta, True)}" if j.eta and j.state == "activo" else "") +
                (f" · {j.message}" if j.message else ""))
        if j.state != "activo" or not j.current:
            return text
        name = current_name(j.current)
        return f"{name} · {text}" if text else name

    def _render_detail(self):
        """Panel «detalle»: el trabajo seleccionado o, si no hay, el primero en marcha."""
        j = self._sel_job()
        if j is None:
            act = self.jobs.active()
            j = act[0] if act else None
        lines = job_detail_lines(j, time.time()) if j else []
        if j is None:
            lines = ["(ningún trabajo en marcha)"]
        elif not lines:
            lines = [f"{j.title} · {j.state}"]
        self.detail.setText("\n".join(lines))

    def _update_buttons(self):
        """Cada botón, solo si tiene sentido para el trabajo seleccionado."""
        j = self._sel_job()
        st = j.state if j else None
        self.b_pause.setEnabled(st == "activo")
        self.b_resume.setEnabled(st == "pausado")
        self.b_stop.setEnabled(st in ("en cola", "activo", "pausado"))
        self.b_clear.setEnabled(any(x.state in ("hecho", "error", "parado") for x in self.jobs.jobs))

    def showEvent(self, e):
        self._pending_render = True
        self._render()
        super().showEvent(e)

    def _sel_job(self):
        rows = self.table.selectionModel().selectedRows()
        r = rows[0].row() if rows else -1
        if r < 0 or not self.table.item(r, 0):
            return None
        jid = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
        return next((j for j in self.jobs.jobs if j.id == jid), None)

    def _do(self, what):
        j = self._sel_job()
        if j:
            getattr(self.jobs, what)(j)

    def _show_log(self):
        j = self._sel_job()
        if j:
            self.log.setPlainText("\n".join(j.log[-200:]) or "(sin mensajes)")

    def _render_pending(self):
        sk = S.current()
        jobs = self.jobs.jobs
        blocks = []
        for d in self.state.lib.disks():
            p = self.state.lib.disk_pending(d["id"])
            on = d["id"] in self.state.connected
            views = disk_task_views(p, on, d["id"], jobs)
            rows = [self._pending_row(sk, d["id"], v) for v in views.values()
                    if listed(v, bool(d["opt_whisper"]), bool(d["opt_visual"]))]
            if rows:
                head_ = (f'<span style="color:{sk.hex("accent")}">● {html_escape(d["name"])}</span>' if on else
                         f'<span style="color:{sk.hex("fg")}">○ {html_escape(d["name"])}</span>'
                         f'<span style="color:{sk.hex("dim")}"> · desconectado</span>')
                blocks.append(f'<tr><td colspan="2" style="padding-top:6px">{head_}</td></tr>' + "".join(rows))
        self.pend.setText(f'<table cellspacing="0" cellpadding="1">{"".join(blocks)}</table>' if blocks else
                          f'<span style="color:{sk.hex("dim")}">No hay tareas pendientes.</span>')

    @staticmethod
    def _pending_row(sk, disk_id, v) -> str:
        """Fila de una tarea: qué queda (o qué se está haciendo) | estado y enlace."""
        what = v.status if v.kind == "scan" else f'{fmt_int(v.pending)} {PENDING_LABEL[v.kind]}'
        status = "" if v.kind == "scan" or v.state in ("ready", "needs_disk") else v.status
        color = {"running": "accent", "error": "danger"}.get(v.state, "dim")
        right = f'<span style="color:{sk.hex(color)}">{html_escape(status)}</span>' if status else ""
        href = {"start": f"start:{v.kind}:{disk_id}", "retry": f"retry:{v.kind}:{disk_id}",
                "resume": f"resume:{v.job.id}" if v.job else ""}.get(v.action or "")
        if href:
            right += (f' <a href="{href}" style="color:{sk.hex("accent")}">'
                      f'[{LINK_LABEL[v.kind] if v.action == "start" else ACTION_LABEL[v.action]}]</a>')
        return (f'<tr><td style="padding-left:18px; padding-right:24px">{what}</td>'
                f'<td>{right}</td></tr>')

    def _pend_link(self, href):
        parts = href.split(":")
        if parts[0] == "resume" and len(parts) == 2:
            j = next((x for x in self.jobs.jobs if x.id == int(parts[1])), None)
            if j is not None:
                self.jobs.resume(j)
        elif parts[0] in ("start", "retry") and len(parts) == 3:
            kind, did = parts[1], int(parts[2])
            d = self.state.lib.disk(did)
            # El enlace puede llevar hasta 700 ms pintado: se comprueba que la tarea sigue libre.
            v = task_view(kind, self.state.lib.disk_pending(did), did in self.state.connected, did, self.jobs.jobs)
            if d is not None and v.action in ("start", "retry"):
                self.jobs.add(kind, did, d["name"])
        self._render_pending()
