"""Rutas del programa. Todo vive dentro de la carpeta del programa (portable)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# app/diogenes/paths.py -> raíz = dos niveles por encima de app/
ROOT = Path(__file__).resolve().parent.parent.parent
APP = ROOT / "app"
RUNTIME = ROOT / "runtime"
BIN = ROOT / "bin"
MODELS = ROOT / "models"
SKINS = ROOT / "skins"
DATA = Path(os.environ.get("DIOGENES_DATA", ROOT / "data"))
TMP = DATA / "tmp"
BACKUPS = DATA / "backups"

CATALOG_DB = DATA / "catalog.db"
THUMBS_DB = DATA / "thumbs.db"
VECTORS_DB = DATA / "vectors.db"
PASSAGES_DB = DATA / "passages.db"
SETTINGS = DATA / "settings.json"

FFMPEG = BIN / "ffmpeg.exe"
FFPROBE = BIN / "ffprobe.exe"

WHISPER_MODEL = MODELS / "whisper"
CLIP_IMAGE_MODEL = MODELS / "clip-image"
CLIP_TEXT_MODEL = MODELS / "clip-text"
PHRASE_MODEL = MODELS / "phrases"


def python_exe(console: bool = False) -> str:
    """Intérprete a usar para los procesos de trabajo."""
    name = "python.exe" if console else "pythonw.exe"
    p = RUNTIME / name
    if p.exists():
        return str(p)
    return sys.executable


def ensure_dirs() -> None:
    for d in (DATA, TMP, BACKUPS):
        d.mkdir(parents=True, exist_ok=True)
