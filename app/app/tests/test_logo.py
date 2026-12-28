"""Logotipo: la escena se reproduce una vez, vuelve al reposo y respeta el ajuste de animaciones de Windows."""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication

from diogenes import DESARROLLO_PROGRAMA, SINOPSIS_PROGRAMA
from diogenes.gui import logo
from diogenes.gui import skin as S
from diogenes.gui.about import AboutDialog
from diogenes.gui.lamina import STATUS_GAP, PlatePanel

app = QApplication.instance() or QApplication([])


class TestScene(unittest.TestCase):
    def setUp(self):
        self.scene = logo.LogoScene("medio.webp", "escena-media.webp")

    def test_se_reproduce_entera_y_vuelve_al_reposo(self):
        still = self.scene.image(48)
        with mock.patch.object(logo, "animations_enabled", return_value=True):
            self.scene.play()
        self.assertNotEqual(self.scene.image(48), still)
        for _ in range(logo.FRAMES):
            self.assertIsNotNone(self.scene.index)
            self.assertEqual(self.scene.image(48).width(), 48)
            self.scene._advance()
        self.assertIsNone(self.scene.index)
        self.assertEqual(self.scene.image(48), still)

    def test_sin_animaciones_en_windows_no_se_mueve(self):
        with mock.patch.object(logo, "animations_enabled", return_value=False):
            self.scene.play()
        self.assertIsNone(self.scene.index)

    def test_las_hojas_llevan_todos_los_fotogramas(self):
        for name in ("escena.webp", "escena-media.webp"):
            sheet = logo._load(S.current().dir / "logo" / name)
            side = sheet.width() // logo.SHEET_COLUMNS
            self.assertEqual(sheet.height(), side * logo.FRAMES // logo.SHEET_COLUMNS, name)


class TestTitle(unittest.TestCase):
    def test_baja_de_tamano_si_la_columna_es_estrecha(self):
        title = logo.TitleButton()
        title.fit(400)
        wide = title.width()
        title.fit(200)
        self.assertLess(title.width(), wide)
        self.assertLessEqual(title.width(), 200)


class TestStatus(unittest.TestCase):
    def test_el_estado_se_queda_con_lo_que_cabe_junto_al_nombre(self):
        panel = PlatePanel(lambda: [])
        fits = []
        panel.status_fits_changed.connect(fits.append)
        full, short = "11,1 TB libres<br>1 nuevo", "1 nuevo"
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        panel.show()                       # oculto, Qt no le avisa de los cambios de tamaño
        self.addCleanup(panel.close)
        panel.resize(400, 400)
        panel.set_status((full, short), "")
        self.assertEqual((panel.status.text(), fits), (full, [True]))
        self.assertEqual(panel.status.geometry().right() + 1, panel.width())
        panel.resize(panel.title.width() + STATUS_GAP + panel.status.width() - 1, 400)
        self.assertEqual((panel.status.text(), panel.status_fits), (short, True))
        panel.resize(150, 400)
        self.assertEqual(fits, [True, False])


class TestFocus(unittest.TestCase):
    def test_solo_se_anima_si_el_foco_llega_con_el_teclado(self):
        title = logo.TitleButton()
        with mock.patch.object(title.scene, "play") as play:
            title.focusInEvent(QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.ActiveWindowFocusReason))
            play.assert_not_called()
            title.focusInEvent(QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
            play.assert_called_once()


class TestAbout(unittest.TestCase):
    def test_textos_dentro_de_su_largo(self):
        self.assertLessEqual(len(SINOPSIS_PROGRAMA), 80)
        self.assertLessEqual(len(DESARROLLO_PROGRAMA), 350)

    def test_se_construye(self):
        self.assertEqual(AboutDialog().windowTitle(), "Acerca de Diogenes")


class TestIcon(unittest.TestCase):
    def test_lleva_los_tamanos_de_windows(self):
        sizes = {s.width() for s in S.current().app_icon().availableSizes()}
        self.assertEqual(sizes, {16, 24, 32, 48, 64, 128, 256})


if __name__ == "__main__":
    unittest.main()
