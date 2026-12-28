"""Trabajos, IA, componentes, estado y lanzador: casos límite. Sin red ni ventanas."""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest import mock

import numpy as np
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core import ai, componentes, db
from diogenes.core.library import Library
from diogenes.core.scanner import Control
from diogenes.gui import jobs as jobs_mod
from diogenes.gui import state as state_module
from diogenes.gui.jobs import FAILED_COMPONENTS, Job, JobManager
from diogenes.gui.visual_client import VisualClient
from diogenes.workers import run

app = QApplication.instance() or QApplication([])


class Recorder:
    def __init__(self):
        self.events = []

    def __call__(self, event):
        self.events.append(event)


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)

    def disconnect(self):
        self.slots = []


class FakeQProcess:
    procs: list["FakeQProcess"] = []

    class ProcessChannelMode:
        SeparateChannels = 0

    def __init__(self, parent=None):
        self.readyReadStandardOutput = FakeSignal()
        self.readyReadStandardError = FakeSignal()
        self.finished = FakeSignal()
        self.errorOccurred = FakeSignal()
        self.args = []
        self.started = False
        type(self).procs.append(self)

    @staticmethod
    def nullDevice():
        return ""

    def setProgram(self, program):
        self.program = program

    def setArguments(self, args):
        self.args = list(args)

    def setWorkingDirectory(self, path):
        self.cwd = path

    def setProcessEnvironment(self, env):
        self.env = env

    def setProcessChannelMode(self, mode):
        self.mode = mode

    def setStandardInputFile(self, path):
        self.stdin = path

    def errorString(self):
        return "programa no encontrado"

    def start(self):
        self.started = True


class JobsRevisionTest(unittest.TestCase):
    FAILED = FAILED_COMPONENTS

    def make_manager(self, max_parallel: int = 1, letter=lambda did: "D:\\", lib=None):
        state = NS(settings={"max_parallel": max_parallel, "scan_threads": 3}, letter=letter,
                   backup_root=lambda bid: "H:\\", catalog_changed=mock.Mock(), files_changed=mock.Mock(),
                   lib=lib)
        started: list[Job] = []

        def fake_start(manager, job):
            started.append(job)
            job.state = "activo"

        patcher = mock.patch.object(JobManager, "_start", new=fake_start)
        patcher.start()
        self.addCleanup(patcher.stop)
        return JobManager(state), started

    # 1 ------------------------------------------------------------------
    def test_trabajo_con_componentes_que_faltan_no_arranca_sin_components_failed(self):
        mgr, started = self.make_manager()
        with mock.patch.object(componentes, "missing", return_value=["whisper"]), \
                mock.patch.object(mgr, "_request_components"):
            job = mgr.add("whisper", 1, "D")
        self.assertEqual(started, [])
        self.assertEqual(job.state, "en cola")
        self.assertFalse(mgr._components_failed)

    def test_preparar_no_desbloquea_otros_trabajos(self):
        mgr, started = self.make_manager(max_parallel=2)
        passages = Job(1, "passages", 0, "todo el catálogo", state="en cola", message=self.FAILED)
        scan = Job(2, "scan", 1, "D", state="en cola", message=self.FAILED)
        mgr.jobs = [passages, scan]
        mgr._components_failed = True
        missing_now = {"phrases": ["phrases"], "all": ["whisper"], "scan": ["ffmpeg"]}

        def missing(feature="all"):
            if feature == "phrases":
                return list(missing_now["phrases"])
            if feature == "scan":
                return list(missing_now["scan"])
            return [c for c in missing_now["all"] if c in componentes.FEATURES[feature]]

        with mock.patch.object(componentes, "missing", side_effect=missing):
            returned = mgr.prepare_passages()
            self.assertIs(returned, passages)
            comp = next(j for j in mgr.jobs if j.kind == "componentes")
            self.assertEqual(comp.feature, "phrases")
            self.assertEqual(started, [comp])
            self.assertEqual(scan.state, "en cola")
            missing_now["phrases"] = []
            missing_now["all"] = []
            mgr._on_line(comp, '{"ev": "done"}')
            self.assertIn(passages, started)
            self.assertNotIn(scan, started)
            self.assertEqual(scan.state, "en cola")

    # 2 ------------------------------------------------------------------
    def test_lista_larga_de_ids_va_por_fichero_temporal_en_data(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name) / "data"
        data.mkdir()
        with mock.patch.object(paths, "DATA", data):
            mgr = JobManager(NS(settings={"max_parallel": 1, "scan_threads": 3}, letter=lambda did: "D:\\"))
            job = Job(1, "whisper", 1, "D", files=list(range(1, 1500)), root="D:\\")
            FakeQProcess.procs.clear()
            with mock.patch.object(jobs_mod, "QProcess", FakeQProcess):
                mgr._start(job)
            proc = FakeQProcess.procs[-1]
            self.assertIn("--files-file", proc.args)
            self.assertNotIn("--files", proc.args)
            path = Path(proc.args[proc.args.index("--files-file") + 1])
            self.assertEqual(path.parent, data / "tmp")
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_text(encoding="utf-8"), ",".join(map(str, job.files)))
            path.unlink()

    def test_worker_lee_el_fichero_de_ids_y_lo_borra_aunque_falle(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "ids.txt"
        path.write_text("1,2\n3 4", encoding="utf-8")
        with mock.patch.object(run, "_control_poller"), \
                mock.patch("diogenes.core.locks.DiskLock") as lock, \
                mock.patch.object(ai, "whisper_disk") as whisper:
            lock.return_value.acquire.return_value = True
            code = run.main(["whisper", "--disk", "1", "--root", "D:\\", "--files-file", str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(list(whisper.call_args.args[4]), [1, 2, 3, 4])
        self.assertFalse(path.exists())

        path.write_text("5,6", encoding="utf-8")
        events = Recorder()
        with mock.patch.object(run, "_control_poller"), \
                mock.patch.object(run, "emit", side_effect=events), \
                mock.patch("diogenes.core.locks.DiskLock") as lock, \
                mock.patch.object(ai, "whisper_disk", side_effect=RuntimeError("fallo")):
            lock.return_value.acquire.return_value = True
            code = run.main(["whisper", "--disk", "1", "--root", "D:\\", "--files-file", str(path)])
        self.assertEqual(code, 1)
        self.assertEqual(events.events[0]["ev"], "error")
        self.assertFalse(path.exists())

    def test_error_al_arrancar_deja_el_trabajo_en_error_y_la_cola_sigue(self):
        state = NS(settings={"max_parallel": 1, "scan_threads": 3}, letter=lambda did: "D:\\",
                   backup_root=lambda bid: "H:\\", catalog_changed=mock.Mock(), files_changed=mock.Mock())
        mgr = JobManager(state)
        FakeQProcess.procs.clear()
        with mock.patch.object(componentes, "missing", return_value=[]), \
                mock.patch.object(jobs_mod, "QProcess", FakeQProcess):
            first = mgr.add("whisper", 1, "D")
            second = mgr.add("scan", 2, "E")
            self.assertEqual(first.state, "activo")
            self.assertEqual(second.state, "en cola")
            proc = FakeQProcess.procs[0]
            proc.errorOccurred.emit(QProcess.ProcessError.FailedToStart)
        self.assertEqual(first.state, "error")
        self.assertIn("No se pudo arrancar", first.message)
        self.assertEqual(second.state, "activo")
        self.assertEqual(len(FakeQProcess.procs), 2)

    # 6 ------------------------------------------------------------------
    def test_reintentar_usa_la_feature_del_trabajo_fallido(self):
        mgr, _started = self.make_manager()
        failed = Job(1, "componentes", 0, "programa", state="activo", feature="phrases")
        mgr.jobs.append(failed)
        mgr._on_line(failed, '{"ev": "error", "msg": "sin red"}')
        with mock.patch.object(componentes, "missing", return_value=[]):
            retry = mgr.retry_components()
        self.assertIsNotNone(retry)
        self.assertIsNot(retry, failed)
        self.assertEqual(retry.feature, "phrases")

    # 7 ------------------------------------------------------------------
    def test_pausar_componentes_no_envia_orden(self):
        mgr, _started = self.make_manager()
        sent = []
        with mock.patch.object(mgr, "_send", side_effect=lambda j, cmd: sent.append((j, cmd))):
            comp = Job(1, "componentes", 0, "programa", state="activo")
            mgr.pause(comp)
            self.assertEqual(sent, [])
            other = Job(2, "scan", 1, "D", state="activo")
            mgr.pause(other)
            self.assertEqual(sent, [(other, "pause")])

    # 9 ------------------------------------------------------------------
    def test_resumen_de_verify_y_copy_incluye_fallidos(self):
        mgr, _started = self.make_manager()
        verify = Job(1, "mirror-verify", 1, "A", backup_id=2)
        mgr._on_line(verify, json.dumps({"ev": "mirror", "kind": "verify", "checked": 5, "repaired": 2,
                                         "failed": 3}))
        self.assertIn("3 fallidos", verify.message)
        copy = Job(2, "mirror-copy", 1, "A", backup_id=2)
        mgr._on_line(copy, json.dumps({"ev": "mirror", "kind": "copy", "copied": 3, "copied_bytes": 2048,
                                       "retired": 1, "failed": 2}))
        self.assertIn("2 fallidos", copy.message)

    def test_has_disk_incluye_cola_pausa_y_copias(self):
        lib = NS(backups=lambda did: [{"id": 5}] if did == 1 else [])
        mgr, _started = self.make_manager(lib=lib)
        mgr.jobs = [Job(1, "scan", 1, "A", state="hecho"),
                    Job(2, "mirror-copy", 2, "B", state="pausado", backup_id=5)]
        self.assertTrue(mgr.has_disk(1))  # la copia 5 es del disco 1
        self.assertTrue(mgr.has_disk(2))
        self.assertFalse(mgr.has_disk(7))
        mgr.jobs.append(Job(3, "whisper", 9, "Z", state="en cola"))
        self.assertTrue(mgr.has_disk(9))
        mgr.jobs[-1].state = "error"
        self.assertFalse(mgr.has_disk(9))
        self.assertFalse(mgr.has_disk(5), "5 es una copia, no un disco")


class AiRevisionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        data = self.base / "data"
        data.mkdir()
        models = self.base / "models"
        (models / "whisper").mkdir(parents=True)
        (models / "whisper" / "model.bin").write_bytes(b"x")
        self.whisper_model = models / "whisper"
        self.clip_model = models / "clip-image"
        patches = {
            "DATA": data,
            "TMP": data / "tmp",
            "CATALOG_DB": data / "catalog.db",
            "THUMBS_DB": data / "thumbs.db",
            "VECTORS_DB": data / "vectors.db",
            "SETTINGS": data / "settings.json",
            "WHISPER_MODEL": self.whisper_model,
            "CLIP_IMAGE_MODEL": self.clip_model,
        }
        for name, value in patches.items():
            p = mock.patch.object(paths, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.cat = db.catalog()
        self.addCleanup(self.cat.close)
        self.cat.execute("INSERT INTO disks(id, name, uuid, serial) VALUES(1, 'D1', 'u1', 's1')")
        self.cat.execute("INSERT INTO disks(id, name, uuid, serial) VALUES(2, 'D2', 'u2', 's2')")

    def add_file(self, disk_id: int, fid: int, **fields):
        cols = {"id": fid, "disk_id": disk_id, "name": f"{fid}.mp4", "path": f"{fid}.mp4",
                "kind": "video", "ext": "mp4", "duration": 10}
        cols.update(fields)
        names = ", ".join(cols)
        self.cat.execute(f"INSERT INTO files({names}) VALUES({','.join('?' * len(cols))})", list(cols.values()))

    def fake_diskroot(self):
        class FakeDiskRoot:
            def __init__(self, root, disk_row, emit, ctl):
                self.root = root
                self.emit = emit

            def ok(self):
                return True

            def wait(self):
                return True

        patcher = mock.patch("diogenes.core.reconnect.DiskRoot", FakeDiskRoot)
        patcher.start()
        self.addCleanup(patcher.stop)

    def whisper_env(self, model, load_whisper=None, use_gpu=False):
        self.fake_diskroot()
        settings = {"use_gpu": use_gpu, "whisper_lang": "es"}
        patches = [
            mock.patch.object(ai, "Settings", return_value=settings),
            mock.patch.object(ai, "load_audio", return_value=np.ones(16000, dtype=np.float32)),
            mock.patch.object(ai, "load_whisper", load_whisper or (lambda use, emit: model)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    # 3 ------------------------------------------------------------------
    def test_whisper_filtra_por_disk_id(self):
        self.add_file(1, 1)
        self.add_file(2, 2)
        model = self.fake_model([NS(text="uno dos tres", start=0.0, end=1.0, no_speech_prob=0.0, avg_logprob=0.0)])
        self.whisper_env(model)
        ai.whisper_disk(1, "D:\\", Recorder(), Control(), only_ids=[1, 2])
        rows = {r["id"]: (r["tr_state"], r["disk_id"]) for r in self.cat.execute("SELECT id, tr_state, disk_id FROM files")}
        self.assertEqual(rows[1][0], 1)
        self.assertEqual(rows[2][0], 0)
        self.assertEqual(self.cat.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0], 1)

    def test_whisper_actualiza_transcript_con_on_conflict(self):
        self.add_file(1, 1, tr_state=0)
        self.cat.execute("INSERT INTO transcripts(file_id, lang, text, segments, created) VALUES(1,'es','vieja',"
                         "'[]','2020-01-01')")
        seg = NS(text="texto nuevo completo", start=0.0, end=1.0, no_speech_prob=0.0, avg_logprob=0.0)
        self.whisper_env(self.fake_model([seg]))
        ai.whisper_disk(1, "D:\\", Recorder(), Control(), only_ids=[1])
        rows = self.cat.execute("SELECT text FROM transcripts WHERE file_id=1").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "texto nuevo completo")
        self.assertEqual(self.cat.execute("SELECT text FROM transcripts_fts WHERE rowid=1").fetchone()[0],
                         "texto nuevo completo")

    def test_ffmpeg_con_returncode_distinto_de_cero_falla(self):
        done = NS(returncode=1, stdout=b"audio parcial", stderr=b"error de ffmpeg")
        with mock.patch("subprocess.run", return_value=done):
            with self.assertRaisesRegex(RuntimeError, "error de ffmpeg"):
                ai.load_audio("a.mp4")

    def test_whisper_cuda_sin_memoria_prueba_cpu_y_guarda(self):
        self.add_file(1, 1)
        seg = NS(text="uno dos tres", start=0.0, end=1.0, no_speech_prob=0.0, avg_logprob=0.0)
        gpu = self.fake_model([RuntimeError("CUDA out of memory. Tried to allocate")])
        cpu = self.fake_model([seg])
        calls = []

        def load(use_gpu, emit):
            calls.append(use_gpu)
            return gpu if use_gpu else cpu

        self.whisper_env(gpu, load_whisper=load, use_gpu=True)
        events = Recorder()
        ai.whisper_disk(1, "D:\\", events, Control(), only_ids=[1])
        self.assertEqual(calls, [True, False])
        self.assertEqual(self.cat.execute("SELECT tr_state FROM files WHERE id=1").fetchone()[0], 1)
        self.assertTrue(any(e["ev"] == "log" and "CPU" in e.get("msg", "") for e in events.events))

    def test_whisper_fallo_general_aborta_sin_marcar_clips(self):
        self.add_file(1, 1)
        self.add_file(1, 2)
        self.add_file(1, 3)
        model = self.fake_model([RuntimeError("modelo roto")] * 3)
        self.whisper_env(model)
        events = Recorder()
        ai.whisper_disk(1, "D:\\", events, Control(), only_ids=[1, 2, 3])
        self.assertTrue(any(e["ev"] == "error" for e in events.events))
        self.assertEqual(self.cat.execute("SELECT COUNT(*) FROM files WHERE tr_state=3").fetchone()[0], 0)
        self.assertEqual(self.cat.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0], 0)

    def test_whisper_un_clip_raro_no_detiene_los_demas(self):
        self.add_file(1, 1)
        self.add_file(1, 2)
        seg = NS(text="uno dos tres", start=0.0, end=1.0, no_speech_prob=0.0, avg_logprob=0.0)
        good = self.fake_model([seg]).transcribe
        model = mock.Mock()
        model.transcribe.side_effect = [ValueError("clip raro"), good(None)]
        self.whisper_env(model)
        events = Recorder()
        ai.whisper_disk(1, "D:\\", events, Control(), only_ids=[1, 2])
        states = [r[0] for r in self.cat.execute("SELECT tr_state FROM files ORDER BY id")]
        self.assertEqual(states, [3, 1])
        self.assertFalse(any(e["ev"] == "error" for e in events.events))

    def test_whisper_modelo_que_no_carga_aborta_sin_marcar(self):
        self.add_file(1, 1)
        self.whisper_env(None, load_whisper=mock.Mock(side_effect=RuntimeError("no carga")))
        events = Recorder()
        ai.whisper_disk(1, "D:\\", events, Control(), only_ids=[1])
        self.assertTrue(any(e["ev"] == "error" for e in events.events))
        self.assertEqual(self.cat.execute("SELECT tr_state FROM files WHERE id=1").fetchone()[0], 0)

    # 4 ------------------------------------------------------------------
    def test_visual_solo_marca_emb_state_con_vector_y_registra_el_resto(self):
        self.add_file(1, 1, kind="video", nthumbs=1, emb_state=0)
        self.add_file(1, 2, kind="video", nthumbs=1, emb_state=0)
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), (255, 0, 0)).save(buf, format="PNG")
        thumbs = db.thumbs()
        self.addCleanup(thumbs.close)
        thumbs.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(1, 0, ?)", (buf.getvalue(),))
        thumbs.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(2, 0, ?)", (b"no es imagen",))

        class FakeModel:
            def encode(self, imgs, **kwargs):
                return np.ones((len(imgs), 4), dtype=np.float32)

        module = ModuleType("sentence_transformers")
        module.SentenceTransformer = lambda path, device=None: FakeModel()
        events = Recorder()
        with mock.patch.dict(sys.modules, {"sentence_transformers": module}), \
                mock.patch.object(ai, "Settings", side_effect=AssertionError("visual_disk no usa Settings")):
            ai.visual_disk(1, events, Control())
        states = {r["id"]: r["emb_state"] for r in self.cat.execute("SELECT id, emb_state FROM files")}
        self.assertEqual(states, {1: 1, 2: 0})
        vc = db.vectors()
        self.addCleanup(vc.close)
        self.assertEqual({r[0] for r in vc.execute("SELECT file_id FROM emb")}, {1})
        self.assertTrue(any(e["ev"] == "log" and "1 ficheros" in e.get("msg", "") for e in events.events))

    def fake_model(self, outcomes):
        class FakeModel:
            def __init__(self, items):
                self.items = list(items)

            def transcribe(self, audio, **kwargs):
                outcome = self.items.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                def gen():
                    yield outcome
                return gen(), NS(language="es")

        return FakeModel(outcomes)


class ComponentesRevisionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def zip_file(self, name: str, members: dict[str, bytes]) -> tuple[Path, str]:
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for rel, data in members.items():
                archive.writestr(rel, data)
        import hashlib
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_ffmpeg_part_lleva_sha_y_exige_ffprobe(self):
        source, sha = self.zip_file("ok.zip", {"bin/ffmpeg.exe": b"FF", "bin/ffprobe.exe": b"FP"})
        seen = {}

        class ZipHttp:
            def download(self, url, dest, progress, ctl=None):
                seen["part"] = Path(str(dest) + ".part").name
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)

        with mock.patch.object(componentes, "resolve_ffmpeg", return_value=("http://u/f.zip", sha)):
            componentes.install("ffmpeg", Recorder(), Control(), componentes.load_config(), self.root,
                                http=ZipHttp())
        self.assertIn(sha, seen["part"])
        self.assertTrue((self.root / "bin" / "ffprobe.exe").is_file())

        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        root2 = Path(tmp2.name)
        bad, bad_sha = self.zip_file("bad.zip", {"bin/ffmpeg.exe": b"FF"})
        source = bad
        with mock.patch.object(componentes, "resolve_ffmpeg", return_value=("http://u/f.zip", bad_sha)):
            with self.assertRaisesRegex(componentes.ComponentError, "ffprobe"):
                componentes.install("ffmpeg", Recorder(), Control(), componentes.load_config(), root2,
                                    http=ZipHttp())
        self.assertFalse((root2 / "bin" / "ffmpeg.exe").exists())

    def test_ia_usa_no_cache_dir_y_huella_propia(self):
        (self.root / "requirements").mkdir()
        (self.root / "requirements" / "ia-cpu.txt").write_text("torch==2.6.0+cpu\n", encoding="utf-8")
        (self.root / "requirements" / "ia-gpu.txt").write_text("torch==2.6.0+cu124\n", encoding="utf-8")
        calls = []

        def fake_run(cmd):
            calls.append(cmd)
            return NS(returncode=0)

        with mock.patch.object(componentes, "has_nvidia", return_value=False):
            componentes.install("ia", Recorder(), Control(), componentes.load_config(), self.root,
                                http=mock.Mock(), run=fake_run)
        self.assertIn("--no-cache-dir", calls[0])
        ok = NS(returncode=0)
        with mock.patch.object(componentes.subprocess, "run", return_value=ok):
            self.assertTrue(componentes.is_ready("ia", componentes.load_config(), self.root))
            componentes._ia_marker(self.root).unlink()
            self.assertTrue(componentes.is_ready("ia", componentes.load_config(), self.root),
                            "una instalación anterior a la marca se adopta sin reinstalar")
            (self.root / "requirements" / "ia-cpu.txt").write_text("torch==9.9.9\n", encoding="utf-8")
            self.assertFalse(componentes.is_ready("ia", componentes.load_config(), self.root))

    def test_runtime_error_de_hf_xet_pasa_al_espejo(self):
        cfg = componentes.load_config()
        spec = cfg["models"]["clip-text"]
        siblings = [NS(rfilename="modules.json", size=4, lfs=None),
                    NS(rfilename="config.json", size=3, lfs=None),
                    NS(rfilename="model.safetensors", size=7, lfs=None),
                    NS(rfilename="tokenizer.json", size=3, lfs=None)]
        files = {"modules.json": b"mods", "config.json": b"cfg", "model.safetensors": b"weights",
                 "tokenizer.json": b"tok"}
        endpoints = []

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                endpoints.append(self.endpoint)
                if self.endpoint == "https://huggingface.co":
                    raise RuntimeError("hf_xet: fallo de red")
                return NS(sha="deadbeef", siblings=siblings)

        def fake_download(repo_id, filename, *, revision=None, local_dir=None, endpoint=None, **kw):
            path = Path(local_dir) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[filename])
            return str(path)

        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", fake_download):
            componentes.install("clip-text", Recorder(), Control(), cfg, self.root, http=mock.Mock())
        self.assertEqual(endpoints, ["https://huggingface.co", "https://hf-mirror.com"])
        self.assertTrue((self.root / "models" / "clip-text" / "model.safetensors").is_file())

    def test_detener_corta_la_descarga_en_curso(self):
        cfg = componentes.load_config()
        siblings = [NS(rfilename="config.json", size=3, lfs=None)]
        release = threading.Event()

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                return NS(sha="deadbeef", siblings=siblings)

        def slow_download(repo_id, filename, *, revision=None, local_dir=None, endpoint=None, **kw):
            ctl.stop = True
            release.wait(5)
            return str(Path(local_dir) / filename)

        ctl = Control()
        start = time.time()
        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", slow_download):
            with self.assertRaisesRegex(componentes.ComponentError, "parado"):
                componentes.install("clip-text", Recorder(), ctl, cfg, self.root, http=mock.Mock())
        elapsed = time.time() - start
        release.set()
        self.assertLess(elapsed, 1.5)

    def test_http_no_empieza_si_ya_esta_detenido(self):
        ctl = Control()
        ctl.stop = True
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(componentes.ComponentError, "parado"):
                componentes.Http("x", retries=0).download("http://x/a", self.root / "a", lambda d, t: None, ctl)
        urlopen.assert_not_called()


class VisualClientRevisionTest(unittest.TestCase):
    class FakeProc:
        def __init__(self, data: bytes):
            self.data = data

        def readAllStandardOutput(self):
            data, self.data = self.data, b""
            return data

    def test_error_del_servidor_emite_mensaje_y_no_llama_con_vacio(self):
        client = VisualClient(NS())
        errors = []
        client.error.connect(errors.append)
        cb = mock.Mock()
        client.callbacks[7] = cb
        client.queue.append((8, "playa"))
        client.proc = self.FakeProc(b'{"ev": "error", "msg": "no hay modelo"}\n')
        with mock.patch("diogenes.gui.visual_client.QProcess"):
            client._read()
        self.assertEqual(errors, ["no hay modelo"])
        cb.assert_not_called()
        self.assertEqual(client.callbacks, {})

    def test_muerte_inesperada_emite_error(self):
        client = VisualClient(NS())
        errors = []
        client.error.connect(errors.append)
        cb = mock.Mock()
        client.callbacks[1] = cb
        client._died()
        self.assertEqual(len(errors), 1)
        self.assertIn("servidor", errors[0])
        cb.assert_not_called()


class StateRevisionTest(unittest.TestCase):
    def test_firma_solo_se_guarda_tras_exito(self):
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.executescript(db.CATALOG_SCHEMA)
        db.migrate_catalog(con)
        self.addCleanup(con.close)
        lib = Library.__new__(Library)
        lib.con = con
        with mock.patch.object(state_module, "Library", return_value=lib), \
                mock.patch.object(state_module, "Settings", return_value=NS(data={"max_parallel": 1})), \
                mock.patch.object(state_module.drives, "quick_signature", return_value=("firma",)), \
                mock.patch.object(state_module.drives, "list_volumes",
                                  side_effect=[RuntimeError("fallo"), []]) as list_volumes:
            state = state_module.AppState()
            self.addCleanup(state.timer.stop)
            state.poll()
            state.poll()
            self.assertEqual(list_volumes.call_count, 2)
            state.poll()
            self.assertEqual(list_volumes.call_count, 2)


class LauncherRevisionTest(unittest.TestCase):
    def test_launcher_cumple_sus_garantias(self):
        root = Path(__file__).resolve().parents[2]
        text = (root / "launcher" / "Launcher.cs").read_text(encoding="utf-8")
        self.assertIn("-m pip --version", text)
        self.assertIn("InactivitySeconds = 60", text)
        self.assertIn("ControlBox = true", text)
        self.assertIn("--no-cache-dir", text)
        self.assertIn("IsDiskFull", text)
        self.assertIn("HasLibraries", text)
        self.assertIn("Se abrirá con las librerías ya instaladas", text)


if __name__ == "__main__":
    unittest.main()
