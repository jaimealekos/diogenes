// Motor de movimiento de las láminas de Diogenes: la lámina es una imagen fija y en cada
// fotograma se aplican encima efectos locales (deformaciones de pocos píxeles, flujo del agua
// y capas dibujadas: halo del farol, gotas, sombra del gnomon, motas, pájaros). Es la misma
// lógica que app/diogenes/gui/movimiento.py; coordenadas en píxeles de la lámina a 744×1116.

const S = { k: 1, paused: false, zones: false, hour: null, t: 0, last: performance.now() };
const LAMP = [201, 120, 30];   // naranja del farol: único color permitido

// ruido suave −1..1: suma de senos con frecuencias que no coinciden (no se nota el bucle)
const noise = (t, s = 0) => Math.sin(t * 1.31 + s) * 0.5 + Math.sin(t * 2.73 + s * 1.7) * 0.3 + Math.sin(t * 5.09 + s * 0.37) * 0.2;
const smooth = (a, b, x) => { const u = Math.min(1, Math.max(0, (x - a) / (b - a))); return u * u * (3 - 2 * u); };
// ventana con meseta: 0 en los bordes de la zona, 1 dentro (evita costuras)
const win = (x, x0, x1) => { const u = (x - x0) / (x1 - x0); return smooth(0, 0.2, u) * smooth(1, 0.8, u); };

class Plate {
  constructor(cv, url, effects) {
    this.cv = cv;
    this.ctx = this.cv.getContext("2d");
    this.effects = effects;
    this.img = new Image();
    this.img.onload = () => this.ready();
    this.img.src = url;
  }
  ready() {
    const w = this.img.width, h = this.img.height;
    const off = document.createElement("canvas");
    off.width = w; off.height = h;
    const o = off.getContext("2d");
    o.drawImage(this.img, 0, 0);
    this.src = o.getImageData(0, 0, w, h);
    this.W = w; this.H = h;
    for (const e of this.effects) e.init && e.init(this);
    o.putImageData(this.src, 0, 0);
    this.base = off;                 // lámina ya retocada (p. ej. sin la sombra pintada del gnomon)
    this.ok = true;
  }
  // muestra bilineal de la lámina original
  sample(x, y, out, i) {
    const W = this.W, d = this.src.data;
    x = Math.min(W - 2, Math.max(0, x)); y = Math.min(this.H - 2, Math.max(0, y));
    const x0 = x | 0, y0 = y | 0, fx = x - x0, fy = y - y0;
    const p = (y0 * W + x0) * 4, q = p + W * 4;
    for (let c = 0; c < 3; c++) {
      const a = d[p + c] + (d[p + 4 + c] - d[p + c]) * fx;
      const b = d[q + c] + (d[q + 4 + c] - d[q + c]) * fx;
      out[i + c] = a + (b - a) * fy;
    }
    out[i + 3] = 255;
  }
  // deformación local: fn(x, y) → [dx, dy] en píxeles, atenuada en los bordes de la zona
  warp(box, fn) {
    const [x0, y0, x1, y1] = box, w = x1 - x0, h = y1 - y0;
    const img = this.ctx.createImageData(w, h), d = img.data;
    for (let y = y0; y < y1; y++) {
      const wy = win(y, y0, y1);
      for (let x = x0; x < x1; x++) {
        const m = wy * win(x, x0, x1);
        const i = ((y - y0) * w + (x - x0)) * 4;
        if (m <= 0) { this.sample(x, y, d, i); continue; }
        const [dx, dy] = fn(x, y);
        this.sample(x - dx * m, y - dy * m, d, i);
      }
    }
    this.ctx.putImageData(img, x0, y0);
  }
  frame(t) {
    if (!this.ok) return;
    const c = this.ctx;
    c.globalCompositeOperation = "source-over"; c.globalAlpha = 1;
    c.drawImage(this.base, 0, 0);
    for (const e of this.effects) {
      c.save();
      e.draw(this, t, S.k * (e.gain ?? 1));
      c.restore();
    }
    if (S.zones) {
      c.save();
      c.strokeStyle = "#9a2b1b"; c.lineWidth = 2; c.setLineDash([8, 6]);
      c.font = "italic 22px Palatino Linotype"; c.fillStyle = "#9a2b1b";
      for (const e of this.effects) if (e.box) {
        const [x0, y0, x1, y1] = e.box;
        c.strokeRect(x0, y0, x1 - x0, y1 - y0);
        c.fillText(e.name, x0 + 4, Math.max(22, y0 - 6));
      }
      c.restore();
    }
  }
}

// ───────────────────────── efectos reutilizables

// fija la intensidad propia de un efecto (1 = 100 %)
const G = (gain, e) => Object.assign(e, { gain });

// respiración: abombamiento lento de una zona (pecho bajo el manto, perro dormido)
const breathe = (name, box, cx, cy, rx, ry, period, amp) => ({
  name, box,
  draw(p, t, k) {
    const b = 0.5 - 0.5 * Math.cos(2 * Math.PI * t / period);
    p.warp(box, (x, y) => {
      const g = Math.exp(-(((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2) * 1.6);
      return [0, -amp * k * b * g];
    });
  },
});

// viento: ondulación de hojas, ramas o cipreses; anchor = y donde no se mueve (raíz)
const sway = (name, box, amp, speed, anchorY, seed = 0) => ({
  name, box,
  draw(p, t, k) {
    const [, y0, , y1] = box;
    p.warp(box, (x, y) => {
      const lever = anchorY == null ? 1 : Math.min(1, Math.abs(anchorY - y) / Math.abs(anchorY - y0 || 1));
      return [amp * k * lever * noise(t * speed + x * 0.004 + y * 0.012, seed),
              amp * 0.4 * k * lever * noise(t * speed * 1.3 + x * 0.006, seed + 2)];
    });
  },
});

// llama del farol: temblor de la forma, núcleo que parpadea, halo naranja y luz en el suelo
const flame = (name, box, fx, fy, floorY, halo = 95, glow = 1) => ({
  name, box,
  draw(p, t, k) {
    const [, y0, , y1] = box, c = p.ctx;
    const fl = 0.5 + 0.5 * noise(t * 7.3, 11);           // 0..1
    p.warp(box, (x, y) => {
      const h = (y1 - y) / (y1 - y0);                      // 0 abajo, 1 arriba
      return [1.8 * k * h * noise(t * 9 + y * 0.09, 1), 1.2 * k * h * noise(t * 6.1, 2)];
    });
    c.globalCompositeOperation = "screen";
    const a = Math.min(1, k) * (0.22 + 0.16 * fl) * glow;
    let g = c.createRadialGradient(fx, fy, 2, fx, fy, halo);
    g.addColorStop(0, `rgba(${LAMP},${a})`); g.addColorStop(1, `rgba(${LAMP},0)`);
    c.fillStyle = g; c.fillRect(fx - halo - 5, fy - halo - 5, 2 * halo + 10, 2 * halo + 10);
    g = c.createRadialGradient(fx, fy - 4, 0, fx, fy - 4, 13);
    g.addColorStop(0, `rgba(255,226,160,${Math.min(1, k) * (0.35 + 0.35 * fl)})`); g.addColorStop(1, "rgba(255,226,160,0)");
    c.fillStyle = g; c.fillRect(fx - 15, fy - 20, 30, 34);
    c.save(); c.translate(fx, floorY); c.scale(1, 0.22);
    g = c.createRadialGradient(0, 0, 0, 0, 0, 120);
    g.addColorStop(0, `rgba(${LAMP},${a * 0.6})`); g.addColorStop(1, `rgba(${LAMP},0)`);
    if (floorY != null) { c.fillStyle = g; c.fillRect(-120, -120, 240, 240); }
    c.restore();
  },
});

// estrellas: se detectan solas (puntos claros sobre cielo oscuro) y titilan cada una a su ritmo
const stars = (name, box, exclude) => ({
  name, box,
  init(p) {
    const d = p.src.data, W = p.W, lum = (x, y) => { const i = (y * W + x) * 4; return (d[i] + d[i + 1] + d[i + 2]) / 3; };
    const found = [];
    const [x0, y0, x1, y1] = box;
    for (let y = y0 + 6; y < y1 - 6; y++) for (let x = x0 + 6; x < x1 - 6; x++) {
      if (exclude.some(([a, b, c2, e]) => x >= a && x < c2 && y >= b && y < e)) continue;
      const v = lum(x, y);
      if (v < 168) continue;           // umbrales para las láminas igualadas (14/12)
      const ring = (lum(x - 6, y) + lum(x + 6, y) + lum(x, y - 6) + lum(x, y + 6)) / 4;
      if (ring > 100) continue;
      if (found.some(s => Math.abs(s.x - x) < 10 && Math.abs(s.y - y) < 10)) continue;
      // color medio del cielo alrededor (anillo de 9 px): con él se «apaga» la estrella
      let r = 0, g = 0, b = 0, n = 0;
      for (let a = 0; a < 16; a++) {
        const sx = Math.round(x + 9 * Math.cos(a * Math.PI / 8)), sy = Math.round(y + 9 * Math.sin(a * Math.PI / 8));
        const i = (sy * W + sx) * 4; r += d[i]; g += d[i + 1]; b += d[i + 2]; n++;
      }
      found.push({ x, y, f: 0.6 + Math.random() * 1.4, ph: Math.random() * 50, sky: [r / n | 0, g / n | 0, b / n | 0] });
    }
    this.list = found;
  },
  draw(p, t, k) {
    const c = p.ctx;
    for (const s of this.list) {
      const v = noise(t * s.f, s.ph);
      if (v < -0.15) {                                     // se apaga: se cubre con el color del cielo
        const a = Math.min(0.8, (-v - 0.15) * 1.2 * k);
        const g = c.createRadialGradient(s.x, s.y, 0, s.x, s.y, 6);
        g.addColorStop(0, `rgba(${s.sky},${a})`); g.addColorStop(1, `rgba(${s.sky},0)`);
        c.fillStyle = g; c.fillRect(s.x - 6, s.y - 6, 12, 12);
      } else if (v > 0.55) {                               // destello en cruz
        c.globalCompositeOperation = "screen";
        c.strokeStyle = `rgba(250,244,228,${Math.min(1, (v - 0.55) * 2 * k)})`; c.lineWidth = 1.2;
        const L = 7 * Math.min(1.6, k);
        c.beginPath(); c.moveTo(s.x - L, s.y); c.lineTo(s.x + L, s.y); c.moveTo(s.x, s.y - L); c.lineTo(s.x, s.y + L); c.stroke();
      }
    }
  },
});

// ondas en el agua: anillos que salen del punto donde cae el chorro (elipse aplastada)
const ripples = (name, box, cx, cy, squash) => ({
  name, box,
  draw(p, t, k) {
    p.warp(box, (x, y) => {
      const r = Math.hypot(x - cx, (y - cy) * squash);
      const s = Math.sin(r * 0.22 - t * 3.2) * Math.exp(-r / 140);
      return [1.3 * k * s, 0.5 * k * s];
    });
  },
});

// gotas: trazos de tinta que caen entre las manos, con gravedad, y se desvanecen
const drops = (name, box, sx, sx2, sy, ey) => ({
  name, box, list: [], next: 0,
  draw(p, t, k) {
    const c = p.ctx;
    if (t > this.next) {
      this.list.push({ x: sx + Math.random() * (sx2 - sx), t0: t });
      this.next = t + 0.5 + Math.random() * 1.1 / Math.max(0.3, k);
    }
    this.list = this.list.filter(g => {
      const dt = t - g.t0, y = sy + 140 * dt * dt + 10 * dt;
      if (y > ey) return false;
      const a = Math.min(1, k) * 0.75 * (1 - (y - sy) / (ey - sy));
      c.fillStyle = `rgba(42,33,23,${a})`;
      c.beginPath(); c.ellipse(g.x, y, 1.6, 3.2, 0, 0, 7); c.fill();
      return true;
    });
  },
});

// sombra del gnomon: la lámina trae una sombra pintada a hora fija; se borra rellenándola con
// la mitad simétrica de la esfera (las líneas horarias son simétricas) y se dibuja una cuña rayada
// a tinta según la hora (real o del deslizador)
const inPoly = (x, y, poly) => {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
};
const gnomon = (name, box, center, rx, ry, painted) => ({
  name, box,
  init(p) {
    const d = p.src.data, W = p.W, [cx] = center;
    const xs = painted.map(q => q[0]), ys = painted.map(q => q[1]);
    for (let y = Math.min(...ys); y <= Math.max(...ys); y++)
      for (let x = Math.min(...xs); x <= Math.max(...xs); x++) {
        if (!inPoly(x, y, painted)) continue;
        const i = (y * W + x) * 4, m = (y * W + Math.round(2 * cx - x)) * 4;
        d[i] = d[m]; d[i + 1] = d[m + 1]; d[i + 2] = d[m + 2];
      }
  },
  draw(p, t, k) {
    const c = p.ctx, now = new Date();
    const h = S.hour != null ? S.hour : now.getHours() + now.getMinutes() / 60;
    if (h < 7 || h > 19) return;                            // de noche no hay sombra
    const phi = (h - 12) * Math.PI / 12 * 0.95;             // 0 = mediodía, hacia el espectador
    const len = 58 + 46 * Math.abs(h - 12) / 6;
    const [fx, fy] = center, q = ry / rx;
    const tip = [fx + Math.sin(phi) * len, fy + Math.cos(phi) * len * q];
    const nx = Math.cos(phi) * 9, ny = -Math.sin(phi) * 9 * q;
    c.beginPath(); c.ellipse(fx, fy, rx, ry, 0, 0, 7); c.clip();
    c.beginPath(); c.moveTo(fx - nx, fy - ny); c.lineTo(fx + nx, fy + ny); c.lineTo(tip[0], tip[1]); c.closePath();
    c.clip();
    c.globalCompositeOperation = "multiply";
    c.fillStyle = "rgba(90,74,55,0.35)"; c.fillRect(fx - 130, fy - 130, 260, 260);
    c.strokeStyle = "rgba(42,33,23,0.75)"; c.lineWidth = 1.2;
    for (let i = -180; i < 180; i += 2.6) {                // rayado como en el grabado
      c.beginPath(); c.moveTo(fx + i, fy - 130); c.lineTo(fx + i + 130, fy + 130); c.stroke();
    }
  },
});

// sol que late: haces de luz que giran muy despacio, solo en el trozo de cielo
const sunPulse = (name, box, sx, sy) => ({
  name, box,
  draw(p, t, k) {
    const c = p.ctx, [x0, y0, x1, y1] = box;
    c.beginPath(); c.rect(x0, y0, x1 - x0, y1 - y0); c.clip();
    c.globalCompositeOperation = "screen";
    const a = Math.min(0.45, 0.12 * k * (1 + 0.6 * Math.sin(t * 0.9)));
    let g = c.createRadialGradient(sx, sy, 4, sx, sy, 150);
    g.addColorStop(0, `rgba(255,248,230,${a * 2})`); g.addColorStop(1, "rgba(255,248,230,0)");
    c.fillStyle = g; c.fillRect(x0, y0, x1 - x0, y1 - y0);
    c.globalCompositeOperation = "multiply";
    for (let i = 0; i < 12; i++) {
      const ang = -Math.PI + i * Math.PI / 11 + t * 0.06;
      c.fillStyle = `rgba(90,74,55,${Math.min(0.6, 0.16 * k * (0.5 + 0.5 * Math.sin(t * 0.8 + i * 1.3)))})`;
      c.beginPath(); c.moveTo(sx, sy); c.arc(sx, sy, 200, ang - 0.05, ang + 0.05); c.closePath(); c.fill();
    }
    c.globalCompositeOperation = "screen";
    for (let i = 0; i < 9; i++) {
      const ang = -Math.PI + i * Math.PI / 8 + t * 0.05;
      c.fillStyle = `rgba(255,248,230,${a * (0.5 + 0.5 * Math.sin(t * 0.7 + i))})`;
      c.beginPath(); c.moveTo(sx, sy);
      c.arc(sx, sy, 190, ang - 0.06, ang + 0.06); c.closePath(); c.fill();
    }
  },
});

// motas de polvo que flotan en la luz
const motes = (name, box, n, alpha = 0.45, size = 1) => ({
  name, box,
  init() {
    const [x0, y0, x1, y1] = box;
    this.list = Array.from({ length: n }, () => ({ x: x0 + Math.random() * (x1 - x0), y: y0 + Math.random() * (y1 - y0),
      r: (0.9 + Math.random() * 1.4) * size, s: Math.random() * 99, v: 0.3 + Math.random() * 0.7 }));
  },
  draw(p, t, k) {
    const c = p.ctx, [x0, y0, x1, y1] = box;
    const d = p.src.data, W = p.W;
    for (const m of this.list) {
      const x = x0 + ((m.x - x0 + t * 4 * m.v + 6 * noise(t * 0.3, m.s)) % (x1 - x0) + (x1 - x0)) % (x1 - x0);
      const y = y0 + ((m.y - y0 - t * 2.5 * m.v + 5 * noise(t * 0.25, m.s + 4)) % (y1 - y0) + (y1 - y0)) % (y1 - y0);
      const a = Math.min(1, k * alpha * (0.5 + 0.5 * Math.sin(t * m.v * 1.7 + m.s)) * win(y, y0, y1) * win(x, x0, x1));
      const i = ((y | 0) * W + (x | 0)) * 4, lum = (d[i] + d[i + 1] + d[i + 2]) / 3;
      c.fillStyle = lum > 100 ? `rgba(42,33,23,${a * 0.85})` : `rgba(252,246,230,${a})`;
      c.beginPath(); c.arc(x, y, m.r, 0, 7); c.fill();
    }
  },
});


// sombra de nube: manchas suaves que cruzan despacio la lámina (multiplicar)
const cloudShadows = (name, box, n, speed, alpha) => ({
  name, box,
  draw(p, t, k) {
    const c = p.ctx, [x0, y0, x1, y1] = box, W = x1 - x0;
    c.beginPath(); c.rect(x0, y0, x1 - x0, y1 - y0); c.clip();
    c.globalCompositeOperation = "multiply";
    for (let i = 0; i < n; i++) {
      const span = W + 700, x = x0 - 350 + ((t * speed + i * span / n) % span);
      const y = y0 + (y1 - y0) * (0.3 + 0.45 * ((i * 0.618) % 1)) + 30 * Math.sin(t * 0.05 + i);
      c.save(); c.translate(x, y); c.scale(1, 0.45);
      const g = c.createRadialGradient(0, 0, 40, 0, 0, 260);
      g.addColorStop(0, `rgba(70,58,42,${Math.min(0.8, alpha * k)})`);
      g.addColorStop(0.6, `rgba(70,58,42,${Math.min(0.8, alpha * k) * 0.7})`); g.addColorStop(1, "rgba(70,58,42,0)");
      c.fillStyle = g; c.fillRect(-300, -300, 600, 600); c.restore();
    }
  },
});

// pájaros lejanos: uves de tinta que cruzan el cielo de vez en cuando, batiendo las alas
// behind: siluetas que tapan a los pájaros; sky: si se da, solo se ven dentro de ese hueco de cielo;
// lum: si se da, además solo se ven donde la lámina es clara (cielo), así se esconden tras el follaje
// siguiendo el contorno real de las hojas
const birds = (name, box, every, behind = [], sky = null, lum = null) => ({
  name, box, list: [], next: 2,
  init(p) {
    if (lum == null) return;
    const [x0, y0, x1, y1] = box, w = x1 - x0, h = y1 - y0, d = p.src.data, W = p.W, R = 4;
    // luminosidad suavizada (caja de 9×9) para que el rayado fino del cielo no cuente como hoja
    const L = new Float32Array(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i = ((y + y0) * W + x + x0) * 4; L[y * w + x] = (d[i] + d[i + 1] + d[i + 2]) / 3;
    }
    const m = document.createElement("canvas"); m.width = w; m.height = h;
    const mc = m.getContext("2d"), img = mc.createImageData(w, h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      let sum = 0, n = 0;
      for (let dy = -R; dy <= R; dy += 2) for (let dx = -R; dx <= R; dx += 2) {
        const yy = y + dy, xx = x + dx;
        if (yy >= 0 && yy < h && xx >= 0 && xx < w) { sum += L[yy * w + xx]; n++; }
      }
      img.data[(y * w + x) * 4 + 3] = 255 * smooth(lum - 12, lum + 12, sum / n);
    }
    mc.putImageData(img, 0, 0);
    this.mask = m;
    this.layer = document.createElement("canvas"); this.layer.width = w; this.layer.height = h;
  },
  draw(p, t, k) {
    const [x0, y0, x1, y1] = box;
    const main = p.ctx;
    let c = main;
    if (this.mask) {                       // se dibuja aparte y se recorta con la máscara de cielo
      c = this.layer.getContext("2d");
      c.save();
      c.setTransform(1, 0, 0, 1, -x0, -y0);
      c.clearRect(x0, y0, x1 - x0, y1 - y0);
    }
    const path = poly => { c.moveTo(...poly[0]); for (const q of poly.slice(1)) c.lineTo(...q); c.closePath(); };
    if (sky) { c.beginPath(); path(sky); c.clip(); }
    c.beginPath(); c.rect(0, 0, p.W, p.H);
    for (const poly of behind) path(poly);
    c.clip("evenodd");
    if (t > this.next) {
      const n = 1 + (Math.random() * 4 | 0), y = y0 + Math.random() * (y1 - y0), dir = Math.random() < 0.5 ? 1 : -1;
      for (let i = 0; i < n; i++) this.list.push({ t0: t + i * 0.4, y: y + i * 9 - 9, dir, s: 3 + Math.random() * 2, ph: Math.random() * 6 });
      this.next = t + every / Math.max(0.3, k) * (0.6 + Math.random() * 0.8);
    }
    c.strokeStyle = `rgba(42,33,23,${Math.min(0.9, 0.45 * k)})`; c.lineWidth = 1.2;
    this.list = this.list.filter(b => {
      const dt = t - b.t0;
      if (dt < 0) return true;
      const x = b.dir > 0 ? x0 - 20 + dt * 38 : x1 + 20 - dt * 38;
      if (x < x0 - 30 || x > x1 + 30) return false;
      const y = b.y + 4 * Math.sin(dt * 0.9), wing = b.s * (0.5 + 0.5 * Math.sin(dt * 9 + b.ph));
      c.beginPath(); c.moveTo(x - b.s, y - wing); c.quadraticCurveTo(x - b.s * 0.4, y - wing * 0.2, x, y);
      c.quadraticCurveTo(x + b.s * 0.4, y - wing * 0.2, x + b.s, y - wing); c.stroke();
      return true;
    });
    if (this.mask) {
      c.restore();
      c.globalCompositeOperation = "destination-in"; c.drawImage(this.mask, 0, 0);
      c.globalCompositeOperation = "source-over";
      main.drawImage(this.layer, x0, y0);
    }
  },
});


// deriva horizontal: nubes que se deslizan; mapa de flujo con dos fases cruzadas
const drift = (name, box, speed) => ({
  name, box,
  draw(p, t, k) {
    const [x0, y0, x1, y1] = box, w = x1 - x0, h = y1 - y0, P = 60;
    const img = p.ctx.getImageData(x0, y0, w, h), d = img.data, a = [0, 0, 0, 0], b = [0, 0, 0, 0];
    const f1 = (t * speed * Math.max(0.2, k) / P) % 1, f2 = (f1 + 0.5) % 1, w1 = 1 - Math.abs(2 * f1 - 1), w2 = 1 - w1;
    for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
      const m = win(x, x0, x1) * win(y, y0, y1);
      if (m <= 0) continue;
      p.sample(x - f1 * P, y, a, 0); p.sample(x - f2 * P, y, b, 0);
      const i = ((y - y0) * w + (x - x0)) * 4;
      for (let c = 0; c < 3; c++) d[i + c] += ((a[c] * w1 + b[c] * w2) - d[i + c]) * m;
    }
    p.ctx.putImageData(img, x0, y0);
  },
});

// sombras del pórtico que avanzan con el progreso del trabajo (aquí, un ciclo de 90 s)
const shadowCrawl = (name, box, span) => ({
  name, box,
  draw(p, t, k) {
    const P = (t / 40) % 1;
    p.warp(box, () => [(P - 0.5) * span * Math.min(1.5, k), 0]);
  },
});
