"""Piezas reutilizables de la interfaz: caché de miniaturas, rótulos, botones y avisos."""
from __future__ import annotations

import logging
import queue
import random
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, QPoint, QPropertyAnimation, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from ..core import db
from .appearance import set_icon

# Papeles del icono (en reposo, activo) según la clase del botón; el resto usa los de `set_icon`.
ICON_ROLES = {"Primary": ("on-accent", "on-accent"), "Danger": ("error-text", "error-text")}
_log = logging.getLogger(__name__)


def html_escape(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------------- miniaturas
class ThumbLoader(QObject):
    """Carga miniaturas de thumbs.db en un hilo aparte y las cachea en memoria."""
    loaded = Signal(int, int)  # file_id, idx

    def __init__(self, capacity: int = 4000):
        super().__init__()
        self.cache: OrderedDict[tuple[int, int], QPixmap | None] = OrderedDict()
        self.capacity = capacity
        self.q: queue.LifoQueue = queue.LifoQueue()
        self.pending: set[tuple[int, int]] = set()
        self.lock = threading.Lock()
        self._images: dict[tuple[int, int], tuple[QImage | None, bool]] = {}
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._drain)
        self._timer.start(30)

    def get(self, fid: int, idx: int = 0) -> QPixmap | None:
        key = (fid, idx)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        with self.lock:
            if key not in self.pending:
                self.pending.add(key)
                self.q.put(key)
        return None

    def has(self, fid: int, idx: int = 0) -> bool:
        return (fid, idx) in self.cache

    def invalidate(self, fid: int) -> None:
        for k in [k for k in self.cache if k[0] == fid]:
            del self.cache[k]

    def clear_queue(self) -> None:
        with self.lock:
            while not self.q.empty():
                try:
                    k = self.q.get_nowait()
                    self.pending.discard(k)
                except queue.Empty:
                    break

    def _run(self):
        con = db.thumbs()
        while True:
            key = self.q.get()
            img = None
            error = False
            try:
                r = con.execute("SELECT data FROM thumbs WHERE file_id=? AND idx=?", key).fetchone()
                if r and r[0]:
                    img = QImage()
                    if not img.loadFromData(r[0]):
                        _log.warning("la miniatura %s no es una imagen válida", key)
                        img = None
                        error = True
            except Exception as ex:
                _log.warning("no se pudo cargar la miniatura %s: %s", key, ex)
                img = None
                error = True
            with self.lock:
                self._images[key] = (img, error)

    def _drain(self):
        with self.lock:
            items = list(self._images.items())
            self._images.clear()
        for key, (img, error) in items:
            self.pending.discard(key)
            if error:
                continue
            self.cache[key] = QPixmap.fromImage(img) if img is not None else None
            while len(self.cache) > self.capacity:
                self.cache.popitem(last=False)
            self.loaded.emit(key[0], key[1])


_loader: ThumbLoader | None = None


def thumbs() -> ThumbLoader:
    global _loader
    if _loader is None:
        _loader = ThumbLoader()
    return _loader


class Toast(QFrame):
    """Aviso flotante en la esquina inferior derecha, con un botón de acción opcional."""

    def __init__(self, parent: QWidget, text: str, action: str | None = None, cb=None, ms: int = 7000):
        super().__init__(parent)
        self.setObjectName("Toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setMaximumWidth(420)
        lay.addWidget(lab)
        if action:
            b = QPushButton(action)
            b.clicked.connect(lambda: (cb and cb(), self.close()))
            lay.addWidget(b)
        x = QPushButton()
        set_icon(x, "close")
        x.setToolTip("Cerrar aviso")
        x.setObjectName("Flat")
        x.clicked.connect(self.close)
        lay.addWidget(x)
        self.adjustSize()
        p = parent.rect()
        self.move(p.width() - self.width() - 18, p.height() - self.height() - 40)
        self.show()
        self.raise_()
        QTimer.singleShot(ms, self.close)


def hline() -> QFrame:
    f = QFrame()
    f.setObjectName("Line")
    f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return f


def label(text: str = "", obj: str | None = None, rich: bool = False, wrap: bool = False) -> QLabel:
    l = QLabel(text)
    if obj:
        l.setObjectName(obj)
    if rich:
        l.setTextFormat(Qt.TextFormat.RichText)
    l.setWordWrap(wrap)
    return l


def head(text: str) -> QLabel:
    """Rótulo de una página o de un bloque; su aspecto está en style.qss (#Head)."""
    l = QLabel(text)
    l.setTextFormat(Qt.TextFormat.PlainText)
    l.setObjectName("Head")
    l.setIndent(0)     # con relleno en la hoja de estilo, Qt añade sangría
    l.setMinimumWidth(10)
    return l


class FitLabel(QLabel):
    """Rótulo de una línea que enseña la versión más larga que cabe entera, o ninguna: nunca texto cortado."""

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._variants: list[str] = []

    def set_variants(self, *variants: str) -> None:
        """Versiones del texto, de la más larga a la más corta."""
        self._variants = list(variants)
        self._choose()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._choose()

    def _choose(self):
        for text in (*self._variants, ""):
            self.setText(text)
            if self.sizeHint().width() <= self.width():
                return


def view_title(text: str) -> QLabel:
    """Título de una página (#ViewTitle)."""
    l = head(text)
    l.setObjectName("ViewTitle")
    return l


def button(text: str, icon: str | None = None, obj: str | None = None, cb=None, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    if icon:
        set_icon(b, icon, *ICON_ROLES.get(obj, ()))
    if obj:
        b.setObjectName(obj)
    if cb:
        b.clicked.connect(cb)
    if tip:
        b.setToolTip(tip)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


# ------------------------------------------------------------------------- disposición que salta de línea
from PySide6.QtCore import QPoint as _QPoint, QRect as _QRect, QSize as _QSize
from PySide6.QtWidgets import QLayout as _QLayout, QSizePolicy as _QSP


class FlowLayout(_QLayout):
    """Coloca los widgets en fila y pasa a la siguiente cuando no caben (no impone ancho mínimo)."""

    def __init__(self, parent=None, hspacing=8, vspacing=8):
        super().__init__(parent)
        self._items = []
        self.h, self.v = hspacing, vspacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(_QRect(0, 0, w, 0), True)

    def setGeometry(self, r):
        super().setGeometry(r)
        self._do(r, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = _QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, r, test):
        x, y, line = r.x(), r.y(), 0
        for it in self._items:
            if it.widget() is not None and it.widget().isHidden() and not test:
                continue
            sh = it.sizeHint()
            if it.widget() is not None and it.widget().sizePolicy().horizontalPolicy() == _QSP.Policy.Expanding:
                sh = _QSize(min(max(sh.width(), 200), r.width()), sh.height())
            nx = x + sh.width() + self.h
            if nx - self.h > r.right() + 1 and line > 0:
                x, y = r.x(), y + line + self.v
                nx, line = x + sh.width() + self.h, 0
            if not test:
                it.setGeometry(_QRect(_QPoint(x, y), sh))
            x, line = nx, max(line, sh.height())
        return y + line - r.y()
