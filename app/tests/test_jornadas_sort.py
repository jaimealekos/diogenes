"""Pruebas de la tabla de jornadas: orden por columnas y filtro tras ordenar."""
from __future__ import annotations

import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from diogenes.gui.pages import JornadasPage


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _FakeLib:
    def __init__(self, rows):
        self.rows = rows

    def collections(self):
        return []

    def days(self, collection_id=None):
        return {}

    def jornadas(self, collection_id=None, limit=5000):
        return list(self.rows)


class _FakeState:
    def __init__(self, rows):
        self.lib = _FakeLib(rows)
        self.catalog_changed = _Sig()
        self.open_folder_requested = _Sig()


def row(fid, fecha, jornada, disco, ficheros, segundos):
    return {"id": fid, "date_hint": fecha, "name": jornada, "disk_name": disco,
            "file_count": ficheros, "media_seconds": segundos}


ROWS = [
    row(1, "2026-12-09", "2026.12.09 - Puerto", "RODAJE-ATENAS", 34, 885),
    row(2, "2026-11-29", "2026.11.29 - Agora", "RODAJE-ATENAS", 111, 1577),
    row(3, "2026-11-27", "2026.11.27 - Fuente", "RODAJE-CORINTO", 9, 540),
]


class TestJornadasSort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.page = JornadasPage(_FakeState(ROWS))
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.table = self.page.table

    def column(self, col):
        return [self.table.item(i, col).text() for i in range(self.table.rowCount())]

    def test_orden_inicial_por_fecha_descendente(self):
        self.assertEqual(self.column(0), ["09/12/2026", "29/11/2026", "27/11/2026"])
        self.assertTrue(self.table.isSortingEnabled())

    def test_orden_fecha_ascendente(self):
        self.table.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.column(0), ["27/11/2026", "29/11/2026", "09/12/2026"])

    def test_orden_jornada_y_disco_por_texto(self):
        self.table.sortItems(1, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.column(1), sorted(r["name"] for r in ROWS))
        self.table.sortItems(2, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.column(2), ["RODAJE-ATENAS", "RODAJE-ATENAS", "RODAJE-CORINTO"])

    def test_orden_ficheros_por_numero(self):
        self.table.sortItems(3, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.column(3), ["9", "34", "111"])
        self.table.sortItems(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual(self.column(3), ["111", "34", "9"])

    def test_orden_material_por_duracion(self):
        self.table.sortItems(4, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.column(4), ["9 min 00 s", "14 min 45 s", "26 min 17 s"])
        self.table.sortItems(4, Qt.SortOrder.DescendingOrder)
        self.assertEqual(self.column(4), ["26 min 17 s", "14 min 45 s", "9 min 00 s"])

    def test_filtro_sigue_ocultando_lo_mismo_tras_ordenar(self):
        self.page.filter.setText("agora")
        visible = lambda: [i for i in range(self.table.rowCount()) if not self.table.isRowHidden(i)]
        self.assertEqual(visible(), [1])
        self.table.sortItems(3, Qt.SortOrder.AscendingOrder)
        self.assertEqual(visible(), [2])
        self.assertEqual(self.table.item(visible()[0], 1).text(), "2026.11.29 - Agora")

    def test_recargar_conserva_el_orden_elegido(self):
        self.table.sortItems(3, Qt.SortOrder.AscendingOrder)
        self.page.reload()
        self.assertEqual(self.column(3), ["9", "34", "111"])


if __name__ == "__main__":
    unittest.main()
