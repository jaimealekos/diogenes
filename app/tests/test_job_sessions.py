"""Cifras de sesiones anteriores de un trabajo interrumpido y reanudado.

Sin procesos ni ventanas: `QApplication` solo para las señales de `JobManager`; los ajustes son un
diccionario y el reloj se fija con `mock.patch` sobre `time.time` del gestor.
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from diogenes.gui import jobs as jobs_mod
from diogenes.gui.job_detail import job_detail_lines, job_detail_rows
from diogenes.gui.job_sessions import SETTINGS_KEY, SessionStore, merge, prev_rate, session_key
from diogenes.gui.jobs import Job, JobManager

app = QApplication.instance() or QApplication([])

T0 = 1_700_000_000.0
LABEL = "miniaturas y metadatos"


def manager_state(settings: dict) -> SimpleNamespace:
    return SimpleNamespace(settings=settings, letter=lambda did: "G:", catalog_changed=mock.Mock(),
                           files_changed=mock.Mock())


class MergeTest(unittest.TestCase):
    """`merge` suma la sesión actual a las anteriores; `prev_rate` da la velocidad media."""

    def job(self, **kw) -> Job:
        base = dict(label=LABEL, phase_started=T0, done=100, rate_seen=4.0)
        base.update(kw)
        return Job(1, "analyze", 7, "Disco A", **base)

    def test_primera_sesion(self):
        self.assertEqual(merge(None, self.job(), T0 + 50), {"done": 100, "elapsed": 50, "rate_time": 200})

    def test_suma_a_las_anteriores_y_media_ponderada(self):
        prev = {"done": 30, "elapsed": 150.0, "rate_time": 300.0}
        out = merge(prev, self.job(), T0 + 50)
        self.assertEqual(out, {"done": 130, "elapsed": 200, "rate_time": 500})
        self.assertAlmostEqual(prev_rate(out), 2.5)

    def test_sin_avance_devuelve_lo_anterior(self):
        prev = {"done": 30, "elapsed": 150.0, "rate_time": 300.0}
        self.assertIs(merge(prev, self.job(done=0), T0 + 50), prev)
        self.assertIsNone(merge(None, self.job(label=""), T0 + 50))

    def test_prev_rate_sin_tiempo(self):
        self.assertEqual(prev_rate({"done": 1, "elapsed": 0, "rate_time": 0}), 0.0)

    def test_clave_por_disco_copia_y_fase(self):
        self.assertEqual(session_key(self.job(backup_id=3)), f"7|3|{LABEL}")


class StoreTest(unittest.TestCase):
    def test_guarda_lee_y_borra(self):
        settings: dict = {}
        st = SessionStore(settings)
        self.assertIsNone(st.get("k"))
        st.put("k", {"done": 1})
        self.assertEqual(settings[SETTINGS_KEY], {"k": {"done": 1}})
        st.drop("k")
        self.assertEqual(settings[SETTINGS_KEY], {})
        st.drop("no-existe")


class ManagerFlowTest(unittest.TestCase):
    """Parar guarda la sesión; al reanudar la fase la carga; terminarla la borra."""

    def setUp(self):
        self.settings: dict = {}
        self.mgr = JobManager(manager_state(self.settings))
        self.clock = T0
        patcher = mock.patch.object(jobs_mod.time, "time", side_effect=lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_job(self) -> Job:
        j = Job(len(self.mgr.jobs) + 1, "analyze", 7, "Disco A", state="activo", started=self.clock)
        self.mgr.jobs.append(j)
        return j

    def feed(self, j: Job, **ev):
        self.mgr._on_line(j, json.dumps(ev))

    def run_session(self, j: Job, done: int, total: int, secs: float, mbps: float):
        self.feed(j, ev="phase", phase=2, label=LABEL, total=total)
        self.clock += secs
        self.feed(j, ev="progress", phase=2, done=done, total=total, mbps=mbps)

    def test_parar_y_reanudar(self):
        j1 = self.new_job()
        self.run_session(j1, 600, 5000, 100, 3.0)
        self.feed(j1, ev="stopped")
        self.feed(j1, ev="stopped")  # un segundo aviso no suma dos veces
        self.assertEqual(self.settings[SETTINGS_KEY], {f"7|0|{LABEL}": {"done": 600, "elapsed": 100,
                                                                         "rate_time": 300}})
        j2 = self.new_job()
        self.run_session(j2, 37, 4400, 10, 5.0)
        self.assertEqual(j2.prev["done"], 600)
        rows = {k: (v, b) for k, v, b in job_detail_rows(j2, self.clock)}
        self.assertEqual(rows["avance"], ("37 de 4.400 · 0 %", "600 de 5.000 · 12 %"))
        self.assertEqual(rows["ritmo"], ("5,0 MB/s", "3,0 MB/s"))
        self.assertEqual(rows["en marcha"][1], "1 min 40 s")
        self.feed(j2, ev="done")
        self.assertEqual(self.settings[SETTINGS_KEY], {})

    def test_tres_sesiones_suman_todas_las_anteriores(self):
        j1 = self.new_job()
        self.run_session(j1, 600, 5000, 100, 3.0)
        self.feed(j1, ev="stopped")
        j2 = self.new_job()
        self.run_session(j2, 400, 4400, 300, 1.0)
        self.feed(j2, ev="stopped")
        j3 = self.new_job()
        self.run_session(j3, 10, 4000, 5, 2.0)
        self.assertEqual(j3.prev, {"done": 1000, "elapsed": 400, "rate_time": 600})
        rows = {k: (v, b) for k, v, b in job_detail_rows(j3, self.clock)}
        self.assertEqual(rows["avance"], ("10 de 4.000 · 0 %", "1.000 de 5.000 · 20 %"))
        self.assertEqual(rows["ritmo"][1], "1,5 MB/s")
        self.assertEqual(rows["en marcha"][1], "6 min 40 s")

    def test_cambio_de_fase_borra_la_anterior(self):
        self.settings[SETTINGS_KEY] = {f"7|0|{LABEL}": {"done": 5, "elapsed": 1.0, "rate_time": 0.0}}
        j = self.new_job()
        self.run_session(j, 10, 10, 5, 1.0)
        self.feed(j, ev="phase", phase=3, label="calculando estadísticas")
        self.assertEqual(self.settings[SETTINGS_KEY], {})
        self.assertIsNone(j.prev)

    def test_cerrar_diogenes_guarda_la_sesion(self):
        j = self.new_job()
        self.run_session(j, 50, 100, 20, 2.0)
        self.mgr.stop_all()
        self.assertEqual(self.settings[SETTINGS_KEY][f"7|0|{LABEL}"]["done"], 50)


class LinesTest(unittest.TestCase):
    def test_lo_anterior_va_antes_y_separado(self):
        j = Job(1, "analyze", 7, "Disco A", state="activo", label=LABEL, done=37, total=4400,
                prev={"done": 600, "elapsed": 100.0, "rate_time": 300.0})
        self.assertIn("avance: 600 de 5.000 · 12 % │ 37 de 4.400 · 0 %", job_detail_lines(j, T0))

    def test_sin_sesion_anterior_no_hay_separador(self):
        j = Job(1, "analyze", 7, "Disco A", state="activo", label=LABEL, done=37, total=4400)
        self.assertIn("avance: 37 de 4.400 · 0 %", job_detail_lines(j, T0))


if __name__ == "__main__":
    unittest.main()
