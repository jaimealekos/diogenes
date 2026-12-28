"""Pruebas del estado de las tareas de un disco y de los cambios que introduce en sus usuarios."""
from __future__ import annotations

import sqlite3
import unittest
from types import SimpleNamespace

from diogenes.core.library import Library
from diogenes.gui.disk_tasks import TaskView, disk_task_views, listed, task_view
from diogenes.gui.jobs import Job, JobManager


def job(jid: int, kind: str, disk_id: int = 1, state: str = "activo", **kw) -> Job:
    return Job(jid, kind, disk_id, "Disco", state=state, **kw)


def view(kind: str, pending: int, state: str) -> TaskView:
    return TaskView(kind, pending, state, None, None, "", "", "")


class TestTaskViewReady(unittest.TestCase):
    def test_scan_listo(self):
        v = task_view("scan", {}, True, 1, [])
        self.assertEqual((v.kind, v.pending, v.state), ("scan", 0, "ready"))
        self.assertEqual((v.action, v.status, v.job), ("start", "", None))
        self.assertEqual(v.button_text, "re-escanear cambios")
        self.assertTrue(v.tooltip)

    def test_tareas_con_pendiente_listas(self):
        cases = (("analyze", "probe", "completar miniaturas"),
                 ("whisper", "whisper", "transcribir disco"),
                 ("visual", "visual", "búsqueda visual"))
        for kind, key, button in cases:
            with self.subTest(kind=kind):
                v = task_view(kind, {key: 5}, True, 1, [])
                self.assertEqual((v.state, v.action, v.pending), ("ready", "start", 5))
                self.assertEqual(v.status, "")
                self.assertEqual(v.button_text, button)
                self.assertTrue(v.tooltip)

    def test_tareas_sin_pendiente_estan_hechas(self):
        cases = (("analyze", "probe", "completar miniaturas"),
                 ("whisper", "whisper", "transcribir disco"),
                 ("visual", "visual", "búsqueda visual"))
        for kind, key, button in cases:
            with self.subTest(kind=kind):
                v = task_view(kind, {key: 0}, True, 1, [])
                self.assertEqual((v.state, v.action, v.pending), ("done", None, 0))
                self.assertEqual(v.status, "nada pendiente")
                self.assertEqual(v.button_text, button)
                self.assertEqual(v.tooltip, "Nada pendiente en este disco.")

    def test_visual_no_necesita_el_disco(self):
        v = task_view("visual", {"visual": 4}, False, 1, [])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_necesita_el_disco(self):
        cases = (("scan", {}, "re-escanear cambios"),
                 ("analyze", {"probe": 3}, "completar miniaturas"),
                 ("whisper", {"whisper": 3}, "transcribir disco"))
        for kind, pending, button in cases:
            with self.subTest(kind=kind):
                v = task_view(kind, pending, False, 1, [])
                self.assertEqual((v.state, v.action), ("needs_disk", None))
                self.assertEqual(v.status, "conecta el disco")
                self.assertEqual(v.button_text, button)
                self.assertEqual(v.tooltip, "Conecta el disco para hacerlo.")


class TestTaskViewRunning(unittest.TestCase):
    def test_analyze_por_analyze_con_progreso(self):
        j = job(1, "analyze", done=34, total=100)
        v = task_view("analyze", {"probe": 10}, True, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("running", None, j))
        self.assertEqual(v.status, "completando 34 %")
        self.assertEqual(v.button_text, "completando… 34 %")
        self.assertEqual(v.tooltip, "Ya está en marcha: mira 4:trabajos.")

    def test_analyze_por_scan_en_fase_1(self):
        j = job(1, "scan", phase=1, total=0)
        v = task_view("analyze", {"probe": 10}, True, 1, [j])
        self.assertEqual(v.state, "running")
        self.assertEqual(v.job, j)
        self.assertEqual(v.status, "re-escaneando; después, las miniaturas")
        self.assertEqual(v.button_text, "completando…")

    def test_analyze_por_scan_en_fase_2(self):
        j = job(1, "scan", phase=2, done=10, total=20)
        v = task_view("analyze", {"probe": 10}, True, 1, [j])
        self.assertEqual(v.status, "completando 50 %")
        self.assertEqual(v.button_text, "completando… 50 %")

    def test_scan_structure_only_no_cubre_analyze(self):
        j = job(1, "scan", structure_only=True, phase=2, done=10, total=20)
        v = task_view("analyze", {"probe": 10}, True, 1, [j])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_scan_propio(self):
        j = job(1, "scan", done=50, total=200)
        v = task_view("scan", {}, True, 1, [j])
        self.assertEqual((v.state, v.job), ("running", j))
        self.assertEqual(v.status, "re-escaneando 25 %")
        self.assertEqual(v.button_text, "re-escaneando…")

    def test_whisper_con_y_sin_progreso(self):
        j = job(1, "whisper", done=3, total=10)
        v = task_view("whisper", {"whisper": 8}, True, 1, [j])
        self.assertEqual(v.status, "transcribiendo 30 %")
        self.assertEqual(v.button_text, "transcribiendo… 30 %")
        sin_total = job(2, "whisper")
        v = task_view("whisper", {"whisper": 8}, True, 1, [sin_total])
        self.assertEqual(v.status, "transcribiendo")
        self.assertEqual(v.button_text, "transcribiendo…")

    def test_visual_con_progreso(self):
        j = job(1, "visual", done=1, total=10)
        v = task_view("visual", {"visual": 8}, True, 1, [j])
        self.assertEqual(v.status, "preparando 10 %")
        self.assertEqual(v.button_text, "preparando… 10 %")

    def test_mensaje_de_disco_desconectado(self):
        j = job(1, "whisper", message="disco desconectado · esperando a que vuelva…")
        v = task_view("whisper", {"whisper": 8}, True, 1, [j])
        self.assertEqual(v.status, "esperando a que vuelva el disco")

    def test_en_marcha_gana_a_necesita_el_disco(self):
        j = job(1, "analyze", done=1, total=2)
        v = task_view("analyze", {"probe": 8}, False, 1, [j])
        self.assertEqual((v.state, v.job), ("running", j))


class TestTaskViewPausedQueued(unittest.TestCase):
    def test_pausado(self):
        j = job(1, "whisper", state="pausado")
        v = task_view("whisper", {"whisper": 8}, True, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("paused", "resume", j))
        self.assertEqual(v.status, "pausado")
        self.assertEqual(v.button_text, "reanudar transcripción")
        self.assertTrue(v.tooltip)

    def test_en_cola_conectado(self):
        j = job(1, "analyze", state="en cola")
        v = task_view("analyze", {"probe": 8}, True, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("queued", None, j))
        self.assertEqual(v.status, "en cola")
        self.assertEqual(v.button_text, "miniaturas en cola")
        self.assertEqual(v.tooltip, "Ya está en marcha: mira 4:trabajos.")

    def test_en_cola_desconectado_y_necesita_el_disco(self):
        for kind, pending in (("scan", {}), ("analyze", {"probe": 8}), ("whisper", {"whisper": 8})):
            with self.subTest(kind=kind):
                j = job(1, kind, state="en cola")
                v = task_view(kind, pending, False, 1, [j])
                self.assertEqual(v.state, "queued")
                self.assertEqual(v.status, "en cola · esperando al disco")

    def test_en_cola_desconectado_sin_necesitar_el_disco(self):
        j = job(1, "visual", state="en cola")
        v = task_view("visual", {"visual": 8}, False, 1, [j])
        self.assertEqual(v.status, "en cola")

    def test_pausado_gana_a_necesita_el_disco(self):
        j = job(1, "whisper", state="pausado")
        v = task_view("whisper", {"whisper": 8}, False, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("paused", "resume", j))

    def test_en_cola_gana_a_sin_pendiente(self):
        j = job(1, "analyze", state="en cola")
        v = task_view("analyze", {"probe": 0}, True, 1, [j])
        self.assertEqual((v.state, v.job), ("queued", j))

    def test_sin_pendiente_gana_a_necesita_el_disco(self):
        v = task_view("analyze", {"probe": 0}, False, 1, [])
        self.assertEqual((v.state, v.action), ("done", None))

    def test_whisper_parcial_no_cubre_el_disco(self):
        j = job(1, "whisper", files=[7])
        v = task_view("whisper", {"whisper": 8}, True, 1, [j])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_whisper_entero_en_cola_con_parcial_activo(self):
        parcial = job(1, "whisper", files=[7])
        entero = job(2, "whisper", state="en cola")
        v = task_view("whisper", {"whisper": 8}, True, 1, [parcial, entero])
        self.assertEqual((v.state, v.job), ("queued", entero))

    def test_activo_gana_a_pausado(self):
        pausado = job(1, "analyze", state="pausado")
        activo = job(2, "scan", state="activo", phase=1)
        v = task_view("analyze", {"probe": 8}, True, 1, [pausado, activo])
        self.assertEqual((v.state, v.job), ("running", activo))

    def test_pausado_gana_a_en_cola(self):
        en_cola = job(1, "scan", state="en cola")
        pausado = job(2, "analyze", state="pausado")
        v = task_view("analyze", {"probe": 8}, True, 1, [en_cola, pausado])
        self.assertEqual((v.state, v.job), ("paused", pausado))

    def test_a_igualdad_manda_el_propio_kind(self):
        scan = job(1, "scan", state="pausado", phase=1)
        analyze = job(2, "analyze", state="pausado")
        v = task_view("analyze", {"probe": 8}, True, 1, [scan, analyze])
        self.assertEqual(v.job, analyze)

    def test_a_igualdad_activos_manda_el_propio_kind(self):
        scan = job(1, "scan", state="activo", phase=1)
        analyze = job(2, "analyze", state="activo", done=1, total=2)
        v = task_view("analyze", {"probe": 8}, True, 1, [scan, analyze])
        self.assertEqual(v.job, analyze)
        self.assertEqual(v.status, "completando 50 %")


class TestTaskViewError(unittest.TestCase):
    def test_ultimo_fallido(self):
        j = job(5, "analyze", state="error", message="no se pudo abrir el fichero")
        v = task_view("analyze", {"probe": 2}, True, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("error", "retry", j))
        self.assertEqual(v.status, "falló: no se pudo abrir el fichero")
        self.assertEqual(v.button_text, "reintentar miniaturas")
        self.assertTrue(v.tooltip)

    def test_mensaje_recortado_a_80(self):
        j = job(5, "whisper", state="error", message="x" * 120)
        v = task_view("whisper", {"whisper": 2}, True, 1, [j])
        self.assertEqual(v.status, "falló: " + "x" * 80)

    def test_el_ultimo_terminado_bien_no_es_error(self):
        fallido = job(5, "analyze", state="error", message="boom")
        bueno = job(6, "analyze", state="hecho")
        v = task_view("analyze", {"probe": 2}, True, 1, [fallido, bueno])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_el_ultimo_parado_no_es_error(self):
        fallido = job(5, "analyze", state="error", message="boom")
        parado = job(6, "analyze", state="parado")
        v = task_view("analyze", {"probe": 2}, True, 1, [fallido, parado])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_error_de_scan(self):
        j = job(1, "scan", state="error", message="boom")
        v = task_view("scan", {}, True, 1, [j])
        self.assertEqual((v.state, v.action, v.job), ("error", "retry", j))
        self.assertEqual(v.status, "falló: boom")
        self.assertEqual(v.button_text, "reintentar re-escaneo")

    def test_error_de_otro_disco_no_cuenta(self):
        j = job(1, "analyze", disk_id=2, state="error", message="boom")
        v = task_view("analyze", {"probe": 2}, True, 1, [j])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_error_de_scan_no_hace_fallar_analyze(self):
        j = job(1, "scan", state="error", message="boom")
        v = task_view("analyze", {"probe": 2}, True, 1, [j])
        self.assertEqual((v.state, v.action), ("ready", "start"))

    def test_necesita_el_disco_gana_a_error(self):
        j = job(1, "analyze", state="error", message="boom")
        v = task_view("analyze", {"probe": 2}, False, 1, [j])
        self.assertEqual((v.state, v.action), ("needs_disk", None))

    def test_sin_pendiente_gana_a_error(self):
        j = job(1, "analyze", state="error", message="boom")
        v = task_view("analyze", {"probe": 0}, True, 1, [j])
        self.assertEqual((v.state, v.action), ("done", None))


class TestDiskTaskViews(unittest.TestCase):
    def test_devuelve_las_cuatro_tareas_en_orden(self):
        views = disk_task_views({"probe": 3, "whisper": 2, "visual": 1}, True, 1, [])
        self.assertEqual(list(views), ["scan", "analyze", "whisper", "visual"])
        self.assertEqual(views["analyze"].pending, 3)
        self.assertEqual(views["whisper"].pending, 2)
        self.assertEqual(views["visual"].pending, 1)
        self.assertEqual(views["scan"].pending, 0)

    def test_pendiente_ausente_es_cero(self):
        views = disk_task_views({}, True, 1, [])
        self.assertEqual(views["analyze"].pending, 0)
        self.assertEqual(views["whisper"].pending, 0)
        self.assertEqual(views["visual"].pending, 0)


class TestListed(unittest.TestCase):
    def test_en_marcha_siempre_aparece(self):
        for state in ("running", "paused", "queued"):
            with self.subTest(state=state):
                self.assertTrue(listed(view("analyze", 0, state), False, False))
                self.assertTrue(listed(view("whisper", 0, state), False, False))
                self.assertTrue(listed(view("visual", 0, state), False, False))

    def test_scan_en_marcha_solo_si_es_de_estructura(self):
        # El escaneo completo ya sale en la línea de miniaturas, que cubre; el de solo estructura, no.
        for state in ("running", "paused", "queued"):
            with self.subTest(state=state):
                full = TaskView("scan", 0, state, None, Job(1, "scan", 1, "d"), "", "", "")
                structure = TaskView("scan", 0, state, None, Job(2, "scan", 1, "d", structure_only=True),
                                     "", "", "")
                self.assertFalse(listed(full, True, True))
                self.assertTrue(listed(structure, True, True))

    def test_scan_solo_aparece_en_marcha(self):
        self.assertFalse(listed(view("scan", 0, "ready"), True, True))
        self.assertFalse(listed(view("scan", 0, "needs_disk"), True, True))
        self.assertFalse(listed(view("scan", 0, "error"), True, True))

    def test_pendiente_con_opciones(self):
        self.assertTrue(listed(view("analyze", 3, "ready"), False, False))
        self.assertFalse(listed(view("analyze", 0, "done"), True, True))
        self.assertTrue(listed(view("whisper", 3, "ready"), True, False))
        self.assertFalse(listed(view("whisper", 3, "ready"), False, True))
        self.assertTrue(listed(view("visual", 3, "ready"), False, True))
        self.assertFalse(listed(view("visual", 3, "ready"), True, False))

    def test_error_y_necesita_disco_con_pendiente_aparecen(self):
        self.assertTrue(listed(view("analyze", 3, "error"), False, False))
        self.assertTrue(listed(view("whisper", 3, "needs_disk"), True, False))


class TestDiskPending(unittest.TestCase):
    def setUp(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE files(disk_id INTEGER, kind TEXT, probe INTEGER, tr_state INTEGER, "
                    "duration REAL, nthumbs INTEGER, emb_state INTEGER)")
        rows = [
            (1, "video", 0, 0, 10, 1, 0),
            (1, "photo", 0, 0, 0, 1, 0),
            (1, "doc", 0, 0, 0, 0, 0),
            (1, "sidecar", 0, 0, 0, 0, 0),
            (1, "card", 0, 0, 0, 0, 0),
            (1, "raw", 1, 0, 0, 1, 0),
            (2, "video", 0, 0, 10, 1, 0),
            (1, "audio", 0, 0, 10, 0, 0),
            (1, "video", 0, 0, 4, 1, 0),
            (1, "video", 0, 1, 10, 1, 0),
            (1, "photo", 0, 0, 0, 0, 0),
        ]
        con.executemany("INSERT INTO files VALUES(?,?,?,?,?,?,?)", rows)
        self.lib = Library.__new__(Library)
        self.lib.con = con
        self.addCleanup(con.close)

    def test_probe_solo_cuenta_tipos_de_media(self):
        pend = self.lib.disk_pending(1)
        self.assertEqual(pend["probe"], 6)

    def test_transcripcion_y_huella_visual(self):
        pend = self.lib.disk_pending(1)
        self.assertEqual(pend["whisper"], 2)
        self.assertEqual(pend["visual"], 5)


class TestJobManagerAdd(unittest.TestCase):
    def setUp(self):
        self.mgr = JobManager(SimpleNamespace(settings={"max_parallel": 1}, letter=lambda did: None))
        self.mgr._schedule = lambda: None
        self.mgr._needs_components = lambda kind: False   # no depende de los modelos descargados

    def test_disco_entero_no_se_une_a_un_parcial(self):
        parcial = self.mgr.add("whisper", 1, "Disco", files=[7])
        entero = self.mgr.add("whisper", 1, "Disco")
        self.assertIsNot(entero, parcial)
        self.assertEqual(entero.files, [])
        self.assertEqual(len(self.mgr.jobs), 2)

    def test_disco_entero_reutiliza_el_disco_entero(self):
        primero = self.mgr.add("analyze", 1, "Disco")
        segundo = self.mgr.add("analyze", 1, "Disco")
        self.assertIs(segundo, primero)

    def test_kind_distinto_no_se_reutiliza(self):
        self.mgr.add("analyze", 1, "Disco")
        otro = self.mgr.add("scan", 1, "Disco")
        self.assertEqual(otro.kind, "scan")
        self.assertEqual(len(self.mgr.jobs), 2)


if __name__ == "__main__":
    unittest.main()
