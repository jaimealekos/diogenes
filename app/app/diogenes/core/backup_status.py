"""Estado de las copias de seguridad de un disco y de toda la biblioteca.

Funciones puras sobre datos (sin Qt y sin base de datos) para probarlas sin ventana y usarlas
tanto en la ficha del disco como en el resumen de la biblioteca.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .util import fmt_date, fmt_int, fmt_missing

REMIND_DAYS = 30   # días sin comprobar una copia de un disco no completado

_GLYPHS = {"none": "◇", "ok": "◆", "stale": "◐", "error": "✕"}


@dataclass(frozen=True)
class BackupStatus:
    mark: str      # "none" (sin copia) | "ok" | "stale" | "error"
    glyph: str     # "◇" none · "◆" ok · "◐" stale · "✕" error
    text: str      # una línea en castellano para tooltip y ficha
    remind: bool   # hay que recordar al conectar A


@dataclass(frozen=True)
class Summary:
    without: int   # discos sin copia
    stale: int     # discos con alguna copia stale
    error: int     # discos con alguna copia en error
    text: str      # "3 discos sin copia · 1 desfasada · 1 con error" (solo partes > 0; "" si todo ok)


def _get(row, key: str, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def _checked_at(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def disk_backup_status(disk, backups: list, now: datetime) -> BackupStatus:
    backups = list(backups or [])
    closed = bool(_get(disk, "closed", 0))
    offsite = _get(disk, "backup_offsite", "")
    if not backups:
        if offsite:
            text = f"copia fuera de casa, marcada a mano el {fmt_date(offsite)}"
            return BackupStatus("ok", _GLYPHS["ok"], text, False)
        return BackupStatus("none", _GLYPHS["none"], "sin copia de seguridad", False)

    error = next((b for b in backups if _get(b, "state", "") == "error"), None)
    if error is not None:
        label = _get(error, "label") or "disco de copia"
        text = f"copia en {label}: {_get(error, 'message', '')}"
        return BackupStatus("error", _GLYPHS["error"], text, True)

    stale = next((b for b in backups if _get(b, "state", "") in ("", "pending")), None)
    if stale is not None:
        if _get(stale, "state", "") == "pending":
            text = (fmt_missing(_get(stale, 'missing_files', 0), _get(stale, 'missing_bytes', 0))
                    + " en la copia")
        else:
            text = "copia sin comprobar todavía"
        return BackupStatus("stale", _GLYPHS["stale"], text, True)

    checks = [_checked_at(_get(b, "last_check")) for b in backups]
    oldest = min((c for c in checks if c is not None), default=None)
    oldest_iso = oldest.strftime("%Y-%m-%d %H:%M:%S") if oldest else ""
    if len(backups) == 1:
        text = f"copia al día · comprobada el {fmt_date(oldest_iso)}"
    else:
        text = f"{len(backups)} copias al día · comprobada el {fmt_date(oldest_iso)}"
    remind = False
    if not closed:
        limit = now - timedelta(days=REMIND_DAYS)
        remind = any(c is None or c < limit for c in checks)
    return BackupStatus("ok", _GLYPHS["ok"], text, remind)


def library_summary(disks: list, backups_by_disk: dict[int, list], now: datetime) -> Summary:
    without = stale = error = 0
    for disk in disks:
        status = disk_backup_status(disk, backups_by_disk.get(_get(disk, "id"), []), now)
        if status.mark == "none":
            without += 1
        elif status.mark == "stale":
            stale += 1
        elif status.mark == "error":
            error += 1
    parts = []
    if without:
        parts.append(f"{fmt_int(without)} {'disco' if without == 1 else 'discos'} sin copia")
    if stale:
        parts.append(f"{fmt_int(stale)} {'desfasada' if stale == 1 else 'desfasadas'}")
    if error:
        parts.append(f"{fmt_int(error)} con error")
    return Summary(without, stale, error, " · ".join(parts))
