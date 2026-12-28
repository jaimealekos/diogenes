"""Inteligencia artificial local (sin internet):
  - Whisper (faster-whisper) para transcribir entrevistas y poder buscar por lo que se dice.
  - CLIP para buscar por contenido visual ("plano aéreo de playa") usando las miniaturas guardadas.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time

from .. import paths
from . import db
from .settings import Settings
from .util import VISUAL_KINDS_SQL, now_iso

HALLUCINATIONS = re.compile(
    r"amara\.org|subt[ií]tulos (realizados|por)|gracias por ver|suscr[ií]bete|www\.|\.com\b|"
    r"transcripci[oó]n (realizada|hecha)|¡?gracias!?$|^\s*\.+\s*$|♪", re.IGNORECASE)

PROGRESS_EVERY = 0.5           # segundos entre avisos del avance dentro del fichero (Whisper)


def _add_cuda_dlls():
    """cuBLAS/cuDNN vienen dentro de torch/lib: los compartimos con CTranslate2."""
    try:
        import importlib.util
        spec = importlib.util.find_spec("torch")
        if spec and spec.origin:
            lib = os.path.join(os.path.dirname(spec.origin), "lib")
            if os.path.isdir(lib):
                os.add_dll_directory(lib)
                os.environ["PATH"] = lib + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


# ============================================================================ WHISPER
def load_audio(path: str):
    """Audio a 16 kHz mono float32 usando el ffmpeg incluido (no depende de PyAV)."""
    import subprocess
    import numpy as np
    r = subprocess.run([str(paths.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path,
                        "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                       capture_output=True, timeout=3600, creationflags=0x08000000, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-300:] or "ffmpeg no pudo leer el audio")
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def load_whisper(use_gpu: bool, emit):
    _add_cuda_dlls()
    from faster_whisper import WhisperModel
    model_dir = str(paths.WHISPER_MODEL)
    if use_gpu:
        try:
            m = WhisperModel(model_dir, device="cuda", compute_type="float16")
            emit({"ev": "log", "msg": "Whisper en GPU (float16)"})
            return m
        except Exception as ex:
            emit({"ev": "log", "msg": f"GPU no disponible para Whisper ({ex}); uso CPU"})
    return WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=max(2, (os.cpu_count() or 4) - 2))


# Un clip raro se marca como fallido y se sigue; tantos seguidos es que falla Whisper, no el clip.
WHISPER_FAILED_RUN = 3


def _is_gpu_failure(ex: BaseException) -> bool:
    """La GPU se queda sin memoria o le falta una librería de NVIDIA: en CPU puede funcionar."""
    msg = str(ex).lower()
    return any(word in msg for word in ("out of memory", "cuda", "cublas", "cudnn"))


def _transcribe(model, audio, lang: str | None, ctl, on_segment):
    segments, info = model.transcribe(
        audio, language=lang, beam_size=1, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 700}, condition_on_previous_text=False,
        no_speech_threshold=0.6)
    out = []
    for s in segments:
        if ctl.stop:
            break
        txt = (s.text or "").strip()
        if not txt or HALLUCINATIONS.search(txt):
            continue
        if s.no_speech_prob > 0.7 and s.avg_logprob < -0.9:
            continue
        out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": txt})
        on_segment(s)
    return out, info


def whisper_disk(disk_id: int, root: str, emit, ctl, only_ids: list[int] | None = None) -> None:
    st = Settings()
    con = db.catalog()
    root = root if root.endswith("\\") else root + "\\"
    if only_ids:
        rows = con.execute(f"SELECT id, path, duration FROM files WHERE disk_id=? "
                           f"AND id IN ({','.join(str(int(i)) for i in only_ids)})", (disk_id,)).fetchall()
    else:
        rows = con.execute("SELECT id, path, duration FROM files WHERE disk_id=? AND kind IN ('video','audio') AND tr_state=0 "
                           "AND duration >= 5 ORDER BY path", (disk_id,)).fetchall()
    total = len(rows)
    emit({"ev": "phase", "phase": 1, "label": "transcribiendo audio (Whisper)", "total": total})
    if not total:
        emit({"ev": "done"})
        return
    if not (paths.WHISPER_MODEL / "model.bin").exists():
        emit({"ev": "error", "msg": "Falta el modelo de Whisper en la carpeta models/whisper"})
        return
    use_gpu = bool(st["use_gpu"])
    try:
        model = load_whisper(use_gpu, emit)
    except Exception as ex:
        emit({"ev": "error", "msg": f"No se pudo cargar el modelo de Whisper ({ex}). "
                                    "Comprueba los componentes o vuelve a intentarlo."})
        return
    from .reconnect import DiskRoot
    dr = DiskRoot(root, con.execute("SELECT * FROM disks WHERE id=?", (disk_id,)).fetchone(), emit, ctl)
    lang = st["whisper_lang"] or "es"
    lang = None if lang == "auto" else lang
    t0 = time.time()
    secs_done = 0.0
    secs_total = sum((r["duration"] or 0) for r in rows)
    failed_run: list[int] = []
    for i, r in enumerate(rows):
        ctl.wait()
        if ctl.stop:
            emit({"ev": "stopped"})
            return
        segs_out = []
        state = 2
        dur = r["duration"] or 0
        last_cur = 0.0
        detected = lang
        audio = None
        try:
            try:
                audio = load_audio(dr.root + r["path"])
            except Exception:
                if dr.ok() or not dr.wait():
                    raise
                audio = load_audio(dr.root + r["path"])
            if audio.size < 16000:
                raise RuntimeError("sin pista de audio")
        except Exception as ex:
            emit({"ev": "log", "msg": f"whisper falló en {r['path']}: {ex}"})
            state = 3
        if state != 3:
            def on_segment(s):
                nonlocal last_cur
                now = time.time()
                if dur > 0 and now - last_cur >= PROGRESS_EVERY:
                    last_cur = now
                    secs_now = secs_done + min(s.end, dur)
                    el = now - t0
                    speed = secs_now / el if el > 0 else 0
                    emit({"ev": "progress", "done": i, "total": total, "current": r["path"], "mbps": speed,
                          "eta": (secs_total - secs_now) / speed if speed > 0 else None,
                          "cur_done": min(s.end, dur), "cur_total": dur})
            try:
                try:
                    segs_out, info = _transcribe(model, audio, lang, ctl, on_segment)
                except Exception as ex:
                    if not (use_gpu and _is_gpu_failure(ex)):
                        raise
                    emit({"ev": "log", "msg": f"Whisper no puede seguir en la GPU ({ex}); pruebo en CPU"})
                    use_gpu = False
                    model = load_whisper(False, emit)
                    segs_out, info = _transcribe(model, audio, lang, ctl, on_segment)
                words = sum(len(s["text"].split()) for s in segs_out)
                state = 1 if words >= 3 else 2
                detected = getattr(info, "language", lang)
                failed_run.clear()
            except Exception as ex:
                emit({"ev": "log", "msg": f"whisper falló en {r['path']}: {ex}"})
                state = 3
                failed_run.append(r["id"])
                if len(failed_run) >= WHISPER_FAILED_RUN:
                    con.executemany("UPDATE files SET tr_state=0 WHERE id=?", [(fid,) for fid in failed_run])
                    emit({"ev": "error", "msg": f"Whisper ha fallado en {len(failed_run)} clips seguidos ({ex}). "
                                                "Se detiene la transcripción; esos clips quedan pendientes."})
                    return
        if ctl.stop:
            emit({"ev": "stopped"})
            return
        with db.Tx(con):
            if state == 1:
                text = " ".join(s["text"] for s in segs_out)
                con.execute("INSERT INTO transcripts(file_id, lang, text, segments, created) "
                            "VALUES(?,?,?,?,?) ON CONFLICT(file_id) DO UPDATE SET lang=excluded.lang, "
                            "text=excluded.text, segments=excluded.segments, created=excluded.created",
                            (r["id"], detected, text,
                             json.dumps(segs_out, ensure_ascii=False), now_iso()))
            con.execute("UPDATE files SET tr_state=? WHERE id=?", (state, r["id"]))
        secs_done += r["duration"] or 0
        el = time.time() - t0
        speed = secs_done / el if el > 0 else 0
        eta = (secs_total - secs_done) / speed if speed > 0 else None
        emit({"ev": "progress", "done": i + 1, "total": total, "eta": eta, "current": r["path"],
              "mbps": speed})
        emit({"ev": "batch", "ids": [r["id"]]})
    emit({"ev": "done"})


# ============================================================================ CLIP
def _device(use_gpu: bool) -> str:
    if os.environ.get("DIOGENES_CPU"):
        return "cpu"
    try:
        import torch
        if use_gpu and torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def visual_disk(disk_id: int, emit, ctl) -> None:
    from PIL import Image
    import numpy as np

    con = db.catalog()
    thc = db.thumbs()
    vc = db.vectors()
    rows = con.execute("SELECT id, nthumbs FROM files WHERE disk_id=? AND nthumbs>0 AND emb_state=0 "
                       f"AND kind IN ({VISUAL_KINDS_SQL})", (disk_id,)).fetchall()
    total = len(rows)
    emit({"ev": "phase", "phase": 1, "label": "calculando huellas visuales de las miniaturas", "total": total})
    if not total:
        emit({"ev": "done"})
        return
    from sentence_transformers import SentenceTransformer
    # CPU por prudencia y estabilidad: con 8 núcleos o más tarda pocos minutos por disco
    dev = "cpu"
    model = SentenceTransformer(str(paths.CLIP_IMAGE_MODEL), device=dev)
    emit({"ev": "log", "msg": f"CLIP en {dev}"})
    B = 48
    t0 = time.time()
    done = 0
    skipped = 0
    for i in range(0, total, B):
        ctl.wait()
        if ctl.stop:
            emit({"ev": "stopped"})
            return
        chunk = rows[i:i + B]
        imgs, keys = [], []
        ids = [r["id"] for r in chunk]
        for fid, k, data in thc.execute(
                f"SELECT file_id, idx, data FROM thumbs WHERE file_id IN ({','.join('?' * len(ids))})", ids):
            if data:
                try:
                    imgs.append(Image.open(io.BytesIO(data)).convert("RGB"))
                    keys.append((fid, k))
                except Exception:
                    pass
        vecs = model.encode(imgs, batch_size=64, convert_to_numpy=True, normalize_embeddings=True,
                            show_progress_bar=False) if imgs else []
        stored = set()
        with db.Tx(vc):
            for (fid, k), v in zip(keys, vecs):
                vc.execute("INSERT OR REPLACE INTO emb(file_id, idx, vec) VALUES(?,?,?)",
                           (fid, k, v.astype(np.float16).tobytes()))
                stored.add(fid)
        with db.Tx(con):
            for r in chunk:
                if r["id"] in stored:
                    con.execute("UPDATE files SET emb_state=1 WHERE id=?", (r["id"],))
        skipped += len(chunk) - len(stored)
        done += len(chunk)
        el = time.time() - t0
        rate = done / el if el else 0
        emit({"ev": "progress", "done": done, "total": total, "eta": (total - done) / rate if rate else None})
    if skipped:
        emit({"ev": "log", "msg": f"{skipped} ficheros sin miniaturas legibles: sus huellas visuales quedan pendientes"})
    emit({"ev": "done"})


def visual_server(emit) -> None:
    """Proceso residente: carga las huellas visuales y responde consultas de texto."""
    import numpy as np
    from .visual_index import VisualIndex, VisualUnavailable

    index = VisualIndex()

    def load() -> int:
        try:
            index.load()
            index.warm()
        except VisualUnavailable as ex:
            emit({"ev": "log", "msg": str(ex)})
            return 0
        return len(index)

    available = load()
    emit({"ev": "ready", "n": available})
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except Exception:
            continue
        if req.get("reload"):
            available = load()
            emit({"ev": "reloaded", "n": available})
            continue
        q = req.get("q", "")
        rid = req.get("id")
        if not available or not q:
            emit({"ev": "result", "id": rid, "ids": []})
            continue
        scores = index.scores(q)
        # máximo por fichero (varios fotogramas por clip)
        order = np.argsort(-scores)
        best: dict[int, float] = {}
        for k in order[:20000]:
            fid = int(index.file_ids[k])
            if fid not in best:
                best[fid] = float(scores[k])
            if len(best) >= 1500:
                break
        if best:
            top = max(best.values())
            # umbral relativo: lo que se parezca razonablemente a la mejor coincidencia
            cut = max(top - 0.045, 0.18)
            ids = [f for f, s in sorted(best.items(), key=lambda x: -x[1]) if s >= cut][:400]
        else:
            ids = []
        emit({"ev": "result", "id": rid, "ids": ids})
