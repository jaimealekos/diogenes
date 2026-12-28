"""Rótulo de la barra superior: enseña la versión más larga que cabe y nunca una cortada."""
import unittest

from PySide6.QtWidgets import QApplication

from diogenes.gui.common import FitLabel


class TestFitLabel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.label = FitLabel()
        self.label.set_variants("3 conectados · 1 nuevo", "1 nuevo")

    def _text_at(self, width):
        self.label.resize(width, 20)
        self.label._choose()
        return self.label.text()

    def test_elige_la_version_que_cabe(self):
        self.assertEqual(self._text_at(1000), "3 conectados · 1 nuevo")
        self.label.setText("1 nuevo")
        short = self.label.sizeHint().width()
        self.assertEqual(self._text_at(short), "1 nuevo")

    def test_sin_sitio_queda_vacio(self):
        self.assertEqual(self._text_at(1), "")


if __name__ == "__main__":
    unittest.main()
