"""Detalle del trabajo en curso: avance dentro del fichero, líneas del panel y copia del espejo.

Sin procesos ni ventanas: `QApplication` solo para las señales de `JobManager` y carpetas temporales
para la copia. `CHUNK` y `PROGRESS_EVERY` se reducen para no mover megabytes en las pruebas.
"""
from __future__ import annotations

import json
import os
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from diogenes.core import mirror
from diogenes.gui.job_detail import current_name, job_detail_lines, short_name
from diogenes.gui.jobs import Job, JobManager

app = QApplication.instance() or QApplication([])

NOW = 1_700_000_000.0


class Ctl:
    """Control mínimo: sin pausa."""

    stop = False

    def wait(self):
        pass


def manager_state() -> SimpleNamespace:
    return SimpleNamespace(settings={"max_parallel": 1}, letter=lambda did: "G:",
                           backup_root=lambda bid: "H:\\", catalog_changed=mock.Mock(),
                           files_changed=mock.Mock())


class OnLineTest(unittest.TestCase):
    """`JobManager._on_line` rellena el avance del fichero en curso desde `progress`."""

    def setUp(self):
        self.mgr = JobManager(manager_state())
        self.job = Job(1, "mirror-copy", 1, "Disco A")
        self.mgr.jobs.append(self.job)

    def feed(self, **ev):
        self.mgr._on_line(self.job, json.dumps(ev))

    def test_progress_con_cur_rellenan_el_avance(self):
        self.feed(ev="progress", done=3, total=10, current="sub\\a.bin", cur_done=30, cur_total=120)
        self.assertEqual((self.job.cur_done, self.job.cur_total), (30, 120))
        self.assertAlmostEqual(self.job.cur_frac, 0.25)

    def test_progress_sin_cur_los_pone_a_cero(self):
        self.feed(ev="progress", current="a.bin", cur_done=30, cur_total=120)
        self.feed(ev="progress", current="b.bin", done=1, total=2)
        self.assertEqual((self.job.cur_done, self.job.cur_total), (0, 0))
        self.assertIsNone(self.job.cur_frac)

    def test_phase_los_pone_a_cero(self):
        self.feed(ev="progress", current="a.bin", cur_done=30, cur_total=120)
        self.feed(ev="phase", phase=2, label="leyendo la copia", total=0)
        self.assertEqual((self.job.cur_done, self.job.cur_total), (0, 0))
        self.assertIsNone(self.job.cur_frac)

    def test_cur_total_cero_no_da_porcentaje(self):
        self.feed(ev="progress", current="a.bin", cur_done=10, cur_total=0)
        self.assertIsNone(self.job.cur_frac)


class LinesTest(unittest.TestCase):
    """`job_detail_lines`: solo filas con dato, con rótulo, en castellano y con las cifras de cada tipo."""

    def job(self, **kw) -> Job:
        base = dict(state="activo", started=NOW - 300)
        base.update(kw)
        return Job(1, base.pop("kind", "whisper"), 1, "Disco A", **base)

    def test_con_todo(self):
        j = self.job(label="transcribiendo audio (Whisper)", current="entrevistas\\a.mp4", done=3, total=10,
                     mbps=12.5, eta=90, message="hola", cur_done=30, cur_total=120)
        self.assertEqual(job_detail_lines(j, NOW), [
            "transcribiendo audio (Whisper)",
            "fichero: a.mp4 · 25 %",
            "carpeta: entrevistas",
            "avance: 3 de 10 · 30 %",
            "ritmo: ×12,5 tiempo real",
            "faltan: 1 min 30 s",
            "en marcha: 5 min 00 s",
            "aviso: hola",
        ])

    def test_terminado_no_muestra_fichero_en_curso(self):
        j = self.job(state="hecho", current="a.mp4", cur_done=1, cur_total=1)
        self.assertFalse(any(x.startswith("fichero") for x in job_detail_lines(j, NOW)))

    def test_sin_nada_no_hay_lineas(self):
        self.assertEqual(job_detail_lines(self.job(started=0), NOW), [])

    def test_con_cur_frac_sin_mas_datos(self):
        j = self.job(current="a.mp4", cur_done=1, cur_total=4, started=0)
        self.assertEqual(job_detail_lines(j, NOW), ["fichero: a.mp4 · 25 %"])

    def test_mirror_cifras_en_bytes(self):
        j = self.job(kind="mirror-copy", label="copiando", current="sub\\x.bin", done=1_500_000,
                     total=3_000_000, mbps=2.0, cur_done=500_000, cur_total=3_000_000)
        lines = job_detail_lines(j, NOW)
        self.assertIn("avance: 1,5 MB de 3,0 MB · 50 %", lines)
        self.assertIn("ritmo: 2,0 MB/s", lines)
        self.assertIn("fichero: x.bin · 16 %", lines)
        self.assertIn("carpeta: sub", lines)
        self.assertIn("en marcha: 5 min 00 s", lines)

    def test_nombre_en_curso_y_recorte(self):
        self.assertEqual(current_name("sub\\carpeta\\a.mov"), "a.mov")
        self.assertEqual(short_name("a.mov"), "a.mov")
        largo = "b" * 50
        self.assertEqual(short_name(largo), "b" * 39 + "…")
        self.assertEqual(len(short_name(largo)), 40)


class MirrorCurTest(unittest.TestCase):
    """La copia del espejo informa del avance del fichero que lee."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        self.src = os.path.join(self.base, "A") + "\\"
        self.dst = os.path.join(self.base, "B") + "\\"
        os.makedirs(self.src)
        os.makedirs(self.dst)
        self.events: list[dict] = []

    def write(self, rel: str, data: bytes) -> None:
        path = os.path.join(self.src, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def copy(self, entries: list[mirror.Entry]) -> mirror.ApplyResult:
        plan = mirror.Plan(entries, [], [], [], 0, 0, len(entries), sum(e.size for e in entries), [])
        with mock.patch.object(mirror, "CHUNK", 1024), mock.patch.object(mirror, "PROGRESS_EVERY", 0):
            return mirror.apply(plan, self.src, self.dst, os.path.join(self.base, "retirados"), self.events.append,
                                Ctl())

    def progress(self) -> list[dict]:
        return [e for e in self.events if e.get("ev") == "progress"]

    def test_fichero_mayor_que_dos_chunks(self):
        size = 2 * 1024 + 500
        self.write("grande.bin", b"x" * size)
        res = self.copy([mirror.Entry("grande.bin", size, 0.0)])
        self.assertEqual((res.copied, res.copied_bytes), (1, size))
        prog = self.progress()
        self.assertTrue(prog)
        self.assertTrue(all(e["cur_total"] == size for e in prog))
        done = [e["cur_done"] for e in prog]
        self.assertEqual(done, sorted(done))
        self.assertTrue(all(0 < d <= size for d in done))
        self.assertEqual(done[-1], size)

    def test_al_cambiar_de_fichero_cur_done_vuelve_a_cero(self):
        size = 1024 + 100
        for rel in ("uno.bin", "dos.bin"):
            self.write(rel, b"y" * size)
        self.copy([mirror.Entry("uno.bin", size, 0.0), mirror.Entry("dos.bin", size, 0.0)])
        self.assertTrue(all(e["cur_done"] <= e["cur_total"] for e in self.progress()))
        dos = [e for e in self.progress() if e["current"] == "dos.bin"]
        self.assertEqual(dos[0]["cur_done"], 1024)
        self.assertEqual(dos[-1]["cur_done"], size)

    def test_verificar_informa_el_avance_del_fichero(self):
        size = 2 * 1024 + 300
        self.write("v.bin", b"z" * size)
        self.copy([mirror.Entry("v.bin", size, 0.0)])
        self.events.clear()
        with mock.patch.object(mirror, "CHUNK", 1024), mock.patch.object(mirror, "PROGRESS_EVERY", 0):
            mirror.verify(self.src, self.dst, os.path.join(self.base, "retirados"), self.events.append, Ctl())
        prog = [e for e in self.progress() if e.get("current") == "v.bin" and "cur_total" in e]
        self.assertTrue(prog)
        self.assertTrue(all(e["cur_total"] == size and 0 < e["cur_done"] <= size for e in prog))


if __name__ == "__main__":
    unittest.main()
