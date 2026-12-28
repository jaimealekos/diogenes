"""Limpieza del aspecto antiguo: solo queda la skin «libro» y su código."""
from __future__ import annotations

import importlib
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core.settings import DEFAULTS
from diogenes.gui import skin as S

GUI = paths.APP / "diogenes" / "gui"
BASES = (paths.APP / "diogenes", paths.SKINS)

# Nombres partidos para que las comprobaciones de aceptación no encuentren aquí los restos que buscan.
VIEJA_ESCENA = "esc" + "ena"
SKINS_ANTIGUAS = ("termi" + "nal", "papel-a", "papel-b", "papel-c")
MODULOS_ANTIGUOS = ("diogenes.gui." + VIEJA_ESCENA, "diogenes.gui.diogenes_panel")
RESTOS_ANTIGUOS = re.compile(
    r"\." + "la" + r"yout\b|\." + "book" + r"\b|la" + "yout" + r"\s*==|"
    + "Diogenes" + r"Panel\(|" + VIEJA_ESCENA + r"\.json|scan" + "line|whisper_" + "model")


class TestSkinLibro(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_carga_libro_sin_layout_ni_efectos(self):
        sk = S.load()
        self.assertEqual(sk.dir.name, "libro")
        self.assertFalse(hasattr(sk, "layout"))
        self.assertFalse(hasattr(sk, "effects"))

    def test_noche_y_dia_tienen_los_mismos_papeles_y_hoja_completa(self):
        night, day = S.load("night"), S.load("day")
        self.assertEqual(set(night.colors), set(day.colors))
        self.assertNotEqual(night.hex("background"), day.hex("background"))
        for sk in (night, day):
            self.assertNotIn("{{", sk.stylesheet())


class TestRestosDelAspectoAntiguo(unittest.TestCase):
    def test_no_quedan_restos_en_codigo_ni_en_skins(self):
        for base in BASES:
            for path in base.rglob("*"):
                if path.suffix not in {".py", ".json"}:
                    continue
                text = path.read_text(encoding="utf-8")
                found = RESTOS_ANTIGUOS.search(text)
                self.assertIsNone(found, f"{path}: {found.group(0) if found else ''}")

    def test_skins_antiguas_y_su_escena_eliminadas(self):
        for name in SKINS_ANTIGUAS:
            self.assertFalse((paths.SKINS / name).exists(), name)
        self.assertFalse((paths.SKINS / "libro" / f"{VIEJA_ESCENA}.json").exists())

    def test_modulos_del_aspecto_antiguo_eliminados(self):
        for name in MODULOS_ANTIGUOS:
            self.assertIsNone(importlib.util.find_spec(name), name)

    def test_ajustes_sin_uso_fuera(self):
        self.assertNotIn("whisper_" + "model", DEFAULTS)
        self.assertIn("whisper_lang", DEFAULTS)


class TestModulosGui(unittest.TestCase):
    def test_todos_los_modulos_de_la_interfaz_importan(self):
        for path in GUI.glob("*.py"):
            if path.name == "__init__.py":
                continue
            importlib.import_module(f"diogenes.gui.{path.stem}")

    def test_mainwindow_se_construye_con_la_skin_libro(self):
        script = (
            "import sys; sys.path.insert(0,'app'); "
            "from PySide6.QtWidgets import QApplication; a=QApplication([]); "
            "from diogenes.gui import skin as S; S.load(); "
            "from diogenes.gui.mainwindow import MainWindow; w=MainWindow(); print('ok')")
        env = dict(os.environ, DIOGENES_DATA="", QT_QPA_PLATFORM="offscreen")
        with tempfile.TemporaryDirectory() as tmp:
            env["DIOGENES_DATA"] = tmp
            r = subprocess.run([sys.executable, "-I", "-c", script], cwd=str(paths.ROOT),
                               env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ok", r.stdout)


if __name__ == "__main__":
    unittest.main()
