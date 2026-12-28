// Página del storyboard: panel con el guion, tabla y galería de las diecisiete láminas.
// Reproduce el panel de Diogenes: fundido al cambiar de lámina, cámara que se acerca y se
// aleja muy despacio y, en los trabajos con avance, la lámina que se imprime de arriba abajo.

const FADE_S = 1.2;            // fundido entre láminas
const CAMERA_S = 70;           // ciclo de la cámara (acercar y alejar)
const CAMERA_ZOOM = 0.06;      // acercamiento máximo
const STEP_S = 9;              // tiempo de cada momento en el recorrido
const JOB_S = 16;              // duración simulada de un trabajo con avance
const PAPER = "#f3ecdc";
const $ = id => document.getElementById(id);

// ───────────────────────── láminas (una Plate por lámina, compartida por panel y galería)

const gallery = $("galeria");
const plates = {};
for (const [id, n, title, desc, fx] of LAMINAS) {
  const fig = document.createElement("div");
  fig.className = "lam";
  const uses = GUION.filter(g => g.lam === id).map(g => g.momento).join(" · ");
  fig.innerHTML = `<div class="marco"><canvas width="744" height="1116"></canvas></div>
    <div class="n">lámina ${n}</div><div class="t">${title}.</div><div class="d">${desc}</div>
    <div class="m">${uses}</div>`;
  gallery.appendChild(fig);
  const p = new Plate(fig.querySelector("canvas"), `laminas/${id}.jpg`, fx);
  Object.assign(p, { id, n, title, fig, visible: false });
  plates[id] = p;
}
const seen = new IntersectionObserver(es => es.forEach(e => {
  const p = Object.values(plates).find(q => q.fig === e.target);
  p.visible = e.isIntersecting;
}));
Object.values(plates).forEach(p => seen.observe(p.fig));

// ───────────────────────── guion: lista y tabla

const list = $("lista"), table = $("tabla");
GUION.forEach((g, i) => {
  const p = LAMINAS.find(l => l[0] === g.lam);
  const li = document.createElement("li");
  li.innerHTML = `<button data-i="${i}" aria-pressed="false"><b>${p[1]}</b>${g.momento}<span>${g.porque}</span></button>`;
  list.appendChild(li);
  const tr = document.createElement("tr");
  tr.innerHTML = `<td>${g.momento}</td><td class="l">${p[1]} · <i>${p[2]}</i></td><td>${g.estado}</td>
    <td><i>${g.porque}</i></td>`;
  table.appendChild(tr);
});

// ───────────────────────── panel

const stage = $("stage"), sc = stage.getContext("2d");
const S2 = { cur: 0, prev: null, changed: -1e9, started: 0, auto: true, stepAt: 0 };

function show(i, now) {
  if (i === S2.cur && S2.started) return;
  S2.prev = S2.cur;
  S2.cur = i;
  S2.changed = now;
  S2.started = now;
  const g = GUION[i], p = plates[g.lam];
  $("num").textContent = `lámina ${p.n}`;
  $("tit").textContent = `${p.title}.`;
  $("est").textContent = g.estado;
  $("pie").textContent = g.pie;
  $("prog").hidden = !g.progreso;
  list.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(+b.dataset.i === i)));
}

// dibuja una lámina en el panel con la cámara lenta; frac < 1 imprime solo la parte de arriba
function paint(plate, t, alpha, frac) {
  if (!plate.ok) return;
  const W = stage.width, H = stage.height;
  const z = 1 + CAMERA_ZOOM * (1 - Math.cos(2 * Math.PI * t / CAMERA_S)) / 2;
  const dx = Math.sin(t / 23) * 6, dy = Math.sin(t / 31) * 5;
  sc.save();
  sc.globalAlpha = alpha;
  if (frac < 1) {
    sc.beginPath();
    sc.rect(0, 0, W, H * frac);
    sc.clip();
  }
  sc.translate(W / 2 + dx, H / 2 + dy);
  sc.scale(z, z);
  sc.drawImage(plate.cv, -W / 2, -H / 2, W, H);
  sc.restore();
  if (frac < 1) {   // borde de la estampa: un degradado corto, como la tinta recién pasada
    const y = H * frac, g = sc.createLinearGradient(0, y - 18, 0, y);
    g.addColorStop(0, "rgba(243,236,220,0)");
    g.addColorStop(1, "rgba(243,236,220,1)");
    sc.fillStyle = g;
    sc.fillRect(0, y - 18, W, 18);
  }
}

function drawStage(t, now) {
  const g = GUION[S2.cur], cur = plates[g.lam];
  let frac = 1;
  if (g.progreso) {
    if (!S2.auto && now - S2.started > (JOB_S + 3) * 1000) S2.started = now;   // a mano: se repite
    frac = Math.min(1, ((now - S2.started) / 1000) / JOB_S);
    $("progBar").style.width = `${Math.round(frac * 100)}%`;
    $("est").textContent = `${g.estado} · ${Math.round(frac * 100)} %`;
  }
  sc.fillStyle = PAPER;
  sc.fillRect(0, 0, stage.width, stage.height);
  const fade = Math.min(1, (now - S2.changed) / 1000 / FADE_S);
  if (S2.prev !== null && fade < 1) paint(plates[GUION[S2.prev].lam], t, 1 - fade, 1);
  paint(cur, t, fade, frac);
}

// ───────────────────────── bucle

function loop(now) {
  if (!S.paused) S.t += (now - S.last) / 1000;
  S.last = now;
  if (S2.auto && !S.paused && now - S2.stepAt > STEP_S * 1000) {
    const g = GUION[S2.cur];
    const busy = g.progreso && now - S2.started < (JOB_S + 2) * 1000;
    if (!busy) {
      S2.stepAt = now;
      show((S2.cur + 1) % GUION.length, now);
    }
  }
  const active = new Set([GUION[S2.cur].lam]);
  if (S2.prev !== null) active.add(GUION[S2.prev].lam);
  if (zoomed) active.add(zoomed.id);
  for (const p of Object.values(plates)) if (p.visible || active.has(p.id)) p.frame(S.t);
  drawStage(S.t, now);
  if (zoomed) zoomCtx.drawImage(zoomed.cv, 0, 0);
  requestAnimationFrame(loop);
}

// ───────────────────────── visor: la lámina en grande, con su movimiento, sobre la página oscurecida

// Se crea aquí (marcado y estilos) para que funcione aunque el navegador tenga en caché un index.html anterior.
const VISOR_CSS = `
  .lam .marco { cursor: zoom-in; }
  .visor { position: fixed; inset: 0; z-index: 50; background: rgba(20, 15, 10, .82); display: flex;
           align-items: center; justify-content: center; cursor: zoom-out; }
  .visor[hidden] { display: none; }
  .visor .hoja { background: var(--papel); padding: 18px 18px 12px; text-align: center; cursor: default;
                 max-width: 100%; box-sizing: border-box; box-shadow: 0 10px 40px rgba(0, 0, 0, .5); }
  .visor canvas { display: block; height: min(80vh, 1116px); width: auto; aspect-ratio: 2 / 3; }
  .visor .n { margin-top: 10px; font-variant: small-caps; letter-spacing: .18em; color: var(--tenue); font-size: 12px; }
  .visor .t { font-style: italic; font-size: 17px; }
  body.con-visor { overflow: hidden; }`;
document.head.insertAdjacentHTML("beforeend", `<style>${VISOR_CSS}</style>`);
document.body.insertAdjacentHTML("beforeend", `<div class="visor" id="visor" hidden><div class="hoja">
  <div class="marco"><canvas id="visorLamina" width="744" height="1116" aria-label="Lámina ampliada"></canvas></div>
  <div class="n" id="visorN"></div><div class="t" id="visorT"></div></div></div>`);
const visor = $("visor"), zoomCtx = $("visorLamina").getContext("2d");
let zoomed = null;
function openZoom(p) {
  zoomed = p;
  $("visorN").textContent = `lámina ${p.n}`;
  $("visorT").textContent = `${p.title}.`;
  visor.hidden = false;
  document.body.classList.add("con-visor");
}
function closeZoom() {
  zoomed = null;
  visor.hidden = true;
  document.body.classList.remove("con-visor");
}
gallery.addEventListener("click", e => {
  const fig = e.target.closest(".marco");
  const p = fig && Object.values(plates).find(q => q.fig.contains(fig));
  if (p) openZoom(p);
});
visor.addEventListener("click", e => { if (!e.target.closest(".hoja")) closeZoom(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && zoomed) closeZoom(); });

// ───────────────────────── mandos

list.addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  S2.auto = false;
  $("bAuto").setAttribute("aria-pressed", "false");
  S2.started = 0;
  show(+b.dataset.i, performance.now());
});
$("bAuto").onclick = e => {
  S2.auto = !S2.auto;
  S2.stepAt = performance.now();
  e.target.setAttribute("aria-pressed", String(S2.auto));
};
$("bPausa").onclick = e => { S.paused = !S.paused; e.target.setAttribute("aria-pressed", String(S.paused)); };
$("bZonas").onclick = e => { S.zones = !S.zones; e.target.setAttribute("aria-pressed", String(S.zones)); };

// ?momento=<id> abre ese momento sin recorrido (enlaces directos y capturas)
const asked = GUION.findIndex(g => g.id === new URLSearchParams(location.search).get("momento"));
if (asked >= 0) {
  S2.auto = false;
  $("bAuto").setAttribute("aria-pressed", "false");
}
show(asked >= 0 ? asked : 0, performance.now());
S2.stepAt = performance.now();
requestAnimationFrame(loop);
