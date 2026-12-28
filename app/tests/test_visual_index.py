"""Pruebas del índice de huellas visuales y del servidor visual."""
from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from diogenes import paths
from diogenes.core import ai, db, visual_index
from diogenes.core.visual_index import FrameHit, VisualIndex, VisualUnavailable


class VisualFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "vectors.db"
        p1 = mock.patch.object(paths, "VECTORS_DB", self.db_path)
        p2 = mock.patch.object(paths, "ensure_dirs", lambda: None)
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def create_db(self, rows):
        con = sqlite3.connect(str(self.db_path))
        con.executescript(db.VECTORS_SCHEMA)
        for fid, idx, vec in rows:
            con.execute("INSERT INTO emb(file_id, idx, vec) VALUES(?,?,?)",
                        (fid, idx, np.asarray(vec, dtype=np.float16).tobytes()))
        con.commit()
        con.close()

    def encoder(self, mapping):
        def encode(texts):
            return np.asarray([mapping[t] for t in texts], dtype=np.float32)
        return encode

    def make_index(self, rows, mapping):
        self.create_db(rows)
        idx = VisualIndex()
        p = mock.patch.object(visual_index, "_load_encoder", lambda: self.encoder(mapping))
        p.start()
        self.addCleanup(p.stop)
        return idx


class TestVisualIndex(VisualFixture):
    def test_dos_descripciones_gana_el_que_cumple_muy_bien_una(self):
        idx = self.make_index(
            [(1, 0, [1, 0]), (2, 0, [0.7071, 0.7071])],
            {"playa": [1, 0], "monte": [0, 1]})
        hits = idx.search(["playa", "monte"], [], None, {1, 2}, 10)
        self.assertEqual([h.file_id for h in hits], [1, 2])
        self.assertEqual(hits[0].idx, 0)

    def test_avoid_baja_un_resultado_que_se_parece_a_lo_evitado(self):
        idx = self.make_index(
            [(1, 0, [0.8, 0.6]), (2, 0, [0.7, 0.0])],
            {"playa": [1, 0], "perro": [0, 1]})
        sin_avoid = idx.search(["playa"], [], None, {1, 2}, 10)
        self.assertEqual([h.file_id for h in sin_avoid], [1, 2])
        con_avoid = idx.search(["playa"], ["perro"], None, {1, 2}, 10)
        self.assertEqual([h.file_id for h in con_avoid], [2, 1])
        self.assertAlmostEqual(con_avoid[1].score, 0.8 - 0.5 * 0.6, places=2)

    def test_varios_fotogramas_de_un_fichero_salen_una_vez_con_el_mejor(self):
        idx = self.make_index(
            [(1, 0, [0.2, 0]), (1, 1, [0.9, 0]), (1, 2, [0.5, 0]), (2, 0, [0.7, 0])],
            {"playa": [1, 0]})
        hits = idx.search(["playa"], [], None, {1, 2}, 10)
        self.assertEqual(len(hits), 2)
        self.assertEqual((hits[0].file_id, hits[0].idx), (1, 1))
        self.assertEqual((hits[1].file_id, hits[1].idx), (2, 0))

    def test_fichero_no_permitido_ni_sale_ni_sirve_de_similar_to(self):
        idx = self.make_index(
            [(1, 0, [1.0, 0]), (2, 0, [0.9, 0])],
            {"playa": [1, 0]})
        hits = idx.search(["playa"], [], None, {1}, 10)
        self.assertEqual([h.file_id for h in hits], [1])
        msg = "El fotograma indicado no tiene huella visual."
        with self.assertRaises(ValueError) as no_permitido:
            idx.search([], [], (2, 0), {1}, 10)
        with self.assertRaises(ValueError) as inexistente:
            idx.search([], [], (99, 0), {1}, 10)
        self.assertEqual(str(no_permitido.exception), msg)
        self.assertEqual(str(inexistente.exception), msg)
        with self.assertRaises(ValueError) as idx_malo:
            idx.search([], [], (1, 7), {1, 2}, 10)
        self.assertEqual(str(idx_malo.exception), msg)

    def test_similar_to_usa_la_huella_guardada_y_excluye_su_fichero(self):
        idx = self.make_index(
            [(1, 0, [1.0, 0]), (2, 0, [0.9, 0])],
            {})
        hits = idx.search([], [], (1, 0), {1, 2}, 10)
        self.assertEqual([h.file_id for h in hits], [2])
        self.assertAlmostEqual(hits[0].score, 0.9, places=3)

    def test_limit_se_completa_con_permitidos_aunque_los_mejores_no_lo_sean(self):
        idx = self.make_index(
            [(1, 0, [1.0, 0]), (2, 0, [0.95, 0]), (3, 0, [0.5, 0]), (4, 0, [0.4, 0])],
            {"playa": [1, 0]})
        hits = idx.search(["playa"], [], None, {3, 4}, 2)
        self.assertEqual([h.file_id for h in hits], [3, 4])
        self.assertEqual(idx.search(["playa"], [], None, {3, 4}, 0), [])
        self.assertEqual(idx.search(["playa"], [], None, set(), 5), [])

    def test_sin_likes_ni_similar_to_es_error(self):
        idx = self.make_index([(1, 0, [1.0, 0])], {"playa": [1, 0]})
        with self.assertRaises(ValueError):
            idx.search([], [], None, {1}, 10)

    def test_len_y_scores_cargan_solos_la_primera_vez(self):
        idx = self.make_index(
            [(1, 0, [1.0, 0]), (1, 1, [0.0, 1.0])],
            {"playa": [1, 0]})
        self.assertEqual(len(idx), 0)
        sc = idx.scores("playa")
        self.assertEqual(len(idx), 2)
        self.assertEqual(sc.dtype, np.float32)
        self.assertEqual([round(float(x), 3) for x in sc], [1.0, 0.0])

    def test_refresh_ve_las_huellas_nuevas(self):
        self.create_db([(1, 0, [1, 0])])
        idx = VisualIndex()
        idx.refresh()
        self.assertEqual(len(idx), 1)
        with mock.patch.object(idx, "load") as load:
            idx.refresh()
        load.assert_not_called()
        con = sqlite3.connect(str(paths.VECTORS_DB), isolation_level=None)
        con.execute("INSERT INTO emb(file_id, idx, vec) VALUES(2, 0, ?)", (np.array([0, 1], np.float16).tobytes(),))
        con.close()
        idx.refresh()
        self.assertEqual(len(idx), 2)

    def test_base_sin_huellas_lanza_visual_unavailable(self):
        self.create_db([])
        idx = VisualIndex()
        with self.assertRaises(VisualUnavailable) as ctx:
            idx.load()
        self.assertEqual(
            str(ctx.exception),
            "La búsqueda por imagen no está preparada: en la ficha del disco, activa «búsqueda visual».")
        with self.assertRaises(VisualUnavailable):
            idx.scores("playa")
        with self.assertRaises(VisualUnavailable):
            idx.search(["playa"], [], None, {1}, 10)

    def test_vectors_db_inexistente_lanza_visual_unavailable(self):
        idx = VisualIndex()
        with self.assertRaises(VisualUnavailable):
            idx.load()


class TestVisualServer(VisualFixture):
    def test_visual_server_conserva_ids_y_orden(self):
        self.create_db([
            (10, 0, [0.97, 0]), (10, 1, [1.0, 0]),
            (11, 0, [0.98, 0]),
            (12, 0, [0.5, 0]),
        ])
        stdin = io.StringIO("\n".join([
            json.dumps({"id": 1, "q": "playa"}),
            "",
            "no es json",
            json.dumps({"reload": True}),
            json.dumps({"id": 2, "q": "playa"}),
        ]) + "\n")
        events = []
        with mock.patch.object(visual_index, "_load_encoder", lambda: self.encoder({"playa": [1, 0]})), \
                mock.patch.object(sys, "stdin", stdin):
            ai.visual_server(events.append)
        self.assertEqual(events[0], {"ev": "ready", "n": 4})
        self.assertEqual(events[1], {"ev": "result", "id": 1, "ids": [10, 11]})
        self.assertEqual(events[2], {"ev": "reloaded", "n": 4})
        self.assertEqual(events[3], {"ev": "result", "id": 2, "ids": [10, 11]})

    def test_visual_server_sin_huellas_responde_lista_vacia(self):
        self.create_db([])

        def fail():
            raise AssertionError("no debe cargar el modelo")

        stdin = io.StringIO(json.dumps({"id": 5, "q": "playa"}) + "\n")
        events = []
        with mock.patch.object(visual_index, "_load_encoder", fail), \
                mock.patch.object(sys, "stdin", stdin):
            ai.visual_server(events.append)
        self.assertEqual(events[0]["ev"], "log")
        self.assertEqual(events[1:], [
            {"ev": "ready", "n": 0},
            {"ev": "result", "id": 5, "ids": []},
        ])


if __name__ == "__main__":
    unittest.main()
