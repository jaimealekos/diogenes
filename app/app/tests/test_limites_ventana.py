"""Ventana, biblioteca y fichas: casos límite. Sin red ni ventanas visibles."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import logging
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QPushButton

from diogenes import paths
from diogenes.core import db
from diogenes.core.library import Library
from diogenes.core.util import norm
from diogenes.gui import common as common_mod
from diogenes.gui import library_page as library_page_mod
from diogenes.gui import mainwindow as mainwindow_mod
from diogenes.gui import sidebar as sidebar_mod
from diogenes.gui import skin as S
from diogenes.gui.advanced_search import AdvancedSearchDialog
from diogenes.gui.info import InfoPanel
from diogenes.gui.library_page import LibraryPage
from diogenes.gui.mainwindow import BASKET_CANCEL_WAIT_S, MainWindow
from diogenes.gui.name_search import NameSearchDialog
from diogenes.gui.sidebar import Sidebar
from diogenes.gui.visual_client import VisualClient


class GuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        S.load()


class FakeState(QObject):
    connected_changed = Signal()
    catalog_changed = Signal()
    files_changed = Signal(object)
    search_requested = Signal(str)
    open_folder_requested = Signal(int)

    def __init__(self, lib, settings=None, connected=None):
        super().__init__()
        self.lib = lib
        self.settings = settings or {"history": [], "show_aux": False, "view": "grid",
                                     "thumb_size": 200, "max_parallel": 1}
        self.connected = set(connected or ())
        self.letters = {}
        self.source_roots = {}
        self.opened = []
        self.open_result = True

    def letter(self, disk_id):
        return self.letters.get(disk_id)

    def source_root(self, disk_id):
        return self.source_roots.get(disk_id)

    def via_backup(self, disk_id):
        return disk_id not in self.connected and self.source_root(disk_id) is not None

    def open_file(self, row):
        self.opened.append(row)
        return self.open_result

    def reveal(self, row=None, folder_row=None, disk_id=None):
        return True


class FakeInfo:
    def __init__(self):
        self.highlight = []
        self.refreshed = 0

    def refresh(self):
        self.refreshed += 1

    def _add_tag(self):
        pass


class CatalogCase(GuiCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        db.tune(self.con, set_journal=False)
        db.migrate_catalog(self.con)
        self.addCleanup(self.con.close)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con

    def add_disk(self, name="Disco"):
        return self.con.execute("INSERT INTO disks(name, uuid) VALUES(?, ?)", (name, f"uuid-{name}")).lastrowid

    def add_folder(self, did, name, path, parent_id=None):
        return self.con.execute(
            "INSERT INTO folders(disk_id, parent_id, name, path) VALUES(?, ?, ?, ?)",
            (did, parent_id, name, path)).lastrowid

    def add_file(self, did, folder_id, name="clip.mp4", path=None, kind="video",
                 shoot_date="2024-01-02", size=100, duration=10.0):
        path = path or f"{name}"
        return self.con.execute(
            "INSERT INTO files(disk_id, folder_id, name, path, norm, kind, shoot_date, size, duration) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (did, folder_id, name, path, norm(path), kind, shoot_date, size, duration)).lastrowid


# --------------------------------------------------------------------------- 1 notas
class TestInfoNotes(CatalogCase):
    def setUp(self):
        super().setUp()
        self.did = self.add_disk()
        self.fid = self.add_folder(self.did, "", "")
        self.f1 = self.add_file(self.did, self.fid, "a.mp4", "a.mp4")
        self.f2 = self.add_file(self.did, self.fid, "b.mp4", "b.mp4")
        self.state = FakeState(self.lib)
        self.info = InfoPanel(self.state)
        self.addCleanup(self.info.deleteLater)

    def test_alto_de_la_miniatura_no_depende_de_la_barra_de_desplazamiento(self):
        self.info.resize(336, 700)
        self.info.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.info.show()
        heights = set()
        for policy in (Qt.ScrollBarPolicy.ScrollBarAlwaysOff, Qt.ScrollBarPolicy.ScrollBarAlwaysOn):
            self.info.scroll.setVerticalScrollBarPolicy(policy)
            self.app.processEvents()
            heights.add(self.info.big.height())
        self.assertEqual(heights, {(336 - 40) * 9 // 16 + 8})

    def test_cambiar_de_objeto_vuelca_la_nota_pendiente_en_el_suyo(self):
        cambios = []
        self.state.files_changed.connect(cambios.append)
        self.info.show_file(self.lib.file(self.f1))
        self.info.notes.setPlainText("nota nueva")
        self.assertTrue(self.info._notes_timer.isActive())

        self.info.show_file(self.lib.file(self.f2))

        self.assertEqual(self.lib.file(self.f1)["notes"], "nota nueva")
        self.assertEqual(self.lib.file(self.f2)["notes"], "")
        self.assertIn([self.f1], cambios)
        self.assertFalse(self.info._notes_timer.isActive())

    def test_refrescar_no_pisa_lo_que_se_esta_escribiendo(self):
        self.info.show_file(self.lib.file(self.f1))
        self.info.notes.setPlainText("escribiendo")
        self.info.refresh()
        self.assertEqual(self.info.notes.toPlainText(), "escribiendo")
        self.assertEqual(self.lib.file(self.f1)["notes"], "escribiendo")

    def test_al_mostrar_relee_la_fila_de_la_base(self):
        self.info.show_file(self.lib.file(self.f1))
        vieja = dict(self.lib.file(self.f1))
        vieja["notes"] = "vieja"
        self.lib.set_notes("file", self.f1, "de la base")
        self.info.show_file(vieja)
        self.assertEqual(self.info.notes.toPlainText(), "de la base")

    def test_close_event_vuelca_la_nota(self):
        self.info.show_file(self.lib.file(self.f1))
        self.info.notes.setPlainText("al cerrar")
        self.info.closeEvent(QCloseEvent())
        self.assertEqual(self.lib.file(self.f1)["notes"], "al cerrar")


# --------------------------------------------------------------------------- 2 transcribir
class TestTranscribir(GuiCase):
    def test_un_trabajo_por_disco_solo_audio_video_y_con_letra(self):
        rows = {
            1: {"id": 1, "disk_id": 1, "kind": "video"},
            2: {"id": 2, "disk_id": 1, "kind": "audio"},
            3: {"id": 3, "disk_id": 1, "kind": "photo"},
            4: {"id": 4, "disk_id": 2, "kind": "video"},
            5: {"id": 5, "disk_id": 3, "kind": "audio"},
            6: {"id": 6, "disk_id": 2, "kind": "video"},
        }
        disks = {1: {"id": 1, "name": "D1"}, 2: {"id": 2, "name": "D2"}, 3: {"id": 3, "name": "D3"}}
        letras = {1: "D:", 2: "E:"}
        stub = SimpleNamespace(
            lib=SimpleNamespace(rows=lambda ids: rows, disk=lambda did: disks.get(did)),
            state=SimpleNamespace(letter=lambda did: letras.get(did)),
            jobs=SimpleNamespace(add=mock.Mock()),
            toast=mock.Mock(),
        )

        MainWindow.transcribe(stub, 1, [1, 2, 3, 4, 5, 6])

        self.assertEqual(stub.jobs.add.call_args_list, [
            mock.call("whisper", 1, "D1", files=[1, 2]),
            mock.call("whisper", 2, "D2", files=[4, 6]),
        ])
        stub.toast.assert_called_once_with("Transcripción en cola.")


# --------------------------------------------------------------------------- 3 copia catálogo
class InlineThread:
    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


class TestBackupSignal(GuiCase):
    def test_avisa_con_senal_de_qt_y_no_con_qtime_singleshot(self):
        w = SimpleNamespace(
            state=SimpleNamespace(settings={"backup_dir": ""}),
            sidebar=SimpleNamespace(mascot=mock.Mock()),
            toast=mock.Mock(),
        )
        # se conecta igual que al construir la ventana
        recibidos = []
        w.backup_done = type("Senal", (), {"connect": lambda self, slot: recibidos.append(slot),
                                           "emit": lambda self, *a: [s(*a) for s in recibidos]})()
        w.backup_done.connect(lambda ok, silent, err: MainWindow._backup_finished(w, ok, silent, err))

        with mock.patch.object(mainwindow_mod, "backup") as bk, \
                mock.patch.object(mainwindow_mod.threading, "Thread", InlineThread), \
                mock.patch.object(mainwindow_mod.QTimer, "singleShot",
                                  side_effect=AssertionError("no debe usar QTimer.singleShot")):
            MainWindow.backup_now(w, silent=False)

        bk.backup.assert_called_once_with()
        w.toast.assert_called_once_with("Copia del catálogo hecha.")
        self.assertIn("last_backup", w.state.settings)


# --------------------------------------------------------------------------- 4 mirror
class TestMirrorAviso(GuiCase):
    def stub(self, backup_row):
        stub = SimpleNamespace(
            lib=SimpleNamespace(backup=lambda bid: backup_row),
            state=SimpleNamespace(settings={"auto_mirror": False}),
            sidebar=SimpleNamespace(mascot=SimpleNamespace(say=mock.Mock(), event_=mock.Mock())),
            toast=mock.Mock(),
            jobs=SimpleNamespace(add=mock.Mock()),
        )
        stub._mirror_missing_text = lambda r, b: MainWindow._mirror_missing_text(stub, r, b)
        return stub

    def test_copy_pending_no_dice_al_dia_y_dice_que_falta(self):
        b = {"label": "COPIA", "missing_files": 3, "missing_bytes": 1500, "message": ""}
        stub = self.stub(b)
        job = SimpleNamespace(
            kind="mirror-copy", state="hecho", disk_name="A", backup_id=5, disk_id=1,
            message="", title="", result={"kind": "copy", "state": "pending", "copied": 2,
                                          "copied_bytes": 100, "failed": 0, "retired": 0},
        )
        MainWindow._mirror_finished(stub, job)

        textos = ([c.args[0] for c in stub.sidebar.mascot.say.call_args_list]
                  + [c.args[0] for c in stub.toast.call_args_list])
        self.assertTrue(textos)
        self.assertFalse(any("al día" in t for t in textos), textos)
        self.assertTrue(any("faltan 3 ficheros" in t for t in textos), textos)


# --------------------------------------------------------------------------- 5 ficha desde copia
class TestFichaDesdeCopia(CatalogCase):
    def setUp(self):
        super().setUp()
        self.did = self.add_disk("Original")
        self.fid = self.add_folder(self.did, "Carpeta", "Carpeta")
        self.file_id = self.add_file(self.did, self.fid, "a.mp4", "Carpeta\\a.mp4")
        self.state = FakeState(self.lib)
        self.state.source_roots[self.did] = "H:\\copia\\"
        self.info = InfoPanel(self.state)
        self.addCleanup(self.info.deleteLater)

    def test_fichero_servido_desde_su_copia_reproduce_y_abre_carpeta(self):
        self.info.show_file(self.lib.file(self.file_id))
        botones = {b.text(): b for b in self.info.actions.findChildren(QPushButton)}
        self.assertIn("Reproducir", botones)
        self.assertIn("Carpeta", botones)
        self.assertTrue(botones["Reproducir"].isEnabled())
        self.assertTrue(botones["Carpeta"].isEnabled())

    def test_carpeta_servida_desde_su_copia_abre_en_windows(self):
        self.info.show_folder(self.lib.folder(self.fid))
        botones = {b.text(): b for b in self.info.actions.findChildren(QPushButton)}
        self.assertIn("Abrir en Windows", botones)
        self.assertTrue(botones["Abrir en Windows"].isEnabled())


# --------------------------------------------------------------------------- 6 selección múltiple
class TestSeleccionMultiple(GuiCase):
    def test_show_multi_usa_selection_totals_con_todos_los_ids(self):
        ids = list(range(120000))
        calls = {}

        def totals(values):
            calls["ids"] = values
            return {"size": 1500000000, "seconds": 3725.5, "disks": ["A", "B"]}

        fake_lib = SimpleNamespace(selection_totals=totals,
                                   rows=mock.Mock(side_effect=AssertionError("no debe leer filas")))
        state = FakeState(fake_lib)
        info = InfoPanel(state)
        self.addCleanup(info.deleteLater)

        info.show_multi(ids)

        self.assertEqual(len(calls["ids"]), 120000)
        fake_lib.rows.assert_not_called()
        self.assertIn("1,5 GB", info.kv.text())
        self.assertIn("A, B", info.kv.text())

    def test_valorar_varios_en_ficha_pide_confirmacion_con_el_numero(self):
        fake_lib = SimpleNamespace(selection_totals=lambda ids: {"size": 0, "seconds": 0.0, "disks": []},
                                   set_rating=mock.Mock())
        state = FakeState(fake_lib)
        info = InfoPanel(state)
        self.addCleanup(info.deleteLater)
        info.cur = ("multi", [1, 2])

        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as q:
            info._rate(4)
        self.assertIn("2", q.call_args.args[2])
        fake_lib.set_rating.assert_not_called()

        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            info._rate(4)
        fake_lib.set_rating.assert_called_once_with([1, 2], 4)

    def test_valorar_varios_en_biblioteca_pide_confirmacion_y_una_sola_transaccion(self):
        lib = SimpleNamespace(set_rating=mock.Mock())
        stub = SimpleNamespace(lib=lib, state=SimpleNamespace(files_changed=SimpleNamespace(emit=mock.Mock())),
                               info=SimpleNamespace(refresh=mock.Mock()))
        with mock.patch.object(library_page_mod.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.No) as q:
            LibraryPage._rate(stub, [1, 2, 3], 5)
        self.assertIn("3", q.call_args.args[2])
        lib.set_rating.assert_not_called()

        with mock.patch.object(library_page_mod.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes):
            LibraryPage._rate(stub, [1, 2, 3], 5)
        lib.set_rating.assert_called_once_with([1, 2, 3], 5)
        stub.info.refresh.assert_called_once_with()

    def test_export_menu_calcula_la_seleccion_una_sola_vez(self):
        fake_menu = mock.MagicMock()
        stub = SimpleNamespace(
            selected_file_ids=mock.Mock(return_value=[1]),
            model=SimpleNamespace(file_ids=lambda: [1, 2]),
            exp_btn=SimpleNamespace(rect=lambda: QRect(0, 0, 10, 10),
                                    mapToGlobal=lambda p: QPoint(0, 0)),
            export_cb=None,
        )
        with mock.patch.object(library_page_mod, "QMenu", return_value=fake_menu):
            LibraryPage._export_menu(stub)
        self.assertEqual(stub.selected_file_ids.call_count, 1)


# --------------------------------------------------------------------------- 7 buscar carpeta
class TestBuscarCarpeta(CatalogCase):
    def test_por_id_y_descendientes_no_por_nombre(self):
        did = self.add_disk("D")
        root = self.add_folder(did, "", "")
        a = self.add_folder(did, "Rodaje", "Rodaje", parent_id=root)
        a_sub = self.add_folder(did, "Día 1", "Rodaje\\Día 1", parent_id=a)
        b = self.add_folder(did, "Rodaje", "Otra\\Rodaje", parent_id=root)
        f1 = self.add_file(did, a, "uno.mp4", "Rodaje\\uno.mp4")
        f2 = self.add_file(did, a_sub, "dos.mp4", "Rodaje\\Día 1\\dos.mp4")
        f3 = self.add_file(did, b, "tres.mp4", "Otra\\Rodaje\\tres.mp4")
        f4 = self.add_file(did, root, "cuatro.mp4", "cuatro.mp4")

        page = LibraryPage(FakeState(self.lib), FakeInfo())
        self.addCleanup(page.deleteLater)

        page.search_folder(self.lib.folder(a))

        self.assertEqual(set(page.model.file_ids()), {f1, f2})
        self.assertNotIn(f3, page.model.file_ids())
        self.assertNotIn(f4, page.model.file_ids())

        page._sort("nombre")                                   # reordenar no sale de la carpeta
        self.assertEqual(page.model.file_ids(), [f2, f1])
        page.rerun()
        self.assertEqual(page.model.file_ids(), [f2, f1])
        page.run_query("")
        page.rerun()
        self.assertIn(f3, page.model.file_ids())


# --------------------------------------------------------------------------- 8 varios
class TestPunto8(CatalogCase):
    def test_resaltado_una_expresion_sobre_texto_escapado(self):
        segs = [{"start": 0, "text": "<casa> y casa"}]
        salida = InfoPanel._render_transcript(SimpleNamespace(highlight=["casa", "casa"]), segs)
        self.assertEqual(salida.count('<span style="background:'), 2)
        self.assertIn("&lt;<span", salida)
        self.assertNotIn("<casa>", salida)

    def test_explorar_disco_sin_escanear_vacia_la_ficha(self):
        did = self.add_disk("Sin escanear")
        page = LibraryPage(FakeState(self.lib), FakeInfo())
        self.addCleanup(page.deleteLater)
        eventos = []
        page.selection_changed.connect(eventos.append)

        page.explore(None, disk_id=did)

        self.assertEqual(eventos, [None])

    def test_excluir_quita_guiones_iniciales(self):
        lib = SimpleNamespace(disks=lambda: [], collections=lambda: [], tag_names=lambda: [],
                              baskets=lambda: [], facets=lambda: {"cameras": []})
        dlg = AdvancedSearchDialog(lib, "")
        self.addCleanup(dlg.deleteLater)
        dlg.exclude.setText("-carga -bruma")
        self.assertEqual(dlg.query_text(), "-carga -bruma")

    def test_coleccion_repetida_avisa(self):
        state = SimpleNamespace(
            lib=SimpleNamespace(collections=lambda: [{"id": 1, "name": "Documental"}],
                                add_collection=mock.Mock(), rename_collection=mock.Mock()),
            catalog_changed=SimpleNamespace(emit=mock.Mock()),
        )
        stub = SimpleNamespace(state=state)
        stub._collection_name_taken = lambda name, exclude_id=None: Sidebar._collection_name_taken(
            stub, name, exclude_id)
        with mock.patch.object(sidebar_mod.QInputDialog, "getText", return_value=("documental", True)), \
                mock.patch.object(sidebar_mod.QMessageBox, "warning") as warn:
            Sidebar._new_collection(stub)
        warn.assert_called_once()
        self.assertIn("documental", warn.call_args.args[2])
        state.lib.add_collection.assert_not_called()

        with mock.patch.object(sidebar_mod.QInputDialog, "getText", return_value=("Documental", True)), \
                mock.patch.object(sidebar_mod.QMessageBox, "warning") as warn:
            Sidebar._rename_collection(stub, 2)
        warn.assert_called_once()
        state.lib.rename_collection.assert_not_called()

    def test_menu_en_el_hueco_vacio_ofrece_nueva_coleccion(self):
        tree = SimpleNamespace(itemAt=lambda pos: None,
                               viewport=lambda: SimpleNamespace(mapToGlobal=lambda p: p))
        stub = SimpleNamespace(tree=tree, state=SimpleNamespace(lib=None), _new_collection=lambda: None)
        with mock.patch.object(sidebar_mod, "QMenu") as menu_cls:
            Sidebar._menu(stub, QPoint(0, 0))
        self.assertEqual(menu_cls.return_value.addAction.call_args.args[0], "Nueva colección…")

    def test_fichero_movido_con_disco_conectado_mensaje_propio(self):
        toast = mock.Mock()
        state = SimpleNamespace(open_file=lambda r: False, source_root=lambda did: "D:\\")
        model = SimpleNamespace(
            entry=lambda row: ("file", {"id": 1}),
            file_row=lambda row: {"id": 1, "name": "clip.mp4", "disk_id": 1, "disk_name": "Disco"},
        )
        stub = SimpleNamespace(model=model, state=state,
                               window=lambda: SimpleNamespace(toast=toast), explore=lambda *a: None)
        LibraryPage._activate(stub, 0)
        mensaje = toast.call_args.args[0]
        self.assertNotIn("no está conectado", mensaje)
        self.assertIn("movido", mensaje)

    def test_dialogo_nombre_fichero_movido_mensaje_propio(self):
        class Lib:
            def find_folders_by_name(self, text, limit=200):
                return []

            def find_files_by_name(self, text, limit=200):
                return [{"id": 1, "disk_id": 1, "name": "clip.mp4", "path": "Carpeta\\clip.mp4",
                         "kind": "video", "shoot_date": None, "disk_name": "Disco"}]

        state = FakeState(Lib())
        state.source_roots[1] = "D:\\"
        state.open_result = False
        dlg = NameSearchDialog(state)
        self.addCleanup(dlg.deleteLater)
        dlg.edit.setText("clip")
        dlg.refresh()
        item = next(dlg.listw.item(i) for i in range(dlg.listw.count())
                    if dlg.listw.item(i).data(256))
        dlg._activate(item)
        self.assertNotIn("no está conectado", dlg.status.text())
        self.assertIn("movido", dlg.status.text())

    def test_cambio_cuadricula_lista_sincroniza_seleccion(self):
        did = self.add_disk("D")
        fid = self.add_folder(did, "", "")
        for i in range(3):
            self.add_file(did, fid, f"c{i}.mp4", f"c{i}.mp4")
        page = LibraryPage(FakeState(self.lib), FakeInfo())
        self.addCleanup(page.deleteLater)
        page.model.set_files([1, 2, 3])
        page.set_view("grid")
        page.grid.setCurrentIndex(page.model.index(1, 0))      # como un clic
        page.set_view("list")
        self.assertEqual(page.selected_file_ids(), [2])
        page.set_view("grid")
        self.assertEqual(page.selected_file_ids(), [2])

    def test_seleccionar_en_cuadricula_avisa_a_la_ficha(self):
        did = self.add_disk("D")
        fid = self.add_folder(did, "", "")
        ids = [self.add_file(did, fid, f"c{i}.mp4", f"c{i}.mp4") for i in range(3)]
        page = LibraryPage(FakeState(self.lib), FakeInfo())
        self.addCleanup(page.deleteLater)
        page.model.set_files(ids)
        for view in ("grid", "list"):
            page.set_view(view)
            page.current_view().clearSelection()
            seen = []
            page.selection_changed.connect(seen.append)
            page.current_view().setCurrentIndex(page.model.index(0, 0))
            self.assertEqual(seen[-1][0], "file", view)
            page.current_view().selectAll()
            self.assertEqual(seen[-1], ("multi", ids), view)
            page.selection_changed.disconnect(seen.append)

    def test_exportar_pdf_con_espera_y_captura_de_errores(self):
        class W(MainWindow):
            def __init__(self):
                QMainWindow.__init__(self)
                self.lib = SimpleNamespace(disk=lambda did: {"name": "D"})
                self.toast = mock.Mock()
                self.sidebar = SimpleNamespace(mascot=SimpleNamespace(event_=mock.Mock()))

            def _layout_state(self):
                return {}

        w = W()
        formas = []

        def fallar(lib, did, path):
            formas.append(w.cursor().shape())
            raise OSError("disco lleno")

        with mock.patch.object(mainwindow_mod.QFileDialog, "getSaveFileName",
                               return_value=("C:\\ficha.pdf", "PDF (*.pdf)")), \
                mock.patch.object(mainwindow_mod.EX, "export_disk_sheet", side_effect=fallar), \
                mock.patch.object(mainwindow_mod.QMessageBox, "warning") as warn:
            MainWindow.export_disk_sheet(w, 3)
        self.assertEqual(formas, [mainwindow_mod.Qt.CursorShape.WaitCursor])
        warn.assert_called_once()
        self.assertIn("disco lleno", str(warn.call_args.args))
        self.assertNotEqual(w.cursor().shape(), mainwindow_mod.Qt.CursorShape.WaitCursor)

        formas.clear()
        with mock.patch.object(mainwindow_mod.QFileDialog, "getSaveFileName",
                               return_value=("C:\\lista.pdf", "PDF (*.pdf)")), \
                mock.patch.object(mainwindow_mod.EX, "export_pdf",
                                  side_effect=lambda lib, ids, path, title: (
                                      formas.append(w.cursor().shape()), (_ for _ in ()).throw(OSError("fallo pdf")))), \
                mock.patch.object(mainwindow_mod.QMessageBox, "warning") as warn:
            MainWindow.export(w, "pdf", [1], "T")
        self.assertEqual(formas, [mainwindow_mod.Qt.CursorShape.WaitCursor])
        warn.assert_called_once()
        self.assertIn("fallo pdf", str(warn.call_args.args))

    def test_miniatura_con_error_registra_y_no_cachea(self):
        class Malo:
            def execute(self, *args, **kwargs):
                raise sqlite3.OperationalError("base bloqueada")

        with mock.patch.object(common_mod.db, "thumbs", return_value=Malo()), \
                self.assertLogs("diogenes.gui.common", level="WARNING") as logs:
            loader = common_mod.ThumbLoader()
            loader._timer.stop()
            loader.q.put((7, 0))
            limite = time.time() + 2
            while (7, 0) not in loader._images and time.time() < limite:
                time.sleep(0.01)
            self.assertIn((7, 0), loader._images)
            loader._drain()
        self.assertFalse(loader.has(7, 0))
        self.assertNotIn((7, 0), loader.cache)
        self.assertNotIn((7, 0), loader.pending)
        self.assertTrue(any("7" in line for line in logs.output), logs.output)

    def test_preferencias_delete_later_tras_exec(self):
        dlg = mock.MagicMock()
        dlg.exec.return_value = False
        stub = SimpleNamespace(state=mock.Mock(), jobs=mock.Mock(), appearance=None)
        with mock.patch.object(mainwindow_mod, "SettingsDialog", return_value=dlg) as dlg_cls:
            MainWindow.open_settings(stub)
        dlg_cls.assert_called_once_with(stub.state, stub.jobs, stub)
        dlg.deleteLater.assert_called_once_with()

    def test_quitar_set_scope_si_nadie_lo_usa(self):
        self.assertFalse(hasattr(LibraryPage, "set_scope"))


# --------------------------------------------------------------------------- 9 closeEvent
class TestCloseEvent(GuiCase):
    class W(MainWindow):
        def __init__(self):
            QMainWindow.__init__(self)
            self.jobs = SimpleNamespace(active=lambda: [], stop_all=mock.Mock())
            self.baskets = SimpleNamespace(copying=lambda: True, cancel_copy=mock.Mock())
            self.info = SimpleNamespace(flush_notes=mock.Mock())
            self.state = SimpleNamespace(settings=SimpleNamespace(data={}, save=mock.Mock()))
            self.visual = SimpleNamespace(shutdown=mock.Mock())

        def _layout_state(self):
            return {}

    def test_la_ficha_real_tiene_lo_que_llama_el_cierre(self):
        self.assertTrue(callable(InfoPanel.flush_notes))

    def test_si_hay_copia_de_cesta_pregunta_y_si_se_cancela_no_cierra(self):
        w = self.W()
        e = QCloseEvent()
        with mock.patch.object(mainwindow_mod.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.No) as q:
            MainWindow.closeEvent(w, e)
        q.assert_called_once()
        self.assertIn("cesta", q.call_args.args[1].lower())
        self.assertFalse(e.isAccepted())
        w.baskets.cancel_copy.assert_not_called()
        w.state.settings.save.assert_not_called()

    def test_si_se_cierra_cancela_limpio_y_espera(self):
        w = self.W()
        e = QCloseEvent()
        with mock.patch.object(mainwindow_mod.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes):
            MainWindow.closeEvent(w, e)
        w.baskets.cancel_copy.assert_called_once_with(BASKET_CANCEL_WAIT_S)
        self.assertGreater(BASKET_CANCEL_WAIT_S, 0)
        w.info.flush_notes.assert_called_once_with()
        w.state.settings.save.assert_called_once_with()
        w.jobs.stop_all.assert_called_once_with()
        w.visual.shutdown.assert_called_once_with()
        self.assertTrue(e.isAccepted())


# --------------------------------------------------------------------------- 10 avisos
class TestAvisos(GuiCase):
    class W(MainWindow):
        def __init__(self):
            QMainWindow.__init__(self)
            self.state = SimpleNamespace(settings=SimpleNamespace(warning=""))
            self.toast = mock.Mock()

        def _layout_state(self):
            return {}

    def test_settings_warning_se_muestra_al_abrir_la_ventana(self):
        w = self.W()
        w.state.settings.warning = "settings.json está dañado"
        w.showEvent(QShowEvent())
        w.toast.assert_called_once_with("settings.json está dañado")
        w.toast.reset_mock()
        w.showEvent(QShowEvent())
        w.toast.assert_not_called()

    def test_visual_error_deja_de_aparecer_como_en_curso(self):
        class FakeLib:
            def search(self, text, extra_ids=None):
                from diogenes.core.query import parse
                return SimpleNamespace(ids=[], query=parse(text), elapsed=0.0, disks=0)

            def tag_names(self):
                return []

        class FakeVisual:
            def __init__(self):
                self.ready = True

            def available(self):
                return True

            def query(self, text, cb):
                pass

        page = LibraryPage(FakeState(FakeLib()), FakeInfo())
        self.addCleanup(page.deleteLater)
        page.visual_client = FakeVisual()
        page.run_query("hombre")
        self.assertIn("buscando también por contenido visual", page.res_lab.text())
        page.visual_failed("servidor caído")
        self.assertNotIn("buscando", page.res_lab.text().lower())
        self.assertIn("servidor caído", page.flags.text())

    def test_visual_client_no_llama_al_callback_vacio_si_falla(self):
        client = VisualClient(SimpleNamespace())
        llamado = mock.Mock()
        client.callbacks[1] = llamado
        client.queue.append((1, "consulta"))
        client._fail("servidor caído")
        llamado.assert_not_called()

    def test_ventana_ensena_error_visual_y_avisa_a_la_busqueda(self):
        script = (
            "import sys; sys.path.insert(0, 'app'); "
            "from unittest import mock; "
            "from PySide6.QtWidgets import QApplication; app=QApplication([]); "
            "from diogenes.core import drives; "
            "drives.quick_signature=mock.Mock(return_value=0); "
            "drives.list_volumes=mock.Mock(return_value=[]); "
            "from diogenes.gui import skin as S; S.load(); "
            "from diogenes.gui import mainwindow as mw; "
            "from diogenes.gui.visual_client import VisualClient; "
            "mw.MainWindow._auto_backup=lambda self: None; "
            "mw.MainWindow._check_components=lambda self: None; "
            "mw.MainWindow._welcome=lambda self: None; "
            "VisualClient.warmup=lambda self: None; "
            "w=mw.MainWindow(); "
            "toasts=[]; "
            "w.toast=lambda text, *a, **k: toasts.append(text); "
            "w.library.visual_failed=lambda msg: toasts.append('vf:' + msg); "
            "w.visual.error.emit('servidor caído'); "
            "w.state.settings.warning='aviso de ajustes'; "
            "w.show(); app.processEvents(); "
            "ok=(any('servidor caído' in t for t in toasts) and "
            "    'vf:servidor caído' in toasts and "
            "    any('aviso de ajustes' in t for t in toasts)); "
            "print('OK' if ok else 'FALLO ' + repr(toasts))"
        )
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, DIOGENES_DATA=tmp, QT_QPA_PLATFORM="offscreen")
            r = subprocess.run([sys.executable, "-I", "-c", script], cwd=str(paths.ROOT),
                               env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
