"""Páginas, diálogos, exportación, lámina y web: casos límite."""
from __future__ import annotations

import csv
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QListWidgetItem, QMessageBox

from diogenes.core import basket_copy, query as Q
from diogenes.gui import dialogs, export as EX, pages as pages_mod
from diogenes.gui.dialogs import AddDiskDialog, DiskSheet, SettingsDialog
from diogenes.gui.jobs import Job
from diogenes.gui.lamina import PlatePanel
from diogenes.gui.pages import BasketsPage, JornadasPage, JobsPage, TagsPage

app = QApplication.instance() or QApplication([])


class Sig(QObject):
    def __init__(self, name="changed"):
        super().__init__()
        self._slots = []
        self._name = name

    def connect(self, slot):
        self._slots.append(slot)

    def disconnect(self, slot=None):
        if slot is None:
            self._slots.clear()
        elif slot in self._slots:
            self._slots.remove(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class FakeState(QObject):
    connected_changed = Signal()
    catalog_changed = Signal()
    files_changed = Signal(list)
    search_requested = Signal(str)
    open_folder_requested = Signal(int)

    def __init__(self, lib):
        super().__init__()
        self.lib = lib
        self.connected = {}
        self.roots = {}

    def source_root(self, disk_id):
        return self.roots.get(disk_id)

    def letter(self, disk_id):
        return self.roots.get(disk_id)


def make_row(**kw):
    row = {
        "id": 1, "name": "a.mov", "disk_name": "Disco", "path": r"c\a.mov", "shoot_date": "2026-01-02",
        "shoot_src": "nombre", "kind": "video", "width": 1920, "height": 1080, "fps": 25.0,
        "interlaced": 0, "duration": 12.0, "vcodec": "h264", "camera": "Canon", "size": 100,
        "rating": 0, "notes": "", "nthumbs": 0,
    }
    row.update(kw)
    return row


class ExportLib:
    def __init__(self, rows=None, thumb_data=None):
        self._rows = rows or {}
        self._thumb = thumb_data
        self._disk = {"id": 1, "name": "D", "date_min": "2020-01-01", "date_max": "2020-01-02",
                      "file_count": 1, "total_size": 10, "media_seconds": 1.0, "serial": "S",
                      "label": "L", "cameras": ""}

    def rows(self, ids):
        return {i: self._rows[i] for i in ids if i in self._rows}

    def tags_for(self, kind, oid):
        return []

    def thumb(self, fid, idx=0):
        return self._thumb

    def disk(self, did):
        return self._disk

    def root_folder(self, did):
        return None


class ExportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_pdf_que_no_se_puede_escribir_lanza_oserror(self):
        lib = ExportLib()
        with self.assertRaises(OSError):
            EX.export_pdf(lib, [], str(self.dir))
        with self.assertRaises(OSError):
            EX.export_disk_sheet(lib, 1, str(self.dir))
        with self.assertRaises(OSError):
            EX.export_pdf(lib, [], str(self.dir / "no_existe" / "x.pdf"))

    def test_csv_escapa_formulas_y_tabulador(self):
        row = make_row(name="=1+1", disk_name="+disco", path=r"-ruta\a.mov", camera="@cam", notes="\tnota")
        lib = ExportLib({1: row})
        path = self.dir / "x.csv"
        EX.export_csv(lib, [1], str(path))
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f, delimiter=";"))
        data = rows[1]
        self.assertEqual(data[0], "'=1+1")
        self.assertEqual(data[1], "'+disco")
        self.assertEqual(data[2], "'-ruta\\a.mov")
        self.assertEqual(data[10], "'@cam")
        self.assertEqual(data[15], "'\tnota")

    def test_xlsx_fuerza_texto_y_quita_controles(self):
        from openpyxl import load_workbook
        row = make_row(name="=SUM(1,1)", path="+cmd", notes="hola\x00\x07mundo")
        lib = ExportLib({1: row})
        path = self.dir / "x.xlsx"
        EX.export_xlsx(lib, [1], str(path))
        ws = load_workbook(path).active
        self.assertEqual(ws["B2"].value, "=SUM(1,1)")
        self.assertEqual(ws["B2"].data_type, "s")
        self.assertEqual(ws["B2"].number_format, "@")
        self.assertEqual(ws["D2"].value, "+cmd")
        self.assertEqual(ws["D2"].data_type, "s")
        self.assertEqual(ws["Q2"].value, "holamundo")

    def test_miniaturas_fallidas_se_cuentan_y_se_dicen(self):
        row = make_row(nthumbs=1)
        lib = ExportLib({1: row}, thumb_data=b"no-es-una-imagen")
        xlsx = self.dir / "x.xlsx"
        msg = EX.export_xlsx(lib, [1], str(xlsx))
        self.assertIn("1", msg)
        self.assertIn("miniatura", msg.lower())
        self.assertTrue(xlsx.exists())
        pdf = self.dir / "x.pdf"
        msg = EX.export_pdf(lib, [1], str(pdf))
        self.assertIn("1", msg)
        self.assertIn("miniatura", msg.lower())
        self.assertTrue(pdf.exists())


class BasketsLib:
    def __init__(self, rows, sidecars=None):
        self._rows = rows
        self._sidecars = sidecars or {}

    def baskets(self):
        return [{"id": 1, "name": "Cesta", "n": len(self._rows), "origin": "", "notes": ""}]

    def basket_files(self, bid):
        return list(self._rows)

    def basket_disks(self, bid):
        return [{"id": 1, "name": "Disco", "n": len(self._rows), "s": 10}]

    def rows(self, ids):
        return {i: self._rows[i] for i in ids if i in self._rows}

    def sidecars(self, i):
        return list(self._sidecars.get(i, []))


class FakeTimer:
    last = None

    def __init__(self, parent=None):
        self.timeout = Sig()
        FakeTimer.last = self

    def start(self, ms):
        self.ms = ms

    def stop(self):
        self.stopped = True


class FakeProgressDialog:
    last = None

    def __init__(self, *args, **kwargs):
        self.canceled = Sig()
        self.modality = None
        self.value = 0
        self.label = ""
        self.shown = False
        FakeProgressDialog.last = self

    def setWindowTitle(self, t):
        self.title = t

    def setWindowModality(self, m):
        self.modality = m

    def setMinimumDuration(self, ms):
        pass

    def setValue(self, v):
        self.value = v

    def setLabelText(self, t):
        self.label = t

    def wasCanceled(self):
        return False

    def close(self):
        self.closed = True

    def show(self):
        self.shown = True


class BasketsPageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.src = self.base / "src"
        (self.src / "c").mkdir(parents=True)
        (self.src / "c" / "a.mov").write_bytes(b"video")
        row = {"id": 1, "disk_id": 1, "disk_name": "Disco", "path": r"c\a.mov"}
        self.lib = BasketsLib({1: row})
        self.state = FakeState(self.lib)
        self.state.roots[1] = str(self.src) + os.sep
        self.page = BasketsPage(self.state, lambda *_: None)
        self.addCleanup(self.page.deleteLater)

    def test_ver_en_biblioteca_escapa_comillas(self):
        name = 'Proyecto "A" y B'
        self.page.bid = 1
        self.page.name = name
        got = []
        self.state.search_requested.connect(got.append)
        self.page._to_library()
        self.assertEqual(len(got), 1)
        q = Q.parse(got[0])
        self.assertEqual(q.flags.get("--cesta"), [name])

    def test_dialogo_modal_copying_y_cancel_copy(self):
        dest = self.base / "dest"
        started = threading.Event()

        def fake_run(work_plan, progress, cancelled):
            started.set()
            while not cancelled():
                time.sleep(0.01)
            return basket_copy.Report(copied=0, failed=[("a.mov", "fallo de prueba")], cancelled=True)

        infos = []
        warns = []
        with mock.patch.object(pages_mod, "QProgressDialog", FakeProgressDialog), \
                mock.patch.object(pages_mod, "QTimer", FakeTimer), \
                mock.patch.object(pages_mod.QFileDialog, "getExistingDirectory", return_value=str(dest)), \
                mock.patch.object(pages_mod.basket_copy, "run", side_effect=fake_run), \
                mock.patch.object(pages_mod.QMessageBox, "information",
                                  side_effect=lambda *a: infos.append(a)), \
                mock.patch.object(pages_mod.QMessageBox, "warning",
                                  side_effect=lambda *a: warns.append(a)):
            self.assertFalse(self.page.copying())
            self.page._copy()
            self.assertIsNotNone(FakeProgressDialog.last)
            self.assertEqual(FakeProgressDialog.last.modality, Qt.WindowModality.ApplicationModal)
            self.assertTrue(FakeProgressDialog.last.shown)
            self.assertTrue(started.wait(2))
            self.assertTrue(self.page.copying())
            self.assertTrue(self.page.cancel_copy(2))
            self.assertFalse(self.page.copying())
            FakeTimer.last.timeout.emit()
        self.assertTrue(FakeProgressDialog.last.closed)
        self.assertEqual(len(warns), 1)
        title, msg = warns[0][1], warns[0][2]
        self.assertIn("cancelada", title.lower())
        self.assertIn("cancelada", msg.lower())
        self.assertIn("fallo de prueba", msg)


class JornadasLib:
    def __init__(self):
        self.detail = [
            {"folder_id": 1, "path": "A", "name": "Jornada A", "disk_name": "Uno", "disk_id": 1,
             "c": 2, "s": 10.0, "cams": ""},
            {"folder_id": 2, "path": "B", "name": "Jornada B", "disk_name": "Dos", "disk_id": 2,
             "c": 1, "s": 5.0, "cams": ""},
        ]

    def collections(self):
        return [{"id": 1, "name": "Col Uno"}, {"id": 2, "name": "Col Dos"}]

    def days(self, collection_id=None):
        return {"2026-01-01": (2, 10.0)}

    def jornadas(self, collection_id=None, limit=5000):
        return []

    def disks(self, collection_id=None):
        if collection_id == 1:
            return [{"id": 1}]
        if collection_id == 2:
            return [{"id": 2}]
        return [{"id": 1}, {"id": 2}]

    def day_detail(self, day):
        return list(self.detail)


class JornadasTest(unittest.TestCase):
    def test_panel_del_dia_respeta_coleccion_y_se_refresca(self):
        lib = JornadasLib()
        state = FakeState(lib)
        page = JornadasPage(state)
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.day, "2026-01-01")
        self.assertEqual(page.day_list.count(), 2)
        page.coll.setCurrentIndex(1)
        self.assertEqual(page.day_list.count(), 1)
        self.assertIn("Uno", page.day_list.item(0).text())
        lib.detail[0]["c"] = 5
        page.reload()
        self.assertIn("5 ficheros", page.day_list.item(0).text())
        page.coll.setCurrentIndex(2)
        self.assertEqual(page.day_list.count(), 1)
        self.assertIn("Dos", page.day_list.item(0).text())


class JobsLib:
    def disks(self):
        return []


class FakeJobs:
    def __init__(self):
        self.changed = Sig()
        self.finished = Sig()
        self.jobs = [Job(1, "scan", 1, "D", state="activo")]

    def active(self):
        return [j for j in self.jobs if j.state == "activo"]

    def clear_finished(self):
        pass


class JobsLogTest(unittest.TestCase):
    def test_registro_del_trabajo_se_actualiza(self):
        state = FakeState(JobsLib())
        jobs = FakeJobs()
        page = JobsPage(state, jobs)
        self.addCleanup(page.deleteLater)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        page.show()
        page._pending_render = True
        page._render()
        page.table.selectRow(0)
        page._show_log()
        self.assertNotIn("nueva línea", page.log.toPlainText())
        jobs.jobs[0].log.append("nueva línea")
        jobs.changed.emit(jobs.jobs[0])
        self.assertTrue(page._pending_render)
        page._render()
        self.assertIn("nueva línea", page.log.toPlainText())


class TagsLib:
    def __init__(self):
        self.renamed = []
        self.deleted = []

    def tags(self):
        return [{"id": 1, "name": "#", "n": 0}, {"id": 2, "name": "valida", "n": 1}]

    def rename_tag(self, tid, name):
        self.renamed.append((tid, name))

    def delete_tag(self, tid):
        self.deleted.append(tid)

    def tag_names(self):
        return ["#", "valida"]


class TagsTest(unittest.TestCase):
    def test_etiqueta_solo_almohadilla_no_vale(self):
        lib = TagsLib()
        state = FakeState(lib)
        page = TagsPage(state)
        self.addCleanup(page.deleteLater)
        page.list.setCurrentRow(1)
        got = []
        state.search_requested.connect(got.append)
        page._search(page.list.item(0))
        self.assertEqual(got, [])
        page.list.setCurrentRow(0)
        with mock.patch.object(pages_mod.QInputDialog, "getText", return_value=("#", True)), \
                mock.patch.object(pages_mod.QMessageBox, "information") as info:
            page._rename()
        self.assertEqual(lib.renamed, [])
        self.assertEqual(info.call_count, 1)


class AutoBackupTest(unittest.TestCase):
    def test_cero_dias_se_conserva(self):
        settings = {"appearance": "system", "scan_threads": 3, "max_parallel": 1, "backup_dir": "",
                    "auto_backup_days": 0, "whisper_lang": "es", "use_gpu": True, "auto_mirror": False}
        fake = SimpleNamespace(state=SimpleNamespace(settings=settings), _pick=lambda: None,
                               _backup_now=lambda: None)
        page = SettingsDialog._general_page(fake)
        self.assertEqual(fake.days.value(), 0)
        self.assertEqual(SettingsDialog._general_values(fake)["auto_backup_days"], 0)


class AddDiskTest(unittest.TestCase):
    class CountingDialog(AddDiskDialog):
        def __init__(self, state, parent=None):
            self.picked_count = 0
            super().__init__(state, parent)

        def _coll_pick(self, i):
            self.picked_count += 1

    def make_state(self):
        class Lib:
            def collections(self):
                return [{"id": 1, "name": "Col"}]

        return SimpleNamespace(lib=Lib())

    def test_activated_conectado_una_sola_vez(self):
        dlg = self.CountingDialog(self.make_state())
        dlg._fill_collections()
        dlg._fill_collections()
        dlg.coll.activated.emit(0)
        dlg.timer.stop()
        self.assertEqual(dlg.picked_count, 1)

    def test_casillas_se_restablecen_al_cambiar_de_disco(self):
        dlg = self.CountingDialog(self.make_state())
        vol = SimpleNamespace(letter="G:", label="NUEVO", total=1000, free=900, external=True,
                              model="", bus="USB", fs="exFAT")
        it = QListWidgetItem()
        it.setData(Qt.ItemDataRole.UserRole, (vol, None))
        dlg.list.addItem(it)
        dlg.whisper.setChecked(False)
        dlg.visual.setChecked(False)
        dlg._picked(0)
        dlg.timer.stop()
        self.assertTrue(dlg.whisper.isChecked())
        self.assertTrue(dlg.visual.isChecked())


class DiskSheetDeleteTest(unittest.TestCase):
    def test_no_deja_quitar_disco_con_has_disk(self):
        calls = []

        class Jobs:
            def has_disk(self, did):
                calls.append(("has_disk", did))
                return True

            def busy_disk(self, did):
                raise AssertionError("no se debe usar busy_disk")

        sheet = SimpleNamespace(did=7, d={"name": "D"}, jobs=Jobs())
        with mock.patch.object(dialogs.QMessageBox, "information") as info, \
                mock.patch.object(dialogs.QMessageBox, "question") as question:
            DiskSheet._delete(sheet)
        self.assertEqual(calls, [("has_disk", 7)])
        self.assertEqual(question.call_count, 0)
        self.assertEqual(info.call_count, 1)
        self.assertIn("trabajos", info.call_args.args[2].lower())


class DiskSheetNotesTest(unittest.TestCase):
    def make_sheet(self):
        disk = {"id": 1, "name": "D", "collection_id": 1, "notes": "original", "opt_whisper": 0,
                "opt_visual": 0, "opt_exclude": None, "total_bytes": 1000, "free_bytes": 500,
                "last_seen": "2026-01-01", "label": "L", "serial": "S", "fs": "exFAT", "model": "M",
                "added": "2026-01-01", "last_scan": "2026-01-01", "closed": 0, "backup_offsite": ""}

        class Lib:
            def disk(self, did):
                return disk

            def collections(self):
                return [{"id": 1, "name": "Col"}]

            def disk_breakdown(self, did):
                return []

            def disk_live(self, did):
                return {"files": 0, "size": 0, "secs": 0, "date_min": None, "date_max": None, "cameras": ""}

            def disk_pending(self, did):
                return {"probe": 0, "whisper": 0, "visual": 0}

            def backups(self, did):
                return []

            def update_disk(self, did, **fields):
                pass

            def delete_disk(self, did):
                pass

        class Jobs:
            def __init__(self):
                self.changed = Sig()
                self.finished = Sig()
                self.jobs = []

            def has_disk(self, did):
                return False

        state = FakeState(Lib())
        jobs = Jobs()
        return DiskSheet(state, jobs, 1)

    def test_cerrar_con_notas_cambiadas_pregunta(self):
        sheet = self.make_sheet()
        finished = []
        sheet.finished.connect(finished.append)
        self.addCleanup(lambda: finished or sheet.done(0))
        with mock.patch.object(dialogs.QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as q:
            sheet.reject()
        self.assertEqual(q.call_count, 0)
        self.assertEqual(finished, [0])

        sheet = self.make_sheet()
        finished = []
        sheet.finished.connect(finished.append)
        self.addCleanup(lambda: finished or sheet.done(0))
        sheet.notes.setPlainText("cambiada")
        with mock.patch.object(dialogs.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.No) as q:
            sheet.reject()
        self.assertEqual(q.call_count, 1)
        self.assertEqual(finished, [])
        with mock.patch.object(dialogs.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes):
            sheet.reject()
        self.assertEqual(finished, [0])


class LaminaRepaintTest(unittest.TestCase):
    def test_no_repinta_si_nada_cambia(self):
        panel = PlatePanel(lambda: [])
        self.addCleanup(panel.close)
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        img = QImage(10, 10, QImage.Format.Format_RGB32)
        img.fill(Qt.GlobalColor.black)
        with mock.patch.object(panel, "_frame", return_value=img), \
                mock.patch.object(panel.window(), "isActiveWindow", return_value=False), \
                mock.patch.object(panel, "update") as upd:
            panel._tick()
            self.assertEqual(upd.call_count, 1)
            panel._tick()
            self.assertEqual(upd.call_count, 1)


class WebTest(unittest.TestCase):
    def test_lamina_web_respeta_ancho_maximo(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "web" / "laminas" / "index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r"max-width:\s*100%")


if __name__ == "__main__":
    unittest.main()
