"""Catálogo, escaneo, media, ajustes y búsqueda: casos límite."""
from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from diogenes import paths
from diogenes.core import db, media, query as Q, scanner, settings as settings_mod
from diogenes.core.library import Library
from diogenes.core.settings import Settings
from diogenes.core.util import norm


class TempData(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.disk_root = self.root / "disco"
        self.disk_root.mkdir()
        vals = {
            "DATA": self.data,
            "TMP": self.data / "tmp",
            "BACKUPS": self.data / "backups",
            "CATALOG_DB": self.data / "catalog.db",
            "THUMBS_DB": self.data / "thumbs.db",
            "VECTORS_DB": self.data / "vectors.db",
            "SETTINGS": self.data / "settings.json",
        }
        for name, value in vals.items():
            p = mock.patch.object(paths, name, value)
            p.start()
            self.addCleanup(p.stop)


def _schema_con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.row_factory = sqlite3.Row
    con.executescript(db.CATALOG_SCHEMA)
    db.tune(con, set_journal=False)
    return con


class TestDbShared(TempData):
    def test_norm_sql_igual_que_util_y_null_vacio(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        db.tune(con, set_journal=False)
        self.assertEqual(con.execute("SELECT norm('Árbol Ñandú')").fetchone()[0], norm("Árbol Ñandú"))
        self.assertEqual(con.execute("SELECT norm(NULL)").fetchone()[0], "")
        self.assertEqual(con.execute("SELECT norm('')").fetchone()[0], "")

    def test_purge_borra_ficheros_carpetas_y_su_contenido(self):
        con = _schema_con()
        self.addCleanup(con.close)
        did = con.execute("INSERT INTO disks(name) VALUES('D')").lastrowid
        f1 = con.execute("INSERT INTO folders(disk_id,path,name) VALUES(?,?,?)", (did, "A", "A")).lastrowid
        f2 = con.execute("INSERT INTO folders(disk_id,path,name) VALUES(?,?,?)", (did, "B", "B")).lastrowid
        a = con.execute("INSERT INTO files(disk_id,folder_id,path,name) VALUES(?,?,?,?)",
                        (did, f1, "A\\a.mp4", "a.mp4")).lastrowid
        b = con.execute("INSERT INTO files(disk_id,folder_id,path,name) VALUES(?,?,?,?)",
                        (did, f2, "B\\b.mp4", "b.mp4")).lastrowid
        con.execute("INSERT INTO files_fts(rowid,name,path) VALUES(?,?,?)", (a, norm("a.mp4"), norm("A")))
        con.execute("INSERT INTO files_fts(rowid,name,path) VALUES(?,?,?)", (b, norm("b.mp4"), norm("B")))
        tid = con.execute("INSERT INTO tags(name) VALUES('x')").lastrowid
        con.execute("INSERT INTO taglinks VALUES(?, 'file', ?)", (tid, a))
        con.execute("INSERT INTO taglinks VALUES(?, 'file', ?)", (tid, b))
        con.execute("INSERT INTO taglinks VALUES(?, 'folder', ?)", (tid, f2))
        bid = con.execute("INSERT INTO baskets(name) VALUES('C')").lastrowid
        con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (bid, a))
        con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (bid, b))
        con.execute("INSERT INTO transcripts(file_id,text) VALUES(?, 'hola')", (a,))
        with db.Tx(con):
            db.purge(con, [a], [f1])
        self.assertIsNone(con.execute("SELECT 1 FROM files WHERE id=?", (a,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM files WHERE id=?", (b,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM files_fts WHERE rowid=?", (a,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM files_fts WHERE rowid=?", (b,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM taglinks WHERE obj_type='file' AND obj_id=?", (a,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM taglinks WHERE obj_type='file' AND obj_id=?", (b,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM taglinks WHERE obj_type='folder' AND obj_id=?", (f1,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM taglinks WHERE obj_type='folder' AND obj_id=?", (f2,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM basket_items WHERE file_id=?", (a,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM basket_items WHERE file_id=?", (b,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM transcripts WHERE file_id=?", (a,)).fetchone())
        self.assertIsNone(con.execute("SELECT 1 FROM folders WHERE id=?", (f1,)).fetchone())
        self.assertIsNotNone(con.execute("SELECT 1 FROM folders WHERE id=?", (f2,)).fetchone())

    def test_purge_media_borra_y_propaga_error(self):
        thc = db.thumbs()
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(1,0,?)", (b"a",))
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(2,0,?)", (b"b",))
        thc.close()
        vc = db.vectors()
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(1,0,?)", (b"v1",))
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(2,0,?)", (b"v2",))
        vc.close()
        db.purge_media([1])
        thc = db.thumbs()
        self.assertEqual([r[0] for r in thc.execute("SELECT file_id FROM thumbs ORDER BY file_id")], [2])
        thc.close()
        vc = db.vectors()
        self.assertEqual([r[0] for r in vc.execute("SELECT file_id FROM emb ORDER BY file_id")], [2])
        vc.close()
        with mock.patch.object(db, "thumbs", side_effect=sqlite3.OperationalError("bloqueada")):
            with self.assertRaises(sqlite3.OperationalError):
                db.purge_media([2])

    def test_migracion_purga_huerfanos_una_vez_y_reconstruye_fts(self):
        con = sqlite3.connect(str(paths.CATALOG_DB), isolation_level=None)
        con.executescript(db.CATALOG_SCHEMA)
        con.execute("INSERT INTO disks(id,name) VALUES(1,'D')")
        con.execute("INSERT INTO folders(id,disk_id,path,name) VALUES(1,1,'','')")
        con.execute("INSERT INTO files(id,disk_id,folder_id,path,name) VALUES(1,1,1,'a.mp4','a.mp4')")
        con.execute("INSERT INTO files(id,disk_id,folder_id,path,name) VALUES(2,1,1,'b.mp4','b.mp4')")
        tid = con.execute("INSERT INTO tags(name) VALUES('t')").lastrowid
        con.execute("INSERT INTO taglinks VALUES(?, 'file', 1)", (tid,))
        con.execute("INSERT INTO taglinks VALUES(?, 'file', 99)", (tid,))
        con.execute("INSERT INTO taglinks VALUES(?, 'folder', 99)", (tid,))
        con.execute("INSERT INTO taglinks VALUES(?, 'disk', 99)", (tid,))
        bid = con.execute("INSERT INTO baskets(name) VALUES('C')").lastrowid
        con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,1)", (bid,))
        con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,99)", (bid,))
        for tr in ("tr_ai", "tr_ad", "tr_au"):
            con.execute(f"DROP TRIGGER {tr}")
        con.execute("INSERT INTO transcripts(file_id,text) VALUES(2, 'palabra secreta')")
        con.execute("INSERT INTO transcripts(file_id,text) VALUES(99, 'huérfana')")
        con.commit()
        con.close()
        thc = sqlite3.connect(str(paths.THUMBS_DB), isolation_level=None)
        thc.executescript(db.THUMBS_SCHEMA)
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(1,0,?)", (b"a",))
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(99,0,?)", (b"b",))
        thc.close()
        vc = sqlite3.connect(str(paths.VECTORS_DB), isolation_level=None)
        vc.executescript(db.VECTORS_SCHEMA)
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(1,0,?)", (b"a",))
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(99,0,?)", (b"b",))
        vc.close()

        c = db.catalog()
        try:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM basket_items WHERE file_id=99").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM basket_items WHERE file_id=1").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM taglinks WHERE obj_id=99").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM taglinks WHERE obj_id=1").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM transcripts WHERE file_id=99").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM transcripts WHERE file_id=2").fetchone()[0], 1)
            self.assertEqual(c.execute(
                "SELECT rowid FROM transcripts_fts WHERE transcripts_fts MATCH 'secreta'").fetchone()[0], 2)
        finally:
            c.close()
        thc = sqlite3.connect(str(paths.THUMBS_DB), isolation_level=None)
        self.assertEqual([r[0] for r in thc.execute("SELECT file_id FROM thumbs")], [1])
        thc.close()
        vc = sqlite3.connect(str(paths.VECTORS_DB), isolation_level=None)
        self.assertEqual([r[0] for r in vc.execute("SELECT file_id FROM emb")], [1])
        vc.close()


class TestLibraryShared(unittest.TestCase):
    def setUp(self):
        self.con = _schema_con()
        self.addCleanup(self.con.close)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        self.d1 = self.con.execute("INSERT INTO disks(name) VALUES('Disco B')").lastrowid
        self.d2 = self.con.execute("INSERT INTO disks(name) VALUES('Disco A')").lastrowid
        self.d3 = self.con.execute("INSERT INTO disks(name) VALUES('Disco C')").lastrowid

    def add_file(self, did, name, size=0, duration=0.0, **extra):
        cols = {"disk_id": did, "name": name, "path": name, "norm": norm(name),
                "kind": "video", "size": size, "duration": duration}
        cols.update(extra)
        names = ", ".join(cols)
        marks = ",".join("?" * len(cols))
        return self.con.execute(f"INSERT INTO files({names}) VALUES({marks})", list(cols.values())).lastrowid

    def test_set_rating_varios_en_una_llamada_y_sueltos(self):
        a = self.add_file(self.d1, "a.mp4")
        b = self.add_file(self.d1, "b.mp4")
        self.lib.set_rating([a, b], 4)
        self.assertEqual([r[0] for r in self.con.execute("SELECT rating FROM files WHERE id IN (?,?)", (a, b))],
                         [4, 4])
        self.lib.set_rating(b, 9)
        self.assertEqual(self.con.execute("SELECT rating FROM files WHERE id=?", (b,)).fetchone()[0], 5)

    def test_selection_totals_y_120000_ids(self):
        a = self.add_file(self.d1, "a.mp4", size=100, duration=10.5)
        b = self.add_file(self.d2, "b.mp4", size=200, duration=2.5)
        self.add_file(self.d2, "c.mp4", size=50, duration=1)
        totals = self.lib.selection_totals([a, b])
        self.assertEqual(totals["size"], 300)
        self.assertEqual(totals["seconds"], 13.0)
        self.assertEqual(totals["disks"], ["Disco A", "Disco B"])
        big = list(range(100001, 220001)) + [a, b]
        totals = self.lib.selection_totals(big)
        self.assertEqual(totals["size"], 300)
        self.assertEqual(totals["disks"], ["Disco A", "Disco B"])

    def test_search_en_discos_correcto_con_mas_de_20000_resultados(self):
        rows = []
        for i in range(20001):
            did = self.d1 if i % 2 else self.d2
            rows.append((did, f"f{i}.mp4", f"f{i}.mp4", norm(f"f{i}.mp4"), "video", 0))
        self.con.executemany(
            "INSERT INTO files(disk_id,name,path,norm,kind,size) VALUES(?,?,?,?,?,?)", rows)
        res = self.lib.search("")
        self.assertEqual(len(res.ids), 20001)
        self.assertEqual(res.disks, 2)

    def test_no_existe_search_folders(self):
        self.assertFalse(hasattr(Library, "search_folders"))

    def test_indice_files_name_size(self):
        idx = None
        for r in self.con.execute("PRAGMA index_list(files)"):
            cols = [x[2] for x in self.con.execute(f"PRAGMA index_info('{r[1]}')")]
            if cols == ["name", "size"]:
                idx = r[1]
        self.assertIsNotNone(idx)


class TestDeleteDiskIntegration(TempData):
    def test_delete_disk_purga_catalogo_y_medios(self):
        lib = Library()
        self.addCleanup(lib.con.close)
        self.addCleanup(lib.thc.close)
        did = lib.con.execute("INSERT INTO disks(name) VALUES('D')").lastrowid
        fo = lib.con.execute("INSERT INTO folders(disk_id,path,name) VALUES(?,'A','A')", (did,)).lastrowid
        fid = lib.con.execute("INSERT INTO files(disk_id,folder_id,path,name) VALUES(?,?,'A\\a.mp4','a.mp4')",
                              (did, fo)).lastrowid
        tid = lib.con.execute("INSERT INTO tags(name) VALUES('t')").lastrowid
        lib.con.execute("INSERT INTO taglinks VALUES(?, 'file', ?)", (tid, fid))
        lib.con.execute("INSERT INTO taglinks VALUES(?, 'folder', ?)", (tid, fo))
        bid = lib.con.execute("INSERT INTO baskets(name) VALUES('C')").lastrowid
        lib.con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (bid, fid))
        lib.con.execute("INSERT INTO transcripts(file_id,text) VALUES(?, 'hola')", (fid,))
        lib.thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(?,0,?)", (fid, b"x"))
        vc = db.vectors()
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(?,0,?)", (fid, b"v"))
        vc.close()
        lib.con.execute("INSERT INTO backups(disk_id,uuid) VALUES(?, 'u')", (did,))
        lib.delete_disk(did)
        for table in ("files", "folders", "taglinks", "basket_items", "transcripts", "backups"):
            self.assertEqual(lib.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
        self.assertIsNone(lib.con.execute("SELECT 1 FROM disks WHERE id=?", (did,)).fetchone())
        thc = db.thumbs()
        self.assertEqual(thc.execute("SELECT COUNT(*) FROM thumbs").fetchone()[0], 0)
        thc.close()
        vc = db.vectors()
        self.assertEqual(vc.execute("SELECT COUNT(*) FROM emb").fetchone()[0], 0)
        vc.close()


class TestQueryRev(TempData):
    def setUp(self):
        super().setUp()
        self.con = _schema_con()
        self.addCleanup(self.con.close)
        self.c1 = self.con.execute("INSERT INTO collections(id,name) VALUES(1,'Rodaje')").lastrowid
        self.c2 = self.con.execute("INSERT INTO collections(id,name) VALUES(2,'Rodaje 2')").lastrowid
        self.d1 = self.con.execute(
            "INSERT INTO disks(id,name,label,collection_id) VALUES(1,'Árbol','Copia',1)").lastrowid
        self.d2 = self.con.execute(
            "INSERT INTO disks(id,name,label,collection_id) VALUES(2,'Otro','Otra',2)").lastrowid
        self.fo = self.con.execute("INSERT INTO folders(id,disk_id,path,name) VALUES(1,1,'','')").lastrowid

    def add_file(self, fid, did, name="x.mp4", notes="", **extra):
        self.con.execute(
            "INSERT INTO folders(id,disk_id,path,name) SELECT ?,?,?,? WHERE NOT EXISTS "
            "(SELECT 1 FROM folders WHERE disk_id=?)", (fid, did, "", "", did))
        vals = {"id": fid, "disk_id": did, "folder_id": self.fo, "name": name, "path": name,
                "norm": norm(name), "kind": "video", "size": 0, "duration": 0.0, "notes": notes}
        vals.update(extra)
        cols = ", ".join(vals)
        marks = ",".join("?" * len(vals))
        self.con.execute(f"INSERT INTO files({cols}) VALUES({marks})", list(vals.values()))
        self.con.execute("INSERT INTO files_fts(rowid,name,path) VALUES(?,?,?)", (fid, norm(name), ""))
        return fid

    def ids(self, text):
        q = Q.parse(text)
        sql, args = Q.build_sql(q)
        rows = self.con.execute(sql, args).fetchall()
        return [r[0] for r in rows], q

    def test_norm_en_columnas_y_escape_like(self):
        a = self.add_file(1, 1, "a.mp4", notes="Añoranza 100% a_b")
        b = self.add_file(2, 2, "b.mp4", notes="Anoranza 100X axb")
        tid = self.con.execute("INSERT INTO tags(name) VALUES('Café')").lastrowid
        self.con.execute("INSERT INTO taglinks VALUES(?, 'file', ?)", (tid, a))
        bid = self.con.execute("INSERT INTO baskets(name) VALUES('Cesta Ñ')").lastrowid
        self.con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (bid, a))
        self.assertEqual(self.ids("--disco arbol")[0], [a])
        self.assertEqual(self.ids("--col rodaje")[0], [a])
        self.assertEqual(self.ids("--tag cafe")[0], [a])
        self.assertEqual(self.ids("--tag caf")[0], [], "la etiqueta es exacta")
        self.assertEqual(self.ids('--cesta "Cesta n"')[0], [a])
        self.assertEqual(self.ids("--notas 100%")[0], [a])
        self.assertEqual(self.ids("--notas a_b")[0], [a])
        self.assertEqual(self.ids("anoranza")[0], [a, b])
        self.assertNotIn(b, self.ids("--notas añoranza 100%")[0])

    def test_cesta_y_col_exacta_si_existe_y_si_no_contiene(self):
        a = self.add_file(1, 1, "a.mp4")
        b = self.add_file(2, 2, "b.mp4")
        self.assertEqual(set(self.ids("--col rodaje")[0]), {a})
        self.assertEqual(set(self.ids("--col rod")[0]), {a, b})
        b1 = self.con.execute("INSERT INTO baskets(name) VALUES('Proyecto')").lastrowid
        b2 = self.con.execute("INSERT INTO baskets(name) VALUES('Proyecto X')").lastrowid
        self.con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (b1, a))
        self.con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (b2, b))
        self.assertEqual(set(self.ids("--cesta proyecto")[0]), {a})
        self.assertEqual(set(self.ids("--cesta proy")[0]), {a, b})

    def test_fechas_imposibles_y_numericos_no_validos_dan_error_legible(self):
        for text in ("--fecha 2021-02-30", "--desde 31/04/2021", "--hasta 2021-13",
                     "--est alto", "--tam >grande"):
            with self.subTest(text=text):
                ids, q = self.ids(text)
                self.assertEqual(ids, [])
                self.assertTrue(q.errors, text)
                self.assertIn("no entendid", q.errors[0])

    def test_op_con_igual_y_espacios(self):
        q = Q.parse('--op="dos palabras" --cam="Canon EOS"')
        self.assertEqual(q.flags["--op"], ["dos palabras"])
        self.assertEqual(q.flags["--cam"], ["Canon EOS"])
        a = self.add_file(1, 1, "a.mp4", notes="dos palabras")
        self.assertEqual(self.ids('--notas="dos palabras"')[0], [a])


class ScannerBase(TempData):
    def setUp(self):
        super().setUp()
        self.con = db.catalog()
        self.addCleanup(self.con.close)
        self.did = self.con.execute("INSERT INTO disks(name) VALUES('D')").lastrowid

    def write(self, rel: str, data: bytes = b"x") -> Path:
        p = self.disk_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def scan(self, events=None, structure_only=True, ctl=None, root=None):
        events = events if events is not None else []
        with mock.patch.object(db, "catalog", return_value=self.con):
            scanner.scan_disk(self.did, str(root or self.disk_root), events.append,
                              ctl or scanner.Control(), threads=1, structure_only=structure_only)
        return events


class TestScannerRev(ScannerBase):
    def test_ilegible_carpeta_conserva_subarbol_y_cuenta(self):
        self.write("Buena/ok.mov")
        self.write("Mala/dentro.mov")
        self.write("Mala/Sub/mas.mov")
        self.write("Fuera/borrar.mov")
        self.scan()
        borrar = self.disk_root / "Fuera" / "borrar.mov"
        borrar.unlink()
        real_scandir = os.scandir
        mala = os.path.normcase(str(self.disk_root / "Mala"))

        def side(path):
            if os.path.normcase(str(path)) == mala:
                raise PermissionError("sin permiso")
            return real_scandir(path)

        events = []
        with mock.patch.object(scanner.os, "scandir", side_effect=side):
            self.scan(events)
        paths_db = [r[0] for r in self.con.execute(
            "SELECT path FROM files WHERE disk_id=? ORDER BY path", (self.did,))]
        self.assertIn("Mala\\dentro.mov", paths_db)
        self.assertIn("Mala\\Sub\\mas.mov", paths_db)
        self.assertNotIn("Fuera\\borrar.mov", paths_db)
        folders = [r[0] for r in self.con.execute(
            "SELECT path FROM folders WHERE disk_id=? AND path<>''", (self.did,))]
        self.assertIn("Mala\\Sub", folders)
        self.assertTrue(any(e.get("ev") == "log" and "Mala" in e.get("msg", "") for e in events))
        done = [e for e in events if e.get("ev") == "phase_done"]
        self.assertEqual(done[0]["unreadable"], 1)

    def test_ilegible_fichero_se_conserva(self):
        self.write("Foto/ilegible.mp4")
        self.write("Foto/otro.mp4")
        self.scan()
        real_scandir = os.scandir
        carpeta = os.path.normcase(str(self.disk_root / "Foto"))

        class BadEntry:
            def __init__(self, e):
                self._e = e

            def __getattr__(self, n):
                return getattr(self._e, n)

            def stat(self, *a, **k):
                raise PermissionError("sin permiso")

        def side(path):
            if os.path.normcase(str(path)) == carpeta:
                return [BadEntry(e) if e.name == "ilegible.mp4" else e
                        for e in real_scandir(path)]
            return real_scandir(path)

        events = []
        with mock.patch.object(scanner.os, "scandir", side_effect=side):
            self.scan(events)
        names = [r[0] for r in self.con.execute("SELECT path FROM files WHERE disk_id=?", (self.did,))]
        self.assertIn("Foto\\ilegible.mp4", names)
        self.assertTrue(any(e.get("ev") == "log" and "ilegible.mp4" in e.get("msg", "") for e in events))
        self.assertEqual([e for e in events if e.get("ev") == "phase_done"][0]["unreadable"], 1)

    def test_raiz_ilegible_error_y_no_borra_nada(self):
        self.write("a.mov")
        self.scan()
        with mock.patch.object(scanner.os, "scandir", side_effect=PermissionError("sin permiso")):
            events = self.scan()
        self.assertTrue(any(e.get("ev") == "error" for e in events))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM files WHERE disk_id=?", (self.did,)).fetchone()[0], 1)

    def test_no_escribe_si_dr_ok_falso_al_empezar(self):
        self.write("a.mov")
        events = []
        with mock.patch.object(scanner.DiskRoot, "ok", return_value=False):
            self.scan(events)
        self.assertTrue(any(e.get("ev") == "error" for e in events))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM folders").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT scan_state FROM disks WHERE id=?", (self.did,)).fetchone()[0], "")

    def test_no_borra_si_dr_ok_falso_antes_de_borrar(self):
        p = self.write("a.mov")
        self.scan()
        p.unlink()
        with mock.patch.object(scanner.DiskRoot, "ok", side_effect=[True, False]):
            events = self.scan()
        self.assertTrue(any(e.get("ev") == "error" for e in events))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM files WHERE disk_id=?", (self.did,)).fetchone()[0], 1)

    def test_commit_antes_de_ctl_wait_y_no_por_carpeta(self):
        self.write("A/a.mov")
        self.write("B/b.mov")
        comms = []
        self.con.set_trace_callback(lambda s: comms.append(s) if s.strip().upper().startswith("COMMIT") else None)

        class Pause(scanner.Control):
            def __init__(self, con):
                super().__init__()
                self.con = con
                self.seen = []
                self.run.clear()

            def wait(self):
                self.seen.append(self.con.in_transaction)
                self.run.set()

        ctl = Pause(self.con)
        self.scan(ctl=ctl)
        self.assertEqual(ctl.seen, [False])
        self.assertLess(len(comms), 10)

    def test_commit_antes_de_dr_wait(self):
        self.write("Sub/a.mov")
        real_scandir = os.scandir
        sub = os.path.normcase(str(self.disk_root / "Sub"))
        estado = {"fail": True, "fake": None}

        class FakeRoot:
            def __init__(self, root, disk, emit, ctl):
                self.root = root
                self.con = self_con
                self.disconnected = False
                self.seen_tx = []
                estado["fake"] = self

            def ok(self):
                return not self.disconnected

            def wait(self):
                self.seen_tx.append(self.con.in_transaction)
                self.disconnected = False
                return True

        def side(path):
            if os.path.normcase(str(path)) == sub and estado["fail"]:
                estado["fail"] = False
                estado["fake"].disconnected = True
                raise OSError("disco ido")
            return real_scandir(path)

        self_con = self.con
        with mock.patch.object(scanner, "DiskRoot", FakeRoot), \
                mock.patch.object(scanner.os, "scandir", side_effect=side):
            events = self.scan()
        self.assertEqual(estado["fake"].seen_tx, [False])
        self.assertTrue(any(e.get("ev") == "done" for e in events))

    def test_reescaneo_borra_con_purge_y_media(self):
        p = self.write("A/borrar.mov")
        self.write("A/quedar.mov")
        self.scan()
        fid = self.con.execute("SELECT id FROM files WHERE path='A\\borrar.mov'").fetchone()[0]
        tid = self.con.execute("INSERT INTO tags(name) VALUES('t')").lastrowid
        self.con.execute("INSERT INTO taglinks VALUES(?, 'file', ?)", (tid, fid))
        bid = self.con.execute("INSERT INTO baskets(name) VALUES('C')").lastrowid
        self.con.execute("INSERT INTO basket_items(basket_id,file_id) VALUES(?,?)", (bid, fid))
        self.con.execute("INSERT INTO transcripts(file_id,text) VALUES(?, 'hola')", (fid,))
        thc = db.thumbs()
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(?,0,?)", (fid, b"t"))
        thc.close()
        vc = db.vectors()
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(?,0,?)", (fid, b"v"))
        vc.close()
        p.unlink()
        self.scan()
        self.assertIsNone(self.con.execute("SELECT 1 FROM files WHERE id=?", (fid,)).fetchone())
        for table, col in (("taglinks", "obj_id"), ("basket_items", "file_id"),
                           ("transcripts", "file_id")):
            self.assertEqual(self.con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=?", (fid,)).fetchone()[0], 0)
        thc = db.thumbs()
        self.assertEqual(thc.execute("SELECT COUNT(*) FROM thumbs WHERE file_id=?", (fid,)).fetchone()[0], 0)
        thc.close()
        vc = db.vectors()
        self.assertEqual(vc.execute("SELECT COUNT(*) FROM emb WHERE file_id=?", (fid,)).fetchone()[0], 0)
        vc.close()

    def test_fichero_cambiado_conserva_transcripcion_y_huellas_hasta_rehacerlas(self):
        p = self.write("A/c.mp4", b"uno")
        self.scan()
        fid = self.con.execute("SELECT id FROM files WHERE path='A\\c.mp4'").fetchone()[0]
        self.con.execute("INSERT INTO transcripts(file_id,text) VALUES(?, 'algo')", (fid,))
        thc = db.thumbs()
        thc.execute("INSERT INTO thumbs(file_id,idx,data) VALUES(?,0,?)", (fid, b"t"))
        thc.close()
        vc = db.vectors()
        vc.execute("INSERT INTO emb(file_id,idx,vec) VALUES(?,0,?)", (fid, b"v"))
        vc.close()
        self.con.execute("UPDATE files SET tr_state=1, emb_state=1, nthumbs=1 WHERE id=?", (fid,))
        p.write_bytes(b"contenido distinto")
        self.scan()
        r = self.con.execute("SELECT tr_state, emb_state, nthumbs FROM files WHERE id=?", (fid,)).fetchone()
        self.assertEqual(tuple(r), (0, 0, 0))
        self.assertIsNotNone(self.con.execute("SELECT 1 FROM transcripts WHERE file_id=?", (fid,)).fetchone())
        thc = db.thumbs()
        self.assertEqual(thc.execute("SELECT COUNT(*) FROM thumbs WHERE file_id=?", (fid,)).fetchone()[0], 1)
        thc.close()
        vc = db.vectors()
        self.assertEqual(vc.execute("SELECT COUNT(*) FROM emb WHERE file_id=?", (fid,)).fetchone()[0], 1)
        vc.close()

    def test_ffprobe_ausente_deja_probe_cero_y_un_solo_aviso(self):
        self.write("A/uno.mp4", b"1")
        self.write("A/dos.mp4", b"2")
        self.scan(structure_only=True)
        self.con.execute("UPDATE files SET shoot_date='2020-01-02 03:04:05', shoot_src='carpeta'")
        events = []
        with mock.patch.object(media.paths, "FFPROBE", self.root / "no-existe-ffprobe.exe"):
            with mock.patch.object(db, "catalog", return_value=self.con):
                scanner.scan_disk(self.did, str(self.disk_root), events.append, scanner.Control(),
                                  threads=1, structure_only=False)
        probes = [r[0] for r in self.con.execute("SELECT probe FROM files")]
        self.assertEqual(probes, [0, 0])
        fechas = {r[0] for r in self.con.execute("SELECT shoot_date FROM files")}
        self.assertEqual(fechas, {"2020-01-02 03:04:05"})
        avisos = [e for e in events if e.get("ev") == "log" and "ffprobe" in e.get("msg", "")]
        self.assertEqual(len(avisos), 1)

    def test_error_inesperado_solo_cambia_probe_sin_borrar_fechas(self):
        self.write("A/e.mp4", b"1")
        self.scan(structure_only=True)
        self.con.execute("UPDATE files SET shoot_date='2019-05-06 07:08:09', camera='Sony X', probe=0")
        events = []
        with mock.patch.object(media, "analyze_file", side_effect=RuntimeError("fallo raro")):
            with mock.patch.object(db, "catalog", return_value=self.con):
                scanner.scan_disk(self.did, str(self.disk_root), events.append, scanner.Control(),
                                  threads=1, structure_only=False)
        r = self.con.execute("SELECT probe, shoot_date, camera FROM files").fetchone()
        self.assertEqual(tuple(r), (2, "2019-05-06 07:08:09", "Sony X"))

    def test_fecha_anterior_a_1970(self):
        d, src = scanner._provisional_date("", "viejo.mov", -86400.0)
        self.assertRegex(d, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(src, "mtime")
        d2, _ = media.resolve_date(None, False, -86400.0, None, None, "mtime")
        self.assertRegex(d2, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


class TestMediaRev(TempData):
    def _probe_run(self, returncode, stderr=b""):
        return subprocess.CompletedProcess([], returncode, stdout=b"", stderr=stderr)

    def test_ffprobe_ausente_o_caducado_es_probe_cero_y_fichero_malo_probe_dos(self):
        fake = self.root / "ffprobe.exe"
        fake.write_bytes(b"x")
        with mock.patch.object(media.paths, "FFPROBE", self.root / "falta.exe"):
            self.assertEqual(media.analyze_av("x.mp4", 0, None, "video")["probe"], 0)
        with mock.patch.object(media.paths, "FFPROBE", fake), \
                mock.patch.object(media, "_run", return_value=self._probe_run(
                    1, b"Unrecognized option 'print_format'")):
            self.assertEqual(media.analyze_av("x.mp4", 0, None, "video")["probe"], 0)
        with mock.patch.object(media.paths, "FFPROBE", fake), \
                mock.patch.object(media, "_run", return_value=self._probe_run(
                    1, b"Invalid data found when processing input")):
            self.assertEqual(media.analyze_av("x.mp4", 0, None, "video")["probe"], 2)

    def test_exif_orientacion_5_a_8_intercambia_ancho_y_alto(self):
        from PIL import Image
        p = self.root / "foto.jpg"
        img = Image.new("RGB", (40, 20), "red")
        ex = Image.Exif()
        ex[0x0112] = 6
        img.save(p, "JPEG", exif=ex)
        info, thumbs = media.analyze_photo(str(p), 1700000000.0, None, "photo")
        self.assertEqual((info["width"], info["height"]), (20, 40))
        self.assertEqual(info["probe"], 1)
        self.assertTrue(thumbs)

    def test_foto_danada_no_borra_fechas_y_solo_pide_probe(self):
        p = self.root / "rota.jpg"
        p.write_bytes(b"no es una foto")
        info, thumbs = media.analyze_photo(str(p), 1700000000.0, None, "photo")
        self.assertEqual(info.get("probe"), 2)
        self.assertTrue(info.get("_only_probe"))
        self.assertNotIn("shoot_date", info)
        self.assertEqual(thumbs, [])


class TestSettingsRev(TempData):
    def test_json_danado_se_aparta_avisa_y_usa_fabrica(self):
        paths.SETTINGS.write_text("{roto", encoding="utf-8")
        with self.assertLogs("diogenes.core.settings", level="WARNING") as logs:
            st = Settings()
        self.assertEqual(st["scan_threads"], settings_mod.DEFAULTS["scan_threads"])
        self.assertTrue(st.warning)
        self.assertTrue(any("dañado" in x or "fabrica" in x or "fábrica" in x for x in logs.output))
        self.assertFalse(paths.SETTINGS.exists())
        apartados = list(paths.SETTINGS.parent.glob("settings.dañado-*.json"))
        self.assertEqual(len(apartados), 1)
        self.assertEqual(apartados[0].read_text(encoding="utf-8"), "{roto")

    def test_json_valido_no_avisa(self):
        paths.SETTINGS.write_text(json.dumps({"scan_threads": 7}), encoding="utf-8")
        st = Settings()
        self.assertEqual(st["scan_threads"], 7)
        self.assertEqual(st.warning, "")


class TestAuditoria(TempData):
    def test_ajustes_ocupados_un_instante_se_leen_sin_apartarlos(self):
        paths.SETTINGS.write_text('{"scan_threads": 7}', encoding="utf-8")
        real, fails = Path.read_text, [PermissionError("ocupado")] * 2

        def busy(self, *args, **kwargs):
            if fails:
                raise fails.pop()
            return real(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", busy), mock.patch.object(settings_mod.time, "sleep"):
            st = Settings()
        self.assertEqual(st["scan_threads"], 7)
        self.assertEqual(st.warning, "")

    def test_ajustes_sin_permiso_avisan_y_el_fichero_sigue_en_su_sitio(self):
        paths.SETTINGS.write_text('{"scan_threads": 7}', encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("no")), \
                mock.patch.object(settings_mod.time, "sleep"), self.assertLogs(level="WARNING"):
            st = Settings()
        self.assertTrue(st.warning)
        self.assertEqual(json.loads(paths.SETTINGS.read_text(encoding="utf-8")), {"scan_threads": 7})

    def test_catalogo_vacio_no_borra_las_miniaturas(self):
        thc = db.thumbs()
        thc.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(5, 0, x'00')")
        thc.close()
        db.catalog().close()
        thc = db.thumbs()
        self.addCleanup(thc.close)
        self.assertEqual(thc.execute("SELECT COUNT(*) FROM thumbs").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
