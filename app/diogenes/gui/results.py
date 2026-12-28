"""Modelo de resultados (carga perezosa) y vistas de cuadrícula/lista con miniaturas."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, QSize, Qt, Signal, QEvent, QPoint
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QListView, QStyle, QStyledItemDelegate, QTableView

from ..core.util import KIND_LABEL, fmt_date, fmt_dur, fmt_fps, fmt_int, fmt_size, res_label
from . import skin as S
from .common import thumbs

COLUMNS = [("", 72), ("Nombre", 240), ("Rodaje", 160), ("Resolución", 148), ("Fps", 68), ("Duración", 96),
           ("Cámara", 150), ("Disco", 144), ("Tamaño", 104), ("Ruta", 400)]
NUMBER_COLS = (4, 5, 8)        # alineadas a la derecha
CARD_GAP = 16                  # hueco entre tarjetas de la cuadrícula
CARD_TEXT_H = 52               # bajo la miniatura: aire, nombre y datos
ORDER_FOR_COL = {1: "nombre", 2: "fecha", 3: "res", 5: "dur", 6: "cam", 7: "disco", 8: "tam", 9: "ruta"}
BADGE_ALPHA = 200      # fondo de las insignias sobre la miniatura (0-255)
STAR_SIZE = 12         # px de cada estrella de valoración
SECTION_HEIGHT = 28
SECTION_TOP_MARGIN = 3
SECTION_BOTTOM_MARGIN = 6
KIND_ICON = {"video": "clip", "audio": "audio", "photo": "photo", "raw": "raw", "doc": "doc", "other": "file",
             "sidecar": "file", "card": "file"}


class ResultsModel(QAbstractTableModel):
    def __init__(self, lib, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.entries: list[tuple[str, object]] = []   # ("file", id) | ("folder", row) | ("section", texto)
        self.rows: dict[int, object] = {}
        self.connected: set[int] = set()

    def set_entries(self, entries):
        self.beginResetModel()
        self.entries = entries
        self.rows = {}
        self.endResetModel()
        thumbs().clear_queue()

    def set_files(self, ids: list[int], folders=None):
        e = [("folder", f) for f in (folders or [])] + [("file", i) for i in ids]
        self.set_entries(e)

    def set_blocks(self, blocks: list[tuple[str, list[int]]]):
        """Pone bloques con cabecera; si solo queda uno (o ninguno), sin cabecera."""
        filled = [(title, list(ids)) for title, ids in blocks if ids]
        if len(filled) <= 1:
            self.set_files(filled[0][1] if filled else [])
            return
        entries: list[tuple[str, object]] = []
        for title, ids in filled:
            entries.append(("section", f"{title} · {len(ids)}"))
            entries.extend(("file", i) for i in ids)
        self.set_entries(entries)

    def append_block(self, title: str, ids: list[int]):
        """Añade una cabecera y sus ficheros al final, conservando la selección previa."""
        if not ids:
            return
        row = len(self.entries)
        self.beginInsertRows(QModelIndex(), row, row + len(ids))
        self.entries.append(("section", f"{title} · {len(ids)}"))
        self.entries.extend(("file", i) for i in ids)
        self.endInsertRows()

    def insert_section(self, row: int, title: str, n: int):
        self.beginInsertRows(QModelIndex(), row, row)
        self.entries.insert(row, ("section", f"{title} · {n}"))
        self.endInsertRows()

    def file_ids(self) -> list[int]:
        return [v for k, v in self.entries if k == "file"]

    def refresh_rows(self, ids=None):
        if ids is None:
            self.rows = {}
        else:
            for i in ids:
                self.rows.pop(i, None)
        if self.entries:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.entries) - 1, len(COLUMNS) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section][0]
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.TextAlignmentRole \
                and section in NUMBER_COLS:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def entry(self, row: int):
        if 0 <= row < len(self.entries):
            return self.entries[row]
        return None

    def flags(self, index):
        if index.isValid():
            e = self.entry(index.row())
            if e and e[0] == "section":
                return Qt.ItemFlag.NoItemFlags
        return super().flags(index)

    def file_row(self, row: int):
        e = self.entry(row)
        if not e or e[0] != "file":
            return None
        fid = e[1]
        r = self.rows.get(fid)
        if r is None:
            # cargar un bloque alrededor
            lo, hi = max(0, row - 150), min(len(self.entries), row + 350)
            ids = [v for k, v in self.entries[lo:hi] if k == "file" and v not in self.rows]
            self.rows.update(self.lib.rows(ids))
            r = self.rows.get(fid)
        return r

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        e = self.entry(index.row())
        if e is None:
            return None
        col = index.column()
        if role == Qt.ItemDataRole.TextAlignmentRole and col in NUMBER_COLS and e[0] != "section":
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if e[0] == "section":
            if role == Qt.ItemDataRole.DisplayRole:
                return e[1]
            if role == Qt.ItemDataRole.ForegroundRole:
                return S.current().c("text")
            if role == Qt.ItemDataRole.FontRole:
                return S.current().font(2, "medium")
            return None
        if e[0] == "folder":
            f = e[1]
            if role == Qt.ItemDataRole.DisplayRole:
                if col == 1:
                    return f["name"] or "/"
                if col == 2:
                    return fmt_date(f["date_hint"]) if f["date_hint"] else ""
                if col == 5:
                    return fmt_dur(f["media_seconds"]) if f["media_seconds"] else ""
                if col == 8:
                    return fmt_size(f["total_size"])
                if col == 9:
                    return f"{fmt_int(f['file_count'])} ficheros"
            return None
        r = self.file_row(index.row())
        if r is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 1:
                return r["name"]
            if col == 2:
                return fmt_date(r["shoot_date"], True)
            if col == 3:
                if r["width"]:
                    return f"{res_label(r['width'], r['height'])} {r['width']}×{r['height']}"
                return KIND_LABEL.get(r["kind"], "")
            if col == 4:
                return fmt_fps(r["fps"], bool(r["interlaced"])) if r["fps"] else ""
            if col == 5:
                return fmt_dur(r["duration"]) if r["duration"] else ""
            if col == 6:
                return r["camera"] or ""
            if col == 7:
                return r["disk_name"]
            if col == 8:
                return fmt_size(r["size"])
            if col == 9:
                return r["path"]
        if role == Qt.ItemDataRole.ToolTipRole and col in (1, 9):
            return f"{r['disk_name']}\\{r['path']}"
        if role == Qt.ItemDataRole.ForegroundRole:
            sk = S.current()
            if col == 3:
                return sk.c("text-secondary")
            if col == 7:
                return sk.c("accent-text") if r["disk_id"] in self.connected else sk.c("text-secondary")
            if col in (2, 8, 9):
                return sk.c("text-secondary")
        return None


# ------------------------------------------------------------------------- cuadrícula
class GridDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):
        model: ResultsModel = index.model()
        e = model.entry(index.row()) if model else None
        if e and e[0] == "section":
            return QSize(max(1, self.view.viewport().width() - 1), SECTION_HEIGHT)
        return self.view.cell_size()

    def paint(self, p: QPainter, option, index):
        sk = S.current()
        model: ResultsModel = index.model()
        e = model.entry(index.row())
        if e is None:
            return
        p.save()
        if e[0] == "section":
            f = sk.font(2, "medium")
            p.setFont(f)
            p.setPen(sk.c("text"))
            r = option.rect.adjusted(0, SECTION_TOP_MARGIN, 0, -SECTION_BOTTOM_MARGIN)
            fm = QFontMetrics(f)
            p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(e[1], Qt.TextElideMode.ElideRight, r.width()))
            p.setPen(QPen(sk.c("rule"), 1))
            y = option.rect.bottom() - 2
            p.drawLine(option.rect.left(), y, option.rect.right(), y)
            p.restore()
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = self.view.card_rect(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = self.view.hover_row == index.row()
        inner = r
        tw = inner.width()
        th = int(tw * 9 / 16)
        trect = QRect(inner.left(), inner.top(), tw, th)
        p.fillRect(trect, sk.c("surface-2"))
        fm = QFontMetrics(option.font)
        name_font = sk.font(2, "medium")
        nfm = QFontMetrics(name_font)
        name_color = sk.c("accent-text" if selected else "text")
        if e[0] == "folder":
            f = e[1]
            pm = sk.pixmap("folder", sk.hex("text-secondary"), 48)
            p.drawPixmap(trect.center().x() - 24, trect.center().y() - 30, 48, 48, pm)
            p.setPen(sk.c("text-secondary"))
            p.drawText(trect.adjusted(0, 0, 0, -8), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                       f"{fmt_int(f['file_count'])} ficheros · {fmt_size(f['total_size'])}")
            p.setFont(name_font)
            p.setPen(name_color)
            y = trect.bottom() + 8
            p.drawText(QRect(inner.left(), y, tw, nfm.height()), Qt.AlignmentFlag.AlignLeft,
                       nfm.elidedText((f["name"] or "/"), Qt.TextElideMode.ElideRight, tw))
            if f["date_hint"]:
                p.setFont(sk.font(1))
                p.setPen(sk.c("text-secondary"))
                p.drawText(QRect(inner.left(), y + nfm.height() + 1, tw, nfm.height()), Qt.AlignmentFlag.AlignLeft,
                           fmt_date(f["date_hint"]))
            self._paint_outline(p, sk, trect, selected, hovered)
            p.restore()
            return
        row = model.file_row(index.row())
        if row is None:
            p.restore()
            return
        n = row["nthumbs"] or 0
        frame = 0
        if hovered and n > 1 and self.view.hover_frac is not None:
            frame = min(n - 1, int(self.view.hover_frac * n))
        pm = thumbs().get(row["id"], frame) if n else None
        if pm is None and frame:
            pm = thumbs().get(row["id"], 0)
        if pm is not None and not pm.isNull():
            s = pm.size().scaled(trect.size(), Qt.AspectRatioMode.KeepAspectRatio)
            x = trect.left() + (trect.width() - s.width()) // 2
            y = trect.top() + (trect.height() - s.height()) // 2
            p.drawPixmap(QRect(x, y, s.width(), s.height()), pm)
        else:
            ic = sk.pixmap(KIND_ICON.get(row["kind"], "file"), sk.hex("text-tertiary"), 40)
            p.drawPixmap(trect.center().x() - 20, trect.center().y() - 24, 40, 40, ic)
            p.setPen(sk.c("text-tertiary"))
            label = (row["ext"] or "").upper()
            if row["kind"] in ("video", "audio", "photo", "raw") and row["probe"] == 0:
                label += " · pendiente"
            p.drawText(trect.adjusted(0, 0, 0, -6), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                       label)
        # insignias
        small = sk.font(1)
        p.setFont(small)
        sfm = QFontMetrics(small)
        if row["width"]:
            lab = res_label(row["width"], row["height"])
            bw = sfm.horizontalAdvance(lab) + 8
            br = QRect(trect.left() + 4, trect.top() + 4, bw, sfm.height() + 2)
            c = sk.c("background")
            c.setAlpha(BADGE_ALPHA)
            p.fillRect(br, c)
            p.setPen(sk.c("text"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, lab)
        if row["duration"] and row["kind"] in ("video", "audio"):
            lab = fmt_dur(row["duration"])
            bw = sfm.horizontalAdvance(lab) + 8
            br = QRect(trect.right() - bw - 3, trect.bottom() - sfm.height() - 5, bw, sfm.height() + 2)
            c = sk.c("background")
            c.setAlpha(BADGE_ALPHA)
            p.fillRect(br, c)
            p.setPen(sk.c("text"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, lab)
        if row["rating"]:
            star = sk.pixmap("star", sk.hex("accent-text"), STAR_SIZE)
            for i in range(row["rating"]):
                p.drawPixmap(trect.right() - 3 - (i + 1) * (STAR_SIZE + 1), trect.top() + 5,
                             STAR_SIZE, STAR_SIZE, star)
        self._paint_outline(p, sk, trect, selected, hovered)
        # barra de recorrido: solo mientras se recorre
        y = trect.bottom() + 3
        if hovered and n > 1:
            seg_w = (tw - (n - 1) * 2) / n
            for i in range(n):
                c = sk.c("accent-text") if (hovered and i == frame) else sk.c("text-tertiary")
                p.fillRect(QRect(int(inner.left() + i * (seg_w + 2)), y, int(seg_w), 2), c)
        # textos
        p.setFont(name_font)
        y += 5
        p.setPen(name_color)
        p.drawText(QRect(inner.left(), y, tw, nfm.height()), Qt.AlignmentFlag.AlignLeft,
                   nfm.elidedText(row["name"], Qt.TextElideMode.ElideMiddle, tw))
        y += nfm.height() + 1
        p.setFont(small)
        meta = []
        if row["fps"]:
            meta.append(fmt_fps(row["fps"], bool(row["interlaced"])))
        if row["camera"]:
            meta.append(row["camera"].replace("Canon EOS ", "").replace("Sony ", ""))
        left = " · ".join(meta) or KIND_LABEL.get(row["kind"], "")
        date = fmt_date(row["shoot_date"])
        dw = sfm.horizontalAdvance(date)
        p.setPen(sk.c("text-secondary"))
        p.drawText(QRect(inner.left(), y, tw - dw - 6, sfm.height()), Qt.AlignmentFlag.AlignLeft,
                   sfm.elidedText(left, Qt.TextElideMode.ElideRight, tw - dw - 6))
        p.drawText(QRect(inner.left(), y, tw, sfm.height()), Qt.AlignmentFlag.AlignRight, date)
        # punto de disco conectado, al final de la línea del nombre
        if row["disk_id"] in model.connected:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sk.c("accent"))
            p.drawEllipse(QPoint(inner.right() - 3, trect.bottom() + 8 + nfm.height() // 2), 3, 3)
        p.restore()

    @staticmethod
    def _paint_outline(p, sk, rect, selected, hovered):
        """Contorno de la miniatura: grueso en la elegida, fino en la que está bajo el puntero."""
        if not (selected or hovered):
            return
        width = 3 if selected else 1
        for i in range(width):
            p.setPen(QPen(sk.c("accent-text"), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(rect.adjusted(i, i, -1 - i, -1 - i))


class GridView(QListView):
    activated_entry = Signal(int)
    hover_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thumb_w = 200
        self.hover_row = -1
        self.hover_frac = None
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setItemDelegate(GridDelegate(self))
        self.setLayoutMode(QListView.LayoutMode.Batched)
        self.setBatchSize(200)
        self.doubleClicked.connect(lambda i: self.activated_entry.emit(i.row()))
        thumbs().loaded.connect(self._on_thumb)

    def setModel(self, m):
        super().setModel(m)
        if m is not None:
            m.modelReset.connect(self._update_uniform)
            m.rowsInserted.connect(self._update_uniform)
        self._update_uniform()

    def _update_uniform(self):
        m = self.model()
        has_sections = bool(m and any(k == "section" for k, _ in m.entries))
        self.setUniformItemSizes(not has_sections)
        self.doItemsLayout()

    def _columns(self) -> int:
        return max(1, (self.viewport().width() - 1 + CARD_GAP) // (self.thumb_w + CARD_GAP))

    def _card_width(self) -> int:
        """Ancho de tarjeta que llena la fila entera; `thumb_w` es el mínimo que pide el usuario."""
        cols = self._columns()
        return max(80, (self.viewport().width() - 1 - (cols - 1) * CARD_GAP) // cols)

    def cell_size(self) -> QSize:
        w = (self.viewport().width() - 1) // self._columns()
        return QSize(max(80, w), int(self._card_width() * 9 / 16) + CARD_TEXT_H + CARD_GAP)

    def card_rect(self, cell: QRect) -> QRect:
        """Tarjeta dentro de su celda, desplazada para que la primera y la última toquen los bordes."""
        width = self._card_width()
        col = round(cell.x() / max(1, cell.width()))
        return QRect(col * (width + CARD_GAP), cell.y(), width, cell.height() - CARD_GAP)

    def set_thumb_width(self, w: int):
        self.thumb_w = w
        self.doItemsLayout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.doItemsLayout()

    def _on_thumb(self, fid, idx):
        self.viewport().update()

    def mouseMoveEvent(self, e):
        idx = self.indexAt(e.position().toPoint())
        row = idx.row() if idx.isValid() else -1
        frac = None
        if idx.isValid():
            rect = self.card_rect(self.visualRect(idx))
            frac = max(0.0, min(0.999, (e.position().x() - rect.left()) / max(1, rect.width())))
        if row != self.hover_row or frac != self.hover_frac:
            old = self.hover_row
            self.hover_row, self.hover_frac = row, frac
            if old >= 0:
                self.update(self.model().index(old, 0))
            if row >= 0:
                self.update(idx)
            self.hover_changed.emit()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        old = self.hover_row
        self.hover_row, self.hover_frac = -1, None
        if old >= 0 and self.model():
            self.update(self.model().index(old, 0))
        super().leaveEvent(e)


# ------------------------------------------------------------------------- lista
class ThumbCellDelegate(QStyledItemDelegate):
    def paint(self, p, option, index):
        sk = S.current()
        model = index.model()
        super().paint(p, option, index)
        row = model.file_row(index.row())
        r = option.rect.adjusted(4, 2, -4, -2)
        if row is None:
            e = model.entry(index.row())
            if e and e[0] == "folder":
                pm = sk.pixmap("folder", sk.hex("text-secondary"), 18)
                p.drawPixmap(r.center().x() - 9, r.center().y() - 9, 18, 18, pm)
            return
        pm = thumbs().get(row["id"], 0) if row["nthumbs"] else None
        if pm is not None and not pm.isNull():
            s = pm.size().scaled(r.size(), Qt.AspectRatioMode.KeepAspectRatio)
            p.drawPixmap(QRect(r.left() + (r.width() - s.width()) // 2, r.top() + (r.height() - s.height()) // 2,
                               s.width(), s.height()), pm)
        else:
            ic = sk.pixmap(KIND_ICON.get(row["kind"], "file"), sk.hex("text-tertiary"), 16)
            p.drawPixmap(r.center().x() - 8, r.center().y() - 8, 16, 16, ic)


class ListView(QTableView):
    activated_entry = Signal(int)
    sort_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setShowGrid(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(40)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegateForColumn(0, ThumbCellDelegate(self))
        h = self.horizontalHeader()
        h.setHighlightSections(False)
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        h.setSectionsClickable(True)
        h.setStretchLastSection(True)
        h.sectionClicked.connect(self._sort)
        self.doubleClicked.connect(lambda i: self.activated_entry.emit(i.row()))
        self.setWordWrap(False)
        thumbs().loaded.connect(lambda *_: self.viewport().update())
        self._sort_state: dict[int, bool] = {}

    def setModel(self, m):
        super().setModel(m)
        for i, (_, w) in enumerate(COLUMNS):
            self.setColumnWidth(i, w)
        if m is not None:
            m.modelReset.connect(self._apply_spans)
            m.rowsInserted.connect(self._apply_spans)
        self._apply_spans()

    def _apply_spans(self):
        self.clearSpans()
        m = self.model()
        if m is None:
            return
        for row, (kind, _) in enumerate(m.entries):
            if kind == "section":
                self.setSpan(row, 0, 1, len(COLUMNS))

    def _sort(self, col):
        key = ORDER_FOR_COL.get(col)
        if not key:
            return
        asc = not self._sort_state.get(col, key in ("nombre", "ruta", "disco", "cam"))
        self._sort_state = {col: asc}
        self.sort_requested.emit(("+" if asc else "-") + key)
