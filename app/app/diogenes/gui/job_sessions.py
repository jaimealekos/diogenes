"""Cifras de las sesiones anteriores de un trabajo interrumpido, para enseñarlas al reanudarlo.

Al parar un trabajo (o cerrar Diogenes con él en marcha) se suman las cifras de la fase en curso a
las de sesiones anteriores y se guardan en los ajustes (`job_sessions`). La clave es disco, copia y
etiqueta de la fase: un escaneo parado en «miniaturas y metadatos» y reanudado como trabajo de
miniaturas comparten cifras. Al terminar la fase se borran.
"""
from __future__ import annotations

SETTINGS_KEY = "job_sessions"


def session_key(j) -> str:
    """Clave de la fase en curso del trabajo: disco, copia y etiqueta."""
    return f"{j.disk_id}|{j.backup_id}|{j.label}"


def merge(prev: dict | None, j, now: float) -> dict | None:
    """Suma la sesión actual de `j` a las anteriores; si no avanzó, devuelve `prev` tal cual.

    `done` son unidades hechas (ficheros o bytes), `elapsed` segundos en la fase y `rate_time` la
    velocidad por segundos, para sacar después la velocidad media de todas las sesiones.
    """
    if not j.label or not j.done or not j.phase_started or now <= j.phase_started:
        return prev
    elapsed = now - j.phase_started
    p = prev or {"done": 0, "elapsed": 0.0, "rate_time": 0.0}
    return {"done": p["done"] + j.done, "elapsed": p["elapsed"] + elapsed,
            "rate_time": p["rate_time"] + j.rate_seen * elapsed}


def prev_rate(prev: dict) -> float:
    """Velocidad media de las sesiones anteriores (0 si no consta)."""
    return prev["rate_time"] / prev["elapsed"] if prev.get("elapsed") else 0.0


class SessionStore:
    """Cifras guardadas por clave en los ajustes; cada cambio se escribe al momento."""

    def __init__(self, settings):
        self.settings = settings

    def _all(self) -> dict:
        return dict(self.settings.get(SETTINGS_KEY) or {})

    def get(self, key: str) -> dict | None:
        return self._all().get(key)

    def put(self, key: str, value: dict) -> None:
        data = self._all()
        data[key] = value
        self.settings[SETTINGS_KEY] = data

    def drop(self, key: str) -> None:
        data = self._all()
        if data.pop(key, None) is not None:
            self.settings[SETTINGS_KEY] = data
