"""Pruebas de model_access: ajustes, resolución de carpetas y catálogo de solo lectura."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from diogenes import paths
from diogenes.core import db
from diogenes.core.model_access import (
    DATA_KINDS,
    Access,
    CatalogUnavailable,
    LostRule,
    Resolution,
    access_to_dict,
    apply_scope,
    carry_rules,
    load_access,
    open_catalog,
    resolve,
)
from diogenes.core.settings import Settings


class ModelAccessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.settings_path = root / "settings.json"
        self.catalog_path = root / "catalog.db"
        for attr, value in (("SETTINGS", self.settings_path), ("CATALOG_DB", self.catalog_path)):
            patcher = mock.patch.object(paths, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_settings(self, data) -> None:
        self.settings_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def memory_catalog(self) -> sqlite3.Connection:
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.executescript(db.CATALOG_SCHEMA)
        self.addCleanup(con.close)
        return con

    def file_catalog(self, wal: bool = False) -> None:
        con = sqlite3.connect(str(self.catalog_path), isolation_level=None)
        try:
            if wal:
                con.execute("PRAGMA journal_mode=WAL")
            con.executescript(db.CATALOG_SCHEMA)
            con.execute("INSERT INTO disks(id, name, uuid) VALUES(1, 'Disco A', 'uuid-a')")
            con.execute("INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(1, 1, NULL, '', '')")
            if wal:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
        if wal:
            for suffix in ("-wal", "-shm"):
                extra = Path(str(self.catalog_path) + suffix)
                if extra.exists():
                    extra.unlink()

    def add_disk(self, con, disk_id: int, uuid: str | None, name: str = "Disco") -> None:
        con.execute("INSERT INTO disks(id, name, uuid) VALUES(?, ?, ?)", (disk_id, name, uuid))

    def add_folder(self, con, folder_id: int, disk_id: int, parent_id: int | None, path: str) -> None:
        name = path.rsplit("\\", 1)[-1] if path else ""
        con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(?, ?, ?, ?, ?)",
            (folder_id, disk_id, parent_id, name, path),
        )

    def add_file(self, con, file_id: int, disk_id: int, folder_id: int, kind: str = "video") -> None:
        con.execute(
            "INSERT INTO files(id, disk_id, folder_id, name, kind, path) VALUES(?, ?, ?, ?, ?, ?)",
            (file_id, disk_id, folder_id, f"f{file_id}", kind, f"f{file_id}.dat"),
        )

    def scope_ids(self, con: sqlite3.Connection) -> list[int]:
        return [row[0] for row in con.execute("SELECT folder_id FROM temp.scope ORDER BY folder_id")]

    # 1 -----------------------------------------------------------------
    def test_sin_clave_mcp_esta_apagado_por_defecto(self):
        self.write_settings({"view": "grid"})
        access = load_access()
        self.assertEqual(access, Access())
        self.assertFalse(access.enabled)
        self.assertFalse(access.baskets)
        self.assertEqual(access.data, frozenset(DATA_KINDS))
        self.assertEqual(access.rules, {})
        self.assertTrue(access.new_disks)

    def test_sin_fichero_de_ajustes_esta_apagado_por_defecto(self):
        self.assertFalse(self.settings_path.exists())
        self.assertEqual(load_access(), Access(enabled=False))

    # 2 -----------------------------------------------------------------
    def test_ajustes_corruptos_o_reglas_con_lista_apagan_todo(self):
        self.settings_path.write_text("{no es json", encoding="utf-8")
        self.assertEqual(load_access(), Access(enabled=False))

        base = {
            "enabled": True,
            "baskets": True,
            "data": list(DATA_KINDS),
            "rules": {},
            "new_disks": True,
        }
        self.write_settings({"mcp": dict(base, rules=[])})
        self.assertEqual(load_access(), Access(enabled=False))

    def test_tipos_inesperados_o_categoria_desconocida_apagan_todo(self):
        base = {
            "enabled": True,
            "baskets": True,
            "data": list(DATA_KINDS),
            "rules": {"uuid-a": {"X": False}},
            "new_disks": True,
        }
        cases = (
            dict(base, enabled="si"),
            dict(base, baskets=1),
            dict(base, new_disks="no"),
            dict(base, data="speech"),
            dict(base, data=list(DATA_KINDS) + ["otra"]),
            dict(base, rules={"uuid-a": []}),
            dict(base, rules={"uuid-a": {"X": "si"}}),
            list(DATA_KINDS),
        )
        for case in cases:
            with self.subTest(case=case):
                self.write_settings({"mcp": case})
                self.assertEqual(load_access(), Access(enabled=False))

    # 3 -----------------------------------------------------------------
    def test_ida_y_vuelta_conserva_todo(self):
        access = Access(
            enabled=True,
            baskets=True,
            data=frozenset({"speech", "marks"}),
            rules={"uuid-a": {"": True, "Rodajes\\2024": False}, "uuid-b": {"X": True}},
            new_disks=False,
        )
        data = access_to_dict(access)
        self.assertEqual(set(data), {"enabled", "baskets", "data", "rules", "new_disks"})
        self.assertIsInstance(data["data"], list)
        self.write_settings({"mcp": data})
        self.assertEqual(load_access(), access)

    # 4 -----------------------------------------------------------------
    def test_regla_propia_y_heredada_de_la_carpeta_mas_cercana(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "A")
        self.add_folder(con, 3, 1, 2, "A\\B")
        self.add_folder(con, 4, 1, 2, "A\\C")
        self.add_file(con, 1, 1, 1, "video")
        self.add_file(con, 2, 1, 1, "sidecar")
        self.add_file(con, 3, 1, 2, "video")
        self.add_file(con, 4, 1, 3, "photo")
        self.add_file(con, 5, 1, 4, "video")
        self.add_file(con, 6, 1, 1, "card")
        access = Access(rules={"uuid-a": {"": True, "A": False, "A\\B": True}})
        result = resolve(con, access)
        self.assertEqual(result.folder_ids, frozenset({1, 3}))
        self.assertEqual(result.files_out, 2)
        self.assertEqual(result.files_total, 4)
        self.assertEqual(result.disks_out, 1)
        self.assertEqual(result.disks_total, 1)
        self.assertEqual(result.lost, ())

    # 5 -----------------------------------------------------------------
    def test_disco_sin_reglas_depende_de_new_disks(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "Sub")
        self.add_file(con, 1, 1, 1, "video")
        self.add_file(con, 2, 1, 2, "photo")

        sale = resolve(con, Access(rules={}, new_disks=True))
        self.assertEqual(sale.folder_ids, frozenset({1, 2}))
        self.assertEqual(sale.files_out, 2)
        self.assertEqual(sale.disks_out, 1)

        fuera = resolve(con, Access(rules={}, new_disks=False))
        self.assertEqual(fuera.folder_ids, frozenset())
        self.assertEqual(fuera.files_out, 0)
        self.assertEqual(fuera.disks_out, 0)
        self.assertEqual(fuera.files_total, 2)
        self.assertEqual(fuera.disks_total, 1)

    # 6 -----------------------------------------------------------------
    def test_regla_false_perdida_saca_al_antecesor_vivo_entero(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a", "Disco A")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "X")
        self.add_folder(con, 3, 1, 2, "X\\Z")
        self.add_file(con, 1, 1, 1, "video")
        self.add_file(con, 2, 1, 2, "video")
        self.add_file(con, 3, 1, 3, "video")
        rules = {"": True, "X": True, "X\\Z": True, "X\\Y": False}
        result = resolve(con, Access(rules={"uuid-a": rules}))
        self.assertEqual(result.folder_ids, frozenset({1}))
        self.assertEqual(result.files_out, 1)
        self.assertEqual(result.files_total, 3)
        self.assertEqual(result.lost, (LostRule("uuid-a", "Disco A", "X\\Y", False),))

    def test_regla_false_perdida_sin_padre_vivo_saca_la_raiz(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a", "Disco A")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "Z")
        rules = {"": True, "Z": True, "X\\Y": False}
        result = resolve(con, Access(rules={"uuid-a": rules}))
        self.assertEqual(result.folder_ids, frozenset())
        self.assertEqual(result.lost, (LostRule("uuid-a", "Disco A", "X\\Y", False),))

    # 7 -----------------------------------------------------------------
    def test_regla_true_perdida_va_a_lost_sin_cambiar_nada(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a", "Disco A")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "X")
        rules = {"": True, "X": False, "X\\Y": True}
        result = resolve(con, Access(rules={"uuid-a": rules}))
        self.assertEqual(result.folder_ids, frozenset({1}))
        self.assertEqual(result.lost, (LostRule("uuid-a", "Disco A", "X\\Y", True),))

    def test_regla_de_disco_que_no_esta_se_ignora(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a", "Disco A")
        self.add_folder(con, 1, 1, None, "")
        rules = {"uuid-desconocido": {"X\\Y": False}}
        result = resolve(con, Access(rules=rules))
        self.assertEqual(result.folder_ids, frozenset({1}))
        self.assertEqual(result.lost, ())

    # 8 -----------------------------------------------------------------
    def test_dos_discos_con_la_misma_ruta_no_se_mezclan(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "uuid-a", "Disco A")
        self.add_disk(con, 2, "uuid-b", "Disco B")
        self.add_folder(con, 1, 1, None, "")
        self.add_folder(con, 2, 1, 1, "X")
        self.add_folder(con, 3, 2, None, "")
        self.add_folder(con, 4, 2, 3, "X")
        rules = {"uuid-a": {"": True, "X": False}, "uuid-b": {"": True}}
        result = resolve(con, Access(rules=rules))
        self.assertEqual(result.folder_ids, frozenset({1, 3, 4}))
        self.assertEqual(result.disks_out, 2)
        self.assertEqual(result.disks_total, 2)
        self.assertEqual(result.lost, ())

    # 9 -----------------------------------------------------------------
    def test_open_catalog_rechaza_escrituras_y_apply_scope_funciona(self):
        self.file_catalog()
        con = open_catalog()
        self.addCleanup(con.close)
        self.assertIs(con.row_factory, sqlite3.Row)
        self.assertEqual(self.scope_ids(con), [])
        statements = (
            "INSERT INTO disks(id, name) VALUES(9, 'Nuevo')",
            "UPDATE disks SET name='Otro' WHERE id=1",
            "DELETE FROM disks WHERE id=1",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                with self.assertRaises(sqlite3.OperationalError):
                    con.execute(statement)
        apply_scope(con, Resolution(frozenset({1}), (), 0, 0, 0, 0))
        self.assertEqual(self.scope_ids(con), [1])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM disks").fetchone()[0], 1)

    # 10 ----------------------------------------------------------------
    def test_open_catalog_abre_wal_sin_wal_ni_shm(self):
        self.file_catalog(wal=True)
        wal = Path(str(self.catalog_path) + "-wal")
        shm = Path(str(self.catalog_path) + "-shm")
        self.assertFalse(wal.exists())
        self.assertFalse(shm.exists())
        con = open_catalog()
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT name FROM disks").fetchone()["name"], "Disco A")
        self.assertEqual(self.scope_ids(con), [])

    def test_conexion_abierta_ve_los_cambios_de_diogenes(self):
        self.file_catalog(wal=True)
        con = open_catalog()
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM disks").fetchone()[0], 1)
        writer = sqlite3.connect(self.catalog_path, isolation_level=None)
        self.addCleanup(writer.close)
        writer.execute("INSERT INTO disks(id, name, uuid) VALUES(2, 'Disco B', 'uuid-b')")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM disks").fetchone()[0], 2)

    # Fugas halladas en la revisión -------------------------------------
    def rescan_with_renamed_folder(self, con):
        """Recorrido a medias: «Privado» ya se vio con su nombre nuevo y la fila antigua sigue ahí."""
        self.add_disk(con, 1, "u")
        for folder_id, parent, path in ((1, None, ""), (2, 1, "Privado"), (3, 2, "Privado\\Notas"),
                                        (4, 1, "Privado2"), (5, 4, "Privado2\\Notas")):
            self.add_folder(con, folder_id, 1, parent, path)
        con.execute("UPDATE disks SET gen=1")
        con.execute("UPDATE folders SET gen=1")
        con.execute("UPDATE folders SET gen=2 WHERE id IN (1, 4, 5)")

    def test_carpeta_excluida_renombrada_no_sale_con_el_reescaneo_a_medias(self):
        for path in ("Privado", "Privado\\Notas"):
            with self.subTest(path):
                con = self.memory_catalog()
                self.rescan_with_renamed_folder(con)
                result = resolve(con, Access(enabled=True, rules={"u": {"": True, path: False}}))
                self.assertEqual(result.folder_ids, frozenset())
                self.assertEqual(result.lost, ())      # olvidar una regla que aún vale abriría la carpeta

    def test_reescaneo_que_ya_ha_visto_la_excluida_no_oculta_de_mas(self):
        con = self.memory_catalog()
        self.rescan_with_renamed_folder(con)
        con.execute("UPDATE folders SET gen=2 WHERE id=2")
        result = resolve(con, Access(enabled=True, rules={"u": {"": True, "Privado": False}}))
        self.assertEqual(result.folder_ids, frozenset({1, 4, 5}))

    def test_disco_sin_identificador_no_sale(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, None)
        self.add_folder(con, 1, 1, None, "")
        self.assertEqual(resolve(con, Access(enabled=True, new_disks=True)).folder_ids, frozenset())

    def test_al_ascender_una_copia_las_exclusiones_van_con_el_disco(self):
        self.write_settings({"mcp": access_to_dict(Access(enabled=True, rules={"viejo": {"": True, "Privado": False}}))})
        carry_rules(Settings(), "viejo", "nuevo")
        self.assertEqual(load_access().rules["nuevo"], {"": True, "Privado": False})
        carry_rules(Settings(), "sin-reglas", "otro")
        self.assertNotIn("otro", load_access().rules)

    # 11 ----------------------------------------------------------------
    def test_apply_scope_dos_veces_deja_solo_la_segunda(self):
        self.file_catalog()
        con = open_catalog()
        self.addCleanup(con.close)
        apply_scope(con, Resolution(frozenset({1, 2}), (), 0, 0, 0, 0))
        self.assertEqual(self.scope_ids(con), [1, 2])
        apply_scope(con, Resolution(frozenset({2, 3}), (), 0, 0, 0, 0))
        self.assertEqual(self.scope_ids(con), [2, 3])

    # 12 ----------------------------------------------------------------
    def test_catalogo_inexistente_avisa_y_no_crea_ficheros(self):
        self.assertFalse(self.catalog_path.exists())
        with self.assertRaises(CatalogUnavailable) as cm:
            open_catalog()
        message = str(cm.exception)
        self.assertIn("No se pudo abrir el catálogo (", message)
        self.assertIn("). Abre Diogenes una vez y vuelve a intentarlo.", message)
        self.assertFalse(self.catalog_path.exists())
        self.assertFalse(Path(str(self.catalog_path) + "-wal").exists())
        self.assertFalse(Path(str(self.catalog_path) + "-shm").exists())

    def test_catalogo_de_una_version_anterior_pide_abrir_diogenes(self):
        self.file_catalog()
        con = sqlite3.connect(str(self.catalog_path), isolation_level=None)
        con.execute("ALTER TABLE baskets DROP COLUMN origin")
        con.close()
        with self.assertRaisesRegex(CatalogUnavailable, "versión anterior.*Abre Diogenes una vez"):
            open_catalog()

    def test_catalogo_corrupto_avisa(self):
        self.catalog_path.write_bytes(b"esto no es una base sqlite")
        with self.assertRaises(CatalogUnavailable) as cm:
            open_catalog()
        self.assertIn("No se pudo abrir el catálogo (", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
