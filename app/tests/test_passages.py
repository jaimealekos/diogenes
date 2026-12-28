"""Pasajes: troceado, índice, estado y búsqueda literal.

Cada prueba usa un catálogo en memoria y una base de pasajes temporal; no toca data/ ni la red.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from diogenes import paths
from diogenes.core import componentes, db, passages


class FakeCtl:
    def __init__(self, stop_after: int | None = None):
        self.stop = False
        self.stop_after = stop_after
        self.waits = 0

    def wait(self):
        self.waits += 1
        if self.stop_after is not None and self.waits > self.stop_after:
            self.stop = True


class PassagesBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "passages.db"
        patcher = mock.patch.object(paths, "PASSAGES_DB", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        ready = mock.patch.object(componentes, "is_ready", return_value=True)
        self.is_ready = ready.start()
        self.addCleanup(ready.stop)
        self.catalog = sqlite3.connect(":memory:", isolation_level=None)
        self.catalog.row_factory = sqlite3.Row
        self.catalog.executescript(db.CATALOG_SCHEMA)
        self.addCleanup(self.catalog.close)

    def add_transcript(self, file_id: int, segments: list[dict], created: str = "2026-01-01",
                       text: str | None = None) -> None:
        if text is None:
            text = " ".join(s["text"] for s in segments)
        self.catalog.execute(
            "INSERT OR REPLACE INTO transcripts(file_id, lang, text, segments, created) "
            "VALUES(?,?,?,?,?)",
            (file_id, "es", text, json.dumps(segments, ensure_ascii=False), created))

    def open_db(self) -> sqlite3.Connection:
        con = passages.open_passages()
        self.addCleanup(con.close)
        return con

    def build(self, con: sqlite3.Connection, ctl: FakeCtl | None = None) -> tuple[int, list[dict]]:
        events: list[dict] = []
        count = passages.build(self.catalog, con, events.append, ctl or FakeCtl())
        return count, events


class SplitTest(PassagesBase):
    # 1 -----------------------------------------------------------------
    def test_tres_segmentos_cortos_forman_un_pasaje(self):
        segments = [
            {"start": 0.0, "end": 1.0, "text": "uno"},
            {"start": 1.5, "end": 2.0, "text": "dos"},
            {"start": 2.5, "end": 4.0, "text": "tres"},
            {"start": 5.0, "end": 6.0, "text": "   "},
        ]
        self.assertEqual(passages.split(segments), [(0.0, 4.0, "uno dos tres")])

    # 2 -----------------------------------------------------------------
    def test_mas_de_450_caracteres_dos_pasajes_que_comparten_segmento(self):
        a, b, c = "a" * 200, "b" * 200, "c" * 200
        segments = [
            {"start": 0.0, "end": 1.0, "text": a},
            {"start": 1.0, "end": 2.0, "text": b},
            {"start": 2.0, "end": 3.0, "text": c},
        ]
        self.assertEqual(passages.split(segments), [
            (0.0, 2.0, f"{a} {b}"),
            (1.0, 3.0, f"{b} {c}"),
        ])

    # 3 -----------------------------------------------------------------
    def test_silencio_de_11_segundos_corta_sin_repetir(self):
        segments = [
            {"start": 0.0, "end": 1.0, "text": "uno"},
            {"start": 12.0, "end": 13.0, "text": "dos"},
        ]
        self.assertEqual(passages.split(segments), [
            (0.0, 1.0, "uno"),
            (12.0, 13.0, "dos"),
        ])
        self.assertEqual(
            passages.split([
                {"start": 0.0, "end": 1.0, "text": "uno"},
                {"start": 11.0, "end": 12.0, "text": "dos"},
            ]),
            [(0.0, 12.0, "uno dos")])

    # 4 -----------------------------------------------------------------
    def test_segmento_de_900_caracteres_queda_entero(self):
        text = "x" * 900
        self.assertEqual(
            passages.split([{"start": 0.0, "end": 5.0, "text": text}]),
            [(0.0, 5.0, text)])


class BuildTest(PassagesBase):
    # 5 -----------------------------------------------------------------
    def test_segunda_pasada_sin_cambios_devuelve_cero(self):
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "hola mundo"}])
        con = self.open_db()
        first, events = self.build(con)
        second, _ = self.build(con)
        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertTrue(any(e.get("ev") == "phase" for e in events))
        self.assertTrue(any(e.get("ev") == "progress" for e in events))
        self.assertEqual(con.execute("SELECT created, length FROM sources").fetchone()[:],
                         ("2026-01-01", 10))
        row = con.execute("SELECT start, end, text FROM passages").fetchone()
        self.assertEqual(tuple(row), (0.0, 1.0, "hola mundo"))

    # 6 -----------------------------------------------------------------
    def test_otro_created_rehace_y_borrar_quita_pasajes_y_fts(self):
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "hola"}], created="c1")
        con = self.open_db()
        self.assertEqual(self.build(con)[0], 1)
        self.assertEqual(len(passages.search_literal(con, "hola", {1})), 1)

        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "hola"}], created="c2")
        self.assertEqual(self.build(con)[0], 1)
        self.assertEqual(con.execute("SELECT created FROM sources WHERE file_id=1").fetchone()[0], "c2")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 1)

        self.catalog.execute("DELETE FROM transcripts WHERE file_id=1")
        self.assertEqual(self.build(con)[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 0)
        self.assertEqual(passages.search_literal(con, "hola", {1}), [])

    # 7 -----------------------------------------------------------------
    def test_excepcion_a_mitad_de_transcripcion_conserva_lo_anterior(self):
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "viejo"}], created="c1")
        con = self.open_db()
        self.assertEqual(self.build(con)[0], 1)

        self.add_transcript(1, [
            {"start": 0.0, "end": 1.0, "text": "primero"},
            {"start": 12.0, "end": 13.0, "text": "FALLO"},
        ], created="c2")
        con.execute("CREATE TRIGGER fail_mid BEFORE INSERT ON passages "
                    "WHEN NEW.text = 'FALLO' BEGIN SELECT RAISE(ABORT, 'fallo simulado'); END")
        with self.assertRaises(sqlite3.DatabaseError):
            self.build(con)
        self.assertEqual(con.execute("SELECT text FROM passages WHERE file_id=1").fetchall()[0][0],
                         "viejo")
        self.assertEqual(con.execute("SELECT created FROM sources WHERE file_id=1").fetchone()[0],
                         "c1")

        con.execute("DROP TRIGGER fail_mid")
        self.assertEqual(self.build(con)[0], 1)
        texts = [r[0] for r in con.execute("SELECT text FROM passages WHERE file_id=1 ORDER BY id")]
        self.assertEqual(texts, ["primero", "FALLO"])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 1)


class SearchTest(PassagesBase):
    def setUp(self):
        super().setUp()
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "la policía local"}])
        self.add_transcript(2, [{"start": 0.0, "end": 1.0, "text": "nos vamos, no"}])
        self.add_transcript(3, [{"start": 0.0, "end": 1.0, "text": "los vecinos del barrio"}])
        self.con = self.open_db()
        self.build(self.con)
        self.allowed = {1, 2, 3}

    # 8 -----------------------------------------------------------------
    def test_sin_acentos_frase_exacta_y_prefijo(self):
        hits = passages.search_literal(self.con, "policia", self.allowed)
        self.assertEqual([h.file_id for h in hits], [1])
        self.assertIn("policía", hits[0].text)

        self.assertEqual(passages.search_literal(self.con, '"no nos vamos"', self.allowed), [])
        self.assertEqual(
            [h.file_id for h in passages.search_literal(self.con, '"nos vamos"', self.allowed)], [2])

        hits = passages.search_literal(self.con, "vecin*", self.allowed)
        self.assertEqual([h.file_id for h in hits], [3])

    # 9 -----------------------------------------------------------------
    def test_proximidad_de_diez_palabras(self):
        self.add_transcript(10, [{"start": 0.0, "end": 1.0, "text": "policia a b c d vecinos"}])
        self.add_transcript(11, [{"start": 0.0, "end": 1.0, "text":
                                  "policia " + " ".join(["x"] * 29) + " vecinos"}])
        self.build(self.con)
        hits = passages.search_literal(self.con, "policia ~10 vecinos", {10, 11})
        self.assertEqual([h.file_id for h in hits], [10])

    # 10 ----------------------------------------------------------------
    def test_caracteres_especiales_no_dan_error_de_sqlite(self):
        for query in ("NOT", "(", '"', "col:x"):
            with self.subTest(query=query):
                try:
                    passages.search_literal(self.con, query, self.allowed)
                except ValueError:
                    pass
                except sqlite3.Error as ex:
                    self.fail(f"{query!r} provocó un error de SQLite: {ex}")
        self.assertIsInstance(passages.search_literal(self.con, "NOT", self.allowed), list)
        self.assertIsInstance(passages.search_literal(self.con, "col:x", self.allowed), list)
        with self.assertRaisesRegex(ValueError, r"^Escribe al menos una palabra\.$"):
            passages.search_literal(self.con, "   ", self.allowed)

    # 11 ----------------------------------------------------------------
    def test_allowed_se_aplica_antes_del_limite(self):
        self.add_transcript(20, [{"start": 0.0, "end": 1.0, "text": "policia policia policia"}])
        self.add_transcript(21, [{"start": 0.0, "end": 1.0, "text": "policia algo"}])
        self.build(self.con)
        allowed = self.allowed | {20, 21}
        best = passages.search_literal(self.con, "policia", allowed, limit=1)
        self.assertEqual([h.file_id for h in best], [20])
        next_best = passages.search_literal(self.con, "policia", {21}, limit=1)
        self.assertEqual([h.file_id for h in next_best], [21])


class OpenAndStatusTest(PassagesBase):
    def test_solo_lectura_sin_fichero_avisa(self):
        with self.assertRaises(passages.PassagesMissing) as cm:
            passages.open_passages(readonly=True)
        self.assertEqual(
            str(cm.exception),
            "Las transcripciones aún no están preparadas. En Diogenes: "
            "Preferencias, modelos (MCP), preparar.")

    def test_status_y_solo_lectura_con_tablas_temporales(self):
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "uno"}])
        self.add_transcript(2, [{"start": 0.0, "end": 1.0, "text": "dos"}])
        self.assertEqual(passages.status(self.catalog),
                         passages.IndexStatus(2, 2, True))
        self.is_ready.assert_called_with("phrases")

        con = self.open_db()
        self.build(con)
        self.assertEqual(passages.status(self.catalog),
                         passages.IndexStatus(2, 2, True))
        con.execute("UPDATE passages SET vec=? WHERE file_id=1", (b"\x00",))
        self.assertEqual(passages.status(self.catalog),
                         passages.IndexStatus(2, 1, True))
        con.execute("UPDATE passages SET vec=? WHERE file_id=2", (b"\x00",))
        self.assertEqual(passages.status(self.catalog),
                         passages.IndexStatus(2, 0, True))

        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "uno"}], created="c2")
        self.assertEqual(passages.status(self.catalog),
                         passages.IndexStatus(2, 1, True))

        ro = passages.open_passages(readonly=True)
        self.addCleanup(ro.close)
        ro.execute("CREATE TEMP TABLE prueba(a)")
        ro.execute("INSERT INTO prueba VALUES(1)")
        self.assertEqual(ro.execute("SELECT a FROM prueba").fetchone()[0], 1)
        self.assertEqual(len(passages.search_literal(ro, "uno", {1})), 1)

    def test_build_atiende_stop(self):
        self.add_transcript(1, [{"start": 0.0, "end": 1.0, "text": "uno"}])
        self.add_transcript(2, [{"start": 0.0, "end": 1.0, "text": "dos"}])
        con = self.open_db()
        ctl = FakeCtl(stop_after=1)
        count, events = self.build(con, ctl)
        self.assertEqual(count, 1)
        self.assertTrue(ctl.stop)
        self.assertEqual(catalog_file_ids(con), {1})
        self.assertTrue(any(e.get("ev") == "phase" for e in events))


def catalog_file_ids(con: sqlite3.Connection) -> set[int]:
    return {r[0] for r in con.execute("SELECT file_id FROM sources").fetchall()}


if __name__ == "__main__":
    unittest.main()
