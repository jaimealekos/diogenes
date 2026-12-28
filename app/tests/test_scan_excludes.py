"""Omisión de carpetas y ficheros al escanear: reglas, columna del disco, escáner y editor."""
from __future__ import annotations

import sqlite3
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core import db, excludes
from diogenes.core.library import Library
from diogenes.core.scanner import Control, scan_disk


def write(root: Path, rel: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


class TestExcludes(unittest.TestCase):
    def test_parsea_json_y_listas(self):
        self.assertEqual(excludes.parse_rules(""), [])
        self.assertEqual(excludes.parse_rules("no es json"), [])
        rules = excludes.parse_rules('[{"name": "Proxies", "enabled": true}, {"name": "x", "enabled": false}]')
        self.assertEqual(rules, [{"name": "Proxies", "enabled": True}, {"name": "x", "enabled": False}])
        self.assertEqual(excludes.enabled_names('[{"name": "Proxies", "enabled": true}, '
                                                 '{"name": "x", "enabled": false}]'), {"proxies"})
        self.assertEqual(excludes.enabled_names('["a", "b"]'), {"a", "b"})

    def test_dump_ida_y_vuelta_conserva_desactivadas(self):
        rules = [{"name": "proxies", "enabled": False}, {"name": "cache", "enabled": True}]
        self.assertEqual(excludes.parse_rules(excludes.dump_rules(rules)), rules)

    def test_por_defecto_proxies_activado(self):
        self.assertEqual(excludes.parse_rules(excludes.DEFAULT_JSON), [{"name": "proxies", "enabled": True}])


class TestMigracionExcluir(unittest.TestCase):
    def test_anade_opt_exclude_con_proxies_activado(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE disks(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        con.execute("INSERT INTO disks(name) VALUES('viejo')")
        db.migrate_catalog(con)
        db.migrate_catalog(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(disks)")}
        self.assertIn("opt_exclude", cols)
        raw = con.execute("SELECT opt_exclude FROM disks").fetchone()[0]
        self.assertEqual(excludes.enabled_names(raw), {"proxies"})


class TestLibraryAddDisk(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        db.migrate_catalog(self.con)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        self.addCleanup(self.con.close)
        self.vol = SimpleNamespace(label="ETIQUETA", serial="SER", fs="exFAT", model="Modelo",
                                   total=1000, free=400, letter="G:")

    def test_por_defecto_omite_proxies(self):
        did = self.lib.add_disk(self.vol, "Disco", 1, False, False, "uuid")
        d = self.lib.disk(did)
        self.assertEqual(excludes.enabled_names(d["opt_exclude"]), {"proxies"})

    def test_guarda_la_lista_dada(self):
        raw = excludes.dump_rules([{"name": "cache", "enabled": True}])
        did = self.lib.add_disk(self.vol, "Disco", 1, False, False, "uuid", raw)
        self.assertEqual(self.lib.disk(did)["opt_exclude"], raw)


class TestScannerOmite(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "disco"
        self.root.mkdir()
        data = self.base / "datos"
        data.mkdir()
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, value in (("DATA", data), ("TMP", data / "tmp"), ("BACKUPS", data / "backups"),
                            ("CATALOG_DB", data / "catalog.db"), ("THUMBS_DB", data / "thumbs.db"),
                            ("VECTORS_DB", data / "vectors.db")):
            stack.enter_context(mock.patch.object(paths, name, value))
        self.con = db.catalog()
        self.addCleanup(self.con.close)
        self.did = self.con.execute("INSERT INTO disks(name) VALUES('Disco')").lastrowid

    def paths_in_catalog(self, table: str) -> list[str]:
        return [r[0] for r in self.con.execute(
            f"SELECT path FROM {table} WHERE disk_id=? AND path<>'' ORDER BY path", (self.did,))]

    def scan(self):
        with mock.patch.object(db, "catalog", return_value=self.con):
            scan_disk(self.did, str(self.root), lambda ev: None, Control(), structure_only=True)

    def test_omite_proxies_en_carpetas_y_ficheros_bajos(self):
        write(self.root, "Proxies/a.mp4")
        write(self.root, "Sub/Proxies/b.mp4")
        write(self.root, "Sub/keep.mov")
        write(self.root, "Sub/skip.txt")
        self.scan()
        self.assertEqual(self.paths_in_catalog("files"), ["Sub\\keep.mov", "Sub\\skip.txt"])
        self.assertEqual(self.paths_in_catalog("folders"), ["Sub"])
        self.assertTrue(all("proxies" not in p.casefold() for p in self.paths_in_catalog("folders")))

    def test_respeta_desactivadas_y_omite_nombres_nuevos(self):
        write(self.root, "Proxies/a.mp4")
        write(self.root, "Sub/Cache/c.mp4")
        write(self.root, "Sub/keep.mov")
        self.scan()
        self.assertEqual(self.paths_in_catalog("files"), ["Sub\\Cache\\c.mp4", "Sub\\keep.mov"])
        self.assertEqual(self.paths_in_catalog("folders"), ["Sub", "Sub\\Cache"])
        raw = excludes.dump_rules([{"name": "proxies", "enabled": False},
                                   {"name": "CACHE", "enabled": True}])
        self.con.execute("UPDATE disks SET opt_exclude=? WHERE id=?", (raw, self.did))
        write(self.root, "Sub/skip.txt")
        self.scan()
        self.assertEqual(self.paths_in_catalog("files"),
                         ["Proxies\\a.mp4", "Sub\\keep.mov", "Sub\\skip.txt"])
        self.assertEqual(self.paths_in_catalog("folders"), ["Proxies", "Sub"])


class TestExcludeEditor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_por_defecto_proxies_primero_y_activado(self):
        from diogenes.gui.dialogs import ExcludeEditor
        ed = ExcludeEditor()
        ed.set_default()
        self.assertEqual(ed.list.count(), 1)
        self.assertEqual(ed.list.item(0).text(), "proxies")
        self.assertEqual(ed.list.item(0).checkState(), Qt.CheckState.Checked)
        self.assertEqual(excludes.enabled_names(ed.dump()), {"proxies"})

    def test_anadir_desactivar_quitar_y_guardar(self):
        from diogenes.gui.dialogs import ExcludeEditor
        ed = ExcludeEditor()
        ed.set_default()
        ed.edit.setText("Cache")
        ed.add_name()
        ed.edit.setText("cache")
        ed.add_name()
        self.assertEqual(ed.list.count(), 2)
        ed.list.item(0).setCheckState(Qt.CheckState.Unchecked)
        rules = excludes.parse_rules(ed.dump())
        self.assertEqual(rules, [{"name": "proxies", "enabled": False},
                                 {"name": "Cache", "enabled": True}])
        ed.list.setCurrentRow(1)
        ed._remove()
        self.assertEqual(excludes.parse_rules(ed.dump()), [{"name": "proxies", "enabled": False}])
        ed.set_rules(ed.dump())
        self.assertEqual(excludes.parse_rules(ed.dump()), [{"name": "proxies", "enabled": False}])


if __name__ == "__main__":
    unittest.main()
