"""Pruebas de la búsqueda avanzada: composición de la orden y ventana de controles."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtWidgets import QApplication

from diogenes.core.query import compose, decompose, parse
from diogenes.gui.advanced_search import AdvancedSearchDialog


class TestCompose(unittest.TestCase):
    def test_orden_de_las_partes(self):
        text = compose("manifestación", ["carga"], [("--res", "fhd"), ("--desde", "2014")], "+fecha")
        self.assertEqual(text, "manifestación -carga --res fhd --desde 2014 --orden +fecha")

    def test_excluidas_vacias_y_con_espacios(self):
        self.assertEqual(compose("", ["", "foo bar", "baz"], []), "-foo -bar -baz")

    def test_valores_con_espacios_entre_comillas(self):
        self.assertEqual(compose("", [], [("--dice", "presupuestos del año")]),
                         '--dice "presupuestos del año"')
        self.assertEqual(compose("", [], [("--parece", '"plano aéreo"')]),
                         '--parece "plano aéreo"')

    def test_condicion_vacia_se_omite(self):
        self.assertEqual(compose("x", [], [("--cam", ""), ("--dice", "")]), "x")

    def test_orden_omitido_con_fecha_y_presente_con_mas_fecha(self):
        self.assertEqual(compose("", [], []), "")
        self.assertEqual(compose("", [], [], "fecha"), "")
        self.assertEqual(compose("", [], [], ""), "")
        self.assertEqual(compose("", [], [], "+fecha"), "--orden +fecha")

    def test_recorta_palabras_y_excluidas(self):
        self.assertEqual(compose("  foo  ", ["  bar  "], []), "foo -bar")


class TestDecompose(unittest.TestCase):
    def test_piezas(self):
        words, excluded, conditions, order = decompose('"rodea el congreso" -carga --cam canon --orden +fecha')
        self.assertEqual(words, '"rodea el congreso"')
        self.assertEqual(excluded, ["carga"])
        self.assertEqual(conditions, [("--cam", "canon")])
        self.assertEqual(order, "+fecha")

    def test_etiqueta_vuelve_como_flag(self):
        self.assertEqual(decompose("#entrevista")[2], [("--tag", "entrevista")])

    def test_vacio(self):
        self.assertEqual(decompose(""), ("", [], [], "fecha"))

    def test_ida_y_vuelta(self):
        texts = (
            "manifestación -carga --res fhd --desde 2014",
            '"rodea el congreso" --cam canon --dur >30s',
            '#entrevista --est >=4 --dice "presupuestos"',
            '--parece "plano aéreo" --orden +fecha',
            "",
        )
        for text in texts:
            with self.subTest(text=text):
                original = parse(text)
                vuelta = parse(compose(*decompose(text)))
                self.assertEqual(vuelta.words, original.words)
                self.assertEqual(vuelta.excluded, original.excluded)
                self.assertEqual(vuelta.flags, original.flags)
                self.assertEqual(vuelta.visual, original.visual)
                self.assertEqual(vuelta.order, original.order)


class FakeLib:
    def disks(self):
        return [{"name": "RAW-1"}, {"name": "Archivo"}]

    def collections(self):
        return [{"name": "Documental"}]

    def tag_names(self):
        return ["entrevista", "paisaje"]

    def baskets(self):
        return [{"name": "Proyecto X"}]

    def facets(self):
        return {"cameras": ["canon", "a7s"]}


class GuiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.lib = FakeLib()

    def row(self, dialog, flag):
        return next(r for r in dialog.rows if r.flag.currentData() == flag)


class TestAdvancedSearchDialog(GuiTestCase):
    def test_precarga_numericas_y_combos(self):
        text = 'manifestación --res >30s --dur 1m-10m --disco RAW-1 --cam canon --orden +fecha'
        dialog = AdvancedSearchDialog(self.lib, text)
        self.assertEqual(dialog.words.text(), "manifestación")
        self.assertEqual(len(dialog.rows), 4)

        res = self.row(dialog, "--res")
        self.assertEqual(res.op.currentData(), ">")
        self.assertEqual(res.v1.text(), "30s")
        self.assertTrue(res.v2.isHidden())

        dur = self.row(dialog, "--dur")
        self.assertEqual(dur.op.currentData(), "entre")
        self.assertEqual((dur.v1.text(), dur.v2.text()), ("1m", "10m"))
        self.assertFalse(dur.v2.isHidden())

        disco = self.row(dialog, "--disco")
        self.assertTrue(disco.combo.isEditable())
        self.assertEqual(disco.combo.currentText(), "RAW-1")
        self.assertEqual(self.row(dialog, "--cam").combo.currentText(), "canon")
        self.assertEqual(dialog.order.currentData(), "+fecha")
        self.assertEqual(dialog.query_text(), text)

    def test_texto_vacio_deja_una_fila_vacia(self):
        dialog = AdvancedSearchDialog(self.lib, "")
        self.assertEqual(len(dialog.rows), 1)
        self.assertEqual(dialog.rows[0].value_text(), "")
        self.assertEqual(dialog.query_text(), "")

    def test_opciones_sin_orden_y_con_su_descripcion(self):
        dialog = AdvancedSearchDialog(self.lib, "")
        combo = dialog.rows[0].flag
        self.assertEqual(combo.itemText(0), "resolución (--res)")
        flags = [combo.itemData(i) for i in range(combo.count())]
        self.assertNotIn("--orden", flags)

    def test_anadir_y_quitar_filas(self):
        dialog = AdvancedSearchDialog(self.lib, "manifestación --res fhd")
        self.assertEqual(len(dialog.rows), 1)
        dialog._add_row()
        self.assertEqual(len(dialog.rows), 2)
        self.assertEqual(dialog.query_text(), "manifestación --res fhd")

        dialog.rows[0].remove_btn.click()
        self.assertEqual(len(dialog.rows), 1)
        self.assertEqual(dialog.query_text(), "manifestación")

    def test_entre_con_un_solo_valor_omite_la_condicion(self):
        dialog = AdvancedSearchDialog(self.lib, "")
        row = dialog.rows[0]
        row.op.setCurrentIndex(row.op.findData("entre"))
        row.v1.setText("1m")
        self.assertEqual(dialog.query_text(), "")
        row.v2.setText("10m")
        self.assertEqual(dialog.query_text(), "--res 1m-10m")

    def test_cambiar_la_opcion_vacia_el_valor(self):
        dialog = AdvancedSearchDialog(self.lib, "--res 5")
        row = dialog.rows[0]
        self.assertEqual(row.value_text(), "5")
        row.flag.setCurrentIndex(row.flag.findData("--codec"))
        self.assertEqual(row.value_text(), "")
        self.assertEqual(row.line.placeholderText(), "h264 · hevc · prores")
        self.assertEqual(dialog.query_text(), "")

    def test_query_text_tras_cambiar_controles(self):
        dialog = AdvancedSearchDialog(self.lib, "")
        dialog.words.setText("rodea el congreso")
        dialog.exclude.setText("carga bruma")
        row = dialog.rows[0]
        row.flag.setCurrentIndex(row.flag.findData("--dur"))
        row.op.setCurrentIndex(row.op.findData(">"))
        row.v1.setText("30s")
        dialog.order.setCurrentIndex(dialog.order.findData("+fecha"))
        self.assertEqual(dialog.query_text(),
                         "rodea el congreso -carga -bruma --dur >30s --orden +fecha")
        self.assertEqual(dialog.preview.text(), dialog.query_text())

    def test_precarga_de_tipo_desconocido_lo_anade(self):
        dialog = AdvancedSearchDialog(self.lib, "--tipo videos")
        row = self.row(dialog, "--tipo")
        self.assertGreaterEqual(row.combo.findText("videos"), 0)
        self.assertEqual(row.value_text(), "videos")
        self.assertEqual(dialog.query_text(), "--tipo videos")

    def test_precarga_de_combo_editable_con_valor_fuera_de_lista(self):
        dialog = AdvancedSearchDialog(self.lib, '--disco "Disco externo"')
        row = self.row(dialog, "--disco")
        self.assertEqual(row.combo.currentText(), "Disco externo")
        self.assertEqual(dialog.query_text(), '--disco "Disco externo"')

    def test_precarga_de_etiqueta(self):
        dialog = AdvancedSearchDialog(self.lib, "--est >=4 #entrevista")
        self.assertEqual(self.row(dialog, "--tag").combo.currentText(), "entrevista")
        self.assertEqual(dialog.query_text(), "--est >=4 --tag entrevista")

    def test_precarga_de_orden_desconocido_lo_conserva(self):
        dialog = AdvancedSearchDialog(self.lib, "x --orden -nombre")
        self.assertEqual(dialog.query_text(), "x --orden -nombre")

    def test_compose_recorta_y_entrecomilla_cualquier_espacio(self):
        self.assertEqual(compose("", [], [("--res", " fhd "), ("--cam", "a\tb")]), '--res fhd --cam "a\tb"')


if __name__ == "__main__":
    unittest.main()
