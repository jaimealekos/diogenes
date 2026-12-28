"""Preferencias del usuario (data/settings.json)."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime

from .. import paths

_log = logging.getLogger(__name__)

# El programa y el servidor de modelos comparten el fichero: Windows niega el acceso
# un instante si uno lo lee justo cuando el otro lo sustituye.
_BUSY_TRIES = 10
_BUSY_PAUSE_S = 0.05


def _retry_busy(action):
    for left in range(_BUSY_TRIES - 1, -1, -1):
        try:
            return action()
        except PermissionError:
            if not left:
                raise
            time.sleep(_BUSY_PAUSE_S)

DEFAULTS = {
    "scan_threads": 3,
    "backup_dir": "",
    "auto_backup_days": 7,
    "last_backup": "",
    "whisper_lang": "es",
    "use_gpu": True,
    "show_aux": False,
    "view": "grid",
    "thumb_size": 200,
    "geometry": "",
    "layout": {},
    "history": [],
    "auto_rescan": False,
    "auto_mirror": False,
    "max_parallel": 1,
    "collapsed_collections": [],   # colecciones plegadas en el panel izquierdo (ids)
    "appearance": "system",        # aspecto: system (el de Windows), night o day
    "mcp": {},                      # qué ven los modelos (core/model_access.py)
}


class Settings:
    def __init__(self):
        self.data = dict(DEFAULTS)
        self.warning = ""
        try:
            raw = _retry_busy(lambda: paths.SETTINGS.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except OSError as ex:
            # no se aparta: el fichero puede estar bien y solo ocupado
            self.warning = f"no se pudo leer {paths.SETTINGS.name} ({ex}); se usan los ajustes de fábrica"
            _log.warning(self.warning)
            return
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("el contenido no es un objeto JSON")
        except Exception as ex:
            self._damaged(f"{paths.SETTINGS.name} está dañado ({ex})")
            return
        self.data.update(parsed)

    def _damaged(self, reason: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = paths.SETTINGS.with_name(f"settings.dañado-{stamp}.json")
        n = 2
        while dest.exists():
            dest = paths.SETTINGS.with_name(f"settings.dañado-{stamp}-{n}.json")
            n += 1
        try:
            paths.SETTINGS.replace(dest)
            apartado = f"; el antiguo se ha guardado como {dest.name}"
        except OSError as ex:
            apartado = f"; tampoco se pudo apartar el fichero antiguo ({ex})"
        msg = f"{reason}; se usan los ajustes de fábrica{apartado}"
        self.warning = msg
        _log.warning(msg)

    def __getitem__(self, k):
        return self.data.get(k, DEFAULTS.get(k))

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()

    def get(self, k, default=None):
        return self.data.get(k, default)

    def save(self):
        paths.ensure_dirs()
        tmp = paths.SETTINGS.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        _retry_busy(lambda: tmp.replace(paths.SETTINGS))
