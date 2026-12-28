"""Búsqueda por significado de los pasajes.

Cada prueba usa una base temporal y un codificador falso; no toca data/ ni la red.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from diogenes import paths
from diogenes.core import componentes, meaning, passages
from diogenes.core.meaning import DIMENSIONS, MeaningIndex, MeaningUnavailable, embed_pending

MISSING_MSG = ("La búsqueda por significado no está preparada. En Diogenes: "
               "Preferencias, modelos (MCP), preparar. Mientras, usa el modo literal.")
LONG = "Este pasaje tiene más de cuarenta caracteres para que la búsqueda lo tenga en cuenta."


class FakeCtl:
    def __init__(self, stop_after: int | None = None):
        self.stop = False
        self.stop_after = stop_after
        self.waits = 0

    def wait(self):
        self.waits += 1
        if self.stop_after is not None and self.waits > self.stop_after:
            self.stop = True


class MeaningBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)
        self.db_path = self.tmp_path / "passages.db"
        p1 = mock.patch.object(paths, "PASSAGES_DB", self.db_path)
        p2 = mock.patch.object(paths, "PHRASE_MODEL", self.tmp_path / "phrases")
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.con = sqlite3.connect(str(self.db_path), isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(passages.SCHEMA)
        self.addCleanup(self.con.close)

    def add_passage(self, pid: int, fid: int, text: str, vec=None, con=None):
        blob = None if vec is None else np.asarray(vec, dtype=np.float16).tobytes()
        (con or self.con).execute(
            "INSERT INTO passages(id, file_id, start, end, text, vec) VALUES(?,?,?,?,?,?)",
            (pid, fid, 0.0, 1.0, text, blob))

    def patch_encoder(self, encode):
        return mock.patch.object(meaning, "_load_encoder", lambda device: encode)


class MeaningTest(MeaningBase):
    # 1 -----------------------------------------------------------------
    def test_1_orden_por_cercania_y_score_decreciente(self):
        texts = {
            1: "El perro corre feliz por el parque al atardecer y ladra fuerte.",
            2: "Receta tradicional de paella valenciana con azafrán y marisco.",
            3: "El perro juega contento en el parque con su dueño cada tarde.",
        }
        for pid, text in texts.items():
            self.add_passage(pid, pid, text)
        mapping = [("ladra", [0.99, 0.14]), ("juega", [0.7, 0.71]),
                   ("paella", [0.0, 1.0]), ("perro", [1.0, 0.0])]

        def encode(items):
            out = []
            for item in items:
                out.append(next(vec for key, vec in mapping if key in item))
            return np.asarray(out, dtype=np.float32)

        with self.patch_encoder(encode):
            self.assertEqual(embed_pending(self.con, lambda e: None, FakeCtl(), False), 3)
            hits = MeaningIndex(self.con).search("perro", {1, 2, 3})
        self.assertEqual([h.passage_id for h in hits], [1, 3, 2])
        self.assertGreaterEqual(hits[0].score, hits[1].score)
        self.assertGreaterEqual(hits[1].score, hits[2].score)
        self.assertEqual(hits[0].text, texts[1])

    # 2 -----------------------------------------------------------------
    def test_2_prefijos_de_pasaje_y_consulta(self):
        self.add_passage(1, 1, LONG)
        seen: list[str] = []

        def encode(items):
            seen.extend(items)
            return np.asarray([[1.0, 0.0] for _ in items], dtype=np.float32)

        with self.patch_encoder(encode):
            embed_pending(self.con, lambda e: None, FakeCtl(), False)
            self.assertEqual(seen, ["passage: " + LONG])
            seen.clear()
            MeaningIndex(self.con).search("frase de prueba", {1})
            self.assertEqual(seen, ["query: frase de prueba"])

    # 3 -----------------------------------------------------------------
    def test_3_no_permitido_se_descarta_y_limit_se_completa(self):
        self.add_passage(1, 1, LONG + " uno", [1.0, 0.0])
        self.add_passage(2, 2, LONG + " dos", [0.8, 0.6])
        self.add_passage(3, 3, LONG + " tres", [0.6, 0.8])
        self.add_passage(4, 4, LONG + " cuatro", [0.4, 0.92])
        encoder = lambda items: np.asarray([[1.0, 0.0] for _ in items], dtype=np.float32)
        with self.patch_encoder(encoder):
            idx = MeaningIndex(self.con)
            hits = idx.search("consulta", {2, 3}, limit=2)
            self.assertEqual([h.passage_id for h in hits], [2, 3])
            self.assertTrue(all(h.file_id != 1 for h in hits))
            self.assertEqual(idx.search("consulta", {2, 3}, limit=0), [])
            self.assertEqual(idx.search("consulta", set()), [])

    def test_descarta_pasajes_de_menos_de_40_caracteres(self):
        self.add_passage(1, 1, "texto corto", [1.0, 0.0])
        self.add_passage(2, 2, LONG, [0.5, 0.5])
        encoder = lambda items: np.asarray([[1.0, 0.0] for _ in items], dtype=np.float32)
        with self.patch_encoder(encoder):
            hits = MeaningIndex(self.con).search("consulta", {1, 2})
        self.assertEqual([h.passage_id for h in hits], [2])

    # 4 -----------------------------------------------------------------
    def test_4_parada_tras_primer_lote_y_segunda_pasada(self):
        for i in range(1, 131):
            self.add_passage(i, i, f"pasaje numero {i} " + "x" * 40)
        seen: list[str] = []

        def encode(items):
            seen.extend(items)
            return np.asarray([[1.0, 0.0] for _ in items], dtype=np.float32)

        with self.patch_encoder(encode):
            ctl = FakeCtl(stop_after=1)
            first = embed_pending(self.con, lambda e: None, ctl, False)
            self.assertEqual(first, 128)
            self.assertTrue(ctl.stop)
            self.assertEqual(
                self.con.execute("SELECT COUNT(*) FROM passages WHERE vec IS NOT NULL").fetchone()[0], 128)
            self.assertEqual(
                self.con.execute("SELECT COUNT(*) FROM passages WHERE vec IS NULL").fetchone()[0], 2)
            second = embed_pending(self.con, lambda e: None, FakeCtl(), False)
        self.assertEqual(second, 2)
        self.assertEqual(
            self.con.execute("SELECT COUNT(*) FROM passages WHERE vec IS NOT NULL").fetchone()[0], 130)
        self.assertEqual(len(seen), 130)
        self.assertEqual(len(set(seen)), 130)

    # 5 -----------------------------------------------------------------
    def test_5_pasajes_nuevos_entre_dos_busquedas(self):
        self.add_passage(1, 1, LONG + " perro", [1.0, 0.0])
        encoder = lambda items: np.asarray([[1.0, 0.0] for _ in items], dtype=np.float32)
        with self.patch_encoder(encoder):
            idx = MeaningIndex(self.con)
            first = idx.search("perro", {1, 2})
            self.assertEqual([h.passage_id for h in first], [1])
            other = sqlite3.connect(str(self.db_path), isolation_level=None)
            try:
                self.add_passage(2, 2, LONG + " perro nuevo", [0.99, 0.1], con=other)
            finally:
                other.close()
            second = idx.search("perro", {1, 2})
        self.assertEqual([h.passage_id for h in second], [1, 2])

    # 6 -----------------------------------------------------------------
    def test_sin_vectores_lanza_meaning_unavailable(self):
        self.add_passage(1, 1, LONG)
        with self.assertRaises(MeaningUnavailable) as cm:
            MeaningIndex(self.con).search("algo", {1})
        self.assertEqual(str(cm.exception), MISSING_MSG)

    def test_sin_modelo_lanza_meaning_unavailable(self):
        self.add_passage(1, 1, LONG, [1.0, 0.0])
        with self.assertRaises(MeaningUnavailable) as cm:
            MeaningIndex(self.con).search("algo", {1})
        self.assertEqual(str(cm.exception), MISSING_MSG)
        self.add_passage(2, 1, LONG)
        with self.assertRaises(MeaningUnavailable) as cm2:
            embed_pending(self.con, lambda e: None, FakeCtl(), False)
        self.assertEqual(str(cm2.exception), MISSING_MSG)


class ComponentesTest(unittest.TestCase):
    # 7 -----------------------------------------------------------------
    def test_7_phrases_fuera_de_all_y_presente_en_su_feature(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(componentes, "is_ready", return_value=False):
            all_missing = componentes.missing("all", cfg={"models": {}}, root=Path(tmp.name))
            phrases_missing = componentes.missing("phrases", cfg={"models": {}}, root=Path(tmp.name))
        self.assertNotIn("phrases", all_missing)
        self.assertIn("phrases", phrases_missing)
        self.assertIn("ia", phrases_missing)

    def test_modelo_phrases_configurado(self):
        cfg = componentes.load_config()
        spec = cfg["models"]["phrases"]
        self.assertEqual(spec["repo"], "intfloat/multilingual-e5-base")
        self.assertEqual(spec["revision"], "d128750597153bb5987e10b1c3493a34e5a4502a")
        self.assertEqual(spec["dir"], "models/phrases")
        for pattern in ("onnx/*", "openvino/*", "pytorch_model.bin"):
            self.assertIn(pattern, spec["ignore"])
        self.assertEqual(DIMENSIONS, 768)
        self.assertEqual(paths.PHRASE_MODEL, paths.MODELS / "phrases")


if __name__ == "__main__":
    unittest.main()
