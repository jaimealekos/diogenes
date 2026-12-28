"""Movimiento sutil sobre una lámina fija (skin «libro»).

Cada fotograma parte de la lámina y le aplica efectos locales descritos en
skins/libro/movimiento.json: deformaciones de pocos píxeles (viento, respiración, ondas, temblor
de la llama), hechas con numpy, y capas pintadas encima con QPainter (halo del farol, estrellas,
gotas, motas, pájaros, sol, sombra del gnomon, sombras de nube).

Las coordenadas del fichero están en píxeles de la lámina original (744×1116). `Motion` trabaja
a la escala en que se va a mostrar (`scale` ≤ 1): así cada fotograma cuesta poco y no se pierde
nitidez. Prototipo y referencia visual: bocetos/movimiento/.
"""
from __future__ import annotations

import math
import random

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient

LAMP = (201, 120, 30)       # naranja del farol: único color permitido
INK = (42, 33, 23)          # tinta de gotas, pájaros y rayado
SHADE = (90, 74, 55)        # sombra (multiplicar)
LIGHT = (255, 248, 230)     # luz del sol (trama)
EDGE = 0.2                  # ancho relativo del borde de cada zona donde el efecto se desvanece

_C = QPainter.CompositionMode


# ───────────────────────── utilidades

def noise(t, s=0.0):
    """Ruido suave −1..1: suma de senos de frecuencias que no coinciden (no se nota el bucle)."""
    return np.sin(t * 1.31 + s) * 0.5 + np.sin(t * 2.73 + s * 1.7) * 0.3 + np.sin(t * 5.09 + s * 0.37) * 0.2


def smooth(a, b, x):
    u = np.clip((x - a) / (b - a), 0.0, 1.0)
    return u * u * (3 - 2 * u)


def win(x, x0, x1):
    """Ventana con meseta: 0 en los bordes de la zona y 1 dentro (evita costuras)."""
    u = (x - x0) / (x1 - x0)
    return smooth(0, EDGE, u) * smooth(1, 1 - EDGE, u)


def rgba(rgb, a) -> QColor:
    c = QColor(*rgb)
    c.setAlphaF(float(max(0.0, min(1.0, a))))
    return c


def to_array(img: QImage) -> np.ndarray:
    """QImage → matriz alto×ancho×3 (uint8)."""
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes())
    return buf.reshape(h, bpl)[:, :w * 3].reshape(h, w, 3).copy()


def to_image(arr: np.ndarray) -> QImage:
    """Matriz alto×ancho×3 (uint8) → QImage RGB32 (con datos propios)."""
    arr = np.ascontiguousarray(arr)
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, 3 * w, QImage.Format.Format_RGB888).convertToFormat(QImage.Format.Format_RGB32)


def sample(src: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Muestra bilineal de `src` (gris float32, alto×ancho) en las posiciones x, y."""
    h, w = src.shape
    flat = src.ravel()
    x = np.clip(x, 0, w - 2.001)
    y = np.clip(y, 0, h - 2.001)
    x0 = x.astype(np.int32)
    y0 = y.astype(np.int32)
    fx, fy = x - x0, y - y0
    i = y0 * w + x0
    a, b = flat.take(i), flat.take(i + 1)
    c, d = flat.take(i + w), flat.take(i + w + 1)
    top = a + (b - a) * fx
    return top + (c + (d - c) * fx - top) * fy


def tone_map(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Las láminas están entintadas en un solo tono (tinta → papel): se reducen a gris y una tabla
    de 256 colores lo devuelve a la gama de la lámina. Deformar solo el gris cuesta un tercio."""
    gray = rgb.astype(np.float32).mean(axis=2)
    g = np.clip(gray + 0.5, 0, 255).astype(np.uint8)
    count = np.bincount(g.ravel(), minlength=256)
    have = np.nonzero(count)[0]
    lut = np.empty((256, 3), np.uint8)
    for ch in range(3):
        mean = np.bincount(g.ravel(), weights=rgb[..., ch].ravel(), minlength=256)[have] / count[have]
        lut[:, ch] = np.clip(np.interp(np.arange(256), have, mean) + 0.5, 0, 255).astype(np.uint8)
    return gray, lut


def polygon(points) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in points])


def wedge(cx, cy, r, a0, a1) -> QPainterPath:
    """Cuña de círculo (ángulos en radianes, sentido de la pantalla: y hacia abajo)."""
    path = QPainterPath(QPointF(cx, cy))
    for i in range(5):
        a = a0 + (a1 - a0) * i / 4
        path.lineTo(cx + r * math.cos(a), cy + r * math.sin(a))
    path.closeSubpath()
    return path


# ───────────────────────── efectos

MOTE_LIGHT = 100   # sobre fondo más claro que esto la mota es de tinta; si no, de papel

class Effect:
    """Base: `prepare` ve la lámina original (puede retocarla); `rescale` se adapta a la escala de
    trabajo; los de deformación implementan `displace`, los pintados `paint` (coordenadas de la
    lámina original: el pintor ya viene escalado)."""
    warps = False

    def __init__(self, cfg: dict):
        self.name = cfg.get("name", cfg["type"])
        self.box = cfg["box"]
        self.gain = cfg.get("gain", 1.0)
        self.rng = random.Random()

    def prepare(self, full: np.ndarray, lum: np.ndarray):
        pass

    def rescale(self, s: float, shape):
        pass

    def paint(self, p: QPainter, t: float, k: float, ctx: "Motion"):
        pass


class WarpEffect(Effect):
    warps = True

    def rescale(self, s, shape):
        h, w = shape
        x0, y0, x1, y1 = self.box
        self.sl = (slice(max(0, int(y0 * s)), min(h, math.ceil(y1 * s))),
                   slice(max(0, int(x0 * s)), min(w, math.ceil(x1 * s))))
        ys = np.arange(self.sl[0].start, self.sl[0].stop, dtype=np.float32)
        xs = np.arange(self.sl[1].start, self.sl[1].stop, dtype=np.float32)
        self.xw, self.yw = np.meshgrid(xs, ys)
        self.xn, self.yn = self.xw / s, self.yw / s
        self.mask = (win(self.xn, x0, x1) * win(self.yn, y0, y1) * s).astype(np.float32)

    def apply(self, out: np.ndarray, src: np.ndarray, lut: np.ndarray, t: float, k: float):
        if self.xw.size == 0:
            return
        dx, dy = self.displace(self.xn, self.yn, t, k)
        x = (self.xw - dx * self.mask).astype(np.float32, copy=False)
        y = (self.yw - dy * self.mask).astype(np.float32, copy=False)
        res = sample(src, x, y)
        out[self.sl] = lut[np.clip(res + 0.5, 0, 255).astype(np.uint8)]

    def displace(self, x, y, t, k):
        raise NotImplementedError


class Sway(WarpEffect):
    """Viento: ondulación de hojas, ramas o cipreses; `anchor` = y que no se mueve (la raíz)."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.amp, self.speed = cfg["amp"], cfg["speed"]
        self.anchor, self.seed = cfg.get("anchor"), cfg.get("seed", 0)

    def displace(self, x, y, t, k):
        if self.anchor is None:
            lever = 1.0
        else:
            lever = np.minimum(1.0, np.abs(self.anchor - y) / (abs(self.anchor - self.box[1]) or 1))
        a = self.amp * k * lever
        return (a * noise(t * self.speed + x * 0.004 + y * 0.012, self.seed),
                a * 0.4 * noise(t * self.speed * 1.3 + x * 0.006, self.seed + 2))


class Breathe(WarpEffect):
    """Respiración: abombamiento lento de una zona (pecho bajo el manto, perro dormido)."""

    def __init__(self, cfg):
        super().__init__(cfg)
        (self.cx, self.cy), (self.rx, self.ry) = cfg["center"], cfg["radius"]
        self.period, self.amp = cfg["period"], cfg["amp"]

    def displace(self, x, y, t, k):
        b = 0.5 - 0.5 * math.cos(2 * math.pi * t / self.period)
        g = np.exp(-(((x - self.cx) / self.rx) ** 2 + ((y - self.cy) / self.ry) ** 2) * 1.6)
        return 0.0, -self.amp * k * b * g


class Ripples(WarpEffect):
    """Ondas en el agua: anillos que salen de donde cae el chorro (elipse aplastada)."""

    def __init__(self, cfg):
        super().__init__(cfg)
        (self.cx, self.cy), self.squash = cfg["center"], cfg["squash"]

    def displace(self, x, y, t, k):
        r = np.hypot(x - self.cx, (y - self.cy) * self.squash)
        s = np.sin(r * 0.22 - t * 3.2) * np.exp(-r / 140)
        return 1.3 * k * s, 0.5 * k * s


class Flame(WarpEffect):
    """Llama del farol: temblor de la forma, núcleo que parpadea, halo naranja y luz en el suelo."""

    def __init__(self, cfg):
        super().__init__(cfg)
        (self.fx, self.fy), self.floor = cfg["center"], cfg.get("floor")
        self.halo, self.glow = cfg.get("halo", 95), cfg.get("glow", 1.0)

    def displace(self, x, y, t, k):
        y0, y1 = self.box[1], self.box[3]
        h = (y1 - y) / (y1 - y0)
        return 1.8 * k * h * noise(t * 9 + y * 0.09, 1), 1.2 * k * h * noise(t * 6.1, 2)

    def paint(self, p, t, k, ctx):
        fl = 0.5 + 0.5 * noise(t * 7.3, 11)
        a = min(1.0, k) * (0.22 + 0.16 * fl) * self.glow
        fx, fy, r = self.fx, self.fy, self.halo
        p.setCompositionMode(_C.CompositionMode_Screen)
        g = QRadialGradient(QPointF(fx, fy), r)
        g.setColorAt(0, rgba(LAMP, a))
        g.setColorAt(1, rgba(LAMP, 0))
        p.fillRect(QRectF(fx - r - 5, fy - r - 5, 2 * r + 10, 2 * r + 10), g)
        g = QRadialGradient(QPointF(fx, fy - 4), 13)
        g.setColorAt(0, rgba((255, 226, 160), min(1.0, k) * (0.35 + 0.35 * fl)))
        g.setColorAt(1, rgba((255, 226, 160), 0))
        p.fillRect(QRectF(fx - 15, fy - 20, 30, 34), g)
        if self.floor is not None:
            p.save()
            p.translate(fx, self.floor)
            p.scale(1, 0.22)
            g = QRadialGradient(QPointF(0, 0), 120)
            g.setColorAt(0, rgba(LAMP, a * 0.6))
            g.setColorAt(1, rgba(LAMP, 0))
            p.fillRect(QRectF(-120, -120, 240, 240), g)
            p.restore()


class Stars(Effect):
    """Estrellas: se detectan solas (puntos claros sobre cielo oscuro) y titilan a su ritmo."""
    RING, MIN_GAP = 6, 10
    STAR_MIN, RING_MAX = 168, 100       # estrella: punto claro con entorno oscuro (láminas igualadas)

    def __init__(self, cfg):
        super().__init__(cfg)
        self.exclude = cfg.get("exclude", [])
        self.list: list[tuple] = []

    def prepare(self, full, lum):
        x0, y0, x1, y1 = self.box
        R = self.RING
        ys, xs = np.mgrid[y0 + R:y1 - R, x0 + R:x1 - R]
        v = lum[ys, xs]
        ring = (lum[ys, xs - R] + lum[ys, xs + R] + lum[ys - R, xs] + lum[ys + R, xs]) / 4
        ok = (v >= self.STAR_MIN) & (ring <= self.RING_MAX)
        for a, b, c, e in self.exclude:
            ok &= ~((xs >= a) & (xs < c) & (ys >= b) & (ys < e))
        found = []
        for y, x in zip(ys[ok].tolist(), xs[ok].tolist()):
            if any(abs(sx - x) < self.MIN_GAP and abs(sy - y) < self.MIN_GAP for sx, sy, *_ in found):
                continue
            ang = np.arange(16) * math.pi / 8
            px = np.clip(np.round(x + 9 * np.cos(ang)).astype(int), 0, full.shape[1] - 1)
            py = np.clip(np.round(y + 9 * np.sin(ang)).astype(int), 0, full.shape[0] - 1)
            sky = tuple(int(c) for c in full[py, px].mean(axis=0))
            found.append((x, y, 0.6 + self.rng.random() * 1.4, self.rng.random() * 50, sky))
        self.list = found

    def paint(self, p, t, k, ctx):
        for x, y, f, ph, sky in self.list:
            v = float(noise(t * f, ph))
            if v < -0.15:                                   # se apaga: se cubre con el color del cielo
                p.setCompositionMode(_C.CompositionMode_SourceOver)
                g = QRadialGradient(QPointF(x, y), 6)
                g.setColorAt(0, rgba(sky, min(0.8, (-v - 0.15) * 1.2 * k)))
                g.setColorAt(1, rgba(sky, 0))
                p.fillRect(QRectF(x - 6, y - 6, 12, 12), g)
            elif v > 0.55:                                  # destello en cruz
                p.setCompositionMode(_C.CompositionMode_Screen)
                p.setPen(QPen(rgba((250, 244, 228), min(1.0, (v - 0.55) * 2 * k)), 1.2))
                L = 7 * min(1.6, k)
                p.drawLine(QPointF(x - L, y), QPointF(x + L, y))
                p.drawLine(QPointF(x, y - L), QPointF(x, y + L))


class Drops(Effect):
    """Gotas: trazos de tinta que caen entre las manos, con gravedad, y se desvanecen."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.x_from, self.x_to = cfg["x_from"], cfg["x_to"]
        self.y_from, self.y_to = cfg["y_from"], cfg["y_to"]
        self.list: list[tuple[float, float]] = []
        self.next = 0.0

    def paint(self, p, t, k, ctx):
        if t > self.next:
            self.list.append((self.x_from + self.rng.random() * (self.x_to - self.x_from), t))
            self.next = t + 0.5 + self.rng.random() * 1.1 / max(0.3, k)
        p.setPen(Qt.PenStyle.NoPen)
        keep = []
        for x, t0 in self.list:
            dt = t - t0
            y = self.y_from + 140 * dt * dt + 10 * dt
            if y > self.y_to:
                continue
            keep.append((x, t0))
            p.setBrush(rgba(INK, min(1.0, k) * 0.75 * (1 - (y - self.y_from) / (self.y_to - self.y_from))))
            p.drawEllipse(QPointF(x, y), 1.6, 3.2)
        self.list = keep


class Motes(Effect):
    """Motas de polvo que flotan en la luz: tinta sobre lo claro, luz sobre lo oscuro."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.alpha, size = cfg.get("alpha", 0.45), cfg.get("size", 1.0)
        x0, y0, x1, y1 = self.box
        r = self.rng
        self.list = [(x0 + r.random() * (x1 - x0), y0 + r.random() * (y1 - y0), (0.9 + r.random() * 1.4) * size,
                      r.random() * 99, 0.3 + r.random() * 0.7) for _ in range(cfg["n"])]

    def paint(self, p, t, k, ctx):
        x0, y0, x1, y1 = self.box
        w, h = x1 - x0, y1 - y0
        lum = ctx.lum
        p.setPen(Qt.PenStyle.NoPen)
        for mx, my, r, s, v in self.list:
            x = x0 + (mx - x0 + t * 4 * v + 6 * noise(t * 0.3, s)) % w
            y = y0 + (my - y0 - t * 2.5 * v + 5 * noise(t * 0.25, s + 4)) % h
            a = min(1.0, k * self.alpha * (0.5 + 0.5 * math.sin(t * v * 1.7 + s)) * win(y, y0, y1) * win(x, x0, x1))
            light = lum[min(int(y), lum.shape[0] - 1), min(int(x), lum.shape[1] - 1)] > MOTE_LIGHT
            p.setBrush(rgba(INK, a * 0.85) if light else rgba((252, 246, 230), a))
            p.drawEllipse(QPointF(x, y), r, r)


class Clouds(Effect):
    """Sombras de nube: manchas suaves que cruzan despacio la lámina (multiplicar)."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.n, self.speed, self.alpha = cfg["n"], cfg["speed"], cfg["alpha"]

    def paint(self, p, t, k, ctx):
        x0, y0, x1, y1 = self.box
        p.setClipRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        p.setCompositionMode(_C.CompositionMode_Multiply)
        a = min(0.8, self.alpha * k)
        span = (x1 - x0) + 700
        for i in range(self.n):
            x = x0 - 350 + (t * self.speed + i * span / self.n) % span
            y = y0 + (y1 - y0) * (0.3 + 0.45 * ((i * 0.618) % 1)) + 30 * math.sin(t * 0.05 + i)
            p.save()
            p.translate(x, y)
            p.scale(1, 0.45)
            g = QRadialGradient(QPointF(0, 0), 260)
            g.setColorAt(0, rgba(SHADE, a))
            g.setColorAt(40 / 260, rgba(SHADE, a))
            g.setColorAt(172 / 260, rgba(SHADE, a * 0.7))
            g.setColorAt(1, rgba(SHADE, 0))
            p.fillRect(QRectF(-300, -300, 600, 600), g)
            p.restore()


class Sun(Effect):
    """Sol que late: resplandor y haces de luz y de tinta que giran despacio, solo en el cielo."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.sx, self.sy = cfg["center"]

    def paint(self, p, t, k, ctx):
        x0, y0, x1, y1 = self.box
        sx, sy = self.sx, self.sy
        p.setClipRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        p.setPen(Qt.PenStyle.NoPen)
        a = min(0.45, 0.12 * k * (1 + 0.6 * math.sin(t * 0.9)))
        p.setCompositionMode(_C.CompositionMode_Screen)
        g = QRadialGradient(QPointF(sx, sy), 150)
        g.setColorAt(0, rgba(LIGHT, a * 2))
        g.setColorAt(1, rgba(LIGHT, 0))
        p.fillRect(QRectF(x0, y0, x1 - x0, y1 - y0), g)
        p.setCompositionMode(_C.CompositionMode_Multiply)
        for i in range(12):
            ang = -math.pi + i * math.pi / 11 + t * 0.06
            p.setBrush(rgba(SHADE, min(0.6, 0.16 * k * (0.5 + 0.5 * math.sin(t * 0.8 + i * 1.3)))))
            p.drawPath(wedge(sx, sy, 200, ang - 0.05, ang + 0.05))
        p.setCompositionMode(_C.CompositionMode_Screen)
        for i in range(9):
            ang = -math.pi + i * math.pi / 8 + t * 0.05
            p.setBrush(rgba(LIGHT, a * (0.5 + 0.5 * math.sin(t * 0.7 + i))))
            p.drawPath(wedge(sx, sy, 190, ang - 0.06, ang + 0.06))


class Gnomon(Effect):
    """Sombra del gnomon con la hora real. La lámina trae una sombra pintada a hora fija: se borra
    rellenándola con la mitad simétrica de la esfera y se dibuja una cuña rayada a tinta."""
    DAY_FROM, DAY_TO = 7, 19

    def __init__(self, cfg):
        super().__init__(cfg)
        (self.cx, self.cy), self.rx, self.ry = cfg["center"], cfg["rx"], cfg["ry"]
        self.painted = cfg["painted"]

    def prepare(self, full, lum):
        poly = polygon(self.painted)
        xs = [q[0] for q in self.painted]
        ys = [q[1] for q in self.painted]
        for y in range(min(ys), max(ys) + 1):
            for x in range(min(xs), max(xs) + 1):
                if poly.containsPoint(QPointF(x, y), Qt.FillRule.OddEvenFill):
                    full[y, x] = full[y, round(2 * self.cx - x)]

    def paint(self, p, t, k, ctx):
        h = ctx.hour
        if h < self.DAY_FROM or h > self.DAY_TO:            # de noche no hay sombra
            return
        phi = (h - 12) * math.pi / 12 * 0.95                # 0 = mediodía, hacia el espectador
        length = 58 + 46 * abs(h - 12) / 6
        fx, fy, q = self.cx, self.cy, self.ry / self.rx
        tip = QPointF(fx + math.sin(phi) * length, fy + math.cos(phi) * length * q)
        nx, ny = math.cos(phi) * 9, -math.sin(phi) * 9 * q
        dial = QPainterPath()
        dial.addEllipse(QPointF(fx, fy), self.rx, self.ry)
        cone = QPainterPath()
        cone.addPolygon(QPolygonF([QPointF(fx - nx, fy - ny), QPointF(fx + nx, fy + ny), tip]))
        p.setClipPath(dial.intersected(cone))
        p.setCompositionMode(_C.CompositionMode_Multiply)
        p.fillRect(QRectF(fx - 130, fy - 130, 260, 260), rgba(SHADE, 0.35))
        p.setPen(QPen(rgba(INK, 0.75), 1.2))
        i = -180.0
        while i < 180:                                       # rayado como en el grabado
            p.drawLine(QPointF(fx + i, fy - 130), QPointF(fx + i + 130, fy + 130))
            i += 2.6


class Birds(Effect):
    """Pájaros lejanos: uves de tinta que cruzan el cielo batiendo las alas.
    behind: siluetas que los tapan; sky: solo se ven dentro de ese hueco de cielo; lum: además solo
    donde la lámina es clara, así se esconden tras el follaje siguiendo el contorno de las hojas."""
    SPEED = 38          # px/s
    SMOOTH_R = 4        # radio del suavizado de la máscara (caja de 9×9, paso 2)

    def __init__(self, cfg):
        super().__init__(cfg)
        self.every = cfg["every"]
        self.behind = [polygon(b) for b in cfg.get("behind") or []]
        self.sky = polygon(cfg["sky"]) if cfg.get("sky") else None
        self.lum = cfg.get("lum")
        self.list: list[list] = []
        self.next = 2.0
        self.mask_full: QImage | None = None

    def prepare(self, full, lum):
        if self.lum is None:
            return
        x0, y0, x1, y1 = self.box
        L = lum[y0:y1, x0:x1]
        h, w = L.shape
        acc = np.zeros_like(L)
        n = np.zeros_like(L)
        R = self.SMOOTH_R
        for dy in range(-R, R + 1, 2):
            for dx in range(-R, R + 1, 2):
                ys = slice(max(0, -dy), min(h, h - dy))
                xs = slice(max(0, -dx), min(w, w - dx))
                src = (slice(ys.start + dy, ys.stop + dy), slice(xs.start + dx, xs.stop + dx))
                acc[ys, xs] += L[src]
                n[ys, xs] += 1
        alpha = np.ascontiguousarray((smooth(self.lum - 12, self.lum + 12, acc / n) * 255).astype(np.uint8))
        self.mask_full = QImage(alpha.data, w, h, w, QImage.Format.Format_Alpha8).copy()

    def rescale(self, s, shape):
        self.s = s
        x0, y0, x1, y1 = self.box
        self.pos = QPointF(x0 * s, y0 * s)
        size = (max(1, math.ceil((x1 - x0) * s)), max(1, math.ceil((y1 - y0) * s)))
        self.layer_size = size
        if self.mask_full is not None:
            self.mask = self.mask_full.scaled(*size, Qt.AspectRatioMode.IgnoreAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation)

    def _spawn(self, t, k):
        x0, y0, x1, y1 = self.box
        r = self.rng
        n, y, d = 1 + int(r.random() * 4), y0 + r.random() * (y1 - y0), 1 if r.random() < 0.5 else -1
        for i in range(n):
            self.list.append([t + i * 0.4, y + i * 9 - 9, d, 3 + r.random() * 2, r.random() * 6])
        self.next = t + self.every / max(0.3, k) * (0.6 + r.random() * 0.8)

    def _draw(self, p, t, k, ctx):
        x0, y0, x1, y1 = self.box
        if self.sky is not None:
            sky = QPainterPath()
            sky.addPolygon(self.sky)
            p.setClipPath(sky, Qt.ClipOperation.IntersectClip)
        if self.behind:
            front = QPainterPath()
            front.setFillRule(Qt.FillRule.OddEvenFill)
            front.addRect(QRectF(0, 0, ctx.W, ctx.H))
            for poly in self.behind:
                front.addPolygon(poly)
            p.setClipPath(front, Qt.ClipOperation.IntersectClip)
        p.setPen(QPen(rgba(INK, min(0.9, 0.45 * k)), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        keep = []
        for b in self.list:
            t0, by, d, s, ph = b
            dt = t - t0
            if dt < 0:
                keep.append(b)
                continue
            x = x0 - 20 + dt * self.SPEED if d > 0 else x1 + 20 - dt * self.SPEED
            if x < x0 - 30 or x > x1 + 30:
                continue
            keep.append(b)
            y = by + 4 * math.sin(dt * 0.9)
            wing = s * (0.5 + 0.5 * math.sin(dt * 9 + ph))
            path = QPainterPath(QPointF(x - s, y - wing))
            path.quadTo(QPointF(x - s * 0.4, y - wing * 0.2), QPointF(x, y))
            path.quadTo(QPointF(x + s * 0.4, y - wing * 0.2), QPointF(x + s, y - wing))
            p.drawPath(path)
        self.list = keep

    def paint(self, p, t, k, ctx):
        if t > self.next:
            self._spawn(t, k)
        if self.mask_full is None:
            self._draw(p, t, k, ctx)
            return
        # se dibuja aparte y se recorta con la máscara de cielo
        layer = QImage(*self.layer_size, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        lp = QPainter(layer)
        lp.setRenderHint(QPainter.RenderHint.Antialiasing)
        lp.scale(self.s, self.s)
        lp.translate(-self.box[0], -self.box[1])
        self._draw(lp, t, k, ctx)
        lp.resetTransform()
        lp.setClipping(False)
        lp.setCompositionMode(_C.CompositionMode_DestinationIn)
        lp.drawImage(0, 0, self.mask)
        lp.end()
        p.save()
        p.resetTransform()
        p.setCompositionMode(_C.CompositionMode_SourceOver)
        p.drawImage(self.pos, layer)
        p.restore()


TYPES = {"sway": Sway, "breathe": Breathe, "ripples": Ripples, "flame": Flame, "stars": Stars,
         "drops": Drops, "motes": Motes, "clouds": Clouds, "sun": Sun, "gnomon": Gnomon, "birds": Birds}


def build(cfg: dict) -> Effect:
    try:
        cls = TYPES[cfg["type"]]
    except KeyError:
        raise ValueError(f"movimiento.json: tipo de efecto desconocido «{cfg.get('type')}» "
                         f"en «{cfg.get('name')}»; los válidos son {', '.join(TYPES)}") from None
    return cls(cfg)


# ───────────────────────── lámina animada

class Motion:
    """Una lámina con sus efectos. `frame(t, scale, hour)` devuelve el fotograma (QImage) a la escala
    pedida; t en segundos desde cualquier origen."""

    def __init__(self, img: QImage, effects: list[dict]):
        full = to_array(img)
        self.H, self.W = full.shape[:2]
        self.lum = full.astype(np.float32).mean(axis=2)
        self.effects = [build(e) for e in effects]
        for e in self.effects:
            e.prepare(full, self.lum)
        self.full = to_image(full)                          # lámina ya retocada (sin sombra pintada)
        self.scale = None
        self.hour = 12.0

    def _rescale(self, s: float):
        w, h = max(1, round(self.W * s)), max(1, round(self.H * s))
        base = self.full.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.src, self.lut = tone_map(to_array(base))
        self.base = self.lut[np.clip(self.src + 0.5, 0, 255).astype(np.uint8)]
        for e in self.effects:
            e.rescale(w / self.W, (h, w))
        self.scale = s

    def frame(self, t: float, scale: float, hour: float) -> QImage:
        if scale != self.scale:
            self._rescale(scale)
        self.hour = hour
        out = self.base.copy()
        for e in self.effects:
            if e.warps:
                e.apply(out, self.src, self.lut, t, e.gain)
        img = to_image(out)
        p = QPainter(img)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        s = img.width() / self.W
        for e in self.effects:
            p.save()
            p.scale(s, s)
            e.paint(p, t, e.gain, self)
            p.restore()
        p.end()
        return img
