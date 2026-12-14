"""Líneas de detalle de un trabajo en marcha, en texto plano y sin Qt.

Las usan la página de trabajos y la barra inferior de la ventana; las pruebas las llaman directamente.
"""
from __future__ import annotations

from ..core.util import fmt_dur, fmt_int, fmt_size

# Tipos cuyas cifras de `done`/`total` son bytes, no ficheros.
BYTE_KINDS = ("mirror-check", "mirror-copy", "mirror-verify")
RUNNING = ("activo", "pausado")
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


def _speed(j) -> str:
    """Velocidad en MB/s; en Whisper `mbps` son segundos de audio por segundo real."""
    if not j.mbps:
        return ""
    if j.kind == "whisper":
        return f"×{j.mbps:.1f} tiempo real".replace(".", ",")
    return f"{j.mbps:.1f} MB/s".replace(".", ",")


def job_detail_lines(j, now: float) -> list[str]:
    """Líneas del panel de detalle de un trabajo; solo las que tienen dato."""
    out: list[str] = []
    if j.label:
        out.append(j.label)
    if j.current and j.state in RUNNING:
        line = f"fichero en curso: {j.current}"
        if j.cur_frac is not None:
            line += f" · {int(j.cur_frac * 100)} %"
        out.append(line)
    if j.total:
        out.append(f"llevamos {_amount(j, j.done)} de {_amount(j, j.total)}")
    speed = _speed(j)
    if speed:
        out.append(speed)
    if j.eta:
        out.append(f"faltan {fmt_dur(j.eta, True)}")
    if j.started and j.state in RUNNING and now > j.started:
        out.append(f"en marcha desde hace {fmt_dur(now - j.started, True)}")
    if j.message:
        out.append(j.message)
    return out
