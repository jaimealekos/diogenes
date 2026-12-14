"""Preferencias del usuario (data/settings.json)."""
from __future__ import annotations

import json

from .. import paths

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
}


class Settings:
    def __init__(self):
        self.data = dict(DEFAULTS)
        try:
            self.data.update(json.loads(paths.SETTINGS.read_text(encoding="utf-8")))
        except Exception:
            pass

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
        tmp.replace(paths.SETTINGS)
