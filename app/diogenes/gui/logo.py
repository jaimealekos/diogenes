"""Logotipo: Diógenes con su farol, porque el programa busca entre lo rodado.

`LogoScene` da el fotograma que toca de su escena (cae la noche, baja el farol, se enciende y se va);
`TitleButton` es la caja de título, retrato y nombre, que se anima con el puntero y abre «Acerca de».
Las imágenes están en skins/libro/logo; en reposo se ve el dibujo quieto, nunca un fotograma.
"""
from __future__ import annotations

import ctypes
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton

from . import skin as S

FRAMES = 30                    # fotogramas de cada escena
KEYBOARD_FOCUS = (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
SHEET_COLUMNS = 6              # la hoja los lleva por filas de este largo
FRAME_MS = 83                  # 12 fotogramas por segundo
SPI_GETCLIENTAREAANIMATION = 0x1042
# Caja de título del manual, con el logotipo como figura. En una columna, el nombre va a tamaño M:
# a tamaño L pesaba más que la lámina.
TITLE_SIZES = ("title-size-m", "title-size-s")
LOGO_EM = 1.1                  # diámetro del retrato respecto al cuerpo del nombre
GAP_EM = 0.2                   # aire entre el retrato y el nombre
ASCENT_EM = 0.714              # altura de la ele: el retrato se centra con ella


def animations_enabled() -> bool:
    """Ajuste «Efectos de animación» de Windows."""
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(on), 0)
    return bool(on.value)


def _load(path: Path) -> QImage:
    img = QImage(str(path))
    if img.isNull():
        raise RuntimeError(f"No se puede leer {path}. Vuelve a copiar la carpeta skins.")
    return img


class LogoScene(QObject):
    """Dibujo quieto y su escena, que se reproduce una vez y vuelve al reposo."""
    changed = Signal()

    def __init__(self, still: str, sheet: str, parent=None):
        super().__init__(parent)
        folder = S.current().dir / "logo"
        self._still = _load(folder / still)
        self._sheet_path = folder / sheet
        self._sheet: QImage | None = None
        self._scaled: tuple[int, QImage] | None = None
        self.index: int | None = None          # fotograma en curso; None, en reposo
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._advance)

    def play(self) -> None:
        if self.index is not None or not animations_enabled():
            return
        if self._sheet is None:
            self._sheet = _load(self._sheet_path)
        self.index = 0
        self._timer.start()
        self.changed.emit()

    def _advance(self) -> None:
        self.index += 1
        if self.index >= FRAMES:
            self.index = None
            self._timer.stop()
        self.changed.emit()

    def image(self, size: int) -> QImage:
        """Lo que toca enseñar ahora, a `size` píxeles de pantalla de lado."""
        if self.index is None:
            if self._scaled is None or self._scaled[0] != size:
                self._scaled = (size, self._fit(self._still, size))
            return self._scaled[1]
        side = self._sheet.width() // SHEET_COLUMNS
        row, col = divmod(self.index, SHEET_COLUMNS)
        return self._fit(self._sheet.copy(QRect(col * side, row * side, side, side)), size)

    @staticmethod
    def _fit(img: QImage, size: int) -> QImage:
        return img.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def paint(self, p: QPainter, rect: QRectF) -> None:
        p.drawImage(rect, self.image(round(rect.width() * p.device().devicePixelRatioF())))


class TitleButton(QAbstractButton):
    """Retrato y nombre del programa."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = LogoScene("medio.webp", "escena-media.webp", self)
        self.scene.changed.connect(self.update)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip("Acerca de Diogenes")
        self.setAccessibleName("Acerca de Diogenes")
        self._em = 0

    def fit(self, width: int) -> None:
        """Toma el mayor tamaño de nombre que cabe en `width`."""
        sk = S.current()
        name_em = sk.title_svg().viewBoxF().width() / 1000
        sizes = [sk.px(s) for s in TITLE_SIZES]
        self._em = next((em for em in sizes if em * (LOGO_EM + GAP_EM + name_em) <= width), sizes[-1])
        self.setFixedSize(QSize(round(self._em * (LOGO_EM + GAP_EM + name_em)) + 1, round(self._em * LOGO_EM)))

    def enterEvent(self, e):
        super().enterEvent(e)
        self.scene.play()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        if e.reason() in KEYBOARD_FOCUS:
            self.scene.play()

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        side = self.height()
        self.scene.paint(p, QRectF(0, 0, side, side))
        svg = sk.title_svg()
        box = svg.viewBoxF()
        scale = self._em / 1000
        top = (side - ASCENT_EM * self._em) / 2
        svg.render(p, QRectF(side + GAP_EM * self._em, top, box.width() * scale, box.height() * scale))
        if self.hasFocus():
            p.setPen(QPen(sk.c("focus"), 2))
            p.drawEllipse(QRectF(1, 1, side - 2, side - 2))     # el contorno sigue al medallón
        p.end()
