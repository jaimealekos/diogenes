"""Caja de título y lámina de grabado que cuenta lo que hace el programa.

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

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetricsF, QImage, QPainter, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from . import skin as S
from .logo import TitleButton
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
# Caja de título del manual, medida desde el borde de la ventana: centro del nombre y filete.
TITLE_CENTER = 36
TITLE_BOTTOM = 65
STATUS_GAP = 12                # hueco mínimo entre el nombre y el estado de los discos
PLATE_GAP = 16                 # aire entre el filete y la lámina, y entre la lámina y su pie
CAPTION_H = 76                 # título, estado, pie y filete de progreso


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
        return Choice("alforja", "Descargando", j.label or "descargando componentes",
                      j.frac if j.total else None)
    if "esperando" in msg:
        return Choice("camino", "Esperando un disco", f"Esperando a que vuelva {name}".strip(), None)
    if j.kind == "scan" and j.phase == 1:
        return Choice("columnas", "Escaneando", f"{name} · estructura de carpetas", None)
    if j.kind in ("scan", "analyze"):
        return Choice("tablillas", "Miniaturas", pie, frac)
    if j.kind == "whisper":
        return Choice("leccion", "Transcribiendo", pie, frac)
    if j.kind == "passages":
        return Choice("tablillas", "Preparando la búsqueda por voz", label, frac)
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
        return Choice("sol", "Catálogo vacío", "Conecta un disco y pulsa «Añadir disco»")
    if hour >= NIGHT_FROM or hour < NIGHT_TO or idle_s >= IDLE_SLEEP_S:
        return Choice("dormido", "En reposo", "Sin trabajos en marcha")
    return Choice("sol", "En reposo", "Todo catalogado")


class PlatePanel(QWidget):
    status_fits_changed = Signal(bool)   # si el estado de los discos cabe junto al nombre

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
        self.title = TitleButton(self)
        self.status = QLabel(self)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.status.setStyleSheet(f"font-size: {S.current().px('font-size-1')}px")
        self.status_variants: tuple[str, ...] = ()   # de más a menos líneas
        self.status_fits = False
        self.plate_w = 0.0          # ancho del marco en el último pintado
        self._shown = None          # última combinación pintada, para no repintar lo mismo
        self.t0 = time.monotonic()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(TICK_MS)

    def natural_height(self, width: int) -> int:
        """Alto con la lámina entera a todo el ancho; con menos, la lámina se recorta por arriba y por abajo."""
        return int(TITLE_BOTTOM - self.y() + 2 * PLATE_GAP + width / PLATE_RATIO + CAPTION_H)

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

    def _place_title(self):
        self.title.fit(self.width())
        self.title.move(0, TITLE_CENTER - self.y() - self.title.height() // 2)
        self._place_status()

    def set_status(self, variants: tuple[str, ...], tip: str):
        """Estado de los discos, a la derecha del nombre: se ve la primera variante que quepa."""
        self.status_variants = variants
        self.status.setToolTip(tip)
        self._place_status()

    def _place_status(self):
        room = self.width() - self.title.width() - STATUS_GAP
        fits = False
        for text in self.status_variants:
            self.status.setText(text)
            size = self.status.sizeHint()
            fits = size.width() <= room
            if fits:
                self.status.setGeometry(self.width() - size.width(), TITLE_CENTER - self.y() - size.height() // 2,
                                        size.width(), size.height())
                break
        self.status.setVisible(fits)
        if fits != self.status_fits:
            self.status_fits = fits
            self.status_fits_changed.emit(fits)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_title()

    def moveEvent(self, e):
        super().moveEvent(e)
        self._place_title()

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
        plate_changed = self.cur is None or c.plate != self.cur.plate
        if plate_changed:
            self.prev_img = self.img
            self.changed_at = now
        active = self.window().isActiveWindow()
        # en segundo plano la lámina se queda quieta (no gasta procesador); solo cambia de lámina
        if plate_changed or self.img is None or active:
            self.img = self._frame(c.plate, now)
        self.cur = c
        caption = self.text if self.text and now < self.text_until else c.caption
        fading = self.prev_img is not None and now - self.changed_at < FADE_S
        key = (c, self.img.cacheKey() if self.img is not None else None,
               self.prev_img.cacheKey() if self.prev_img is not None else None,
               fading, caption)
        if active or key != self._shown:
            self._shown = key
            self.update()

    # ---------------------------------------------------------------- pintura
    def paintEvent(self, e):
        sk = S.current()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                         | QPainter.RenderHint.TextAntialiasing)
        W, H = self.width(), self.height()
        head_h = TITLE_BOTTOM - self.y()
        p.fillRect(QRectF(0, head_h, W, 1), sk.c("rule-strong"))
        ph = min(W / PLATE_RATIO, max(120, H - head_h - 2 * PLATE_GAP - CAPTION_H))
        frame = QRectF(0, head_h + PLATE_GAP, W, ph)
        self.plate_w = W
        self._paint_plate(p, sk, frame)
        self._paint_caption(p, sk, W, frame.bottom() + PLATE_GAP - 4)
        p.end()

    def _paint_plate(self, p, sk, frame: QRectF):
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
                p.setPen(QPen(sk.c("text-secondary"), 1))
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
        """Pie, alineado con la lámina: título; estado (con %) y número; pie informativo y progreso."""
        c = self.cur
        if c is None:
            return
        num, title = (sk.plates.get(c.plate) or ["", "", ""])[1:3]
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        caption = self.text if self.text and time.monotonic() < self.text_until else c.caption
        state = c.state + (f" · {int(c.frac * 100)} %" if c.frac is not None else "")
        plate = f"Lámina {num}"
        plate_w = QFontMetricsF(sk.font(1)).horizontalAdvance(plate)
        state_y = y + sk.px("line-height-3")
        for text, font, role, h, w in (
                (title, sk.font(3, "medium"), "text", sk.px("line-height-3"), W),
                (state, sk.font(2, "medium"), "accent-text", sk.px("line-height-2"), W - plate_w - 12),
                (caption, sk.font(1), "text-secondary", sk.px("line-height-1"), W)):
            p.setFont(font)
            p.setPen(sk.c(role))
            p.drawText(QRectF(0, y, w, h), left,
                       QFontMetricsF(font).elidedText(text, Qt.TextElideMode.ElideMiddle, w))
            y += h
        p.setFont(sk.font(1))
        p.setPen(sk.c("text-secondary"))
        p.drawText(QRectF(0, state_y, W, sk.px("line-height-2")),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, plate)
        if c.frac is not None:
            p.fillRect(QRectF(0, y + 8, W, 3), sk.c("surface-3"))
            p.fillRect(QRectF(0, y + 8, W * c.frac, 3), sk.c("accent"))
