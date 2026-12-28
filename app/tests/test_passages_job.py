"""Trabajo de preparar la búsqueda por voz (passages_job): worker, gestor de trabajos y componentes.

Bases temporales, sin red y sin abrir ventanas; el codificador es falso.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core import componentes, db, meaning, passages
from diogenes.core.library import Library
from diogenes.gui import jobs as jobs_mod
from diogenes.gui.jobs import KIND_LABEL, Job, JobManager
from diogenes.workers import run

app = QApplication.instance() or QApplication([])

OFFLINE = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")


class Ctl:
    """Control mínimo para los trabajos: sin pausa y con parada opcional."""

    def __init__(self, stop: bool = False):
        self.stop = stop

    def wait(self):
        pass


class TempData(unittest.TestCase):
    """Aísla data/, los modelos y los ajustes en una carpeta temporal."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        data = self.base / "data"
        data.mkdir()
        changed = {
            "DATA": data,
            "TMP": data / "tmp",
            "BACKUPS": data / "backups",
            "CATALOG_DB": data / "catalog.db",
            "THUMBS_DB": data / "thumbs.db",
            "VECTORS_DB": data / "vectors.db",
            "PASSAGES_DB": data / "passages.db",
            "SETTINGS": data / "settings.json",
            "MODELS": self.base / "models",
            "PHRASE_MODEL": self.base / "models" / "phrases",
        }
        for name, value in changed.items():
            patch = mock.patch.object(paths, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.env_saved = {k: os.environ.get(k) for k in OFFLINE}
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self.env_saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_catalog(self, transcripts: bool = True) -> tuple[int, int]:
        con = sqlite3.connect(str(paths.CATALOG_DB))
        con.executescript(db.CATALOG_SCHEMA)
        did = con.execute(
            "INSERT INTO disks(name, serial, uuid) VALUES('Disco A', 'SERIAL-A', 'uuid-a')").lastrowid
        fid = con.execute(
            "INSERT INTO files(id, disk_id, name, path, kind, ext, duration) "
            "VALUES(1, ?, 'a.mp4', 'a.mp4', 'video', 'mp4', 60)", (did,)).lastrowid
        if transcripts:
            segments = [{"start": 0.0, "end": 2.0, "text": "La primera frase de prueba"},
                        {"start": 2.0, "end": 4.0, "text": "y la segunda frase"}]
            text = " ".join(s["text"] for s in segments)
            con.execute(
                "INSERT INTO transcripts(file_id, lang, text, segments, created) VALUES(?,?,?,?,?)",
                (fid, "es", text, json.dumps(segments, ensure_ascii=False), "2026-01-01T00:00:00"))
        con.commit()
        con.close()
        return did, fid

    def run_worker(self, argv=("passages",)):
        events: list[dict] = []
        with mock.patch.object(run, "emit", side_effect=events.append), \
                mock.patch.object(run, "_control_poller"):
            code = run.main(list(argv))
        return code, events

    @staticmethod
    def wait_for(cond, timeout: float = 15.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.05)
        return cond()


class TestPassagesWorker(TempData):
    # criterio 1 ---------------------------------------------------------
    def test_sin_modelo_crea_la_base_y_termina_en_done(self):
        self.write_catalog()
        with mock.patch.object(componentes, "is_ready", return_value=False):
            code, events = self.run_worker()
        self.assertEqual(code, 0)
        self.assertEqual(events[-1], {"ev": "done"})
        self.assertTrue(paths.PASSAGES_DB.exists())
        con = sqlite3.connect(str(paths.PASSAGES_DB))
        self.addCleanup(con.close)
        rows = con.execute("SELECT file_id, text, vec FROM passages ORDER BY id").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0][2])
        self.assertIn("La primera frase de prueba", rows[0][1])

    # criterio 2 ---------------------------------------------------------
    def test_con_codificador_falso_pending_queda_a_cero(self):
        self.write_catalog()
        paths.SETTINGS.write_text(json.dumps({"use_gpu": False}), encoding="utf-8")
        devices: list[bool] = []

        def fake_device(use_gpu):
            devices.append(use_gpu)
            return "cpu"

        def fake_encoder(device):
            return lambda texts: np.ones((len(texts), 4), dtype=np.float32)

        with mock.patch.object(componentes, "is_ready", return_value=True), \
                mock.patch.object(meaning, "_device", side_effect=fake_device), \
                mock.patch.object(meaning, "_load_encoder", side_effect=fake_encoder):
            code, events = self.run_worker()
            cat = sqlite3.connect(str(paths.CATALOG_DB))
            cat.row_factory = sqlite3.Row
            self.addCleanup(cat.close)
            st = passages.status(cat)
        self.assertEqual(code, 0)
        self.assertEqual(events[-1], {"ev": "done"})
        self.assertEqual(st.pending, 0)
        self.assertTrue(st.model_ready)
        self.assertEqual(devices, [False])
        con = sqlite3.connect(str(paths.PASSAGES_DB))
        self.addCleanup(con.close)
        vectors = [r[0] for r in con.execute("SELECT vec FROM passages").fetchall()]
        self.assertTrue(vectors)
        self.assertTrue(all(v is not None for v in vectors))

    def test_parada_entre_build_y_embed_deja_pendientes_y_preparar_continua(self):
        self.write_catalog()
        real_build = passages.build

        def build_and_stop(cat, con, emit, ctl):
            done = real_build(cat, con, emit, ctl)
            ctl.stop = True
            return done

        with mock.patch.object(passages, "build", side_effect=build_and_stop), \
                mock.patch.object(meaning, "embed_pending") as embed, \
                mock.patch.object(componentes, "is_ready", return_value=True):
            code, events = self.run_worker()
        self.assertEqual(code, 0)
        self.assertEqual(events[-1], {"ev": "stopped"})
        embed.assert_not_called()
        cat = sqlite3.connect(str(paths.CATALOG_DB))
        cat.row_factory = sqlite3.Row
        self.addCleanup(cat.close)
        with mock.patch.object(componentes, "is_ready", return_value=False):
            self.assertEqual(passages.status(cat).pending, 1)
        # «preparar» continúa: una segunda pasada rellena los vectores que faltan
        def fake_encoder(device):
            return lambda texts: np.ones((len(texts), 4), dtype=np.float32)

        with mock.patch.object(componentes, "is_ready", return_value=True), \
                mock.patch.object(meaning, "_device", return_value="cpu"), \
                mock.patch.object(meaning, "_load_encoder", side_effect=fake_encoder):
            code, events = self.run_worker()
            self.assertEqual(code, 0)
            self.assertEqual(events[-1], {"ev": "done"})
            self.assertEqual(passages.status(cat).pending, 0)

    def test_error_del_trabajo_sale_como_evento_error(self):
        self.write_catalog()
        with mock.patch.object(passages, "build", side_effect=RuntimeError("fallo simulado")), \
                mock.patch.object(componentes, "is_ready", return_value=False):
            code, events = self.run_worker()
        self.assertEqual(code, 1)
        errors = [e for e in events if e.get("ev") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("fallo simulado", errors[0]["msg"])

    # criterio 5 ---------------------------------------------------------
    def test_worker_pausa_reanuda_y_termina(self):
        self.write_catalog()
        started = threading.Event()
        proceed = threading.Event()
        continued = threading.Event()

        def fake_build(cat, con, emit, ctl):
            started.set()
            proceed.wait(15)
            ctl.wait()
            if not ctl.stop:
                continued.set()
            return 0

        events: list[dict] = []
        result: dict[str, int] = {}

        def worker():
            result["code"] = run.main(["passages"])

        with mock.patch.object(passages, "build", side_effect=fake_build), \
                mock.patch.object(componentes, "is_ready", return_value=False), \
                mock.patch.object(run, "emit", side_effect=events.append):
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            self.assertTrue(started.wait(15))
            ctl_path = run.control_path(os.getpid())
            with open(ctl_path, "a", encoding="utf-8") as f:
                f.write("pause\n")
            self.assertTrue(self.wait_for(lambda: any(e.get("ev") == "paused" for e in events)))
            proceed.set()
            self.assertFalse(continued.wait(0.4))
            with open(ctl_path, "a", encoding="utf-8") as f:
                f.write("resume\n")
            self.assertTrue(self.wait_for(lambda: any(e.get("ev") == "resumed" for e in events)))
            self.assertTrue(continued.wait(15))
            with open(ctl_path, "a", encoding="utf-8") as f:
                f.write("stop\n")
            thread.join(5)
            self.assertTrue(self.wait_for(lambda: not ctl_path.exists()))
        self.assertFalse(thread.is_alive())
        self.assertEqual(result.get("code"), 0)
        kinds = [e.get("ev") for e in events]
        self.assertIn("paused", kinds)
        self.assertIn("resumed", kinds)
        self.assertIn("done", kinds)
        self.assertNotIn("stopped", kinds)


class FakeSignal:
    def connect(self, slot):
        self.slot = slot


class FakeQProcess:
    """Sustituye a QProcess para capturar los argumentos sin lanzar ningún proceso."""

    last_args: list[str] | None = None

    class ProcessChannelMode:
        SeparateChannels = 0

    def __init__(self, parent=None):
        self.readyReadStandardOutput = FakeSignal()
        self.readyReadStandardError = FakeSignal()
        self.finished = FakeSignal()

    @staticmethod
    def nullDevice():
        return ""

    def setProgram(self, program):
        self.program = program

    def setArguments(self, args):
        type(self).last_args = list(args)

    def setWorkingDirectory(self, path):
        self.cwd = path

    def setProcessEnvironment(self, env):
        self.env = env

    def setProcessChannelMode(self, mode):
        self.mode = mode

    def setStandardInputFile(self, path):
        self.stdin = path

    def start(self):
        self.started = True


class ManagerBase(TempData):
    def make_manager(self, max_parallel: int = 1, letter: str | None = "D:\\"):
        state = SimpleNamespace(settings={"max_parallel": max_parallel}, letter=lambda did: letter)
        started: list[str] = []

        def fake_start(manager, j):
            started.append(j.kind)
            j.state = "activo"

        patcher = mock.patch.object(JobManager, "_start", new=fake_start)
        patcher.start()
        self.addCleanup(patcher.stop)
        return JobManager(state), started


class TestInterfazYPreparar(ManagerBase):
    def test_etiqueta_gpu_y_titulo(self):
        self.assertEqual(KIND_LABEL["passages"], "preparar búsqueda por voz")
        job = Job(1, "passages", 0, "todo el catálogo")
        self.assertTrue(job.gpu)
        self.assertIn("preparar búsqueda por voz", job.title)

    def test_preparar_sin_modelo_encola_componentes_con_feature_phrases(self):
        mgr, started = self.make_manager(max_parallel=1)
        with mock.patch.object(componentes, "missing", return_value=["ia", "phrases"]):
            job = mgr.add("passages", 0, "todo el catálogo")
        comps = [j for j in mgr.jobs if j.kind == "componentes"]
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0].feature, "phrases")
        self.assertEqual(started, ["componentes"])
        self.assertEqual(job.state, "en cola")
        self.assertEqual(job.message, "esperando a que se descarguen los componentes")

    def test_start_de_componentes_pasa_feature_y_passages_va_sin_disk(self):
        state = SimpleNamespace(settings={"max_parallel": 1, "scan_threads": 3}, letter=lambda did: None)
        mgr = JobManager(state)
        with mock.patch.object(componentes, "missing", return_value=["ia", "phrases"]), \
                mock.patch.object(jobs_mod, "QProcess", FakeQProcess):
            mgr.add("passages", 0, "todo el catálogo")
        self.assertEqual(FakeQProcess.last_args,
                         ["-u", "-m", "diogenes", "worker", "componentes", "--feature", "phrases"])
        state2 = SimpleNamespace(settings={"max_parallel": 1, "scan_threads": 3}, letter=lambda did: None)
        mgr2 = JobManager(state2)
        FakeQProcess.last_args = None
        with mock.patch.object(componentes, "missing", return_value=[]), \
                mock.patch.object(jobs_mod, "QProcess", FakeQProcess):
            mgr2.add("passages", 0, "todo el catálogo")
        self.assertEqual(FakeQProcess.last_args, ["-u", "-m", "diogenes", "worker", "passages"])


class TestWhisperYPassages(ManagerBase):
    # criterio 3 ---------------------------------------------------------
    def test_fin_de_whisper_con_passages_db_encola_uno_aunque_acaben_dos(self):
        paths.PASSAGES_DB.write_bytes(b"")
        mgr, _ = self.make_manager(max_parallel=1)
        with mock.patch.object(componentes, "missing", return_value=[]):
            w1 = mgr.add("whisper", 1, "Disco 1")
            w2 = mgr.add("whisper", 2, "Disco 2")
            mgr._on_line(w1, '{"ev": "done"}')
            mgr._on_line(w2, '{"ev": "done"}')
        passages_jobs = [j for j in mgr.jobs if j.kind == "passages"]
        self.assertEqual(len(passages_jobs), 1)
        self.assertEqual(passages_jobs[0].disk_name, "todo el catálogo")

    def test_fin_de_whisper_sin_passages_db_no_encola_nada(self):
        mgr, _ = self.make_manager(max_parallel=1)
        with mock.patch.object(componentes, "missing", return_value=[]):
            w = mgr.add("whisper", 1, "Disco 1")
            mgr._on_line(w, '{"ev": "done"}')
        self.assertEqual([j for j in mgr.jobs if j.kind == "passages"], [])

    # criterio 5 ---------------------------------------------------------
    def test_pausar_reanudar_y_parar_se_envian_al_proceso(self):
        mgr, started = self.make_manager(max_parallel=1)
        with mock.patch.object(componentes, "missing", return_value=[]):
            job = mgr.add("passages", 0, "todo el catálogo")
        self.assertEqual(job.state, "activo")
        self.assertEqual(started, ["passages"])
        sent: list[str] = []
        with mock.patch.object(JobManager, "_send", side_effect=lambda j, cmd: sent.append(cmd)):
            mgr.pause(job)
            mgr.resume(job)
            mgr.stop(job)
        self.assertEqual(sent, ["pause", "resume", "stop"])

    # criterio 6 ---------------------------------------------------------
    def test_no_arranca_a_la_vez_que_un_trabajo_de_whisper(self):
        mgr, started = self.make_manager(max_parallel=2)
        with mock.patch.object(componentes, "missing", return_value=[]):
            whisper = mgr.add("whisper", 1, "Disco 1")
            job = mgr.add("passages", 0, "todo el catálogo")
        self.assertEqual(whisper.state, "activo")
        self.assertEqual(job.state, "en cola")
        self.assertNotIn("passages", started)

    def test_passages_no_necesita_disco_conectado(self):
        mgr, started = self.make_manager(max_parallel=1, letter=None)
        with mock.patch.object(componentes, "missing", return_value=[]):
            job = mgr.add("passages", 0, "todo el catálogo")
        self.assertEqual(job.state, "activo")
        self.assertEqual(started, ["passages"])


class TestComponentesFeature(TempData):
    # criterio 4 ---------------------------------------------------------
    def test_install_missing_sin_argumentos_se_comporta_como_hoy(self):
        seen_missing: list[str] = []
        installed: list[str] = []

        def fake_missing(feature="all", cfg=None, root=None):
            seen_missing.append(feature)
            return ["phrases", "whisper", "ffmpeg"]

        def fake_install(comp, emit, ctl, cfg, root, http, run):
            installed.append(comp)

        events: list[dict] = []
        with mock.patch.object(componentes, "load_config", return_value={"user_agent": "x"}), \
                mock.patch.object(componentes, "missing", side_effect=fake_missing), \
                mock.patch.object(componentes, "install", side_effect=fake_install):
            componentes.install_missing(events.append, Ctl())
        self.assertEqual(seen_missing, ["all"])
        self.assertEqual(installed, ["ffmpeg", "whisper", "phrases"])
        self.assertEqual(events, [{"ev": "done"}])

    def test_install_missing_con_feature_phrases_solo_baja_lo_que_falta_para_phrases(self):
        seen_missing: list[str] = []
        installed: list[str] = []

        def fake_missing(feature="all", cfg=None, root=None):
            seen_missing.append(feature)
            return ["ia", "phrases"] if feature == "phrases" else ["ffmpeg", "ia", "phrases"]

        def fake_install(comp, emit, ctl, cfg, root, http, run):
            installed.append(comp)

        events: list[dict] = []
        with mock.patch.object(componentes, "load_config", return_value={"user_agent": "x"}), \
                mock.patch.object(componentes, "missing", side_effect=fake_missing), \
                mock.patch.object(componentes, "install", side_effect=fake_install):
            componentes.install_missing(events.append, Ctl(), feature="phrases")
        self.assertEqual(seen_missing, ["phrases"])
        self.assertEqual(installed, ["ia", "phrases"])
        self.assertEqual(events, [{"ev": "done"}])

    def test_worker_componentes_pasa_feature_phrases(self):
        events: list[dict] = []
        with mock.patch.object(componentes, "install_missing") as install, \
                mock.patch.object(run, "emit", side_effect=events.append), \
                mock.patch.object(run, "_control_poller"):
            code = run.main(["componentes", "--feature", "phrases"])
        self.assertEqual(code, 0)
        install.assert_called_once()
        self.assertEqual(install.call_args.kwargs.get("feature"), "phrases")

    def test_worker_componentes_sin_feature_usa_all(self):
        events: list[dict] = []
        with mock.patch.object(componentes, "install_missing") as install, \
                mock.patch.object(run, "emit", side_effect=events.append), \
                mock.patch.object(run, "_control_poller"):
            code = run.main(["componentes"])
        self.assertEqual(code, 0)
        install.assert_called_once()
        self.assertEqual(install.call_args.kwargs.get("feature"), "all")


class TestDeleteDisk(TempData):
    def test_delete_disk_no_toca_passages_db_y_build_borra_lo_huerfano(self):
        did, fid = self.write_catalog(transcripts=False)
        pcon = passages.open_passages()
        pcon.execute("INSERT INTO passages(file_id, start, end, text, vec) VALUES(?,?,?,?,NULL)",
                     (fid, 0.0, 1.0, "pasaje huérfano"))
        pcon.execute("INSERT INTO sources(file_id, created, length) VALUES(?,?,?)",
                     (fid, "2026-01-01T00:00:00", 10))
        pcon.close()
        before = paths.PASSAGES_DB.read_bytes()

        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.executescript(db.CATALOG_SCHEMA)
        self.addCleanup(con.close)
        did2 = con.execute(
            "INSERT INTO disks(id, name, serial, uuid) VALUES(?, 'Disco A', 'SERIAL-A', 'uuid-a')",
            (did,)).lastrowid
        con.execute("INSERT INTO files(id, disk_id, name, path, kind, ext, duration) "
                    "VALUES(?, ?, 'a.mp4', 'a.mp4', 'video', 'mp4', 60)", (fid, did2))
        thc = sqlite3.connect(":memory:", isolation_level=None)
        thc.executescript(db.THUMBS_SCHEMA)
        self.addCleanup(thc.close)
        lib = Library.__new__(Library)
        lib.con = con
        lib.thc = thc
        lib.delete_disk(did2)

        self.assertEqual(paths.PASSAGES_DB.read_bytes(), before)
        pcon = passages.open_passages()
        self.addCleanup(pcon.close)
        passages.build(con, pcon, lambda e: None, Ctl())
        self.assertEqual(pcon.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 0)
        self.assertEqual(pcon.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
