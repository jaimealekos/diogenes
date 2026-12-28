"""Cestas de modelo: alta, candados, adopción, migración y errores.

Cada prueba usa un catálogo temporal; no toca data/ ni abre ventanas.
"""
from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from diogenes import paths
from diogenes.core import db, model_baskets as mb
from diogenes.core.library import Library


def seed_catalog(path: Path) -> None:
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.executescript(db.CATALOG_SCHEMA)
        con.execute("INSERT INTO disks(id, name) VALUES(1, 'Disco A')")
        con.execute("INSERT INTO folders(id, disk_id, parent_id, name, path) "
                    "VALUES(1, 1, NULL, '', '')")
        con.execute("INSERT INTO folders(id, disk_id, parent_id, name, path) "
                    "VALUES(2, 1, NULL, 'Otra', 'Otra')")
        for fid, folder in ((1, 1), (2, 1), (3, 2), (4, 2)):
            con.execute("INSERT INTO files(id, disk_id, folder_id, name, path) VALUES(?, 1, ?, ?, ?)",
                        (fid, folder, f"clip{fid}.mp4", f"clip{fid}.mp4"))
    finally:
        con.close()


class CatalogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "catalog.db"
        seed_catalog(self.path)
        patcher = mock.patch.object(paths, "CATALOG_DB", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, isolation_level=None)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        return con

    def open_reader(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, isolation_level=None)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        return con

    def writer(self) -> sqlite3.Connection:
        con = mb.open_writer()
        self.addCleanup(con.close)
        return con

    def add_user_basket(self, name: str = "Fotos", ids: tuple[int, ...] = (1, 2)) -> int:
        con = self.open_db()
        bid = con.execute(
            "INSERT INTO baskets(name, created, notes, origin) VALUES(?,?,?,?)",
            (name, "2026-01-01 10:00:00", "suya", "")).lastrowid
        for fid in ids:
            con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(?,?,?)",
                        (bid, fid, "2026-01-01 10:00:00"))
        return bid


class CreateAndModelBasketsTest(CatalogCase):
    # 1 -----------------------------------------------------------------
    def test_crear_con_tres_clips_y_repetir_no_duplica(self):
        con = self.writer()
        res = mb.create_basket(con, "  Hallazgos ", "primera nota", [1, 2, 3])
        self.assertEqual(res.name, "Hallazgos")
        self.assertEqual((res.added, res.already), (3, 0))
        self.assertGreater(res.basket_id, 0)

        again = mb.add_clips(con, res.basket_id, [1, 2, 3])
        self.assertEqual((again.basket_id, again.name, again.added, again.already),
                         (res.basket_id, "Hallazgos", 0, 3))

        check = self.open_db()
        row = check.execute("SELECT * FROM baskets WHERE id=?", (res.basket_id,)).fetchone()
        self.assertEqual((row["name"], row["notes"], row["origin"]),
                         ("Hallazgos", "primera nota", mb.MODEL_ORIGIN))
        self.assertTrue(row["created"])
        items = [r[0] for r in check.execute(
            "SELECT file_id FROM basket_items WHERE basket_id=? ORDER BY file_id", (res.basket_id,))]
        self.assertEqual(items, [1, 2, 3])

    def test_model_baskets_cuenta_solo_clips_del_scope(self):
        res = mb.create_basket(self.writer(), "Dentro", "", [1, 2, 3])
        self.add_user_basket("Del usuario", (1,))
        reader = self.open_reader()
        reader.execute("INSERT INTO temp.scope(folder_id) VALUES(1)")
        rows = mb.model_baskets(reader)
        self.assertEqual(len(rows), 1)
        self.assertEqual({k: rows[0][k] for k in ("id", "nombre", "clips")},
                         {"id": res.basket_id, "nombre": "Dentro", "clips": 2})
        self.assertTrue(rows[0]["creada"])

    def test_errores_de_validacion_no_crean_cesta(self):
        con = self.writer()
        cases = [
            ("", "", [1]),
            ("x" * (mb.MAX_NAME + 1), "", [1]),
            ("ok", "n" * (mb.MAX_NOTE + 1), [1]),
            ("ok", "", []),
            ("ok", "", list(range(1, mb.MAX_CLIPS + 2))),
        ]
        for name, note, ids in cases:
            with self.subTest(name_len=len(name), note_len=len(note), clips=len(ids)):
                with self.assertRaises(mb.BasketError):
                    mb.create_basket(con, name, note, ids)
        self.assertEqual(self.open_db().execute("SELECT COUNT(*) FROM baskets").fetchone()[0], 0)

    # 5 -----------------------------------------------------------------
    def test_nombre_de_modelo_repetido_da_error_con_su_id(self):
        con = self.writer()
        first = mb.create_basket(con, "Viaje", "", [1])
        with self.assertRaises(mb.BasketError) as cm:
            mb.create_basket(con, "vIaJe", "", [2])
        self.assertIn(str(first.basket_id), str(cm.exception))
        self.assertEqual(self.open_db().execute("SELECT COUNT(*) FROM baskets").fetchone()[0], 1)

    def test_nombre_del_usuario_repetido_usa_sufijo(self):
        self.add_user_basket("Fotos", (1,))
        con = self.writer()
        second = mb.create_basket(con, "fotos", "", [2])
        self.assertEqual(second.name, "fotos (2)")
        self.add_user_basket("Bodas", (1,))
        self.add_user_basket("Bodas (2)", (1,))
        self.assertEqual(mb.create_basket(con, "Bodas", "", [3]).name, "Bodas (3)")

    def test_repetir_un_nombre_que_ya_llevo_sufijo_da_el_id(self):
        self.add_user_basket("Fotos")
        con = self.writer()
        first = mb.create_basket(con, "Fotos", "", [1])
        self.assertEqual(first.name, "Fotos (2)")
        with self.assertRaisesRegex(mb.BasketError, f"id {first.basket_id}"):
            mb.create_basket(con, "fotos", "", [2])

    # 6 -----------------------------------------------------------------
    def test_fallo_a_mitad_del_alta_no_deja_cesta_ni_clips(self):
        setup = self.open_db()
        setup.execute(
            "CREATE TRIGGER fail_item BEFORE INSERT ON basket_items "
            "WHEN NEW.file_id = 4 BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END")
        con = self.writer()
        with self.assertRaises(sqlite3.Error):
            mb.create_basket(con, "A medias", "", [1, 2, 4])
        check = self.open_db()
        self.assertEqual(check.execute("SELECT COUNT(*) FROM baskets").fetchone()[0], 0)
        self.assertEqual(check.execute("SELECT COUNT(*) FROM basket_items").fetchone()[0], 0)

    def test_base_ocupada_da_mensaje_claro(self):
        con = self.writer()
        lock = sqlite3.connect(self.path, isolation_level=None)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(mb.BasketError) as cm:
                mb.create_basket(con, "Ocupada", "", [1])
            self.assertEqual(str(cm.exception), mb.BUSY)
        finally:
            lock.execute("ROLLBACK")
            lock.close()


class WriterLocksTest(CatalogCase):
    def setUp(self):
        super().setUp()
        self.user_basket_id = self.add_user_basket("Fotos", (1, 2))
        self.before = self.snapshot(self.user_basket_id)

    def snapshot(self, bid: int):
        con = sqlite3.connect(self.path)
        try:
            basket = con.execute("SELECT * FROM baskets WHERE id=?", (bid,)).fetchone()
            items = con.execute("SELECT * FROM basket_items WHERE basket_id=? ORDER BY file_id",
                                (bid,)).fetchall()
            return basket, items
        finally:
            con.close()

    # 2 -----------------------------------------------------------------
    def test_solo_insertar_en_baskets_y_basket_items(self):
        con = self.writer()
        attempts = [
            ("UPDATE", "UPDATE baskets SET name='otra' WHERE id=?", (self.user_basket_id,)),
            ("DELETE", "DELETE FROM baskets WHERE id=?", (self.user_basket_id,)),
            ("DROP", "DROP TABLE baskets", ()),
            ("ATTACH", "ATTACH DATABASE ':memory:' AS otra", ()),
            ("INSERT files", "INSERT INTO files(disk_id, name, path) VALUES(1, 'x', 'x')", ()),
            ("PRAGMA", "PRAGMA table_info(baskets)", ()),
            ("REPLACE cesta", "INSERT OR REPLACE INTO baskets(id, name, origin) "
             "VALUES(?, 'pisada', 'modelo')", (self.user_basket_id,)),
            ("clip en la del usuario", "INSERT INTO basket_items(basket_id, file_id) VALUES(?, 4)",
             (self.user_basket_id,)),
        ]
        for label, sql, args in attempts:
            with self.subTest(label=label):
                with self.assertRaises(sqlite3.Error):
                    con.execute(sql, args)
        self.assertEqual(self.snapshot(self.user_basket_id), self.before)


class AddClipsErrorsTest(CatalogCase):
    # 3 -----------------------------------------------------------------
    def test_cesta_ajena_o_inexistente_dan_el_mismo_error(self):
        user_basket = self.add_user_basket("Fotos", (1,))
        con = self.writer()
        for bid in (user_basket, 99999):
            with self.subTest(bid=bid):
                with self.assertRaises(mb.BasketError) as cm:
                    mb.add_clips(con, bid, [2])
                self.assertEqual(str(cm.exception),
                                 "Esa cesta no existe o no la creó un modelo: crea otra.")
        self.assertEqual(self.open_db().execute(
            "SELECT COUNT(*) FROM basket_items WHERE basket_id=?", (user_basket,)).fetchone()[0], 1)


class AdoptionTest(CatalogCase):
    def setUp(self):
        super().setUp()
        self.lib = Library.__new__(Library)
        self.lib.con = self.open_db()
        self.writer_con = self.writer()

    def add_model_basket(self, name: str = "Modelo", ids: tuple[int, ...] = (1, 2)) -> int:
        con = self.lib.con
        bid = con.execute(
            "INSERT INTO baskets(name, created, notes, origin) VALUES(?,?,?,?)",
            (name, "2026-01-01 10:00:00", "nota", mb.MODEL_ORIGIN)).lastrowid
        for fid in ids:
            con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(?,?,?)",
                        (bid, fid, "2026-01-01 10:00:00"))
        return bid

    def origin(self, bid: int):
        return self.lib.con.execute("SELECT origin FROM baskets WHERE id=?", (bid,)).fetchone()[0]

    # 4 -----------------------------------------------------------------
    def test_renombrar_adopta_y_el_modelo_ya_no_toca(self):
        bid = self.add_model_basket()
        self.lib.rename_basket(bid, "Nuevo")
        self.assertEqual(self.origin(bid), "")
        with self.assertRaises(mb.BasketError):
            mb.add_clips(self.writer_con, bid, [3])

    def test_anadir_adopta_y_el_modelo_ya_no_toca(self):
        bid = self.add_model_basket()
        self.lib.basket_add(bid, [3])
        self.assertEqual(self.origin(bid), "")
        with self.assertRaises(mb.BasketError):
            mb.add_clips(self.writer_con, bid, [4])

    def test_quitar_adopta_y_el_modelo_ya_no_toca(self):
        bid = self.add_model_basket()
        self.lib.basket_remove(bid, [1])
        self.assertEqual(self.origin(bid), "")
        with self.assertRaises(mb.BasketError):
            mb.add_clips(self.writer_con, bid, [3])


class MigrationTest(unittest.TestCase):
    # 7 -----------------------------------------------------------------
    def test_migracion_conserva_cestas_y_es_idempotente(self):
        con = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE disks(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE baskets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, created TEXT, notes TEXT DEFAULT '');
            INSERT INTO baskets(id, name, created, notes) VALUES(1, 'Vieja', '2025-01-01', 'nota vieja');
        """)
        db.migrate_catalog(con)
        cols = [r[1] for r in con.execute("PRAGMA table_info(baskets)")]
        self.assertIn("origin", cols)
        before = con.execute("SELECT id, name, created, notes, origin FROM baskets").fetchall()
        self.assertEqual(before, [(1, "Vieja", "2025-01-01", "nota vieja", "")])
        db.migrate_catalog(con)
        self.assertEqual(con.execute("SELECT id, name, created, notes, origin FROM baskets").fetchall(),
                         before)
        self.assertEqual([r[1] for r in con.execute("PRAGMA table_info(baskets)")], cols)

    def test_esquema_nuevo_trae_origin_vacio(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript(db.CATALOG_SCHEMA)
        con.execute("INSERT INTO baskets(name) VALUES('x')")
        self.assertEqual(con.execute("SELECT origin FROM baskets").fetchone()[0], "")


class MissingOriginTest(CatalogCase):
    def test_catalogo_sin_origin_pide_abrir_diogenes(self):
        con = sqlite3.connect(self.path, isolation_level=None)
        con.execute("DROP TABLE basket_items")
        con.execute("DROP TABLE baskets")
        con.execute("CREATE TABLE baskets(id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                    "created TEXT, notes TEXT DEFAULT '')")
        con.close()
        with self.assertRaises(mb.BasketError) as cm:
            mb.open_writer()
        self.assertEqual(str(cm.exception), "Abre Diogenes una vez para actualizar el catálogo.")


if __name__ == "__main__":
    unittest.main()
