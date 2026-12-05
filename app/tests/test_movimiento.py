"""Movimiento sutil de las láminas (gui/movimiento.py) con la configuración real de la skin «libro»."""
import json
import unittest

import numpy as np
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.gui.movimiento import Motion, build, to_array

SKIN = paths.SKINS / "libro"
SCALE = 0.55

app = QApplication.instance() or QApplication([])


def plate(key: str) -> QImage:
    return QImage(str(SKIN / "laminas" / f"{key}.jpg"))


def config() -> dict:
    return json.loads((SKIN / "movimiento.json").read_text(encoding="utf-8"))


class TestMovimiento(unittest.TestCase):
    def test_todas_las_laminas_tienen_movimiento_y_generan_fotogramas(self):
        cfg = config()
        for i in range(1, 15):
            key = f"L{i:02d}"
            with self.subTest(key):
                self.assertTrue(cfg.get(key), f"{key} sin efectos")
                img = Motion(plate(key), cfg[key]).frame(2.0, SCALE, 12.0)
                self.assertEqual((img.width(), img.height()), (round(744 * SCALE), round(1116 * SCALE)))

    def test_el_fotograma_cambia_con_el_tiempo(self):
        m = Motion(plate("L08"), config()["L08"])
        a = to_array(m.frame(1.0, SCALE, 12.0))
        b = to_array(m.frame(2.5, SCALE, 12.0))
        self.assertGreater(np.abs(a.astype(int) - b.astype(int)).sum(), 0)

    def test_la_deformacion_no_sale_de_su_zona(self):
        box = [0, 0, 744, 330]
        m = Motion(plate("L08"), [{"type": "sway", "box": box, "amp": 3, "speed": 1, "anchor": None}])
        a = to_array(m.frame(1.0, SCALE, 12.0)).astype(int)
        b = to_array(m.frame(2.5, SCALE, 12.0)).astype(int)
        below = int(box[3] * SCALE) + 2
        self.assertGreater(np.abs(a[:below] - b[:below]).sum(), 0)
        self.assertEqual(np.abs(a[below:] - b[below:]).sum(), 0)

    def test_se_detectan_las_estrellas_de_la_lamina_nocturna(self):
        m = Motion(plate("L02"), config()["L02"])
        stars = next(e for e in m.effects if e.name == "estrellas")
        self.assertGreater(len(stars.list), 5)

    def test_el_gnomon_no_da_sombra_de_noche_y_si_de_dia(self):
        cfg = [e for e in config()["L14"] if e["type"] == "gnomon"]
        m = Motion(plate("L14"), cfg)
        night = to_array(m.frame(1.0, SCALE, 3.0)).astype(int)
        noon = to_array(m.frame(1.0, SCALE, 12.0)).astype(int)
        self.assertEqual(np.abs(night - to_array(m.frame(9.0, SCALE, 23.0)).astype(int)).sum(), 0)
        self.assertGreater(np.abs(night - noon).sum(), 0)

    def test_tipo_desconocido_da_error_claro(self):
        with self.assertRaisesRegex(ValueError, "tipo de efecto desconocido"):
            build({"type": "tornado", "name": "x", "box": [0, 0, 1, 1]})


if __name__ == "__main__":
    unittest.main()
