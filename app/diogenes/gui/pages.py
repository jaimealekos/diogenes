"""Páginas secundarias: Jornadas, Cestas, Etiquetas y Trabajos."""
from __future__ import annotations

import os
import threading
import time
from datetime import date, timedelta

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QProgressDialog, QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QToolTip,
                               QVBoxLayout, QWidget)

from ..core import basket_copy
from ..core.util import fmt_date, fmt_dur, fmt_int, fmt_size, norm
from . import skin as S
from .common import FlowLayout, button, head, html_escape, label, view_title
from .disk_tasks import ACTION_LABEL, LINK_LABEL, PENDING_LABEL, disk_task_views, listed, task_view
from .job_detail import PREV_SEP, current_name, job_detail_rows
from .results import ListView, ResultsModel

# Datos de cada fila de la lista de cestas: nombre sin recuento y nota.
ROLE_NAME = Qt.ItemDataRole.UserRole + 1
ROLE_NOTE = Qt.ItemDataRole.UserRole + 2
FILTER_W = 240
LOG_H = 200
SIDE_LIST_MIN_W = 280  # columna del día en jornadas
BASKET_LIST_MIN_W = 332  # la lista de cestas, con sus tres botones en una fila
NOTE_MAX_H = 110  # alto máximo de la nota de una cesta; si es más larga, se desplaza

RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


# Panel «detalle» de trabajos: márgenes del bloque (izq., arriba, der., abajo), aire entre filas y
# separación entre rótulo y valor y bajo el título, en píxeles.
DETAIL_MARGINS = (0, 0, 0, 12)
DETAIL_ROW_PAD = 2
DETAIL_TITLE_GAP = 8
DETAIL_SEP_GAP = 12  # a cada lado de la raya entre la sesión anterior y la actual
DETAIL_COL_GAP = 22


def _cap(text: str) -> str:
    """Primera letra en mayúscula; el resto, como venga."""
    return text[:1].upper() + text[1:]


def _quote_arg(value: str) -> str:
    """Valor para la línea de órdenes: comillas sin cerrar a mitad del nombre."""
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    if not any(ch.isspace() for ch in value):
        return value
    return '"' + value.replace('"', '\\"') + '"'


def _detail_html(rows: list[tuple[str, str, str]]) -> str:
    """Filas del detalle en HTML: título destacado y debajo una tabla rótulo · valor espaciada.

    Si el trabajo se reanudó, lo de sesiones anteriores va antes del valor actual, apagado y
    separado por una raya vertical.
    """
    sk = S.current()
    dim = sk.hex("text-secondary")
    resumed = any(before for _k, _v, before in rows)
    cols = 4 if resumed else 2
    pad = f"{DETAIL_ROW_PAD}px"
    body = []
    for key, value, before in rows:
        text = html_escape(value)
        if not key:
            body.append(f'<tr><td colspan="{cols}" style="color:{sk.hex("text")}; '
                        f'padding:0 0 {DETAIL_TITLE_GAP}px 0">{_cap(text)}</td></tr>')
            continue
        color = dim if key == "carpeta" else sk.hex("text")
        cells = [f'<td style="color:{dim}; padding:{pad} {DETAIL_COL_GAP}px {pad} 0">{html_escape(_cap(key))}</td>']
        if resumed:
            sep = PREV_SEP if before else ""
            cells.append(f'<td style="color:{sk.hex("text-secondary")}; padding:{pad} 0">{html_escape(before)}</td>')
            cells.append(f'<td style="color:{sk.hex("text-tertiary")}; padding:{pad} {DETAIL_SEP_GAP}px">{sep}</td>')
        cells.append(f'<td style="color:{color}; padding:{pad} 0">{text}</td>')
        body.append(f'<tr>{"".join(cells)}</tr>')
    return f'<table cellspacing="0" cellpadding="0">{"".join(body)}</table>'


# ============================================================================ JORNADAS
class Heatmap(QWidget):
    day_clicked = Signal(str)
    CELL_MIN, CELL_MAX = 9, 15
    GAP = 2
    LEFT = 56       # rótulos de año
    TOP = 28        # rótulos de mes
    YEAR_GAP = 18
    WEEKS = 54

    def __init__(self):
        super().__init__()
        self.days: dict[str, tuple[int, float]] = {}
        self.years: list[int] = []
        self.sel = None
        self.CELL = self.CELL_MIN
        self.setMouseTracking(True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cell = (self.width() - self.LEFT) // self.WEEKS - self.GAP
        cell = max(self.CELL_MIN, min(self.CELL_MAX, cell))
        if cell != self.CELL:
            self.CELL = cell
            self._fit_height()

    def _year_top(self, i: int) -> int:
        return self.TOP + i * (7 * (self.CELL + self.GAP) + self.YEAR_GAP)

    def _fit_height(self):
        self.setMinimumHeight(self._year_top(len(self.years)))

    def set_days(self, days):
        self.days = days
        ys = sorted({int(d[:4]) for d in days if d and d[:4].isdigit()})
        self.years = ys
        self.max = max([c for c, _ in days.values()] or [1])
        self._fit_height()
        self.setMinimumWidth(self.LEFT + self.WEEKS * (self.CELL_MIN + self.GAP))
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
        top = self._year_top(y_idx)
        return QRect(self.LEFT + col * (self.CELL + self.GAP), top + row * (self.CELL + self.GAP), self.CELL, self.CELL)

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setFont(sk.font(1))
        lv = [sk.c("heat0"), sk.c("heat1"), sk.c("heat2"), sk.c("heat3"), sk.c("heat4")]
        if not self.years:
            p.setPen(sk.c("text-secondary"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Todavía no hay material con fecha.")
            return
        # meses
        p.setPen(sk.c("text-secondary"))
        for m in range(12):
            r = self._geom(0, date(self.years[0], m + 1, 1))
            p.drawText(r.left(), 16, MESES[m])
        for yi, y in enumerate(self.years):
            top = self._year_top(yi)
            tot = sum(c for d, (c, _) in self.days.items() if d.startswith(str(y)))
            p.setPen(sk.c("text"))
            p.setFont(sk.font(1, "medium"))
            p.drawText(QRect(0, top, 50, 16), Qt.AlignmentFlag.AlignLeft, str(y))
            p.setFont(sk.font(1))
            p.setPen(sk.c("text-secondary"))
            p.drawText(QRect(0, top + 16, 50, 16), Qt.AlignmentFlag.AlignLeft, fmt_int(tot))
            d = date(y, 1, 1)
            while d.year == y:
                k = d.isoformat()
                c = self.days.get(k, (0, 0))[0]
                r = self._geom(yi, d)
                p.fillRect(r, lv[self._level(c)])
                if k == self.sel:
                    p.setPen(sk.c("text"))
                    p.drawRect(r.adjusted(-1, -1, 0, 0))
                d += timedelta(days=1)
        p.end()

    def _day_at(self, pos):
        for yi, y in enumerate(self.years):
            top = self._year_top(yi)
            if top <= pos.y() < top + 7 * (self.CELL + self.GAP):
                row = int((pos.y() - top) // (self.CELL + self.GAP))
                col = int((pos.x() - self.LEFT) // (self.CELL + self.GAP))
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
                              (f"{fmt_int(c)} ficheros · {fmt_dur(s, True)}" if c else "sin rodaje"), self)
        else:
            QToolTip.hideText()

    def mousePressEvent(self, e):
        d = self._day_at(e.position().toPoint())
        if d:
            self.sel = d
            self.update()
            self.day_clicked.emit(d)


class _SortItem(QTableWidgetItem):
    """Celda que se ordena por su valor real, no por el texto que muestra."""

    def __init__(self, text, key):
        super().__init__(text)
        self._key = key

    def __lt__(self, other):
        if not isinstance(other, _SortItem):
            return super().__lt__(other)
        return self._key < other._key


class JornadasPage(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setObjectName("Pane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 20, 0, 16)
        lay.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(view_title("Jornadas de rodaje"), 1)
        self.coll = QComboBox()
        self.coll.currentIndexChanged.connect(self.reload)
        top.addWidget(label("Colección", "Dim"))
        top.addWidget(self.coll)
        lay.addLayout(top)
        self.day = None
        sp = QSplitter(Qt.Orientation.Horizontal)
        self.hsplit = sp
        self.user_sized = False
        left = QSplitter(Qt.Orientation.Vertical)
        self.heat = Heatmap()
        self.heat.day_clicked.connect(self.show_day)
        sc = QScrollArea()
        sc.setWidget(self.heat)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QScrollArea.Shape.NoFrame)
        left.addWidget(sc)
        jw = QWidget()
        jl = QVBoxLayout(jw)
        jl.setContentsMargins(0, 12, 24, 0)
        hl = QHBoxLayout()
        jl_lab = head("Carpetas de jornada")
        jl_lab.setToolTip("Carpetas con fecha en el nombre")
        jl_lab.setMinimumWidth(10)
        hl.addWidget(jl_lab)
        hl.addStretch(1)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filtrar…")
        self.filter.setFixedWidth(FILTER_W)
        self.filter.textChanged.connect(self._filter)
        hl.addWidget(self.filter)
        jl.addLayout(hl)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Fecha", "Jornada", "Disco", "Ficheros", "Material"])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setFrameShape(QTableWidget.Shape.NoFrame)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (3, 4):
            self.table.horizontalHeaderItem(c).setTextAlignment(RIGHT)
        self.table.horizontalHeader().setSortIndicator(0, Qt.SortOrder.DescendingOrder)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().sortIndicatorChanged.connect(lambda *_: self._filter(self.filter.text()))
        self.table.cellDoubleClicked.connect(self._open_row)
        jl.addWidget(self.table)
        left.addWidget(jw)
        left.setSizes([420, 300])
        self.left = left
        left.splitterMoved.connect(lambda *_: setattr(self, "user_sized", True))
        sp.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(24, 0, 0, 0)
        rl.setSpacing(8)
        self.day_head = head("Elige un día")
        rl.addWidget(self.day_head)
        self.day_list = QListWidget()
        self.day_list.setObjectName("DayList")
        self.day_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.day_list.itemDoubleClicked.connect(self._open_day_item)
        rl.addWidget(self.day_list, 1)
        self.day_btn = button("Ver en biblioteca", "search", cb=self._day_search)
        self.day_btn.setToolTip("Ver todo lo grabado ese día en la biblioteca")
        right.setMinimumWidth(SIDE_LIST_MIN_W)
        self.day_btn.setEnabled(False)
        rl.addWidget(self.day_btn)
        sp.addWidget(right)
        sp.setSizes([760, 300])
        sp.setStretchFactor(0, 1)
        lay.addWidget(sp, 1)
        state.catalog_changed.connect(self._reload_colls)
        self._reload_colls()

    def _reload_colls(self):
        cur = self.coll.currentData()
        self.coll.blockSignals(True)
        self.coll.clear()
        self.coll.addItem("Todas", None)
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
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        sk = S.current()
        for i, r in enumerate(rows):
            vals = [fmt_date(r["date_hint"]), r["name"], r["disk_name"], fmt_int(r["file_count"]),
                    fmt_dur(r["media_seconds"], True) if r["media_seconds"] else ""]
            keys = [r["date_hint"] or "", norm(r["name"] or ""), norm(r["disk_name"] or ""),
                    int(r["file_count"] or 0), float(r["media_seconds"] or 0)]
            for c, (v, k) in enumerate(zip(vals, keys)):
                it = _SortItem(v, k)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, r["id"])
                    it.setForeground(QBrush(sk.c("text")))
                if c in (3, 4):
                    it.setTextAlignment(RIGHT)
                if c in (2, 4):
                    it.setForeground(QBrush(sk.c("text-secondary")))
                self.table.setItem(i, c, it)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnToContents(0)
        self.table.setColumnWidth(2, 136)
        self.table.setColumnWidth(3, 84)
        self.table.setColumnWidth(4, 116)
        self._filter(self.filter.text())
        if self.day is None and self.heat.days:
            self.show_day(max(self.heat.days))
        elif self.day is not None:
            self.show_day(self.day)

    def _filter(self, t):
        n = norm(t)
        for i in range(self.table.rowCount()):
            txt = norm(self.table.item(i, 1).text() + " " + self.table.item(i, 2).text())
            self.table.setRowHidden(i, bool(n) and n not in txt)

    def _open_row(self, row, col):
        fid = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.state.open_folder_requested.emit(fid)

    def show_day(self, d):
        self.day = d
        self.heat.sel = d
        self.heat.update()
        self.day_btn.setEnabled(True)
        self.day_head.setText(fmt_date(d))
        self.day_list.clear()
        cid = self.coll.currentData()
        allowed = None
        if cid is not None:
            allowed = {d["id"] for d in self.lib.disks(collection_id=cid)}
        for r in self.lib.day_detail(d):
            if allowed is not None and r["disk_id"] not in allowed:
                continue
            where = f"{r['disk_name']} · {fmt_int(r['c'])} fichero{'s' if r['c'] != 1 else ''}"
            what = " · ".join(x for x in (fmt_dur(r["s"], True) if r["s"] else "", r["cams"] or "") if x)
            it = QListWidgetItem("\n".join(x for x in (r["name"] or "/", where, what) if x))
            it.setData(Qt.ItemDataRole.UserRole, r["folder_id"])
            it.setToolTip(r["path"])
            self.day_list.addItem(it)
        if not self.day_list.count():
            self.day_list.addItem("Sin material ese día")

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
        lay.setContentsMargins(0, 20, 0, 16)
        lay.setSpacing(12)
        left = QVBoxLayout()
        left.addWidget(view_title("Cestas"))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._pick)
        left.addWidget(self.list, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        bl.addWidget(button("Nueva", "plus", cb=self._new))
        self.rename_btn = button("Renombrar", cb=self._rename)
        self.delete_btn = button("Borrar", obj="Danger", cb=self._delete)
        bl.addWidget(self.rename_btn)
        bl.addWidget(self.delete_btn)
        left.addWidget(blw)
        left.setContentsMargins(0, 0, 24, 0)
        left.setSpacing(12)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(BASKET_LIST_MIN_W)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(lw)
        lay.addWidget(self.split)
        right = QVBoxLayout()
        right.setContentsMargins(24, 0, 0, 0)
        right.setSpacing(12)
        self.title = head("")
        right.addWidget(self.title)
        self.disks = QLabel()
        self.disks.setTextFormat(Qt.TextFormat.RichText)
        self.disks.setWordWrap(True)
        self.disks.setMinimumWidth(10)
        right.addWidget(self.disks)
        self.note = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.note.setMaximumHeight(NOTE_MAX_H)
        self.note.hide()
        right.addWidget(self.note)
        self._seen: list[tuple] = []
        self.model = ResultsModel(self.lib, self)
        self.view = ListView()
        self.view.setModel(self.model)
        self.view.activated_entry.connect(self._play)
        right.addWidget(self.view, 1)
        abw = QWidget()
        ab = FlowLayout(abw)
        ab.addWidget(button("Copiar a carpeta…", "copy", cb=self._copy,
                            tip="Copia los clips (y sus auxiliares) de los discos conectados a una carpeta de trabajo"))
        ab.addWidget(button("Exportar CSV", "export", cb=lambda: self._export("csv")))
        ab.addWidget(button("Excel", "export", cb=lambda: self._export("xlsx")))
        ab.addWidget(button("PDF", "print", cb=lambda: self._export("pdf")))
        ab.addWidget(button("Ver en biblioteca", "search", cb=self._to_library))
        ab.addWidget(button("Quitar seleccionados", obj="Danger", cb=self._remove))
        right.addWidget(abw)
        self.actions = abw
        self.empty_gap = QWidget()   # ocupa el sitio de la tabla cuando no hay cestas
        right.addWidget(self.empty_gap, 1)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(200)
        self.split.addWidget(rw)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([BASKET_LIST_MIN_W, 700])
        state.connected_changed.connect(self._render_disks)
        self.bid = None
        self._copy_thread = None
        self._copy_cancel = None
        self.reload()

    def reload(self):
        cur = self.bid
        baskets = self.lib.baskets()
        self._seen = self._signature(baskets)
        self.list.blockSignals(True)
        self.list.clear()
        for b in baskets:
            it = QListWidgetItem(f"{b['name']}   ({b['n']})" + (" · modelo" if b["origin"] else ""))
            it.setData(Qt.ItemDataRole.UserRole, b["id"])
            it.setData(ROLE_NAME, b["name"])
            it.setData(ROLE_NOTE, b["notes"] or "")
            self.list.addItem(it)
        self.list.blockSignals(False)
        some = bool(baskets)
        for w in (self.view, self.actions):
            w.setVisible(some)
        self.empty_gap.setVisible(not some)
        self.rename_btn.setEnabled(some)
        self.delete_btn.setEnabled(some)
        row = 0
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.ItemDataRole.UserRole) == cur:
                row = i
        if self.list.count():
            self.list.setCurrentRow(row)
            self._pick(row)
        else:
            self.bid = None
            self.note.hide()
            self.model.set_files([])
            sk = S.current()
            self.title.setText("Ninguna cesta")
            self.disks.setText(f'<span style="color:{sk.hex("text-secondary")}">Crea una cesta para reunir clips de varios discos '
                               f'(p. ej. para un documental). Desde la biblioteca: clic derecho, «Añadir a cesta».</span>')

    @staticmethod
    def _signature(baskets) -> list[tuple]:
        return [(b["id"], b["name"], b["origin"], b["n"]) for b in baskets]

    def reload_if_changed(self):
        """Al volver a la ventana: un modelo puede haber creado cestas mientras tanto."""
        if self._signature(self.lib.baskets()) != self._seen:
            self.reload()

    def _pick(self, row):
        it = self.list.item(row)
        if not it:
            return
        self.bid = it.data(Qt.ItemDataRole.UserRole)
        name = it.data(ROLE_NAME)
        self.note.setPlainText(it.data(ROLE_NOTE))
        self.note.setVisible(bool(it.data(ROLE_NOTE)))
        self.name = name
        self.title.setText(name)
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
            parts.append(f'<span style="color:{sk.hex("accent-text") if on else sk.hex("text")}">'
                         f'{html_escape(d["name"])}</span> <span style="color:{sk.hex("text-secondary")}">'
                         f'({d["n"]} · {fmt_size(d["s"])})</span>')
        head_txt = (f'<span style="color:{sk.hex("warning-text")}">Conecta {need} disco{"s" if need != 1 else ""}:</span> ' if need
                    else f'<span style="color:{sk.hex("accent-text")}">Todos los discos necesarios están conectados.</span> ')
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
            self.state.search_requested.emit(f"--cesta {_quote_arg(self.name)} --orden +fecha")

    def copying(self) -> bool:
        t = getattr(self, "_copy_thread", None)
        return bool(t is not None and t.is_alive())

    def cancel_copy(self, wait_s: float = 5.0) -> bool:
        ev = getattr(self, "_copy_cancel", None)
        if ev is not None:
            ev.set()
        t = getattr(self, "_copy_thread", None)
        if t is not None and t.is_alive():
            t.join(wait_s)
        return not self.copying()

    def _copy(self):
        if self.copying():
            return
        ids = self._selected() or self.model.file_ids()
        if not ids:
            return
        rows = self.lib.rows(ids)
        items, missing, seen = [], set(), set()
        for i in ids:
            r = rows.get(i)
            if not r:
                continue
            root = self.state.source_root(r["disk_id"])
            if not root:
                missing.add(r["disk_name"])
                continue
            src = root + r["path"]
            key = os.path.normcase(src)
            if key not in seen:
                seen.add(key)
                items.append(basket_copy.Item(src, r["disk_name"], r["path"], root))
            folder = r["path"].rsplit("\\", 1)[0] if "\\" in r["path"] else ""
            for s in self.lib.sidecars(i):
                side_src = root + s["path"]
                side_key = os.path.normcase(side_src)
                if side_key in seen:
                    continue
                seen.add(side_key)
                name = s["name"] or s["path"].rsplit("\\", 1)[-1]
                rel = f"{folder}\\{name}" if folder else name
                items.append(basket_copy.Item(side_src, r["disk_name"], rel, root))
        if not items:
            QMessageBox.information(self, "Copiar", "Conecta los discos de la cesta para poder copiar los clips.")
            return
        dest = QFileDialog.getExistingDirectory(self, "Carpeta de destino")
        if not dest:
            return
        try:
            work_plan = basket_copy.plan(items, dest)
        except (ValueError, OSError) as ex:
            QMessageBox.warning(self, "Copiar", str(ex))
            return
        if not work_plan.tasks:
            QMessageBox.information(self, "Copiar", "No hay ficheros que copiar.")
            return
        dlg = QProgressDialog("Copiando…", "cancelar", 0, 1000, self)
        dlg.setWindowTitle("Copiar cesta")
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setMinimumDuration(0)
        cancel_event = threading.Event()
        if hasattr(dlg, "canceled"):
            dlg.canceled.connect(cancel_event.set)
        prog = {"done": 0, "total": max(1, work_plan.total_bytes), "cur": "",
                "end": False, "report": None, "error": ""}
        self._copy_cancel = cancel_event

        def progress(done, total, current):
            prog["done"] = done
            prog["total"] = max(1, total)
            prog["cur"] = current

        def work():
            try:
                prog["report"] = basket_copy.run(work_plan, progress, cancel_event.is_set)
            except Exception as ex:
                prog["error"] = str(ex)
            finally:
                prog["end"] = True

        t = threading.Thread(target=work, daemon=True)
        self._copy_thread = t
        t.start()
        timer = QTimer(self)

        def tick():
            dlg.setValue(int(prog["done"] / max(1, prog["total"]) * 1000))
            dlg.setLabelText(f"{prog['cur']}\n{fmt_size(prog['done'])} / {fmt_size(prog['total'])}")
            if dlg.wasCanceled():
                cancel_event.set()
            if prog["end"]:
                timer.stop()
                dlg.close()
                self._copy_thread = None
                self._copy_cancel = None
                if prog["error"]:
                    QMessageBox.warning(self, "Copia fallida", f"No se pudo copiar: {prog['error']}")
                    return
                self._show_copy_report(prog["report"] or basket_copy.Report(), dest, missing)

        timer.timeout.connect(tick)
        timer.start(200)
        dlg.show()

    def _show_copy_report(self, report, dest, missing):
        lines = []
        if report.cancelled:
            lines.append("Copia cancelada antes de terminar.")
        parts = []
        if report.copied:
            parts.append(f"{fmt_int(report.copied)} copiado{'s' if report.copied != 1 else ''}")
        if report.renamed:
            parts.append(f"{fmt_int(report.renamed)} renombrado{'s' if report.renamed != 1 else ''} con « (2)» "
                         f"porque ya existía otro distinto")
        if report.skipped:
            parts.append(f"{fmt_int(report.skipped)} omitido{'s' if report.skipped != 1 else ''} "
                         f"(ya estaba, mismo tamaño y fecha)")
        if parts:
            lines.append(" · ".join(parts) + f" en {dest}.")
        elif not report.failed:
            lines.append(f"No se copió ningún fichero en {dest}.")
        if missing:
            lines.append(f"No conectados (no copiados): {', '.join(sorted(missing))}")
        if report.failed:
            lines.append(f"Fallaron {fmt_int(len(report.failed))} "
                         f"fichero{'s' if len(report.failed) != 1 else ''}:")
            lines.extend(f"{src}: {err}" for src, err in report.failed[:8])
            if len(report.failed) > 8:
                lines.append(f"… y {len(report.failed) - 8} más.")
        if report.failed:
            QMessageBox.warning(self, "Copia cancelada" if report.cancelled else "Copia con fallos", "\n".join(lines))
        else:
            QMessageBox.information(self, "Copia cancelada" if report.cancelled else "Copia terminada",
                                    "\n".join(lines))


# ============================================================================ ETIQUETAS
class TagsPage(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.lib = state.lib
        self.setObjectName("Pane")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 20, 0, 16)
        lay.setSpacing(12)
        lay.addWidget(view_title("Etiquetas"))
        tip = label("Doble clic para buscar. Renombrar con el nombre de otra etiqueta las fusiona.", "Dim", wrap=True)
        tip.setMinimumWidth(10)
        lay.addWidget(tip)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._search)
        lay.addWidget(self.list, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        bl.addWidget(button("Buscar", "search", cb=lambda: self._search(self.list.currentItem())))
        bl.addWidget(button("Renombrar / fusionar", "edit", cb=self._rename))
        bl.addWidget(button("Borrar", "trash", obj="Danger", cb=self._delete))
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
            self.list.addItem("Todavía no hay etiquetas. Añádelas desde la ficha de un clip.")

    def _cur(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _search(self, it):
        if it and it.data(Qt.ItemDataRole.UserRole):
            name = (it.data(Qt.ItemDataRole.UserRole)[1] or "").strip().lstrip("#").strip()
            if name:
                self.state.search_requested.emit("#" + name)

    def _rename(self):
        c = self._cur()
        if not c:
            return
        name, ok = QInputDialog.getText(self, "Renombrar etiqueta", "Nuevo nombre:", text=c[1])
        clean = name.strip().lstrip("#").strip()
        if ok and not clean:
            QMessageBox.information(self, "Renombrar etiqueta",
                                    "El nombre de la etiqueta no puede quedar vacío ni ser solo «#».")
            return
        if ok and clean:
            self.lib.rename_tag(c[0], clean)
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
        lay.setContentsMargins(0, 20, 0, 16)
        lay.setSpacing(12)
        lay.addWidget(view_title("Trabajos"))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Trabajo", "Estado", "Progreso", "Detalle", ""])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 260)
        self.table.setColumnWidth(1, 110)
        self.table.setColumnWidth(2, 260)
        self.table.itemSelectionChanged.connect(self._show_log)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemSelectionChanged.connect(self._render_detail)
        lay.addWidget(self.table, 1)
        blw = QWidget()
        bl = FlowLayout(blw)
        self.b_pause = button("Pausar", "pause", cb=lambda: self._do("pause"))
        self.b_resume = button("Reanudar", "play", cb=lambda: self._do("resume"))
        self.b_stop = button("Parar", "stop", obj="Danger", cb=lambda: self._do("stop"))
        self.b_clear = button("Limpiar terminados", cb=self.jobs.clear_finished)
        for b in (self.b_pause, self.b_resume, self.b_stop, self.b_clear):
            bl.addWidget(b)
        lay.addWidget(blw)
        # abajo, en dos columnas: qué pasa y qué queda; al lado, el registro
        low = QHBoxLayout()
        low.setSpacing(32)
        info, log = QVBoxLayout(), QVBoxLayout()
        for box in (info, log):
            box.setSpacing(8)
            low.addLayout(box, 1)
        lay.addSpacing(12)
        lay.addLayout(low)
        info.addWidget(head("Detalle"))
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.TextFormat.RichText)
        self.detail.setContentsMargins(*DETAIL_MARGINS)
        self.detail.setWordWrap(True)
        self.detail.setMinimumWidth(10)
        info.addWidget(self.detail)
        info.addWidget(head("Pendiente por disco"))
        self.pend = QLabel()
        self.pend.setTextFormat(Qt.TextFormat.RichText)
        self.pend.setWordWrap(True)
        self.pend.setMinimumWidth(10)
        self.pend.linkActivated.connect(self._pend_link)
        info.addWidget(self.pend)
        info.addStretch(1)
        log.addWidget(head("Registro"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Elige un trabajo para ver sus mensajes.")
        self.log.setFixedHeight(LOG_H)
        log.addWidget(self.log)
        log.addStretch(1)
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
            vals = [_cap(j.title), _cap(j.state),
                    (f"{int(j.frac * 100)} %" if j.total else
                     (f"{fmt_int(j.files_seen)} ficheros" if j.files_seen else "")),
                    self._detail_text(j), ""]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.ItemDataRole.UserRole, j.id)
                if c == 1:
                    it.setForeground(QBrush(sk.c({"activo": "accent-text", "error": "error-text", "pausado": "warning-text"}.get(
                        j.state, "text-secondary"))))
                if c == 2:
                    it.setForeground(QBrush(sk.c("accent-text")))
                self.table.setItem(i, c, it)
            if sel is not None and j.id == sel.id:
                self.table.selectRow(i)
        self._update_buttons()
        self._render_detail()
        self._render_pending()
        self._show_log()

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
        rows = job_detail_rows(j, time.time()) if j else []
        if j is None:
            rows = [("", "Ningún trabajo en marcha", "")]
        elif not rows:
            rows = [("", f"{j.title} · {j.state}", "")]
        self.detail.setText(_detail_html(rows))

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
            text = "\n".join(j.log[-200:]) or "Sin mensajes"
            if text == self.log.toPlainText():
                return                      # no perder la selección ni la posición de quien lee
            bar = self.log.verticalScrollBar()
            pos = bar.value()
            self.log.setPlainText(text)
            bar.setValue(pos)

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
                head_ = (f'<span style="color:{sk.hex("accent-text")}">{html_escape(d["name"])}</span>' if on else
                         f'<span style="color:{sk.hex("text")}">{html_escape(d["name"])}</span>'
                         f'<span style="color:{sk.hex("text-secondary")}"> · desconectado</span>')
                blocks.append(f'<tr><td colspan="2" style="padding-top:8px">{head_}</td></tr>' + "".join(rows))
        self.pend.setText(f'<table cellspacing="0" cellpadding="1">{"".join(blocks)}</table>' if blocks else
                          f'<span style="color:{sk.hex("text-secondary")}">No hay tareas pendientes.</span>')

    @staticmethod
    def _pending_row(sk, disk_id, v) -> str:
        """Fila de una tarea: qué queda (o qué se está haciendo) | estado y enlace."""
        what = v.status if v.kind == "scan" else f'{fmt_int(v.pending)} {PENDING_LABEL[v.kind]}'
        status = "" if v.kind == "scan" or v.state in ("ready", "needs_disk") else v.status
        color = {"running": "accent-text", "error": "error-text"}.get(v.state, "text-secondary")
        right = f'<span style="color:{sk.hex(color)}">{html_escape(status)}</span>' if status else ""
        href = {"start": f"start:{v.kind}:{disk_id}", "retry": f"retry:{v.kind}:{disk_id}",
                "resume": f"resume:{v.job.id}" if v.job else ""}.get(v.action or "")
        if href:
            right += (f' <a href="{href}" style="color:{sk.hex("accent-text")}">'
                      f'{LINK_LABEL[v.kind] if v.action == "start" else ACTION_LABEL[v.action]}</a>')
        return (f'<tr><td style="padding-left:0; padding-right:24px">{what}</td>'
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
