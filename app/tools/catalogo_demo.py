"""Cataloga el disco de ejemplo (tools/disco_demo.py) con los trabajos reales de Diogenes.

Monta cada disco de ejemplo como unidad virtual (subst), lo da de alta en una
carpeta de datos aparte y ejecuta escaneo, transcripción y huellas visuales.
No toca el catálogo del usuario: todo va a la carpeta indicada en --data.

Uso, desde la raíz del repositorio:
    runtime\\python.exe -I tools\\catalogo_demo.py <carpeta-del-disco-demo> <carpeta-de-datos>

Al terminar desmonta las unidades virtuales.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = 0x08000000
LETTERS = {"RODAJE-CORINTO": "V", "RODAJE-ATENAS": "W"}   # letras libres para subst
COLLECTION = "Documental Diógenes"
JOBS = ("scan", "whisper", "visual")


def worker(job: str, disk_id: int, root: str, data: Path) -> None:
    env = dict(os.environ, DIOGENES_DATA=str(data), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    cmd = [str(ROOT / "runtime" / "python.exe"), "-u", "-m", "diogenes", "worker", job, "--disk", str(disk_id),
           "--detached", "--root", root]
    done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NO_WINDOW)
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    errors = [e for e in events if e.get("ev") == "error"]
    if done.returncode != 0 or errors:
        raise RuntimeError(f"Falló {job} en el disco {disk_id}: {errors or done.stderr[-800:]}")
    print(f"{job} disco {disk_id}: hecho", flush=True)


def mount(letter: str, folder: Path) -> None:
    subprocess.run(["subst", f"{letter}:", str(folder)], check=True, creationflags=NO_WINDOW)


def unmount(letter: str) -> None:
    subprocess.run(["subst", f"{letter}:", "/D"], creationflags=NO_WINDOW)


def build(demo: Path, data: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    os.environ["DIOGENES_DATA"] = str(data)
    sys.path.insert(0, str(ROOT / "app"))
    from diogenes.core import drives
    from diogenes.core.library import Library

    for disk, letter in LETTERS.items():
        mount(letter, demo / disk)
    try:
        lib = Library()
        cid = next((c["id"] for c in lib.collections() if c["name"] == COLLECTION), None) \
            or lib.add_collection(COLLECTION)
        volumes = {v.letter.rstrip(":\\").upper(): v for v in drives.list_volumes(with_bus=False)}
        ids = {}
        for disk, letter in LETTERS.items():
            vol = volumes[letter]
            uuid = drives.read_id_file(f"{letter}:\\") or drives.write_id_file(f"{letter}:\\", name=disk)
            vol.uuid = uuid
            # las unidades subst comparten el número de serie de su disco: se identifican por uuid
            row = lib.con.execute("SELECT id FROM disks WHERE uuid=?", (uuid,)).fetchone()
            ids[disk] = row["id"] if row else lib.add_disk(vol, disk, cid, True, True, uuid)
        lib.con.commit()
        for job in JOBS:
            for disk, letter in LETTERS.items():
                worker(job, ids[disk], f"{letter}:\\", data)
    finally:
        for letter in LETTERS.values():
            unmount(letter)


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
