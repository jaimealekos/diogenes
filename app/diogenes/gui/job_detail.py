"""Detalle de un trabajo en marcha (filas con rótulo y texto plano), sin Qt.

Las usan la página de trabajos y la barra inferior de la ventana; las pruebas las llaman directamente.
"""
from __future__ import annotations

from ..core.util import fmt_dur, fmt_int, fmt_size
from .job_sessions import prev_rate

# Tipos cuyas cifras de `done`/`total` son bytes, no ficheros.
BYTE_KINDS = ("mirror-check", "mirror-copy", "mirror-verify")
RUNNING = ("activo", "pausado")
PREV_SEP = "│"  # separa lo de sesiones anteriores de lo de la sesión actual
CURRENT_LIMIT = 40  # caracteres del nombre del fichero en curso en la barra inferior


def current_name(path: str) -> str:
    """Nombre del fichero en curso sin la ruta (las rutas del espejo usan `\\`)."""
    return path.replace("/", "\\").rsplit("\\", 1)[-1]


def short_name(path: str, limit: int = CURRENT_LIMIT) -> str:
    """Nombre del fichero en curso recortado a `limit` caracteres con «…» al final."""
    name = current_name(path)
    return name if len(name) <= limit else name[:limit - 1] + "…"


def _amount(j, value: int | float) -> str:
    return fmt_size(value) if j.kind in BYTE_KINDS else fmt_int(value)


def _speed(kind: str, mbps: float) -> str:
    """Velocidad en MB/s; en Whisper `mbps` son segundos de audio por segundo real."""
    if not mbps:
        return ""
    if kind == "whisper":
        return f"×{mbps:.1f} tiempo real".replace(".", ",")
    return f"{mbps:.1f} MB/s".replace(".", ",")


def _progress(j, done: int | float, total: int | float) -> str:
    return f"{_amount(j, done)} de {_amount(j, total)} · {int(done * 100 / total)} %"


def job_detail_rows(j, now: float) -> list[tuple[str, str, str]]:
    """Filas (rótulo, valor, valor de sesiones anteriores) del panel de detalle; solo las que tienen dato.

    La primera, si el trabajo tiene etiqueta, va sin rótulo: es el título del panel. El tercer valor
    solo lo llevan avance, ritmo y tiempo cuando el trabajo se reanudó tras interrumpirse: el avance
    anterior se da sobre el total de entonces (lo hecho antes más lo que quedaba al reanudar).
    """
    prev = j.prev or {}
    out: list[tuple[str, str, str]] = []
    if j.label:
        out.append(("", j.label, ""))
    if j.current and j.state in RUNNING:
        name = current_name(j.current)
        if j.cur_frac is not None:
            name += f" · {int(j.cur_frac * 100)} %"
        out.append(("fichero", name, ""))
        folder = j.current.replace("/", "\\").rpartition("\\")[0]
        if folder:
            out.append(("carpeta", folder, ""))
    if j.total:
        before = _progress(j, prev["done"], prev["done"] + j.total) if prev.get("done") else ""
        out.append(("avance", _progress(j, j.done, j.total), before))
    speed = _speed(j.kind, j.mbps)
    if speed:
        out.append(("ritmo", speed, _speed(j.kind, prev_rate(prev)) if prev else ""))
    if j.eta:
        out.append(("faltan", fmt_dur(j.eta, True), ""))
    if j.started and j.state in RUNNING and now > j.started:
        before = fmt_dur(prev["elapsed"], True) if prev.get("elapsed") else ""
        out.append(("en marcha", fmt_dur(now - j.started, True), before))
    if j.message:
        out.append(("aviso", j.message, ""))
    return out


def job_detail_lines(j, now: float) -> list[str]:
    """Las filas del detalle en texto plano, una por línea (para el aviso flotante)."""
    out = []
    for key, value, before in job_detail_rows(j, now):
        text = f"{before} {PREV_SEP} {value}" if before else value
        out.append(f"{key}: {text}" if key else text)
    return out
