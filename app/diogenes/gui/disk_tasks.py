"""Estado de las tareas de un disco: re-escanear, miniaturas, transcripción y búsqueda visual.

Funciones puras sobre datos, sin widgets, para poder probarlas sin ventana. Las usan la pestaña
«4:trabajos», la ficha del disco y el menú del disco del panel izquierdo.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .jobs import Job

KINDS = ("scan", "analyze", "whisper", "visual")
_ACTIVE_STATES = ("en cola", "activo", "pausado")
_STATE_RANK = {"activo": 0, "pausado": 1, "en cola": 2}
_VERBS = {"scan": "re-escaneando", "analyze": "completando", "whisper": "transcribiendo",
          "visual": "preparando"}
_BUTTONS = {
    "scan": {"base": "re-escanear cambios", "running": "re-escaneando…", "paused": "reanudar re-escaneo",
             "queued": "re-escaneo en cola", "error": "reintentar re-escaneo"},
    "analyze": {"base": "completar miniaturas", "running": "completando…", "paused": "reanudar miniaturas",
                "queued": "miniaturas en cola", "error": "reintentar miniaturas"},
    "whisper": {"base": "transcribir disco", "running": "transcribiendo…", "paused": "reanudar transcripción",
                "queued": "transcripción en cola", "error": "reintentar transcripción"},
    "visual": {"base": "búsqueda visual", "running": "preparando…", "paused": "reanudar búsqueda visual",
               "queued": "búsqueda visual en cola", "error": "reintentar búsqueda visual"},
}
# Textos de la lista «pendiente por disco».
PENDING_LABEL = {"analyze": "sin miniatura", "whisper": "sin transcribir", "visual": "sin huella visual"}
LINK_LABEL = {"scan": "re-escanear", "analyze": "completar", "whisper": "transcribir", "visual": "preparar"}
ACTION_LABEL = {"resume": "reanudar", "retry": "reintentar"}
_READY_TIPS = {
    "scan": "Re-escanea el disco buscando ficheros nuevos o cambiados.",
    "analyze": "Completa las miniaturas y metadatos que falten.",
    "whisper": "Transcribe los vídeos y audios pendientes.",
    "visual": "Prepara la búsqueda visual con las miniaturas guardadas.",
}
_PAUSED_TIPS = {
    "scan": "Reanuda el re-escaneo donde se quedó.",
    "analyze": "Reanuda las miniaturas donde se quedaron.",
    "whisper": "Reanuda la transcripción donde se quedó.",
    "visual": "Reanuda la búsqueda visual donde se quedó.",
}
_ERROR_TIPS = {
    "scan": "Vuelve a intentar el re-escaneo.",
    "analyze": "Vuelve a intentar completar las miniaturas.",
    "whisper": "Vuelve a intentar la transcripción.",
    "visual": "Vuelve a intentar la búsqueda visual.",
}


@dataclass
class TaskView:
    kind: str               # scan | analyze | whisper | visual
    pending: int            # 0 para scan
    state: str              # running | paused | queued | done | needs_disk | error | ready
    action: str | None      # start | resume | retry | None (deshabilitado)
    job: Job | None         # trabajo que la cubre (running/paused/queued) o el fallido (error)
    status: str             # texto corto del estado, castellano; "" en ready
    button_text: str        # texto del botón de la ficha
    tooltip: str            # por qué está deshabilitado o qué hará


def _pending_count(kind: str, pending: dict) -> int:
    if kind == "scan":
        return 0
    key = "probe" if kind == "analyze" else kind
    return int(pending.get(key, 0) or 0)


def _needs_disk(kind: str) -> bool:
    return kind != "visual"


def _covers(kind: str, j: Job) -> bool:
    if kind == "scan":
        return j.kind == "scan"
    if kind == "analyze":
        return j.kind == "analyze" or (j.kind == "scan" and not j.structure_only)
    if kind == "whisper":
        return j.kind == "whisper" and not j.files
    return j.kind == "visual"


def _covering_job(kind: str, disk_id: int, jobs: list[Job]) -> Job | None:
    best = None
    best_key = None
    for j in jobs:
        if j.disk_id != disk_id or j.state not in _ACTIVE_STATES or not _covers(kind, j):
            continue
        key = (_STATE_RANK[j.state], 0 if j.kind == kind else 1)
        if best_key is None or key < best_key:
            best, best_key = j, key
    return best


def _failed_job(kind: str, disk_id: int, jobs: list[Job]) -> Job | None:
    last = None
    for j in jobs:
        if j.kind == kind and j.disk_id == disk_id and j.state in ("hecho", "error", "parado"):
            if last is None or j.id > last.id:
                last = j
    return last if last is not None and last.state == "error" else None


def _percent(j: Job) -> int:
    return int(j.done * 100 / j.total)


def _running_status(kind: str, j: Job) -> str:
    if kind == "analyze" and j.kind == "scan" and j.phase == 1:
        return "re-escaneando; después, las miniaturas"
    if (j.message or "").strip().lower().startswith("disco desconectado"):
        return "esperando a que vuelva el disco"
    if j.total > 0:
        return f"{_VERBS[kind]} {_percent(j)} %"
    return _VERBS[kind]


def _running_button(kind: str, j: Job) -> str:
    text = _BUTTONS[kind]["running"]
    if kind != "scan" and j.total > 0:
        text += f" {_percent(j)} %"
    return text


def task_view(kind: str, pending: dict, connected: bool, disk_id: int, jobs: list[Job]) -> TaskView:
    if kind not in KINDS:
        raise ValueError(f"tipo de tarea desconocido: {kind!r}")
    n = _pending_count(kind, pending)
    buttons = _BUTTONS[kind]
    j = _covering_job(kind, disk_id, jobs)
    if j is not None and j.state == "activo":
        return TaskView(kind, n, "running", None, j, _running_status(kind, j), _running_button(kind, j),
                        "Ya está en marcha: mira 4:trabajos.")
    if j is not None and j.state == "pausado":
        return TaskView(kind, n, "paused", "resume", j, "pausado", buttons["paused"], _PAUSED_TIPS[kind])
    if j is not None and j.state == "en cola":
        status = "en cola · esperando al disco" if _needs_disk(kind) and not connected else "en cola"
        return TaskView(kind, n, "queued", None, j, status, buttons["queued"],
                        "Ya está en marcha: mira 4:trabajos.")
    if kind != "scan" and n == 0:
        return TaskView(kind, n, "done", None, None, "nada pendiente", buttons["base"],
                        "Nada pendiente en este disco.")
    if _needs_disk(kind) and not connected:
        return TaskView(kind, n, "needs_disk", None, None, "conecta el disco", buttons["base"],
                        "Conecta el disco para hacerlo.")
    failed = _failed_job(kind, disk_id, jobs)
    if failed is not None:
        message = (failed.message or "")[:80]
        return TaskView(kind, n, "error", "retry", failed, f"falló: {message}", buttons["error"],
                        _ERROR_TIPS[kind])
    return TaskView(kind, n, "ready", "start", None, "", buttons["base"], _READY_TIPS[kind])


def disk_task_views(pending: dict, connected: bool, disk_id: int, jobs: list[Job]) -> dict[str, TaskView]:
    return {kind: task_view(kind, pending, connected, disk_id, jobs) for kind in KINDS}


def listed(view: TaskView, opt_whisper: bool, opt_visual: bool) -> bool:
    if view.state in ("running", "paused", "queued"):
        # Escaneo completo: lo cuenta la línea de miniaturas. Solo se lista el de solo estructura.
        return view.kind != "scan" or bool(view.job and view.job.structure_only)
    if view.kind == "scan":
        return False
    if view.pending <= 0:
        return False
    if view.kind == "whisper" and not opt_whisper:
        return False
    if view.kind == "visual" and not opt_visual:
        return False
    return True
