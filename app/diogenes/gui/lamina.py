"""Panel del frontispicio (skin «libro»): lámina de grabado que cuenta lo que hace el programa.

El guion completo está en web/laminas/js/laminas.js. `choose` decide qué lámina toca (función pura, probada);
`PlatePanel` la pinta con su marco, su pie y el progreso, con fundido entre láminas, un
movimiento lento de cámara, el movimiento sutil propio de cada lámina (movimiento.py) y, en los
trabajos largos, la estampa imprimiéndose con el progreso.
Interfaz: say(texto, ms) y event_(nombre).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetricsF, QImage, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import skin as S
from .movimiento import Motion

# Eventos con duración (s), por prioridad: (evento, segundos, lámina, estado)
EVENTS = [
    ("duda", 15, "alejandro", "Fallo"),
    ("nuevo", 12, "recien", "Disco nuevo"),
    ("copia_pendiente", 12, "alforja", "Copia incompleta"),
    ("conectado", 10, "perro", "Disco conocido"),
    ("sin_resultados", 12, "estatua", "Sin resultados"),
    ("buscando", 8, "farol", "Buscando"),
    ("copia", 10, "alforja", "Copia de seguridad"),
    ("copia_al_dia", 10, "sol", "Copia al día"),
    ("terminado", 12, "sol", "Trabajo terminado"),
]
# Trabajos de copia de discos: (lámina, estado)
MIRROR_PLATES = {
    "mirror-check": ("calaveras", "Comparando con la copia"),
    "mirror-copy": ("faroles", "Completando la copia"),
    "mirror-verify": ("monedas", "Verificando la copia"),
    "mirror-empty-trash": ("muchacho", "Vaciando retirados"),
}
IDLE_SLEEP_S = 600          # tras 10 min sin actividad, Diógenes se duerme
NIGHT_FROM, NIGHT_TO = 22, 7
FADE_S = 1.4                # fundido entre láminas
DRIFT_S = 70.0              # periodo del movimiento de cámara
DRIFT_ZOOM = 0.06           # acercamiento máximo del movimiento de cámara
GHOST = 0.16                # opacidad de la parte aún sin estampar
TICK_MS = 66                # ~15 fotogramas por segundo para el movimiento de la lámina
SCALE_STEP = 0.05           # la escala de trabajo se redondea a este paso (no recalcular en cada píxel)
PLATE_W = 744               # ancho de la lámina original
PLATE_RATIO = 2 / 3         # ancho / alto del marco
PROGRESS_W = 300


@dataclass
class Choice:
    plate: str
    state: str
    caption: str
    frac: float | None = None


def _job_choice(j) -> Choice | None:
    if j.state not in ("activo", "pausado"):
        return None
    msg = getattr(j, "message", "") or ""
    name = getattr(j, "disk_name", "") or ""
    frac = j.frac if getattr(j, "total", 0) else None
    label = getattr(j, "label", "") or ""
    pie = " · ".join(x for x in (name, label) if x)
    if j.kind == "componentes":
        return Choice("alforja", "Preparando el equipaje", j.label or "descargando componentes",
                      j.frac if j.total else None)
    if "esperando" in msg:
        return Choice("camino", "Esperando un disco", f"Esperando a que vuelva {name}".strip(), None)
    if j.kind == "scan" and j.phase == 1:
        return Choice("columnas", "Escaneando", f"{name} · estructura de carpetas", None)
    if j.kind in ("scan", "analyze"):
        return Choice("tablillas", "Miniaturas", pie, frac)
    if j.kind == "whisper":
        return Choice("leccion", "Transcribiendo", pie, frac)
    if j.kind == "visual":
        return Choice("muchacho", "Huellas visuales", pie, frac)
    if j.kind in MIRROR_PLATES:
        plate, state = MIRROR_PLATES[j.kind]
        return Choice(plate, state, pie, frac)
    return None


def choose(events: dict, jobs, now: float, hour: int, idle_s: float, page: int, empty: bool) -> Choice:
    """Lámina del guion para el momento: eventos recientes > trabajos > pestaña > reposo."""
    for name, dur, plate, state in EVENTS:
        if now - events.get(name, -1e9) < dur:
            return Choice(plate, state, "")
    for j in jobs:
        c = _job_choice(j)
        if c:
            return c
    if page == 1:
        return Choice("reloj", "Jornadas", "Los días de rodaje")
    if empty:
        return Choice("sol", "Catálogo vacío", "Conecta un disco y pulsa «añadir disco»")
    if hour >= NIGHT_FROM or hour < NIGHT_TO or idle_s >= IDLE_SLEEP_S:
        return Choice("dormido", "En reposo", "Sin trabajos en marcha")
    return Choice("sol", "En reposo", "Todo catalogado")


class PlatePanel(QWidget):
    def __init__(self, jobs_fn, empty_fn=lambda: False, parent=None):
        super().__init__(parent)
        self.jobs_fn = jobs_fn
        self.empty_fn = empty_fn
        self.events: dict[str, float] = {}
        self.page = 0
        self.last_activity = time.monotonic()
        self.text, self.text_until = "", 0.0
        self.cur: Choice | None = None
        self.img: QImage | None = None
        self.prev_img: QImage | None = None
        self.changed_at = 0.0
        self._cache: dict[str, QImage] = {}
        self._motion: dict[str, Motion] = {}
        self.plate_w = 0.0          # ancho del marco en el último pintado
        self.t0 = time.monotonic()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(360)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(TICK_MS)

    # ---------------------------------------------------------------- interfaz
    def say(self, text: str, ms: int = 9000):
        self.text, self.text_until = text, time.monotonic() + ms / 1000
        self.last_activity = time.monotonic()
        self.update()

    def event_(self, name: str):
        self.events[name] = time.monotonic()
        self.last_activity = self.events[name]
        self._tick()

    def set_page(self, i: int):
        self.page = i
        self.last_activity = time.monotonic()
        self._tick()

    # ---------------------------------------------------------------- estado
    def _image(self, key: str) -> QImage | None:
        if key not in self._cache:
            p = S.current().plate_path(key)
            img = QImage(str(p)) if p and p.exists() else QImage()
            self._cache[key] = img if not img.isNull() else None
        return self._cache[key]

    def _motion_for(self, key: str) -> Motion | None:
        if key not in self._motion:
            img = self._image(key)
            effects = S.current().plate_motion(key)
            self._motion[key] = Motion(img, effects) if img is not None and effects else None
        return self._motion[key]

    def _frame(self, key: str, now: float) -> QImage | None:
        """Fotograma de la lámina con su movimiento, a la escala a la que se va a mostrar."""
        m = self._motion_for(key)
        if m is None or self.plate_w <= 0:
            return self._image(key)
        s = min(1.0, self.plate_w * self.devicePixelRatioF() * (1 + DRIFT_ZOOM) / PLATE_W)
        s = min(1.0, math.ceil(s / SCALE_STEP) * SCALE_STEP)
        lt = time.localtime()
        return m.frame(now - self.t0, s, lt.tm_hour + lt.tm_min / 60)

    def _tick(self):
        if not self.isVisible() or self.window().isMinimized():
            return
        now = time.monotonic()
        c = choose(self.events, self.jobs_fn(), now, time.localtime().tm_hour,
                   now - self.last_activity, self.page, self.empty_fn())
        changed = self.cur is None or c.plate != self.cur.plate
        if changed:
            self.prev_img = self.img
            self.changed_at = now
        # en segundo plano la lámina se queda quieta (no gasta procesador); solo cambia de lámina
        if changed or self.img is None or self.window().isActiveWindow():
            self.img = self._frame(c.plate, now)
        self.cur = c
        self.update()

    # ---------------------------------------------------------------- pintura
    def _font(self, delta=0.0, italic=False, caps=False, spacing=0.0) -> QFont:
        sk = S.current()
        f = QFont(sk.family)
        f.setPointSizeF(sk.font_size + delta)
        f.setItalic(italic)
        if caps:
            f.setCapitalization(QFont.Capitalization.SmallCaps)
        if spacing:
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 100 + spacing)
        return f

    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                         | QPainter.RenderHint.TextAntialiasing)
        W, H = self.width(), self.height()
        head_h = self._paint_head(p, sk, W)
        cap_h = 100
        avail_h = H - head_h - cap_h - 20
        ph = max(120, avail_h)
        pw = min(W - 30, ph * PLATE_RATIO)
        ph = pw / PLATE_RATIO
        x = (W - pw) / 2
        y = head_h + 12
        frame = QRectF(x, y, pw, ph)
        self.plate_w = pw
        self._paint_plate(p, sk, frame)
        self._paint_caption(p, sk, W, frame.bottom() + 14)
        p.end()

    def _paint_head(self, p, sk, W) -> float:
        """Título «Diógenes» en versalitas con la ó de rúbrica; subtítulo en cursiva si cabe."""
        f_title = self._font(6, caps=True, spacing=24)
        fm = QFontMetricsF(f_title)
        h = fm.height() + 8
        p.setFont(f_title)
        x = 0.0
        for ch in "Diógenes":
            p.setPen(sk.c("accent") if ch == "ó" else sk.c("fg_strong"))
            p.drawText(QRectF(x, 0, 60, h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, ch)
            x += fm.horizontalAdvance(ch)
        f_sub = self._font(-1, italic=True)
        sub = "archivo de material audiovisual"
        if x + 14 + QFontMetricsF(f_sub).horizontalAdvance(sub) <= W:
            p.setFont(f_sub)
            p.setPen(sk.c("dim"))
            p.drawText(QRectF(0, 0, W, h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, sub)
        p.setPen(QPen(sk.c("border"), 1))
        p.drawLine(0, int(h), W, int(h))
        return h

    def _paint_plate(self, p, sk, frame: QRectF):
        ink = sk.c("fg")
        p.setPen(QPen(ink, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(frame.adjusted(-8, -8, 8, 8))
        p.drawRect(frame.adjusted(-6, -6, 6, 6))
        p.drawRect(frame.adjusted(-0.5, -0.5, 0.5, 0.5))
        now = time.monotonic()
        fade = min(1.0, (now - self.changed_at) / FADE_S)
        if self.prev_img is not None and fade < 1.0:
            self._draw_img(p, self.prev_img, frame, now, 1.0)
        if self.img is not None:
            frac = self.cur.frac if self.cur else None
            if frac is None:
                self._draw_img(p, self.img, frame, now, fade)
            else:
                self._draw_img(p, self.img, frame, now, fade * GHOST)
                cut = frame.top() + frame.height() * max(0.0, min(1.0, frac))
                p.save()
                p.setClipRect(QRectF(frame.left(), frame.top(), frame.width(), cut - frame.top()))
                self._draw_img(p, self.img, frame, now, fade)
                p.restore()
                p.setPen(QPen(sk.c("dim"), 1))
                p.drawLine(int(frame.left()), int(cut), int(frame.right()), int(cut))

    def _draw_img(self, p, img: QImage, frame: QRectF, now: float, opacity: float):
        """Encuadre de la lámina con un acercamiento lento de ida y vuelta (sin animar el dibujo)."""
        k = 0.5 - 0.5 * math.cos(2 * math.pi * now / DRIFT_S)
        zoom = 1.0 + DRIFT_ZOOM * k
        iw, ih = img.width(), img.height()
        scale = max(frame.width() / iw, frame.height() / ih) * zoom
        sw, sh = frame.width() / scale, frame.height() / scale
        sx = (iw - sw) / 2 + (iw - sw) * 0.25 * math.sin(2 * math.pi * now / (DRIFT_S * 1.7))
        sy = (ih - sh) * (0.35 + 0.15 * k)
        p.setOpacity(opacity)
        p.drawImage(frame, img, QRectF(max(0.0, sx), max(0.0, sy), sw, sh))
        p.setOpacity(1.0)

    def _paint_caption(self, p, sk, W, y):
        """Pie: número de lámina, título, estado (con %), pie informativo y filete de progreso."""
        c = self.cur
        if c is None:
            return
        num, title = (sk.plates.get(c.plate) or ["", "", ""])[1:3]
        center = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        p.setFont(self._font(-1, caps=True, spacing=18))
        p.setPen(sk.c("dim"))
        p.drawText(QRectF(0, y, W, 18), center, f"lámina {num}")
        p.setFont(self._font(2, italic=True))
        p.setPen(sk.c("fg"))
        p.drawText(QRectF(0, y + 17, W, 22), center, f"{title}.")
        state = c.state + (f" · {int(c.frac * 100)} %" if c.frac is not None else "")
        p.setFont(self._font(0.5, caps=True, spacing=10))
        p.setPen(sk.c("accent"))
        p.drawText(QRectF(0, y + 42, W, 20), center, state)
        caption = self.text if self.text and time.monotonic() < self.text_until else c.caption
        f_cap = self._font(0, italic=True)
        caption = QFontMetricsF(f_cap).elidedText(caption, Qt.TextElideMode.ElideMiddle, W - 8)
        p.setFont(f_cap)
        p.setPen(sk.c("dim"))
        p.drawText(QRectF(0, y + 61, W, 20), center, caption)
        if c.frac is not None:
            pw = min(PROGRESS_W, W - 40)
            x0 = (W - pw) / 2
            p.setPen(QPen(sk.c("border"), 1))
            p.drawLine(int(x0), int(y + 88), int(x0 + pw), int(y + 88))
            p.fillRect(QRectF(x0, y + 87, pw * c.frac, 3), sk.c("fg"))
