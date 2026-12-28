"""«Acerca de»: el retrato en grande, con su escena al abrir, y los datos del programa."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QAbstractButton, QDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import APP_NAME, DESARROLLO_PROGRAMA, REPOSITORIO, SINOPSIS_PROGRAMA, __version__
from . import skin as S
from .logo import LogoScene

PORTRAIT_W = 320
TEXT_W = 400
NAME_EM = 92                   # cuerpo del nombre: el doble largo que en la cabecera, a lo ancho del texto
PLAY_DELAY_MS = 500            # se ve el retrato quieto antes de que caiga la noche


class Portrait(QAbstractButton):
    """Retrato con todo su detalle; al pulsarlo se repite la escena."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = LogoScene("retrato.webp", "escena.webp", self)
        self.scene.changed.connect(self.update)
        self.clicked.connect(self.scene.play)
        self.setFixedSize(PORTRAIT_W, PORTRAIT_W)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Diógenes con su farol")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.scene.paint(p, QRectF(self.rect()))
        p.end()


class Wordmark(QWidget):
    """El nombre en Helvetica, en trazos."""

    def __init__(self, parent=None):
        super().__init__(parent)
        box = S.current().title_svg().viewBoxF()
        self.setFixedSize(QSize(round(box.width() * NAME_EM / 1000) + 1, round(box.height() * NAME_EM / 1000) + 1))
        self.setAccessibleName(APP_NAME)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        S.current().title_svg().render(p, QRectF(self.rect()))
        p.end()


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        sk = S.current()
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Acerca de Diogenes")
        gap = sk.px("space-6")
        row = QHBoxLayout(self)
        row.setContentsMargins(gap, gap, gap, gap)
        row.setSpacing(gap)
        row.setSizeConstraint(QHBoxLayout.SizeConstraint.SetFixedSize)
        self.portrait = Portrait()
        row.addWidget(self.portrait, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(0)
        row.addLayout(col)
        col.addStretch(1)
        col.addWidget(Wordmark())
        col.addSpacing(sk.px("space-2"))
        col.addWidget(self._text(f"{APP_NAME} {__version__}", 2, "bold"))
        col.addSpacing(sk.px("space-1"))
        col.addWidget(self._text(SINOPSIS_PROGRAMA, 3))
        col.addSpacing(sk.px("space-3"))
        col.addWidget(self._text(DESARROLLO_PROGRAMA, 2, role="text-secondary"))
        col.addSpacing(sk.px("space-5"))
        col.addWidget(self._text("Créditos", 1, role="text-secondary"))
        col.addSpacing(sk.px("space-1"))
        col.addWidget(self._text("Jaime Alekos Miralles", 2, "bold"))
        col.addWidget(self._text("Idea, diseño y dirección", 2))
        col.addSpacing(sk.px("space-4"))
        link = self._text(f'<a href="{REPOSITORIO}#readme" style="color:{sk.hex("accent-text")}">{REPOSITORIO}</a>', 2)
        link.setOpenExternalLinks(True)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        col.addWidget(link)
        col.addStretch(1)
        QTimer.singleShot(PLAY_DELAY_MS, self.portrait.scene.play)

    @staticmethod
    def _text(text: str, level: int, weight: str = "regular", role: str = "text") -> QLabel:
        sk = S.current()
        label = QLabel(text)
        label.setStyleSheet(f"color: {sk.hex(role)}; font-size: {sk.px(f'font-size-{level}')}px;"
                            f"font-weight: {sk.common[f'font-weight-{weight}']}")
        label.setWordWrap(True)
        label.setFixedWidth(TEXT_W)
        return label
