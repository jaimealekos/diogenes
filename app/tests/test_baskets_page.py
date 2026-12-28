"""Página de cestas: lo que crean los modelos se ve, y la recarga no descoloca al usuario."""
from __future__ import annotations

import unittest

from PySide6.QtCore import QObject, Signal

from diogenes.core import model_baskets
from diogenes.gui.pages import BasketsPage
from tests.test_model_access_ui import ModelAccessCase as _Case


class FakeState(QObject):
    connected_changed = Signal()

    def __init__(self, lib):
        super().__init__()
        self.lib = lib
        self.connected = {}


class BasketsPageTest(_Case):
    def setUp(self):
        super().setUp()
        self.mine = [self.con.execute("INSERT INTO baskets(name, created, notes, origin) VALUES(?, '', '', '')",
                                      (name,)).lastrowid for name in ("Alfa", "Zeta")]
        self.con.commit()
        self.page = BasketsPage(FakeState(self.lib), lambda *_: None)
        self.addCleanup(self.page.deleteLater)

    def model_basket(self, name: str, note: str) -> None:
        con = model_baskets.open_writer()
        try:
            file_id = self.con.execute("SELECT MIN(id) FROM files").fetchone()[0]
            model_baskets.create_basket(con, name, note, [file_id])
        finally:
            con.close()

    def test_la_recarga_conserva_la_cesta_elegida(self):
        self.page.list.setCurrentRow(1)
        self.assertEqual(self.page.bid, self.mine[1])
        self.model_basket("Media", "criterio")
        self.page.reload_if_changed()
        texts = [self.page.list.item(i).text() for i in range(self.page.list.count())]
        self.assertEqual(sum("· modelo" in text for text in texts), 1)
        self.assertEqual(self.page.bid, self.mine[1])
        self.assertTrue(self.page.list.currentItem().text().startswith("Zeta"))

    def test_la_nota_se_muestra_como_texto_plano(self):
        note = "<b>minuto 3</b> <img src=x>"
        self.model_basket("Media", note)
        self.page.reload_if_changed()
        row = next(i for i in range(self.page.list.count()) if "modelo" in self.page.list.item(i).text())
        self.page.list.setCurrentRow(row)
        self.assertEqual(self.page.note.toPlainText(), note)
        self.assertFalse(self.page.note.isHidden())


del _Case      # si no, unittest la recoge otra vez desde este módulo

if __name__ == "__main__":
    unittest.main()
