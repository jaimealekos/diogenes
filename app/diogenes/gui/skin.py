"""Skin única del programa («libro»). Una skin es una carpeta en /skins con:
   skin.json  -> colores, fuentes, ASCII art, frases, mensajes
   style.qss  -> hoja de estilo Qt con {{tokens}}
   icons/*.svg -> iconos (stroke="currentColor", se colorean al cargar)
La interfaz pide colores/iconos/textos a la skin activa; nunca los escribe a fuego.
"""
from __future__ import annotations

import json
import random
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .. import paths


APP_ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


class Skin:
    def __init__(self):
        self.dir = paths.SKINS / "libro"
        self.data = json.loads((self.dir / "skin.json").read_text(encoding="utf-8"))
        self.colors: dict[str, str] = self.data["colors"]
        self.ascii: dict = self.data.get("ascii", {})
        self.messages: dict[str, str] = self.data.get("messages", {})
        self._font_family = self._pick_font(self.data["fonts"]["mono"])
        self._prompt_family = self._pick_font(self.data["fonts"].get("prompt", self.data["fonts"]["mono"]))
        self.font_size = self.data["fonts"].get("size", 10)
        self.plates: dict = {k: v for k, v in self.data.get("plates", {}).items() if not k.startswith("_")}
        mov = self.dir / "movimiento.json"
        self.motion: dict = json.loads(mov.read_text(encoding="utf-8")) if mov.exists() else {}

    @staticmethod
    def _pick_font(cands: list[str]) -> str:
        fams = set(QFontDatabase.families())
        for c in cands:
            if c in fams:
                return c
        return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()

    # ------------------------------------------------------------------
    def c(self, key: str) -> QColor:
        return QColor(self.colors.get(key, "#ff00ff"))

    def hex(self, key: str) -> str:
        return self.colors.get(key, "#ff00ff")

    def font(self, delta: int = 0, bold: bool = False) -> QFont:
        f = QFont(self._font_family)
        f.setPointSizeF(self.font_size + delta)
        f.setBold(bold)
        f.setStyleHint(QFont.StyleHint.Monospace)
        return f

    @property
    def family(self) -> str:
        return self._font_family

    def plate_path(self, key: str) -> Path | None:
        """Fichero de la lámina del guion para la clave dada, o None si la skin no la tiene."""
        v = self.plates.get(key)
        return self.dir / "laminas" / f"{v[0]}.jpg" if v else None

    def plate_motion(self, key: str) -> list[dict]:
        """Efectos de movimiento de la lámina (movimiento.json); lista vacía si no tiene."""
        v = self.plates.get(key)
        return self.motion.get(v[0], []) if v else []

    def stylesheet(self) -> str:
        qss = (self.dir / "style.qss").read_text(encoding="utf-8")
        tokens = dict(self.colors)
        tokens["font"] = f'"{self._font_family}"'
        tokens["font_prompt"] = f'"{self._prompt_family}"'
        tokens["fontsize"] = str(self.font_size)
        tokens["fontsize_big"] = str(self.font_size + 1)
        for k, v in tokens.items():
            qss = qss.replace("{{" + k + "}}", v)
        return qss

    @lru_cache(maxsize=512)
    def pixmap(self, name: str, color: str | None = None, size: int = 16) -> QPixmap:
        p = self.dir / "icons" / f"{name}.svg"
        if not p.exists():
            p = self.dir / "icons" / "file.svg"
        svg = p.read_text(encoding="utf-8").replace("currentColor", color or self.hex("fg"))
        r = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        px = int(size * 2)
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        pa = QPainter(pm)
        pa.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(pa, QRectF(0, 0, px, px))
        pa.end()
        return pm

    def icon(self, name: str, color_key: str = "dim", hover_key: str = "accent", size: int = 16) -> QIcon:
        ic = QIcon()
        ic.addPixmap(self.pixmap(name, self.hex(color_key), size), QIcon.Mode.Normal, QIcon.State.Off)
        ic.addPixmap(self.pixmap(name, self.hex(hover_key), size), QIcon.Mode.Active, QIcon.State.Off)
        ic.addPixmap(self.pixmap(name, self.hex(hover_key), size), QIcon.Mode.Normal, QIcon.State.On)
        ic.addPixmap(self.pixmap(name, self.hex("dd"), size), QIcon.Mode.Disabled, QIcon.State.Off)
        return ic

    def msg(self, key: str, **ctx) -> str:
        t = self.messages.get(key, key)
        try:
            return t.format(**ctx)
        except Exception:
            return t

    def app_icon(self) -> QIcon:
        """Icono del programa: icons/app.svg de la skin con sus propios colores; si la skin no lo
        trae, el tonel teñido con el acento."""
        ic = QIcon()
        svg = self.dir / "icons" / "app.svg"
        renderer = QSvgRenderer(str(svg)) if svg.exists() else None
        for s in APP_ICON_SIZES:
            pm = QPixmap(s, s)
            if renderer is not None:
                pm.fill(Qt.GlobalColor.transparent)
                pa = QPainter(pm)
                renderer.render(pa, QRectF(0, 0, s, s))
            else:
                pm.fill(QColor(self.hex("bg")))
                pa = QPainter(pm)
                inner = self.pixmap("barrel", self.hex("accent"), max(12, int(s * 0.8)))
                off = (s - int(s * 0.8)) // 2
                pa.drawPixmap(off, off, int(s * 0.8), int(s * 0.8), inner)
            pa.end()
            ic.addPixmap(pm)
        return ic


_current: Skin | None = None


def current() -> Skin:
    global _current
    if _current is None:
        _current = Skin()
    return _current


def load(name: str = "libro") -> Skin:
    """Carga la skin «libro»; el nombre se acepta por compatibilidad y no elige nada."""
    global _current
    _current = Skin()
    return _current
