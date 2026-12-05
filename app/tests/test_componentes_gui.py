"""Componentes en la interfaz: descarga automática, espera de trabajos, lámina y worker.

Todo sustituye `componentes.missing`, `JobManager._start` y `componentes.install_missing`:
sin procesos reales ni red. QApplication sin mostrar ventanas.
"""
import os
import unittest
from types import SimpleNamespace as J
from unittest import mock

from PySide6.QtWidgets import QApplication

import diogenes
from diogenes.core import componentes
from diogenes.gui.jobs import Job, JobManager
from diogenes.gui.lamina import _job_choice
from diogenes.gui.visual_client import VisualClient
from diogenes.workers import run

app = QApplication.instance() or QApplication([])

OFFLINE = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE")


def job(kind, phase=0, state="activo", message="", frac=0.0, total=0, done=0, label="", name="programa"):
    return J(kind=kind, phase=phase, state=state, message=message, frac=frac, total=total, done=done,
             label=label, disk_name=name)



FAILED = "faltan componentes: la descarga no terminó; reinténtala"

class FakeProc:
    """Proceso falso que no termina al pedirle que pare (para probar el corte del árbol)."""

    def __init__(self, pid=1234):
        self._pid = pid
        self.killed = False
        self.readyReadStandardOutput = mock.Mock()
        self.readyReadStandardError = mock.Mock()
        self.finished = mock.Mock()

    def processId(self):
        return self._pid

    def waitForFinished(self, ms):
        return False

    def kill(self):
        self.killed = True


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.state = J(settings={"max_parallel": 1}, letter=lambda did: "D:\\")
        self.started = []

        def fake_start(manager, j):
            self.started.append(j.kind)
            j.state = "activo"  # como el _start real, que marca el trabajo en marcha

        patcher = mock.patch.object(JobManager, "_start", new=fake_start)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mgr = JobManager(self.state)

    def test_sin_componentes_el_scan_espera_y_se_crea_la_descarga(self):
        with mock.patch.object(componentes, "missing", return_value=["ffmpeg"]):
            scan = self.mgr.add("scan", 1, "D")
        self.assertEqual(scan.state, "en cola")
        self.assertEqual(scan.message, "esperando a que se descarguen los componentes")
        descargas = [j for j in self.mgr.jobs if j.kind == "componentes"]
        self.assertEqual(len(descargas), 1)
        self.assertEqual(descargas[0].disk_id, 0)
        self.assertEqual(descargas[0].disk_name, "programa")
        self.assertIn("componentes", self.started)

    def test_visual_arranca_con_componentes_activo_si_no_le_falta_nada(self):
        def missing(feature="all"):
            return [] if feature == "visual" else ["ffmpeg"]

        with mock.patch.object(componentes, "missing", side_effect=missing):
            self.mgr.add("componentes", 0, "programa")
            visual = self.mgr.add("visual", 0, "programa")
        self.assertEqual(visual.state, "activo")
        self.assertIn("visual", self.started)

    def test_terminar_componentes_emite_la_senal(self):
        with mock.patch.object(componentes, "missing", return_value=[]):
            comp = self.mgr.add("componentes", 0, "programa")
        avisos = []
        self.mgr.components_ready.connect(lambda: avisos.append(True))
        self.mgr._on_line(comp, '{"ev": "done"}')
        self.assertEqual(comp.state, "hecho")
        self.assertEqual(avisos, [True])

    def test_el_titulo_del_trabajo_lo_dice(self):
        self.assertEqual(Job(1, "componentes", 0, "programa").title, "descargando componentes")

    # --- corrección 1: una sola comprobación («all») compartida, invalidada al acabar componentes
    def test_la_cache_de_componentes_es_unica_y_se_invalida_al_terminar(self):
        llamadas = []

        def fake_missing(feature):
            llamadas.append(feature)
            return ["whisper"]

        with mock.patch.object(componentes, "missing", side_effect=fake_missing):
            self.assertEqual(self.mgr.missing("whisper"), ["whisper"])
            self.assertEqual(self.mgr.missing("visual"), [])
            self.mgr.missing("whisper")
            self.assertEqual(llamadas, ["all"])
            comp = self.mgr.add("componentes", 0, "programa")
            self.mgr._on_line(comp, '{"ev": "done"}')
            self.mgr.missing("whisper")
        self.assertEqual(llamadas, ["all", "all"])

    def test_la_cache_de_componentes_se_invalida_al_fallar(self):
        llamadas = []

        def fake_missing(feature):
            llamadas.append(feature)
            return ["whisper"]

        with mock.patch.object(componentes, "missing", side_effect=fake_missing):
            self.mgr.missing("whisper")
            comp = self.mgr.add("componentes", 0, "programa")
            self.mgr._on_line(comp, '{"ev": "error", "msg": "sin red"}')
            self.mgr.missing("whisper")
        self.assertEqual(llamadas.count("all"), 2)

    # --- corrección 2: al desbloquear, desaparece el aviso de espera
    def test_el_aviso_de_espera_se_limpia_al_arrancar(self):
        with mock.patch.object(componentes, "missing", return_value=["ffmpeg"]):
            scan = self.mgr.add("scan", 1, "D")
        comp = next(j for j in self.mgr.jobs if j.kind == "componentes")
        self.assertEqual(scan.message, "esperando a que se descarguen los componentes")
        with mock.patch.object(componentes, "missing", return_value=[]):
            self.mgr._on_line(comp, '{"ev": "done"}')
        self.assertEqual(scan.state, "activo")
        self.assertEqual(scan.message, "")

    # --- corrección 3: tras fallar componentes, los que esperaban no arrancan
    def _scan_esperando_y_descarga_que_acaba(self, ev):
        with mock.patch.object(componentes, "missing", return_value=["ffmpeg"]):
            scan = self.mgr.add("scan", 1, "D")
            comp = next(j for j in self.mgr.jobs if j.kind == "componentes")
            self.mgr._on_line(comp, ev)
        return scan, comp

    def test_tras_fallar_componentes_los_trabajos_esperan_sin_arrancar(self):
        scan, _ = self._scan_esperando_y_descarga_que_acaba('{"ev": "error", "msg": "sin red"}')
        self.assertEqual(scan.state, "en cola")
        self.assertEqual(scan.message, FAILED)
        self.assertNotIn("scan", self.started)

    def test_tras_parar_componentes_los_trabajos_esperan_sin_arrancar(self):
        scan, _ = self._scan_esperando_y_descarga_que_acaba('{"ev": "stopped"}')
        self.assertEqual(scan.state, "en cola")
        self.assertEqual(scan.message, FAILED)
        self.assertNotIn("scan", self.started)

    def test_tras_fallar_un_trabajo_nuevo_relanza_la_descarga(self):
        _, comp = self._scan_esperando_y_descarga_que_acaba('{"ev": "error", "msg": "sin red"}')
        with mock.patch.object(componentes, "missing", return_value=["ffmpeg"]):
            self.mgr.add("scan", 2, "E")
        nuevas = [j for j in self.mgr.jobs if j.kind == "componentes" and j is not comp]
        self.assertEqual(len(nuevas), 1)
        self.assertEqual(nuevas[0].state, "activo")

    # --- corrección 4: reintento explícito que vuelve a liberar la cola
    def test_retry_components_reintenta_y_libera_los_que_esperan(self):
        scan, _ = self._scan_esperando_y_descarga_que_acaba('{"ev": "error", "msg": "sin red"}')
        self.assertEqual(scan.message, FAILED)
        with mock.patch.object(componentes, "missing", return_value=["ffmpeg"]):
            retry = self.mgr.retry_components()
        self.assertIsNotNone(retry)
        self.assertEqual(retry.state, "activo")
        self.assertEqual(scan.message, "esperando a que se descarguen los componentes")
        with mock.patch.object(componentes, "missing", return_value=[]):
            self.mgr._on_line(retry, '{"ev": "done"}')
        self.assertEqual(scan.state, "activo")
        self.assertEqual(scan.message, "")

    # --- corrección 5: ComponentError al comprobar componentes se avisa, no se traga
    def test_add_avisa_si_no_se_pueden_comprobar_los_componentes(self):
        avisos = []
        self.mgr.components_error.connect(avisos.append)
        with mock.patch.object(componentes, "missing", side_effect=componentes.ComponentError("json roto")):
            self.mgr.add("scan", 1, "D")
        self.assertEqual(len(avisos), 1)
        self.assertIn("json roto", avisos[0])

    # --- corrección 6: stop_all mata el árbol de procesos de componentes
    def test_stop_all_mata_el_arbol_del_proceso_de_componentes(self):
        proc = FakeProc()
        comp = self.mgr.add("componentes", 0, "programa")
        comp.proc = proc
        comp.state = "activo"
        with mock.patch.object(JobManager, "_send"), \
                mock.patch("diogenes.gui.jobs.subprocess.run") as run:
            self.mgr.stop_all()
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["taskkill", "/T", "/F", "/PID", "1234"])
        self.assertEqual(kwargs.get("creationflags"), 0x08000000)
        self.assertFalse(proc.killed)


class LaminaTest(unittest.TestCase):
    def test_componentes_activo_usa_la_alforja_y_su_progreso(self):
        c = _job_choice(job("componentes", total=100, done=40, frac=0.4))
        self.assertIsNotNone(c)
        self.assertEqual(c.plate, "alforja")
        self.assertEqual(c.state, "Preparando el equipaje")
        self.assertEqual(c.caption, "descargando componentes")
        self.assertAlmostEqual(c.frac, 0.4)

    def test_componentes_sin_total_no_pinta_progreso(self):
        c = _job_choice(job("componentes", total=0, frac=0.0))
        self.assertIsNone(c.frac)


class WorkerTest(unittest.TestCase):
    def test_componentes_no_fija_las_variables_offline(self):
        saved = {k: os.environ.pop(k, None) for k in OFFLINE}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        with mock.patch.object(componentes, "install_missing") as install, \
                mock.patch.object(run, "_control_poller"):
            code = run.main(["componentes"])
        self.assertEqual(code, 0)
        for k in OFFLINE:
            self.assertNotIn(k, os.environ)
        install.assert_called_once()


class VisualClientTest(unittest.TestCase):
    def test_available_cachea_y_solo_refresca_al_pedirlo(self):
        client = VisualClient(J())
        with mock.patch.object(componentes, "missing", return_value=["ia"]) as missing:
            self.assertFalse(client.available())
            self.assertFalse(client.available())
            self.assertEqual(missing.call_count, 1)
        with mock.patch.object(componentes, "missing", return_value=[]) as missing:
            client.refresh()
            self.assertTrue(client.available())
            self.assertEqual(missing.call_count, 1)

    def test_usa_la_cache_del_gestor_de_trabajos(self):
        mgr = JobManager(J())
        client = VisualClient(J(), missing=mgr.missing)
        with mock.patch.object(componentes, "missing", return_value=[]) as missing:
            client.refresh()
            client.refresh()
            self.assertEqual(missing.call_count, 1)

    def test_warmup_avisa_si_falla_la_comprobacion(self):
        def missing(_):
            raise componentes.ComponentError("config rota")

        client = VisualClient(J(), missing=missing)
        avisos = []
        client.error.connect(avisos.append)
        client.warmup()
        self.assertEqual(avisos, ["config rota"])


class VersionTest(unittest.TestCase):
    def test_version(self):
        self.assertEqual(diogenes.__version__, "0.1")


if __name__ == "__main__":
    unittest.main()
