"""Copias de seguridad del catálogo con la API de copia en caliente de SQLite."""
from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .. import paths


def backup(dest_root: Path | None = None, keep: int = 5) -> Path:
    paths.ensure_dirs()
    root = Path(dest_root) if dest_root else paths.BACKUPS
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = root / f"diogenes_{stamp}"
    n = 2
    while out.exists():
        out = root / f"diogenes_{stamp}_{n}"
        n += 1
    # mkdir y no mkdtemp: la carpeta debe poder abrirse con otro usuario u otro equipo.
    tmp = root / f".diogenes_tmp_{uuid.uuid4().hex}"
    tmp.mkdir()
    try:
        for src in (paths.CATALOG_DB, paths.THUMBS_DB, paths.VECTORS_DB):
            if not src.exists():
                continue
            with closing(sqlite3.connect(str(src))) as s, \
                    closing(sqlite3.connect(str(tmp / src.name))) as d:
                s.backup(d)
        if paths.SETTINGS.exists():
            shutil.copy2(paths.SETTINGS, tmp / paths.SETTINGS.name)
        os.replace(tmp, out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    # rotación: solo cuentan las copias completas (los temporales empiezan por «.»)
    olds = sorted(p for p in root.glob("diogenes_*") if p.is_dir())
    for p in olds[:-keep]:
        shutil.rmtree(p, ignore_errors=True)
    return out
