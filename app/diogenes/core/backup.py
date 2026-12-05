"""Copias de seguridad del catálogo con la API de copia en caliente de SQLite."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .. import paths


def backup(dest_root: Path | None = None, keep: int = 5) -> Path:
    paths.ensure_dirs()
    root = Path(dest_root) if dest_root else paths.BACKUPS
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = root / f"diogenes_{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    for src in (paths.CATALOG_DB, paths.THUMBS_DB, paths.VECTORS_DB):
        if not src.exists():
            continue
        s = sqlite3.connect(str(src))
        d = sqlite3.connect(str(out / src.name))
        with d:
            s.backup(d)
        d.close()
        s.close()
    if paths.SETTINGS.exists():
        shutil.copy2(paths.SETTINGS, out / paths.SETTINGS.name)
    # rotación
    olds = sorted([p for p in root.glob("diogenes_*") if p.is_dir()])
    for p in olds[:-keep]:
        shutil.rmtree(p, ignore_errors=True)
    return out
