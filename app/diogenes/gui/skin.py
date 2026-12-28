"""Aspecto del programa, según el manual de estilo disegno. Vive en /skins/libro:
   tokens.json   -> colores (noche y día), tamaños y medidas; copia sin editar del manual
   skin.json     -> mensajes y láminas del guion
   style.qss     -> hoja de estilo Qt con {{variables}}
   fonts/*.ttf   -> Geist y Geist Mono
   icons/*.svg   -> iconos (stroke="currentColor", se colorean al cargar)
   logo/         -> logotipo: retrato, versión media, sus escenas e icono del programa
   controls/*.svg -> marcas de casilla y flechas que usa la hoja de estilo
La interfaz pide cada color por su papel («text», «accent-text»…); nunca lo escribe a fuego.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .. import paths

MODES = ("system", "night", "day")
UNKNOWN_COLOR = "#ff00ff"
WEIGHTS = {"regular": QFont.Weight.Normal, "medium": QFont.Weight.Medium, "bold": QFont.Weight.Bold}
# Parte de acento en la mezcla con blanco (color-accent-hover y color-accent-pressed del manual).
ACCENT_HOVER_SHARE = 0.82
ACCENT_PRESSED_SHARE = 0.64
TEXT_SELECTION_ALPHA = 0.40
# Mapa de calor de jornadas: parte de acento sobre superficie 2, de menos a más material.
HEAT_SHARES = (0.0, 0.25, 0.5, 0.75, 1.0)


def parse_color(value: str) -> QColor:
    """Color de una variable del manual: «#rrggbb» o «rgba(r, g, b, a)» con a entre 0 y 1."""
    m = re.fullmatch(r"rgba\((\d+), (\d+), (\d+), ([\d.]+)\)", value)
    if not m:
        return QColor(value)
    c = QColor(int(m[1]), int(m[2]), int(m[3]))
    c.setAlphaF(float(m[4]))
    return c


def mix(a: QColor, b: QColor, share: float) -> QColor:
    """Mezcla opaca con la parte `share` de `a` y el resto de `b`."""
    return QColor(*(round(x * share + y * (1 - share))
                    for x, y in zip(a.getRgb()[:3], b.getRgb()[:3])))


def _qss(c: QColor) -> str:
    return c.name() if c.alpha() == 255 else f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"


class Skin:
    def __init__(self, mode: str = "day"):
        self.mode = mode
        self.dir = paths.SKINS / "libro"
        self.data = json.loads((self.dir / "skin.json").read_text(encoding="utf-8"))
        tokens = json.loads((self.dir / "tokens.json").read_text(encoding="utf-8"))
        self.common: dict[str, str] = tokens["common"]
        self.colors = self._load_colors(tokens["modes"][mode])
        self.messages: dict[str, str] = self.data.get("messages", {})
        _load_fonts(self.dir / "fonts")
        self.plates: dict = {k: v for k, v in self.data.get("plates", {}).items() if not k.startswith("_")}
        mov = self.dir / "movimiento.json"
        self.motion: dict = json.loads(mov.read_text(encoding="utf-8")) if mov.exists() else {}

    @staticmethod
    def _load_colors(values: dict[str, str]) -> dict[str, QColor]:
        """Papeles sin el prefijo «color-», con los que el manual calcula a partir del acento."""
        out = {k.removeprefix("color-"): parse_color(v) for k, v in values.items()
               if k.startswith("color-") and "var(" not in v}
        accent, white = out["accent"], QColor("white")
        out["accent-hover"] = mix(accent, white, ACCENT_HOVER_SHARE)
        out["accent-pressed"] = mix(accent, white, ACCENT_PRESSED_SHARE)
        out["focus"] = out["accent-text"]
        out["text-selection"] = QColor(accent)
        out["text-selection"].setAlphaF(TEXT_SELECTION_ALPHA)
        for i, share in enumerate(HEAT_SHARES):
            out[f"heat{i}"] = mix(accent, out["surface-2"], share)
        return out

    # ------------------------------------------------------------------ valores
    def c(self, role: str) -> QColor:
        return QColor(self.colors.get(role, UNKNOWN_COLOR))

    def hex(self, role: str) -> str:
        """Color opaco para HTML e iconos: los translúcidos, ya compuestos sobre el fondo."""
        c = self.c(role)
        return mix(c, self.c("background"), c.alphaF()).name()

    def px(self, name: str) -> int:
        """Medida del manual en píxeles: px("space-3") -> 12."""
        return int(self.common[name].removesuffix("px"))

    def font(self, level: int = 2, weight: str = "regular") -> QFont:
        """Geist en uno de los cinco tamaños del manual."""
        f = QFont(self.family)
        f.setPixelSize(self.px(f"font-size-{level}"))
        f.setWeight(WEIGHTS[weight])
        return f

    @property
    def family(self) -> str:
        return "Geist"

    # ------------------------------------------------------------------ láminas
    def plate_path(self, key: str) -> Path | None:
        """Fichero de la lámina del guion para la clave dada, o None si no existe."""
        v = self.plates.get(key)
        return self.dir / "laminas" / f"{v[0]}.jpg" if v else None

    def plate_motion(self, key: str) -> list[dict]:
        """Efectos de movimiento de la lámina (movimiento.json); lista vacía si no tiene."""
        v = self.plates.get(key)
        return self.motion.get(v[0], []) if v else []

    # ------------------------------------------------------------------ hoja de estilo e iconos
    def stylesheet(self) -> str:
        qss = (self.dir / "style.qss").read_text(encoding="utf-8")
        values = dict(self.common)
        values.update({k: _qss(c) for k, c in self.colors.items()})
        values["controls"] = (self.dir / "controls").as_posix()
        values["mode"] = self.mode

        def value(m: re.Match) -> str:
            if m[1] not in values:
                raise KeyError(f"style.qss pide la variable «{m[1]}», que no está en tokens.json")
            return values[m[1]]

        return re.sub(r"\{\{([\w-]+)\}\}", value, qss)

    @lru_cache(maxsize=512)
    def pixmap(self, name: str, color: str | None = None, size: int = 16, gap: int = 0) -> QPixmap:
        """Icono coloreado; `gap` añade aire transparente a su derecha."""
        path = self.dir / "icons" / f"{name}.svg"
        svg = path.read_text(encoding="utf-8").replace("currentColor", color or self.hex("text"))
        r = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        px = int(size * 2)
        pm = QPixmap(px + gap * 2, px)
        pm.fill(Qt.GlobalColor.transparent)
        pa = QPainter(pm)
        pa.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(pa, QRectF(0, 0, px, px))
        pa.end()
        return pm

    def icon(self, name: str, role: str = "text-secondary", active_role: str = "text", size: int = 16,
             gap: int = 0) -> QIcon:
        """Icono de un control: `role` en reposo, `active_role` con el puntero encima o marcado."""
        ic = QIcon()
        ic.addPixmap(self.pixmap(name, self.hex(role), size, gap), QIcon.Mode.Normal, QIcon.State.Off)
        ic.addPixmap(self.pixmap(name, self.hex(active_role), size, gap), QIcon.Mode.Active, QIcon.State.Off)
        ic.addPixmap(self.pixmap(name, self.hex(active_role), size, gap), QIcon.Mode.Normal, QIcon.State.On)
        ic.addPixmap(self.pixmap(name, self.hex("text-tertiary"), size, gap), QIcon.Mode.Disabled, QIcon.State.Off)
        return ic

    def title_svg(self, role: str = "text") -> QSvgRenderer:
        """Letrero «Diogenes» en Helvetica Neue Bold, en trazos (tools/export_title.py de disegno)."""
        svg = (self.dir / "titulo.svg").read_text(encoding="utf-8").replace("currentColor", self.hex(role))
        return QSvgRenderer(QByteArray(svg.encode("utf-8")))

    def msg(self, key: str, **ctx) -> str:
        t = self.messages.get(key, key)
        try:
            return t.format(**ctx)
        except Exception:
            return t

    def app_icon(self) -> QIcon:
        """Icono del programa, el mismo del ejecutable (tools/icono.py)."""
        return QIcon(str(self.dir / "logo" / "diogenes.ico"))


_current: Skin | None = None
_fonts_loaded = False


def _load_fonts(folder: Path) -> None:
    global _fonts_loaded
    if _fonts_loaded:
        return
    for path in sorted(folder.glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(path)) < 0:
            raise RuntimeError(f"No se puede cargar la fuente {path}. Vuelve a copiar la carpeta skins.")
    _fonts_loaded = True


def resolve_mode(preference: str) -> str:
    """«night» o «day»: la preferencia, o el modo de Windows si es «system»."""
    if preference in ("night", "day"):
        return preference
    dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    return "night" if dark else "day"


def current() -> Skin:
    global _current
    if _current is None:
        _current = Skin()
    return _current


def load(mode: str = "day") -> Skin:
    """Activa el aspecto en el modo dado («night» o «day»)."""
    global _current
    _current = Skin(mode)
    return _current
