"""Pestaña de modelos de Preferencias: casillas de carpetas, permisos, filtro y guardado."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core import db
from diogenes.core.library import Library
from diogenes.core.model_access import Access, access_to_dict, load_access, resolve
from diogenes.core.settings import Settings
from diogenes.gui.dialogs import SettingsDialog
from diogenes.gui.folder_checks import FolderChecks


class FakeJobs(QObject):
    changed = Signal(object)
    finished = Signal(object)

    def __init__(self):
        super().__init__()
        self.jobs = []
        self.prepared = 0

    def prepare_passages(self):
        self.prepared += 1


class ModelAccessCase(unittest.TestCase):
    """Dos discos: «uno» con Bodas y Rodajes (Madrid, Sevilla), y «dos» con Madrid 2020."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in (("DATA", root), ("CATALOG_DB", root / "catalog.db"), ("THUMBS_DB", root / "thumbs.db"),
                            ("VECTORS_DB", root / "vectors.db"), ("PASSAGES_DB", root / "passages.db"),
                            ("SETTINGS", root / "settings.json"), ("BACKUPS", root / "backups")):
            if hasattr(paths, name):
                patcher = mock.patch.object(paths, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)
        self.lib = Library()
        self.con = self.lib.con
        self.addCleanup(self.con.close)
        col = self.con.execute("INSERT INTO collections(name) VALUES('Prueba')").lastrowid
        self.ids = {}
        for disk, uuid, tree in (("uno", "u1", {"Bodas": 2, "Rodajes": 1, r"Rodajes\Madrid": 3, r"Rodajes\Sevilla": 4}),
                                 ("dos", "u2", {"Madrid 2020": 5})):
            did = self.con.execute("INSERT INTO disks(uuid, name, collection_id) VALUES(?,?,?)",
                                   (uuid, disk, col)).lastrowid
            root_id = self._folder(did, None, "", "")
            self.ids[disk] = root_id
            for path, files in tree.items():
                parent, _, name = path.rpartition("\\")
                fid = self._folder(did, self.ids[parent] if parent else root_id, name, path)
                self.ids[path] = fid
                for n in range(files):
                    self.con.execute("INSERT INTO files(disk_id, folder_id, name, path, kind) VALUES(?,?,?,?,'video')",
                                     (did, fid, f"{n}.mov", f"{path}\\{n}.mov"))
        self.con.commit()

    def _folder(self, disk, parent, name, path):
        return self.con.execute("INSERT INTO folders(disk_id, parent_id, name, path) VALUES(?,?,?,?)",
                                (disk, parent, name, path)).lastrowid


class TestFolderChecks(ModelAccessCase):
    def setUp(self):
        super().setUp()
        self.checks = FolderChecks(self.con, Access())

    def test_desmarcar_una_carpeta_deja_la_raiz_y_esa_carpeta(self):
        self.checks.set([self.ids["Bodas"]], False)
        self.assertEqual(self.checks.state(self.ids["uno"]), "some")
        self.assertEqual(self.checks.files(self.ids["uno"]), [8, 10])
        self.assertEqual(self.checks.rules(), {"u1": {"": True, "Bodas": False}, "u2": {"": True}})

    def test_marcar_el_disco_despues_deja_una_sola_regla(self):
        self.checks.set([self.ids[r"Rodajes\Madrid"]], False)
        self.checks.set([self.ids["uno"]], True)
        self.assertEqual(self.checks.rules()["u1"], {"": True})
        self.assertEqual(self.checks.state(self.ids["uno"]), "all")

    def test_marcar_dentro_de_una_carpeta_apagada(self):
        self.checks.set([self.ids["Rodajes"]], False)
        self.checks.set([self.ids[r"Rodajes\Sevilla"]], True)
        self.assertEqual(self.checks.state(self.ids["Rodajes"]), "some")
        self.assertFalse(self.checks.allows(self.ids["Rodajes"]))
        self.assertEqual(self.checks.rules()["u1"], {"": True, "Rodajes": False, r"Rodajes\Sevilla": True})

    def test_las_reglas_minimas_dicen_lo_mismo_que_las_casillas(self):
        self.checks.set([self.ids["Rodajes"]], False)
        self.checks.set([self.ids[r"Rodajes\Sevilla"], self.ids["dos"]], True)
        r = resolve(self.con, Access(enabled=True, rules=self.checks.rules()))
        self.assertEqual(r.folder_ids, self.checks.resolution.folder_ids)

    def test_nombres_sin_tildes_ni_mayusculas_y_todas_las_palabras(self):
        self.assertEqual(set(self.checks.matches("MÁDRID")), {self.ids["Madrid 2020"], self.ids[r"Rodajes\Madrid"]})
        self.assertEqual(self.checks.matches("2020 madrid"), [self.ids["Madrid 2020"]])
        self.assertEqual(self.checks.matches("uno"), [])

    def test_regla_perdida_se_conserva_hasta_olvidarla(self):
        checks = FolderChecks(self.con, Access(rules={"u1": {"": True, r"Rodajes\Cuenca": False}}))
        self.assertEqual(len(checks.resolution.lost), 1)
        self.assertEqual(checks.state(self.ids["Rodajes"]), "none")
        self.assertIn(r"Rodajes\Cuenca", checks.rules()["u1"])
        checks.forget_lost()
        self.assertEqual(checks.rules()["u1"], {"": True})
        self.assertEqual(checks.state(self.ids["Rodajes"]), "all")


class TestSettingsDialog(ModelAccessCase):
    def setUp(self):
        super().setUp()
        self.jobs = FakeJobs()

    def open(self, access: Access | None = None) -> SettingsDialog:
        settings = Settings()
        if access is not None:
            settings["mcp"] = access_to_dict(access)
        self.state = SimpleNamespace(settings=settings, lib=self.lib)
        dialog = SettingsDialog(self.state, self.jobs)
        self.addCleanup(dialog.deleteLater)
        self.tab = dialog.models
        return dialog

    def test_de_fabrica_apagado_y_con_todo_marcado(self):
        self.open()
        access = self.tab.access()
        self.assertFalse(access.enabled or access.baskets)
        self.assertEqual(access.data, Access().data)
        self.assertTrue(access.new_disks)
        self.assertFalse(self.tab.body.isEnabled())
        self.assertEqual(self.tab.summary, "Con el permiso saldrían 15 de 15 ficheros · 2 de 2 discos")

    def test_marcar_todo_no_enciende_las_cestas(self):
        self.open(Access(enabled=True, data=frozenset()))
        self.tab.data_buttons[0].click()
        self.tab.mark.click()
        self.assertFalse(self.tab.access().baskets)
        self.assertEqual(self.tab.access().data, Access().data)

    def test_desmarcar_y_marcar_todo_alcanzan_lo_no_desplegado(self):
        self.open(Access(enabled=True))
        self.tab.unmark.click()
        self.assertEqual(self.tab.access().rules, {"u1": {"": False}, "u2": {"": False}})
        self.assertEqual(self.tab.summary, "No sale ningún fichero")
        self.tab.mark.click()
        self.assertEqual(self.tab.summary, "Salen los 15 ficheros · 2 de 2 discos")

    def test_con_filtro_solo_cambian_las_coincidencias(self):
        self.open(Access(enabled=True))
        self.tab.filter.setText("madrid")
        self.tab._apply_filter()
        self.assertEqual(self.tab.unmark.text(), "Desmarcar las 2 coincidencias")
        self.tab.unmark.click()
        self.assertEqual(self.tab.access().rules, {"u1": {"": True, r"Rodajes\Madrid": False},
                                                   "u2": {"": True, "Madrid 2020": False}})
        self.tab._toggle(self.tab.items[self.ids["uno"]])   # antecesor con carpetas ocultas: no cambia
        self.assertEqual(self.tab.access().rules["u1"], {"": True, r"Rodajes\Madrid": False})

    def test_filtro_sin_coincidencias_desactiva_los_botones(self):
        self.open(Access(enabled=True))
        self.tab.filter.setText("xyz")
        self.tab._apply_filter()
        self.assertFalse(self.tab.mark.isEnabled())
        self.assertIn("xyz", self.tab.empty.text())

    def test_casilla_parcial_pasa_a_marcada(self):
        self.open(Access(enabled=True, rules={"u1": {"": True, "Bodas": False}}))
        self.tab._toggle(self.tab.items[self.ids["uno"]])
        self.assertEqual(self.tab.access().rules["u1"], {"": True})

    def test_guardar_escribe_los_permisos_y_cancelar_no(self):
        self.open().reject()
        self.assertFalse(load_access().enabled)
        dialog = self.open()
        self.tab.master.setChecked(True)
        dialog._save()
        self.assertTrue(load_access().enabled)

    def test_hacer_copia_ahora_no_guarda_permisos(self):
        dialog = self.open()
        self.tab.master.setChecked(True)
        dialog.threads.setValue(5)
        with mock.patch.object(dialog, "parent", return_value=mock.Mock()):
            dialog._backup_now()
        self.assertFalse(load_access().enabled)
        self.assertEqual(Settings()["scan_threads"], 5)

    def test_fallo_al_guardar_no_cierra_ni_deja_cambios(self):
        dialog = self.open()
        self.tab.master.setChecked(True)
        with mock.patch.object(Settings, "save", side_effect=OSError("disco lleno")):
            dialog._save()
        self.assertEqual(dialog.result(), 0)
        self.assertIn("disco lleno", dialog.error.text())
        self.assertEqual(self.state.settings["mcp"], {})

    def test_regla_perdida_avisa_y_se_olvida(self):
        self.open(Access(enabled=True, rules={"u1": {"": True, "Cuenca": False}}))
        self.assertFalse(self.tab.notice.isHidden())
        self.tab.forget.click()
        self.assertTrue(self.tab.notice.isHidden())
        self.assertNotIn("Cuenca", self.tab.access().rules["u1"])

    def test_preparar_pide_el_trabajo(self):
        self.con.execute("INSERT INTO transcripts(file_id, text, created) "
                         "SELECT MIN(id), 'hola', '2026-12-27' FROM files")
        self.con.commit()
        self.open(Access(enabled=True))
        self.tab.prepare.click()
        self.assertEqual(self.jobs.prepared, 1)


if __name__ == "__main__":
    unittest.main()
