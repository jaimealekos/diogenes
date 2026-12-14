"""Pruebas de los discos de copia: esquema, Library, identidad de B y estado de las copias."""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from diogenes.core import db
from diogenes.core.backup_status import library_summary, disk_backup_status
from diogenes.core.drives import read_id_file, read_id_info, write_id_file
from diogenes.core.library import Library

NOW = datetime(2026, 6, 1, 12, 0, 0)


def volume(serial="SERIAL-B", label="Copia", fs="NTFS", model="Marca X", total=1000, free=400,
           letter="G:", uuid=None, copy_of=None) -> SimpleNamespace:
    return SimpleNamespace(serial=serial, label=label, fs=fs, model=model, total=total, free=free,
                           letter=letter, uuid=uuid, copy_of=copy_of)


def disk_row(did: int = 1, closed: int = 0, backup_offsite: str = "") -> dict:
    return {"id": did, "closed": closed, "backup_offsite": backup_offsite}


def backup_row(state: str = "ok", label: str = "Copia", message: str = "", missing_files: int = 0,
               missing_bytes: int = 0, last_check: str = "2026-05-20 09:30:00") -> dict:
    return {"state": state, "label": label, "message": message, "missing_files": missing_files,
            "missing_bytes": missing_bytes, "last_check": last_check}


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        db.migrate_catalog(self.con)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        self.addCleanup(self.con.close)

    def add_disk(self, name: str = "Disco A", serial: str = "SERIAL-A", uuid: str = "uuid-a", **fields) -> int:
        fields.update(name=name, serial=serial, uuid=uuid)
        keys = ", ".join(fields)
        marks = ", ".join("?" * len(fields))
        return self.con.execute(f"INSERT INTO disks({keys}) VALUES({marks})", list(fields.values())).lastrowid


class TestMigration(unittest.TestCase):
    def test_anade_closed_y_es_idempotente(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE disks(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        con.execute("INSERT INTO disks(name) VALUES('viejo')")
        db.migrate_catalog(con)
        db.migrate_catalog(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(disks)")}
        self.assertIn("closed", cols)
        self.assertIn("backup_offsite", cols)
        self.assertEqual(con.execute("SELECT closed FROM disks").fetchone()[0], 0)


class TestBackupsTable(LibraryTest):
    def test_add_y_consultar(self):
        did = self.add_disk()
        bid = self.lib.add_backup(did, volume(), "uuid-b")
        rows = self.lib.backups(did)
        self.assertEqual([r["id"] for r in rows], [bid])
        self.assertEqual(self.lib.backups(), rows)
        self.assertEqual(self.lib.backup(bid)["uuid"], "uuid-b")
        self.assertEqual(self.lib.backup_by_uuid("uuid-b")["id"], bid)
        self.assertIsNone(self.lib.backup_by_uuid("nada"))
        self.assertIsNone(self.lib.backup(999))

    def test_guarda_los_datos_del_volumen(self):
        did = self.add_disk()
        bid = self.lib.add_backup(did, volume(serial="SER", total=2000, free=500, letter="H:"), "uuid-b")
        r = self.lib.backup(bid)
        self.assertEqual((r["disk_id"], r["serial"], r["total_bytes"], r["free_bytes"], r["last_letter"]),
                         (did, "SER", 2000, 500, "H:"))
        self.assertTrue(r["added"])
        self.assertTrue(r["last_seen"])

    def test_uuid_repetido_lanza_valueerror(self):
        did = self.add_disk()
        self.lib.add_backup(did, volume(), "uuid-b")
        with self.assertRaises(ValueError):
            self.lib.add_backup(did, volume(), "uuid-b")

    def test_uuid_de_un_disco_lanza_valueerror(self):
        did = self.add_disk(uuid="uuid-a")
        with self.assertRaises(ValueError):
            self.lib.add_backup(did, volume(), "uuid-a")

    def test_mirror_dir_se_normaliza(self):
        did = self.add_disk()
        self.assertEqual(self.lib.backup(self.lib.add_backup(did, volume(), "u1", mirror_dir="Rodajes"))
                         ["mirror_dir"], "Rodajes\\")
        self.assertEqual(self.lib.backup(self.lib.add_backup(did, volume(), "u2", mirror_dir="Rodajes\\"))
                         ["mirror_dir"], "Rodajes\\")
        self.assertEqual(self.lib.backup(self.lib.add_backup(did, volume(), "u3"))["mirror_dir"], "")

    def test_backups_filtra_por_disco_y_ordena(self):
        a = self.add_disk()
        b = self.add_disk(name="Disco B", serial="SERIAL-B", uuid="uuid-b")
        first = self.lib.add_backup(a, volume(), "u1")
        second = self.lib.add_backup(a, volume(), "u2")
        third = self.lib.add_backup(b, volume(), "u3")
        self.assertEqual([r["id"] for r in self.lib.backups(a)], [first, second])
        self.assertEqual([r["id"] for r in self.lib.backups()], [first, second, third])


class TestFindDiskForVolume(LibraryTest):
    def setUp(self):
        super().setUp()
        self.did = self.add_disk(serial="SERIAL-A", uuid="uuid-a", total_bytes=1000)
        self.lib.add_backup(self.did, volume(), "uuid-b")

    def test_uuid_de_copia_no_se_confunde_por_serial(self):
        self.assertIsNone(self.lib.find_disk_for_volume(volume(serial="SERIAL-A", uuid="uuid-b")))

    def test_copy_of_puesto_no_se_confunde(self):
        self.assertIsNone(self.lib.find_disk_for_volume(volume(serial="SERIAL-A", copy_of="uuid-a")))

    def test_disco_normal_por_uuid(self):
        r = self.lib.find_disk_for_volume(volume(serial="OTRO", uuid="uuid-a"))
        self.assertEqual(r["id"], self.did)

    def test_disco_normal_por_serial(self):
        r = self.lib.find_disk_for_volume(volume(serial="SERIAL-A"))
        self.assertEqual(r["id"], self.did)


class TestPromoteBackup(LibraryTest):
    def test_el_disco_toma_los_datos_de_la_copia(self):
        did = self.add_disk(serial="SERIAL-A", uuid="uuid-a")
        bid = self.lib.add_backup(did, volume(), "uuid-b")
        self.lib.promote_backup(bid, volume(serial="SERIAL-B", total=2000, free=800, letter="H:"), "uuid-nuevo")
        d = self.lib.disk(did)
        self.assertEqual((d["uuid"], d["serial"], d["total_bytes"], d["free_bytes"], d["last_letter"]),
                         ("uuid-nuevo", "SERIAL-B", 2000, 800, "H:"))
        self.assertIsNone(self.lib.backup(bid))
        self.assertEqual(self.lib.backups(did), [])

    def test_con_mirror_dir_lanza_valueerror_y_no_cambia_nada(self):
        did = self.add_disk(serial="SERIAL-A", uuid="uuid-a")
        bid = self.lib.add_backup(did, volume(), "uuid-b", mirror_dir="Rodajes")
        with self.assertRaises(ValueError):
            self.lib.promote_backup(bid, volume(serial="SERIAL-B"), "uuid-nuevo")
        d = self.lib.disk(did)
        self.assertEqual((d["uuid"], d["serial"]), ("uuid-a", "SERIAL-A"))
        self.assertIsNotNone(self.lib.backup(bid))


class TestDeleteDiskAndClosed(LibraryTest):
    def test_delete_disk_borra_sus_copias(self):
        did = self.add_disk()
        other = self.add_disk(name="Disco B", serial="SERIAL-B", uuid="uuid-b")
        self.lib.add_backup(did, volume(), "uuid-c")
        self.lib.add_backup(other, volume(), "uuid-d")
        self.lib.thc = sqlite3.connect(":memory:")
        self.lib.thc.executescript(db.THUMBS_SCHEMA)
        self.addCleanup(self.lib.thc.close)
        vcon = sqlite3.connect(":memory:")
        vcon.executescript(db.VECTORS_SCHEMA)
        self.addCleanup(vcon.close)
        with patch.object(db, "vectors", lambda *a, **k: vcon):
            self.lib.delete_disk(did)
        self.assertEqual(self.lib.backups(did), [])
        self.assertEqual(len(self.lib.backups(other)), 1)
        self.assertIsNone(self.lib.disk(did))

    def test_set_closed_guarda_cero_y_uno(self):
        did = self.add_disk()
        self.lib.set_closed(did, True)
        self.assertEqual(self.lib.disk(did)["closed"], 1)
        self.lib.set_closed(did, False)
        self.assertEqual(self.lib.disk(did)["closed"], 0)

    def test_set_backup_offsite_guarda_fecha_y_la_quita(self):
        did = self.add_disk()
        self.assertEqual(self.lib.disk(did)["backup_offsite"], "")
        self.lib.set_backup_offsite(did, True)
        self.assertRegex(self.lib.disk(did)["backup_offsite"], r"^\d{4}-\d{2}-\d{2} ")
        self.lib.set_backup_offsite(did, False)
        self.assertEqual(self.lib.disk(did)["backup_offsite"], "")


class TestIdFile(unittest.TestCase):
    def test_copia_lleva_rol_y_copia_de(self):
        with TemporaryDirectory() as root:
            self.assertEqual(write_id_file(root, "uuid-b", "Copia", copy_of="abc"), "uuid-b")
            info = read_id_info(root)
            self.assertEqual((info["uuid"], info["rol"], info["copia_de"]), ("uuid-b", "copia", "abc"))
            self.assertEqual(read_id_file(root), "uuid-b")

    def test_sin_copy_of_no_lleva_rol(self):
        with TemporaryDirectory() as root:
            self.assertEqual(write_id_file(root, "uuid-a", "Disco"), "uuid-a")
            info = read_id_info(root)
            self.assertEqual(info["uuid"], "uuid-a")
            self.assertNotIn("rol", info)
            self.assertNotIn("copia_de", info)

    def test_sin_fichero_devuelve_none(self):
        with TemporaryDirectory() as root:
            self.assertIsNone(read_id_info(root))
            self.assertIsNone(read_id_file(root))


class TestDiskBackupStatus(unittest.TestCase):
    def test_sin_copias(self):
        st = disk_backup_status(disk_row(), [], NOW)
        self.assertEqual((st.mark, st.glyph, st.text, st.remind),
                         ("none", "◇", "sin copia de seguridad", False))

    def test_copia_fuera_de_casa_cuenta_como_al_dia_sin_recordar(self):
        st = disk_backup_status(disk_row(backup_offsite="2026-12-14 10:00:00"), [], NOW)
        self.assertEqual((st.mark, st.glyph, st.remind), ("ok", "◆", False))
        self.assertIn("fuera de casa", st.text)

    def test_copia_fuera_de_casa_no_tapa_copias_reales_con_error(self):
        st = disk_backup_status(disk_row(backup_offsite="2026-12-14 10:00:00"),
                                [backup_row(state="error", message="falló")], NOW)
        self.assertEqual(st.mark, "error")

    def test_ok_de_una_copia(self):
        st = disk_backup_status(disk_row(closed=1), [backup_row()], NOW)
        self.assertEqual((st.mark, st.glyph, st.remind), ("ok", "◆", False))
        self.assertEqual(st.text, "copia al día · comprobada el 20/05/2026")

    def test_ok_de_varias_copias_usa_la_mas_antigua(self):
        copies = [backup_row(last_check="2026-05-31 12:00:00"),
                  backup_row(last_check="2026-05-10 08:00:00")]
        st = disk_backup_status(disk_row(closed=1), copies, NOW)
        self.assertEqual(st.text, "2 copias al día · comprobada el 10/05/2026")

    def test_pending(self):
        st = disk_backup_status(disk_row(), [backup_row(state="pending", missing_files=12,
                                                        missing_bytes=3_400_000)], NOW)
        self.assertEqual((st.mark, st.glyph, st.remind), ("stale", "◐", True))
        self.assertEqual(st.text, "faltan 12 ficheros (3,4 MB) en la copia")

    def test_sin_comprobar(self):
        st = disk_backup_status(disk_row(), [backup_row(state="", last_check="")], NOW)
        self.assertEqual((st.mark, st.glyph, st.remind), ("stale", "◐", True))
        self.assertEqual(st.text, "copia sin comprobar todavía")

    def test_error_con_y_sin_label(self):
        st = disk_backup_status(disk_row(), [backup_row(state="error", label="Copia 2",
                                                        message="no se pudo leer")], NOW)
        self.assertEqual((st.mark, st.glyph, st.remind), ("error", "✕", True))
        self.assertEqual(st.text, "copia en Copia 2: no se pudo leer")
        sin_label = disk_backup_status(disk_row(), [backup_row(state="error", label="", message="falló")], NOW)
        self.assertEqual(sin_label.text, "copia en disco de copia: falló")

    def test_manda_el_peor_estado(self):
        cases = (([backup_row(), backup_row(state="pending")], "stale"),
                 ([backup_row(state="pending"), backup_row(state="error", message="x")], "error"),
                 ([backup_row(state="error", message="x"), backup_row()], "error"))
        for copies, mark in cases:
            with self.subTest(mark=mark, copies=copies):
                self.assertEqual(disk_backup_status(disk_row(closed=1), copies, NOW).mark, mark)

    def test_remind(self):
        old = "2026-05-01 12:00:00"   # 31 días
        recent = "2026-05-03 12:00:00"  # 29 días
        cases = (
            (disk_row(closed=1), [backup_row(last_check=old)], False),
            (disk_row(closed=0), [backup_row(last_check=old)], True),
            (disk_row(closed=0), [backup_row(last_check=recent)], False),
            (disk_row(closed=1), [backup_row(state="pending")], True),
            (disk_row(closed=0), [backup_row(state="ok", last_check="")], True),
        )
        for disk, copies, expected in cases:
            with self.subTest(disk=disk, copies=copies):
                self.assertEqual(disk_backup_status(disk, copies, NOW).remind, expected)


class TestLibrarySummary(unittest.TestCase):
    def test_cuenta_y_compone_el_texto(self):
        disks = [disk_row(1, 1), disk_row(2, 0), disk_row(3, 0)]
        backups = {
            1: [],
            2: [backup_row(state="pending", missing_files=1, missing_bytes=10)],
            3: [backup_row(state="error", message="falló")],
        }
        st = library_summary(disks, backups, NOW)
        self.assertEqual((st.without, st.stale, st.error), (1, 1, 1))
        self.assertEqual(st.text, "1 disco sin copia · 1 desfasada · 1 con error")

    def test_todo_ok_texto_vacio(self):
        st = library_summary([disk_row(1, 1)], {1: [backup_row()]}, NOW)
        self.assertEqual((st.without, st.stale, st.error, st.text), (0, 0, 0, ""))

    def test_plural_de_discos_sin_copia(self):
        disks = [disk_row(i, 0) for i in range(1, 4)]
        st = library_summary(disks, {}, NOW)
        self.assertEqual((st.without, st.text), (3, "3 discos sin copia"))


if __name__ == "__main__":
    unittest.main()
