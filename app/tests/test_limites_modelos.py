"""Acceso para modelos: casos límite."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from diogenes import paths
from diogenes.core import componentes, db, media, model_access, model_baskets
from diogenes.core.clip_detail import transcript
from diogenes.core.deep_query import Filters, NotAllowed, SetStore, select_ids
from diogenes.core.library import Library
from diogenes.core.model_access import DATA_KINDS, Access, load_access
from diogenes.core.settings import Settings
from diogenes.core.passages import SCHEMA as PASSAGES_SCHEMA
from diogenes.core.util import norm
from diogenes.core.visual_index import VisualIndex
from diogenes.gui.dialogs import SettingsDialog
from diogenes.modelserver.tools import Tools


class DeepQueryEdgeTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        self.con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        self.addCleanup(self.con.close)
        self.sets = SetStore()

    def allow(self, *folder_ids):
        self.con.executemany("INSERT INTO scope(folder_id) VALUES(?)",
                             [(folder_id,) for folder_id in folder_ids])

    def add_disk(self, disk_id=1):
        self.con.execute("INSERT INTO disks(id, name) VALUES(?, 'Disco')", (disk_id,))

    def add_folder(self, folder_id, parent_id, path):
        self.con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(?, 1, ?, ?, ?)",
            (folder_id, parent_id, path.rsplit("\\", 1)[-1] if path else "", path),
        )

    def add_file(self, file_id, folder_id, name):
        self.con.execute(
            "INSERT INTO files(id, disk_id, folder_id, name, path, norm, kind) VALUES(?, 1, ?, ?, ?, ?, 'video')",
            (file_id, folder_id, name, name, norm(name)),
        )

    def test_cesta_y_notas_vacias_exigen_permiso_marks(self):
        self.add_disk()
        self.add_folder(1, None, "")
        self.add_file(1, 1, "a.mp4")
        self.allow(1)
        access = Access(enabled=True, data=frozenset(k for k in DATA_KINDS if k != "marks"))
        for field in ("cesta", "notas"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(NotAllowed, field):
                    select_ids(self.con, access, Filters(**{field: ""}), self.sets)
        full = Access(enabled=True)
        self.assertIsInstance(select_ids(self.con, full, Filters(notas=""), self.sets), list)
        self.assertIsInstance(select_ids(self.con, full, Filters(cesta=""), self.sets), list)

    def test_carpeta_de_paso_excluida_devuelve_descendientes_permitidos(self):
        self.add_disk()
        self.add_folder(1, None, "")
        self.add_folder(2, 1, "Paso")
        self.add_folder(3, 2, "Paso\\Dentro")
        self.add_folder(4, 3, "Paso\\Dentro\\Nieto")
        self.add_folder(5, 1, "Otra")
        self.add_file(1, 1, "raiz.mp4")
        self.add_file(2, 2, "fuera.mp4")
        self.add_file(3, 3, "dentro.mp4")
        self.add_file(4, 4, "nieto.mp4")
        self.add_file(5, 5, "otra.mp4")
        self.allow(1, 3, 4, 5)
        access = Access(enabled=True)
        ids = select_ids(self.con, access, Filters(carpeta_id=2), self.sets)
        self.assertEqual(set(ids), {3, 4})
        ids = select_ids(self.con, access, Filters(carpeta_id=1), self.sets)
        self.assertEqual(set(ids), {1, 3, 4, 5})


class ClipDetailEdgeTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        self.con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        self.addCleanup(self.con.close)
        self.con.execute("INSERT INTO disks(id, name, uuid) VALUES(1, 'Disco', 'u')")
        self.con.execute("INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(1, 1, NULL, '', '')")
        self.con.execute("INSERT INTO temp.scope(folder_id) VALUES(1)")
        self.con.execute(
            "INSERT INTO files(id, disk_id, folder_id, name, path, kind, duration, timecode, fps) "
            "VALUES(1, 1, 1, 'clip.mp4', 'clip.mp4', 'video', 20.0, '01:00:00:00', 25.0)"
        )
        segments = [
            {"start": 0.0, "end": 5.0, "text": "aaaa"},
            {"start": 5.0, "end": 10.0, "text": "bbbb"},
            {"start": 10.0, "end": 15.0, "text": "cccc"},
        ]
        self.con.execute(
            "INSERT INTO transcripts(file_id, lang, text, segments, created) VALUES(1, 'es', ?, ?, '2024')",
            ("aaaabbbbcccc", json.dumps(segments)),
        )

    def test_transcript_sin_technical_no_da_codigo_tiempo(self):
        no_technical = Access(enabled=True, data=frozenset({"speech"}))
        result = transcript(self.con, 1, 0, None, 100, access=no_technical)
        self.assertTrue(all("codigo_tiempo" not in seg for seg in result["segmentos"]))
        with_technical = Access(enabled=True)
        result = transcript(self.con, 1, 0, None, 100, access=with_technical)
        self.assertEqual(result["segmentos"][0]["codigo_tiempo"], "01:00:00:00")

    def test_transcript_desde_incluye_el_segmento_en_curso(self):
        def texts(start, end=None):
            return [seg["texto"] for seg in transcript(self.con, 1, start, end, 100)["segmentos"]]

        self.assertEqual(texts(3), ["aaaa", "bbbb", "cccc"])
        self.assertEqual(texts(3, 8), ["aaaa", "bbbb"])
        self.assertEqual(texts(5), ["bbbb", "cccc"])
        self.assertEqual(texts(10), ["cccc"])


class VisualIndexEdgeTest(unittest.TestCase):
    def test_solo_evitar_pide_descripcion_o_parecido_a(self):
        idx = VisualIndex()
        with self.assertRaises(ValueError) as cm:
            idx.search([], ["feo"], None, {1}, 10)
        message = str(cm.exception)
        self.assertIn("descripción", message)
        self.assertIn("parecido_a", message)


class ToolsEdgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.data = root / "data"
        self.data.mkdir()
        for attr, value in (
            ("DATA", self.data), ("CATALOG_DB", self.data / "catalog.db"),
            ("THUMBS_DB", self.data / "thumbs.db"), ("VECTORS_DB", self.data / "vectors.db"),
            ("PASSAGES_DB", self.data / "passages.db"), ("SETTINGS", self.data / "settings.json"),
            ("TMP", self.data / "tmp"),
        ):
            patcher = mock.patch.object(paths, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        ready = mock.patch.object(componentes, "is_ready", return_value=False)
        ready.start()
        self.addCleanup(ready.stop)
        self.con = sqlite3.connect(str(paths.CATALOG_DB), isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        self.addCleanup(self.con.close)

    def write_access(self, **overrides):
        access = {
            "enabled": True, "baskets": False, "data": list(DATA_KINDS),
            "rules": {}, "new_disks": True,
        }
        access.update(overrides)
        paths.SETTINGS.write_text(json.dumps({"mcp": access}), encoding="utf-8")

    def session(self, **access):
        self.write_access(**access)
        tools = Tools()
        self.addCleanup(tools.close)
        return tools

    def add_disk(self, disk_id=1, name="Disco A", uuid="uuid-a"):
        self.con.execute("INSERT INTO disks(id, name, uuid) VALUES(?, ?, ?)", (disk_id, name, uuid))

    def add_folder(self, folder_id, disk_id, parent_id, name, path):
        self.con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(?, ?, ?, ?, ?)",
            (folder_id, disk_id, parent_id, name, path),
        )

    def add_file(self, file_id, disk_id, folder_id, folder_path, name, **fields):
        values = {
            "id": file_id, "disk_id": disk_id, "folder_id": folder_id, "name": name,
            "path": f"{folder_path}\\{name}" if folder_path else name,
            "norm": norm(f"{folder_path}\\{name}" if folder_path else name),
            "kind": "video", "size": 100, "duration": 60.0,
            "shoot_date": f"2024-05-0{min(file_id, 9)} 10:00:00", "shoot_src": "meta",
            "tr_state": 0, "emb_state": 0, "rating": 0, "notes": "", "nthumbs": 0,
            "timecode": None, "fps": None,
        }
        values.update(fields)
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        self.con.execute(f"INSERT INTO files({columns}) VALUES({marks})", list(values.values()))
        self.con.execute(
            "INSERT INTO files_fts(rowid, name, path) VALUES(?, ?, ?)",
            (file_id, norm(name), norm(folder_path)),
        )

    def basic_catalog(self, count=1):
        self.add_disk()
        self.add_folder(1, 1, None, "", "")
        for file_id in range(1, count + 1):
            self.add_file(file_id, 1, 1, "", f"clip{file_id}.mp4")

    def make_passages(self, rows, transcript_text="texto"):
        con = sqlite3.connect(str(paths.PASSAGES_DB), isolation_level=None)
        try:
            con.executescript(PASSAGES_SCHEMA)
            for passage_id, file_id, start, end, text, vec in rows:
                con.execute(
                    "INSERT INTO passages(id, file_id, start, end, text, vec) VALUES(?, ?, ?, ?, ?, ?)",
                    (passage_id, file_id, start, end, text, vec),
                )
            for file_id in sorted({row[1] for row in rows}):
                self.con.execute(
                    "INSERT OR REPLACE INTO transcripts(file_id, lang, text, segments, created) "
                    "VALUES(?, 'es', ?, '[]', '2024')",
                    (file_id, transcript_text),
                )
                con.execute(
                    "INSERT OR REPLACE INTO sources(file_id, created, length) VALUES(?, '2024', ?)",
                    (file_id, len(transcript_text)),
                )
        finally:
            con.close()

    def test_leer_transcripcion_sin_technical_y_desde_en_curso(self):
        self.add_disk()
        self.add_folder(1, 1, None, "", "")
        self.add_file(1, 1, 1, "", "clip.mp4", duration=20.0, timecode="01:00:00:00", fps=25.0)
        segments = [
            {"start": 0.0, "end": 5.0, "text": "aaaa"},
            {"start": 5.0, "end": 10.0, "text": "bbbb"},
            {"start": 10.0, "end": 15.0, "text": "cccc"},
        ]
        self.con.execute(
            "INSERT INTO transcripts(file_id, lang, text, segments, created) VALUES(1, 'es', ?, ?, '2024')",
            ("aaaabbbbcccc", json.dumps(segments)),
        )
        tools = self.session(data=["speech"])
        result = tools.leer_transcripcion(1, desde=3)
        self.assertEqual([s["texto"] for s in result["segmentos"]], ["aaaa", "bbbb", "cccc"])
        self.assertTrue(all("codigo_tiempo" not in s for s in result["segmentos"]))
        tools = self.session(data=["speech", "technical"])
        result = tools.leer_transcripcion(1, desde=5)
        self.assertEqual([s["texto"] for s in result["segmentos"]], ["bbbb", "cccc"])
        self.assertEqual(result["segmentos"][0]["codigo_tiempo"], "01:00:05:00")

    def test_cesta_modelo_oculta_no_se_anade_y_crear_no_la_revela(self):
        self.add_disk()
        self.add_folder(1, 1, None, "", "")
        self.add_folder(2, 1, 1, "Privado", "Privado")
        self.add_file(1, 1, 1, "", "ok.mp4")
        self.add_file(2, 1, 2, "Privado", "oculto.mp4")
        for basket_id, name in ((7, "Oculta"), (8, "Oculta (2)")):
            self.con.execute(
                "INSERT INTO baskets(id, name, created, notes, origin) VALUES(?, ?, '', '', ?)",
                (basket_id, name, model_baskets.MODEL_ORIGIN),
            )
            self.con.execute(
                "INSERT INTO basket_items(basket_id, file_id, added) VALUES(?, 2, '')",
                (basket_id,),
            )
        tools = self.session(baskets=True, rules={"uuid-a": {"": True, "Privado": False}})
        with self.assertRaises(model_baskets.BasketError) as cm:
            tools.anadir_a_cesta(7, ids=[1])
        self.assertEqual(str(cm.exception), model_baskets.NOT_FOUND)
        items = [r[0] for r in self.con.execute(
            "SELECT file_id FROM basket_items WHERE basket_id=7 ORDER BY file_id")]
        self.assertEqual(items, [2])

        result = tools.crear_cesta("Oculta", ids=[1])
        self.assertEqual(result["nombre"], "Oculta (3)")
        self.assertNotIn(result["cesta_id"], (7, 8))
        dumped = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("7", dumped)
        self.assertNotIn("8", dumped)
        names = {r[0] for r in self.con.execute("SELECT name FROM baskets")}
        self.assertEqual(names, {"Oculta", "Oculta (2)", "Oculta (3)"})

    def test_buscar_dicho_une_sin_repetir_el_segmento_compartido(self):
        self.basic_catalog(1)
        self.make_passages([
            (1, 1, 0.0, 6.0, "primero compartido", None),
            (2, 1, 5.0, 9.0, "compartido final", None),
        ])
        tools = self.session()
        result = tools.buscar_dicho(["compartido"], modo="literal")
        self.assertEqual(len(result["resultados"]), 1)
        item = result["resultados"][0]
        self.assertEqual(item["texto"], "primero compartido final")
        self.assertEqual((item["inicio"], item["fin"]), (0.0, 9.0))

    def test_buscar_dicho_tope_90s_por_resultado_con_su_codigo(self):
        self.add_disk()
        self.add_folder(1, 1, None, "", "")
        self.add_file(1, 1, 1, "", "clip.mp4", duration=200.0, timecode="01:00:00:00", fps=25.0)
        self.make_passages([
            (1, 1, 0.0, 60.0, "playa inicio", None),
            (2, 1, 50.0, 110.0, "playa final", None),
        ])
        tools = self.session()
        result = tools.buscar_dicho(["playa"], modo="literal")
        by_start = {item["inicio"]: item for item in result["resultados"]}
        self.assertEqual(set(by_start), {0.0, 50.0})
        for item in result["resultados"]:
            self.assertLessEqual(item["fin"] - item["inicio"], 90.0)
        self.assertEqual(by_start[0.0]["codigo_tiempo"], "01:00:00:00")
        self.assertEqual(by_start[50.0]["codigo_tiempo"], "01:00:50:00")

    def test_buscar_dicho_avisa_cuando_el_conjunto_pasa_del_tope(self):
        self.basic_catalog(3)
        self.make_passages([
            (1, 1, 0.0, 4.0, "playa", None),
            (2, 2, 0.0, 4.0, "playa", None),
            (3, 3, 0.0, 4.0, "otra", None),
        ])
        tools = self.session()
        with mock.patch("diogenes.modelserver.tools.MAX_SPEECH_FILES", 2):
            result = tools.buscar_dicho(["playa", "otra"], modo="literal")
        avisos = " ".join(result["avisos"])
        self.assertIn("conjunto guarda", avisos)
        self.assertIn("2", avisos)
        self.assertEqual(len(tools._sets.get(result["conjunto"])), 2)

    def test_buscar_imagen_sin_segundo_si_miniaturas_incompletas(self):
        self.add_disk()
        self.add_folder(1, 1, None, "", "")
        self.add_file(1, 1, 1, "", "clip.mp4", duration=60.0, nthumbs=2)
        vcon = sqlite3.connect(str(paths.VECTORS_DB), isolation_level=None)
        try:
            vcon.executescript(db.VECTORS_SCHEMA)
            vcon.execute(
                "INSERT INTO emb(file_id, idx, vec) VALUES(1, 0, ?)",
                (np.asarray([1.0, 0.0], dtype=np.float16).tobytes(),),
            )
        finally:
            vcon.close()

        def set_thumbs(count):
            tcon = sqlite3.connect(str(paths.THUMBS_DB), isolation_level=None)
            try:
                tcon.executescript(db.THUMBS_SCHEMA)
                tcon.execute("DELETE FROM thumbs")
                for idx in range(count):
                    tcon.execute(
                        "INSERT INTO thumbs(file_id, idx, data) VALUES(1, ?, ?)", (idx, b"webp")
                    )
            finally:
                tcon.close()

        set_thumbs(2)
        tools = self.session()

        def encoder(texts):
            return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)

        with mock.patch("diogenes.core.visual_index._load_encoder", return_value=encoder):
            incomplete = tools.buscar_imagen(["playa"])
            self.assertEqual(len(incomplete["resultados"]), 1)
            self.assertIsNone(incomplete["resultados"][0]["segundo"])
            set_thumbs(5)
            complete = tools.buscar_imagen(["playa"])
            self.assertEqual(len(complete["resultados"]), 1)
            expected = round(media.frame_times(60.0)[0], 3)
            self.assertEqual(complete["resultados"][0]["segundo"], expected)


class FakeJobs(QObject):
    changed = Signal(object)
    finished = Signal(object)

    def __init__(self):
        super().__init__()
        self.jobs = []

    def prepare_passages(self):
        pass


class ModelAccessEdgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in (
            ("DATA", root), ("CATALOG_DB", root / "catalog.db"),
            ("THUMBS_DB", root / "thumbs.db"), ("VECTORS_DB", root / "vectors.db"),
            ("PASSAGES_DB", root / "passages.db"), ("SETTINGS", root / "settings.json"),
            ("BACKUPS", root / "backups"),
        ):
            if hasattr(paths, name):
                patcher = mock.patch.object(paths, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)
        self.lib = Library()
        self.con = self.lib.con
        self.addCleanup(self.con.close)
        col = self.con.execute("INSERT INTO collections(name) VALUES('Prueba')").lastrowid
        did = self.con.execute(
            "INSERT INTO disks(uuid, name, collection_id) VALUES('u1', 'uno', ?)", (col,)
        ).lastrowid
        folder = self.con.execute(
            "INSERT INTO folders(disk_id, parent_id, name, path) VALUES(?, NULL, '', '')", (did,)
        ).lastrowid
        self.con.execute(
            "INSERT INTO files(disk_id, folder_id, name, path, kind) VALUES(?, ?, 'a.mp4', 'a.mp4', 'video')",
            (did, folder),
        )
        self.con.commit()
        self.jobs = FakeJobs()

    def write_invalid(self):
        invalid = {"enabled": "si", "baskets": False, "data": ["speech"], "rules": {}, "new_disks": True}
        paths.SETTINGS.write_text(json.dumps({"mcp": invalid}), encoding="utf-8")
        return invalid

    def open_dialog(self):
        settings = Settings()
        state = SimpleNamespace(settings=settings, lib=self.lib)
        dialog = SettingsDialog(state, self.jobs)
        self.addCleanup(dialog.deleteLater)
        self.tab = dialog.models
        return dialog

    def test_seccion_ilegible_avisa_y_no_se_pisa_sin_cambios(self):
        invalid = self.write_invalid()
        dialog = self.open_dialog()
        self.assertFalse(self.tab.damaged.isHidden())
        self.assertIn("permisos", self.tab.damaged.text())
        self.assertFalse(load_access().enabled)
        dialog._save()
        saved = json.loads(paths.SETTINGS.read_text(encoding="utf-8"))
        self.assertEqual(saved["mcp"], invalid)
        self.assertFalse(load_access().enabled)

    def test_seccion_ilegible_se_sustituye_tras_cambiar_algo(self):
        self.write_invalid()
        dialog = self.open_dialog()
        self.tab.master.setChecked(True)
        dialog._save()
        saved = json.loads(paths.SETTINGS.read_text(encoding="utf-8"))
        section = saved["mcp"]
        self.assertIsInstance(section, dict)
        self.assertTrue(section["enabled"])
        self.assertEqual(set(section), {"enabled", "baskets", "data", "rules", "new_disks"})
        self.assertTrue(load_access().enabled)


if __name__ == "__main__":
    unittest.main()
