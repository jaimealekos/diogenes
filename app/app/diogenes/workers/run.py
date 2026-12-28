"""Procesos de trabajo. Protocolo: líneas JSON por stdout; órdenes (pause/resume/stop) en un fichero
de control data/locks/ctl_<pid>.cmd. No se usa stdin: en Windows, un hilo bloqueado leyendo stdin
impide crear procesos hijos (ffmpeg/ffprobe) y el trabajo se congela.

  python -m diogenes worker scan --disk 3 --root G:
  python -m diogenes worker mirror-copy --disk 3 --root G: --backup 1
  python -m diogenes worker whisper --disk 3 --root G:
  python -m diogenes worker visual --disk 3
  python -m diogenes worker visual-server
  python -m diogenes worker passages
  python -m diogenes worker componentes --feature phrases
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import traceback

from ..core.scanner import Control

_lock = threading.Lock()


def emit(obj: dict) -> None:
    with _lock:
        try:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except Exception:
            pass


def control_path(pid: int):
    from .. import paths
    d = paths.DATA / "locks"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"ctl_{pid}.cmd"


def _delete_files_file(path: str) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as ex:
        emit({"ev": "log", "msg": f"No se pudo borrar el fichero temporal {path} ({ex}); bórralo a mano."})


def _read_ids(files_arg: str, files_file: str) -> list[int]:
    text = files_arg
    if files_file:
        with open(files_file, encoding="utf-8") as fh:
            more = fh.read()
        text = (text + "," if text else "") + more
    return [int(x) for x in re.split(r"[\s,]+", text.strip()) if x]


def _control_poller(ctl: Control, watch_parent: bool, allow_pause: bool = True) -> None:
    """Lee las órdenes del fichero de control y se para si la interfaz que lo lanzó ya no existe."""
    import time
    from ..core.locks import _alive
    path = control_path(os.getpid())
    parent = os.getppid()
    n = 0
    while not ctl.stop:
        time.sleep(0.5)
        n += 1
        try:
            if path.exists():
                cmds = path.read_text(encoding="utf-8").split()
                path.unlink()
                for cmd in cmds:
                    if cmd == "pause":
                        if allow_pause:
                            ctl.run.clear()
                            emit({"ev": "paused"})
                    elif cmd == "resume":
                        ctl.run.set()
                        emit({"ev": "resumed"})
                    elif cmd == "stop":
                        ctl.stop = True
                        ctl.run.set()
        except OSError:
            pass
        if watch_parent and n % 6 == 0 and not _alive(parent):
            ctl.stop = True
            ctl.run.set()
    try:
        path.unlink()
    except OSError:
        pass


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("job")
    ap.add_argument("--disk", type=int)
    ap.add_argument("--root")
    ap.add_argument("--backup", type=int)
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--structure-only", action="store_true")
    ap.add_argument("--files", default="")
    ap.add_argument("--files-file", default="")
    ap.add_argument("--feature", default="all")
    ap.add_argument("--detached", action="store_true", help="no escuchar órdenes por stdin")
    a = ap.parse_args(argv)
    files_file = a.files_file or ""
    # todo es local, salvo descargar componentes: ese trabajo sí necesita internet
    if a.job != "componentes":
        for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
            os.environ[k] = "1"
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    try:
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        if sys.stdin:
            sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ctl = Control()
    try:
        # prioridad baja: el equipo sigue fluido; ffmpeg (hijo) la hereda
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
    except Exception:
        pass
    if a.job != "visual-server":
        threading.Thread(target=_control_poller,
                         args=(ctl, not a.detached, a.job != "componentes"), daemon=True).start()
    if a.job.startswith("mirror-"):
        missing = []
        if a.job != "mirror-empty-trash" and a.disk is None:
            missing.append("--disk")
        if a.backup is None:
            missing.append("--backup")
        if missing:
            emit({"ev": "error", "msg": f"faltan argumentos para {a.job}: {', '.join(missing)}"})
            _delete_files_file(files_file)
            return 2
    locks = []
    if a.job in ("scan", "analyze", "whisper", "visual") and a.disk:
        from ..core.locks import DiskLock
        locks.append(DiskLock(a.disk, "gpu" if a.job in ("whisper", "visual") else "disk"))
    elif a.job == "passages":
        from ..core.locks import DiskLock
        locks.append(DiskLock(0, "gpu"))
    elif a.job.startswith("mirror-"):
        from ..core.locks import DiskLock
        if a.job != "mirror-empty-trash":
            locks.append(DiskLock(a.disk, "disk"))
        locks.append(DiskLock(a.backup, "backup"))
    for lk in locks:
        if not lk.acquire():
            emit({"ev": "error", "msg": "Ese disco ya se está procesando en otro proceso de Diogenes."})
            for held in locks:
                held.release()
            _delete_files_file(files_file)
            return 3
    try:
        if a.job == "scan":
            from ..core.scanner import scan_disk
            scan_disk(a.disk, a.root, emit, ctl, threads=a.threads, structure_only=a.structure_only)
        elif a.job == "analyze":
            from ..core import db
            from ..core.scanner import analyze_pending, compute_stats
            con = db.catalog()
            root = a.root if a.root.endswith("\\") else a.root + "\\"
            analyze_pending(con, a.disk, root, emit, ctl, a.threads)
            compute_stats(con, a.disk)
            emit({"ev": "stopped"} if ctl.stop else {"ev": "done"})
        elif a.job.startswith("mirror-"):
            from ..core import mirror_job
            return mirror_job.run(a.job.removeprefix("mirror-"), a.backup, a.root or "", emit, ctl)
        elif a.job == "whisper":
            from ..core.ai import whisper_disk
            whisper_disk(a.disk, a.root, emit, ctl, _read_ids(a.files, files_file))
        elif a.job == "visual":
            from ..core.ai import visual_disk
            visual_disk(a.disk, emit, ctl)
        elif a.job == "visual-server":
            from ..core.ai import visual_server
            visual_server(emit)
        elif a.job == "passages":
            from ..core import componentes, db, meaning, passages
            from ..core.settings import Settings
            catalog = db.catalog()
            con = passages.open_passages()
            try:
                passages.build(catalog, con, emit, ctl)
                if not ctl.stop and componentes.is_ready("phrases"):
                    meaning.embed_pending(con, emit, ctl, bool(Settings()["use_gpu"]))
                emit({"ev": "stopped"} if ctl.stop else {"ev": "done"})
            finally:
                con.close()
                catalog.close()
        elif a.job == "componentes":
            from ..core import componentes
            componentes.install_missing(emit, ctl, feature=a.feature)
        else:
            emit({"ev": "error", "msg": f"trabajo desconocido: {a.job}"})
            return 2
    except Exception as ex:
        emit({"ev": "error", "msg": str(ex), "trace": traceback.format_exc()})
        return 1
    finally:
        for lk in locks:
            lk.release()
        _delete_files_file(files_file)
    return 0
