"""Pruebas de la búsqueda única: bloques de texto y contenido visual."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest
from types import SimpleNamespace

from PySide6.QtCore import QItemSelectionModel, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from diogenes.core.query import compose, decompose, parse
from diogenes.gui.library_page import TEXT_BLOCK_TITLE, VISUAL_BLOCK_TITLE, LibraryPage
from diogenes.gui.results import GridView, ListView, ResultsModel


class TestResultsModelBlocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_blocks_ponen_cabecera_recuento_y_ficheros(self):
        m = ResultsModel(None)
        m.set_blocks([("por nombre y texto", [1, 2]), ("por contenido de la imagen", [3])])
        self.assertEqual(m.entries, [
            ("section", "por nombre y texto · 2"),
            ("file", 1),
            ("file", 2),
            ("section", "por contenido de la imagen · 1"),
            ("file", 3),
        ])
        self.assertEqual(m.file_ids(), [1, 2, 3])

    def test_bloques_vacios_se_omiten(self):
        m = ResultsModel(None)
        m.set_blocks([("por nombre y texto", []), ("por contenido de la imagen", [7]), ("otro", [])])
        self.assertEqual(m.entries, [("file", 7)])

    def test_un_solo_bloque_no_lleva_cabecera(self):
        m = ResultsModel(None)
        m.set_blocks([("por nombre y texto", [4, 5])])
        self.assertEqual(m.entries, [("file", 4), ("file", 5)])

    def test_seccion_no_es_seleccionable_ni_activable(self):
        m = ResultsModel(None)
        m.set_blocks([("por nombre y texto", [1]), ("por contenido de la imagen", [2])])
        idx = m.index(0, 0)
        self.assertEqual(m.data(idx, Qt.ItemDataRole.DisplayRole), "por nombre y texto · 1")
        flags = m.flags(idx)
        self.assertFalse(bool(flags & Qt.ItemFlag.ItemIsSelectable))
        self.assertFalse(bool(flags & Qt.ItemFlag.ItemIsEnabled))

    def test_append_block_conserva_la_seleccion_previa(self):
        m = ResultsModel(None)
        m.set_files([1, 2])
        view = ListView()
        view.setModel(m)
        view.selectionModel().select(m.index(1, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                     QItemSelectionModel.SelectionFlag.Rows)

        m.append_block(VISUAL_BLOCK_TITLE, [3])

        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        self.assertEqual(rows, [1])
        self.assertEqual(m.file_ids(), [1, 2, 3])

    def test_insertar_cabecera_desplaza_la_seleccion(self):
        m = ResultsModel(None)
        m.set_files([1, 2])
        view = ListView()
        view.setModel(m)
        view.selectionModel().select(m.index(1, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                     QItemSelectionModel.SelectionFlag.Rows)

        m.insert_section(0, TEXT_BLOCK_TITLE, 2)

        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        self.assertEqual(rows, [2])
        self.assertEqual(m.entry(2), ("file", 2))

    def test_uniform_item_sizes_sigue_a_las_secciones(self):
        m = ResultsModel(None)
        view = GridView()
        view.setModel(m)
        m.set_blocks([(TEXT_BLOCK_TITLE, [1]), (VISUAL_BLOCK_TITLE, [2])])
        self.assertFalse(view.uniformItemSizes())
        m.set_files([1, 2])
        self.assertTrue(view.uniformItemSizes())


class FakeLib:
    def __init__(self):
        self.calls: list[tuple[str, list[int] | None]] = []
        self.results: dict[str, list[int]] = {}
        self.errors: dict[str, list[str]] = {}

    def search(self, text, extra_ids=None):
        self.calls.append((text, list(extra_ids) if extra_ids is not None else None))
        ids = list(self.results.get(text, []))
        if extra_ids is not None and text in self.results:
            allowed = set(ids)
            ids = [i for i in extra_ids if i in allowed]
        elif extra_ids is not None:
            ids = list(extra_ids)
        query = parse(text)
        query.errors.extend(self.errors.get(text, []))
        return SimpleNamespace(ids=ids, query=query, elapsed=0.05, disks=1)

    def rows(self, ids):
        return {}

    def tag_names(self):
        return []


class FakeVisual:
    def __init__(self, available=True, ready=True):
        self._available = available
        self.ready = ready
        self.calls = []

    def available(self):
        return self._available

    def query(self, text, cb):
        self.calls.append((text, cb))


class FakeState(QObject):
    files_changed = Signal(object)
    connected_changed = Signal()
    catalog_changed = Signal()

    def __init__(self, lib):
        super().__init__()
        self.lib = lib
        self.settings = {"history": [], "show_aux": False, "view": "grid", "thumb_size": 200}
        self.connected = set()


class FakeInfo:
    def __init__(self):
        self.highlight = []

    def refresh(self):
        pass

    def _add_tag(self):
        pass


class TestRunQuery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def page(self, lib, visual):
        p = LibraryPage(FakeState(lib), FakeInfo())
        p.visual_client = visual
        return p

    def test_palabras_muestra_texto_y_luego_dos_bloques_sin_duplicados(self):
        lib = FakeLib()
        lib.results["hombre --cam canon"] = [1, 2]
        resto = compose("", [], [("--cam", "canon")], decompose("hombre --cam canon")[3])
        self.assertEqual(resto, "--cam canon")
        lib.results[resto] = [1, 3, 4]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre --cam canon")
        self.assertEqual(page.model.file_ids(), [1, 2])
        self.assertIn("buscando también por contenido visual", page.res_lab.text())
        self.assertEqual(visual.calls[0][0], "hombre")

        visual.calls[0][1]([4, 2, 9])
        self.assertEqual(lib.calls[-1], (resto, [4, 2, 9]))
        self.assertEqual(page.model.entries, [
            ("section", "por nombre y texto · 2"),
            ("file", 1),
            ("file", 2),
            ("section", "por contenido de la imagen · 1"),
            ("file", 4),
        ])

    def test_sin_texto_y_con_visual_el_bloque_visual_lleva_cabecera(self):
        lib = FakeLib()
        lib.results["hombre"] = []
        lib.results[""] = [2, 3]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre")
        visual.calls[0][1]([2, 3])
        self.assertEqual(page.model.entries, [
            ("section", "por contenido de la imagen · 2"),
            ("file", 2),
            ("file", 3),
        ])
        self.assertIn("por contenido de la imagen", page.res_lab.text())

    def test_errores_visuales_se_anaden_a_los_filtros(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        lib.results[""] = [2]
        lib.errors[""] = ["fallo visual"]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre")
        visual.calls[0][1]([2])
        self.assertIn("fallo visual", page.flags.text())

    def test_seleccion_ignora_secciones(self):
        page = self.page(FakeLib(), None)
        page.model.set_blocks([(TEXT_BLOCK_TITLE, [1]), (VISUAL_BLOCK_TITLE, [2])])
        page.set_view("list")
        page.listv.selectionModel().select(page.model.index(0, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                           QItemSelectionModel.SelectionFlag.Rows)
        self.assertEqual(page.selected_file_ids(), [])

    def test_clic_derecho_en_seccion_no_cambia_la_seleccion(self):
        page = self.page(FakeLib(), None)
        page.model.set_blocks([(TEXT_BLOCK_TITLE, [1]), (VISUAL_BLOCK_TITLE, [2])])
        page.set_view("list")
        page.resize(800, 400)
        page.show()
        self.app.processEvents()
        v = page.listv
        v.selectionModel().select(page.model.index(1, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                  QItemSelectionModel.SelectionFlag.Rows)
        pos = v.visualRect(page.model.index(0, 0)).center()

        page._context(v, pos)

        rows = sorted({i.row() for i in v.selectionModel().selectedIndexes()})
        self.assertEqual(rows, [1])
        page.close()

    def test_visual_todo_duplicado_deja_un_bloque_sin_cabecera(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        lib.results[""] = [1]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre")
        visual.calls[0][1]([1])
        self.assertEqual(page.model.entries, [("file", 1)])
        self.assertNotIn("por contenido de la imagen", page.res_lab.text())

    def test_done_vacio_deja_solo_el_bloque_de_texto_y_sin_error(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre")
        visual.calls[0][1]([])
        self.assertEqual(page.model.entries, [("file", 1)])
        self.assertNotIn("no hay huellas visuales", page.flags.text())
        self.assertNotIn("buscando también por contenido visual", page.res_lab.text())

    def test_parece_funciona_como_antes_y_avisa_si_no_hay_huellas(self):
        lib = FakeLib()
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query('--parece "hombre"')
        self.assertEqual(visual.calls[0][0], "hombre")
        visual.calls[0][1]([])
        self.assertIn("no hay huellas visuales", page.flags.text())

    def test_respuesta_visual_tardia_se_descarta(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        lib.results["mujer"] = [2]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query("hombre")
        viejo = visual.calls[0][1]
        page.run_query("mujer")
        viejo([9])

        self.assertEqual(page.model.file_ids(), [2])
        self.assertFalse(any(k == "section" for k, _ in page.model.entries))

    def test_respuesta_tardia_de_parece_se_descarta(self):
        lib = FakeLib()
        lib.results["mujer"] = [2]
        visual = FakeVisual()
        page = self.page(lib, visual)

        page.run_query('--parece "hombre"')
        viejo = visual.calls[0][1]
        page.run_query("mujer")
        viejo([])

        self.assertNotIn("no hay huellas visuales", page.flags.text())
        self.assertEqual(page.model.file_ids(), [2])

    def test_sin_cliente_visual_solo_bloque_de_texto(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        page = self.page(lib, None)

        page.run_query("hombre")
        self.assertEqual(page.model.entries, [("file", 1)])
        self.assertNotIn("buscando también por contenido visual", page.res_lab.text())

    def test_cliente_no_disponible_solo_bloque_de_texto(self):
        lib = FakeLib()
        lib.results["hombre"] = [1]
        visual = FakeVisual(available=False)
        page = self.page(lib, visual)

        page.run_query("hombre")
        self.assertEqual(page.model.entries, [("file", 1)])
        self.assertEqual(visual.calls, [])


if __name__ == "__main__":
    unittest.main()
