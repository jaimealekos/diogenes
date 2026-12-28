"""Pruebas de clip_detail: ficha, vecinos, carpeta, transcripción y fotogramas."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from diogenes import paths
from diogenes.core import db, drives, media
from diogenes.core.clip_detail import (
    ClipNotFound,
    DiskNotConnected,
    Frame,
    folder,
    frames,
    neighbours,
    sheet,
    timecode_at,
    transcript,
)
from diogenes.core.model_access import Access


class FakeVolume:
    def __init__(self, letter: str, disk_uuid: str | None, copy_of: str | None = None):
        self.letter = letter
        self.uuid = disk_uuid
        self.copy_of = copy_of

    @property
    def root(self) -> str:
        return self.letter + "\\"


class ClipDetailTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tmp_dir = self.root / "tmp"
        self.tmp_dir.mkdir()
        self.thumbs_path = self.root / "thumbs.db"
        for attr, value in (("TMP", self.tmp_dir), ("THUMBS_DB", self.thumbs_path)):
            patcher = mock.patch.object(paths, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def memory_catalog(self) -> sqlite3.Connection:
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.row_factory = sqlite3.Row
        con.executescript(db.CATALOG_SCHEMA)
        con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        self.addCleanup(con.close)
        return con

    def add_disk(self, con, disk_id: int, name: str = "Disco", disk_uuid: str | None = "uuid-a") -> None:
        con.execute("INSERT INTO disks(id, name, uuid) VALUES(?, ?, ?)", (disk_id, name, disk_uuid))

    def add_folder(self, con, folder_id: int, disk_id: int, parent_id: int | None,
                   name: str, path: str, file_count: int = 0) -> None:
        con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path, file_count) VALUES(?, ?, ?, ?, ?, ?)",
            (folder_id, disk_id, parent_id, name, path, file_count),
        )

    def add_file(self, con, file_id: int, disk_id: int, folder_id: int, **fields) -> None:
        values = {
            "id": file_id,
            "disk_id": disk_id,
            "folder_id": folder_id,
            "name": f"clip{file_id}.mp4",
            "path": f"clip{file_id}.mp4",
            "kind": "video",
            "size": 100,
            "duration": 60.0,
            "shoot_src": "meta",
            "tr_state": 0,
            "nthumbs": 0,
        }
        values.update(fields)
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        con.execute(f"INSERT INTO files({columns}) VALUES({marks})", list(values.values()))

    def scope(self, con, *folder_ids: int) -> None:
        con.executemany("INSERT INTO temp.scope(folder_id) VALUES(?)", [(i,) for i in folder_ids])

    def make_basic(self, con, disk_uuid: str = "uuid-a") -> None:
        self.add_disk(con, 1, "Disco A", disk_uuid)
        self.add_folder(con, 1, 1, None, "", "")
        self.scope(con, 1)

    def make_thumbs_db(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.thumbs_path), isolation_level=None)
        con.executescript(db.THUMBS_SCHEMA)
        return con

    # 1 -----------------------------------------------------------------
    def test_fuera_de_scope_o_inexistente_es_clip_not_found(self):
        con = self.memory_catalog()
        self.make_basic(con)
        self.add_folder(con, 2, 1, 1, "Oculta", "Oculta")
        self.add_file(con, 1, 1, 1)
        self.add_file(con, 2, 1, 2)

        calls = (
            lambda fid: sheet(con, Access(), [fid]),
            lambda fid: neighbours(con, fid),
            lambda fid: transcript(con, fid, 0, None, 100),
            lambda fid: frames(con, fid, None),
            lambda fid: folder(con, fid),
        )
        for call in calls:
            with self.subTest(call=call):
                with self.assertRaises(ClipNotFound) as cm:
                    call(2)
                self.assertEqual(str(cm.exception), "No hay ningún fichero 2 a la vista.")
                with self.assertRaises(ClipNotFound) as missing:
                    call(999)
                self.assertEqual(str(missing.exception), "No hay ningún fichero 999 a la vista.")

    # 2 -----------------------------------------------------------------
    def test_sheet_sin_technical_ni_marks_no_tiene_sus_claves(self):
        con = self.memory_catalog()
        self.make_basic(con)
        self.add_file(
            con, 1, 1, 1, name="toma.mp4", path="A\\toma.mp4", kind="video",
            width=1920, height=1080, fps=25.0, vcodec="h264", acodec="aac",
            camera="Sony A7", timecode="01:00:00:00", extra='{"perfil": "High"}',
            notes="nota", rating=4, shoot_date="2024-05-01 10:00:00", shoot_src="mtime",
            nthumbs=3,
        )
        with mock.patch.object(drives, "list_volumes", return_value=[]):
            rows = sheet(con, Access(enabled=True, data=frozenset({"speech", "images"})), [1])
        row = rows[0]
        self.assertEqual(set(row) & {
            "technical", "marks", "camara", "resolucion", "fps", "vcodec", "acodec",
            "tamano", "codigo_tiempo", "extra", "letra", "copias",
            "etiquetas", "notas", "valoracion", "cestas",
        }, set())
        self.assertEqual(row["tiene_transcripcion"], False)
        self.assertEqual(row["miniaturas"], 3)
        for key in ("id", "nombre", "disco", "ruta", "carpeta_id", "fecha", "fecha_origen",
                    "fecha_dudosa", "tipo", "duracion", "posibles_duplicados"):
            self.assertIn(key, row)
        self.assertTrue(row["fecha_dudosa"])

        with mock.patch.object(drives, "list_volumes", return_value=[]):
            bare = sheet(con, Access(enabled=True, data=frozenset()), [1])[0]
        self.assertNotIn("tiene_transcripcion", bare)
        self.assertNotIn("miniaturas", bare)

        volumes = [FakeVolume("G:", "uuid-a")]
        with mock.patch.object(drives, "list_volumes", return_value=volumes):
            full = sheet(con, Access(enabled=True), [1])[0]
        self.assertEqual(full["technical"]["camara"], "Sony A7")
        self.assertEqual(full["technical"]["letra"], "G:")
        self.assertIn("marks", full)

    # 3 -----------------------------------------------------------------
    def test_duplicado_en_carpeta_excluida_no_figura(self):
        con = self.memory_catalog()
        self.make_basic(con)
        self.add_folder(con, 2, 1, 1, "Excluida", "Excluida")
        self.add_file(con, 1, 1, 1, name="mismo.mp4", size=1234)
        self.add_file(con, 2, 1, 2, name="mismo.mp4", size=1234)
        self.add_file(con, 3, 1, 1, name="mismo.mp4", size=1234)
        self.add_file(con, 4, 1, 1, name="otro.mp4", size=1234)
        rows = sheet(con, Access(enabled=True, data=frozenset()), [1])
        self.assertEqual(rows[0]["posibles_duplicados"], [3])

    # 4 -----------------------------------------------------------------
    def test_neighbours_ordena_por_fecha_entre_discos_y_no_cambia_de_dia(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "Disco A", "uuid-a")
        self.add_disk(con, 2, "Disco B", "uuid-b")
        self.add_folder(con, 1, 1, None, "", "")
        self.add_folder(con, 2, 2, None, "", "")
        self.scope(con, 1, 2)
        self.add_file(con, 1, 1, 1, shoot_date="2024-05-01 10:00:00")
        self.add_file(con, 2, 1, 1, shoot_date="2024-05-01 09:00:00")
        self.add_file(con, 3, 2, 2, shoot_date="2024-05-01 11:00:00")
        self.add_file(con, 4, 2, 2, shoot_date="2024-05-02 00:01:00")
        self.add_file(con, 5, 2, 2, shoot_date="2024-04-30 23:59:00")
        result = neighbours(con, 1, count=10)
        self.assertEqual([item["id"] for item in result], [2, 3])
        self.assertEqual([item["desfase_segundos"] for item in result], [-3600.0, 3600.0])
        self.assertEqual([item["misma_carpeta"] for item in result], [True, False])
        self.assertEqual([item["id"] for item in neighbours(con, 1, count=1)], [2, 3])

    # 5 -----------------------------------------------------------------
    def test_folder_con_hija_excluida_no_la_nombra_ni_la_cuenta(self):
        con = self.memory_catalog()
        self.add_disk(con, 1, "Disco A", "uuid-a")
        self.add_folder(con, 1, 1, None, "", "", file_count=999)
        self.add_folder(con, 2, 1, 1, "Visible", "Visible")
        self.add_folder(con, 3, 1, 1, "Ocultada", "Ocultada")
        self.scope(con, 1, 2)
        self.add_file(con, 1, 1, 1, name="raiz.mp4", size=10, duration=5.0)
        self.add_file(con, 2, 1, 2, name="visible.mp4", size=20, duration=7.0)
        self.add_file(con, 3, 1, 3, name="oculto.mp4", size=999, duration=100.0)
        result = folder(con, 1)
        self.assertEqual([item["nombre"] for item in result["subcarpetas"]], ["Visible"])
        self.assertNotIn("Ocultada", repr(result))
        self.assertEqual(result["recuentos"]["ficheros"], 1)
        self.assertNotIn("tamano", result["recuentos"])
        self.assertEqual([item["id"] for item in result["ficheros"]], [1])
        self.assertEqual(result["subcarpetas"][0]["recuentos"]["ficheros"], 1)

        listed = folder(con, None)
        self.assertEqual([disk["id"] for disk in listed["discos"]], [1])
        self.assertEqual(listed["discos"][0]["carpeta_id"], 1)

    # 6 -----------------------------------------------------------------
    def test_transcript_por_tramo_y_corte_con_continuacion(self):
        con = self.memory_catalog()
        self.make_basic(con)
        self.add_file(con, 1, 1, 1, timecode="01:00:00:00", fps=25.0)
        segments = [
            {"start": 0.0, "end": 5.0, "text": "aaaa"},
            {"start": 5.0, "end": 10.0, "text": "bbbb"},
            {"start": 10.0, "end": 15.0, "text": "cccc"},
        ]
        con.execute(
            "INSERT INTO transcripts(file_id, lang, text, segments) VALUES(?, ?, ?, ?)",
            (1, "es", "aaaabbbbcccc", json.dumps(segments)),
        )
        part = transcript(con, 1, 0, 10, 100)
        self.assertEqual(part["idioma"], "es")
        self.assertEqual([s["texto"] for s in part["segmentos"]], ["aaaa", "bbbb"])
        self.assertEqual(part["segmentos"][0]["codigo_tiempo"], "01:00:00:00")
        self.assertEqual(part["segmentos"][1]["codigo_tiempo"], "01:00:05:00")
        self.assertIsNone(part["sigue_en"])

        first = transcript(con, 1, 0, None, 4)
        self.assertEqual([s["texto"] for s in first["segmentos"]], ["aaaa"])
        self.assertEqual(first["sigue_en"], 5.0)

        collected = []
        start = 0.0
        while start is not None:
            piece = transcript(con, 1, start, None, 4)
            collected.extend(s["texto"] for s in piece["segmentos"])
            start = piece["sigue_en"]
        self.assertEqual(collected, ["aaaa", "bbbb", "cccc"])

        long_first = transcript(con, 1, 0, None, 1)
        self.assertEqual([s["texto"] for s in long_first["segmentos"]], ["aaaa"])
        self.assertEqual(long_first["sigue_en"], 5.0)

    # 7 -----------------------------------------------------------------
    def test_timecode_at(self):
        self.assertEqual(timecode_at("23:59:59:00", 25, 2), "00:00:01:00")
        self.assertIsNone(timecode_at("23:59:59:00", 59.94, 2))
        self.assertIsNone(timecode_at("", 25, 2))
        self.assertIsNone(timecode_at(None, 25, 2))
        self.assertIsNone(timecode_at("00:00:00:25", 25, 0))
        self.assertIsNone(timecode_at("00:00:00:00", 23, 1))
        self.assertIsNone(timecode_at("00:00:00:00", 101, 1))
        self.assertEqual(timecode_at("00:00:00:00", 25.0, 1.5), "00:00:01:13")

    # 8 -----------------------------------------------------------------
    def test_frames_guardados_y_segundos(self):
        con = self.memory_catalog()
        self.make_basic(con)
        self.add_file(con, 1, 1, 1, duration=100.0, nthumbs=5)
        thc = self.make_thumbs_db()
        try:
            for idx in range(5):
                thc.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(?, ?, ?)",
                            (1, idx, f"webp{idx}".encode()))
        finally:
            thc.close()

        result = frames(con, 1, None)
        self.assertEqual(len(result), 5)
        self.assertEqual([f.second for f in result], [8.0, 28.0, 50.0, 72.0, 92.0])
        self.assertTrue(all(f.approximate for f in result))
        self.assertTrue(all(f.mime == "image/webp" for f in result))
        self.assertEqual([f.idx for f in result], [0, 1, 2, 3, 4])
        self.assertEqual(result[0], Frame(1, 0, 8.0, True, b"webp0", "image/webp"))

        thc = sqlite3.connect(str(self.thumbs_path), isolation_level=None)
        try:
            thc.execute("DELETE FROM thumbs WHERE file_id=1 AND idx=4")
        finally:
            thc.close()
        fewer = frames(con, 1, None)
        self.assertEqual(len(fewer), 4)
        self.assertTrue(all(f.second is None for f in fewer))

        self.add_file(con, 2, 1, 1, kind="photo", duration=None, nthumbs=1)
        thc = sqlite3.connect(str(self.thumbs_path), isolation_level=None)
        try:
            thc.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(2, 0, ?)", (b"foto",))
        finally:
            thc.close()
        photo = frames(con, 2, None)
        self.assertEqual(photo, [Frame(2, 0, None, False, b"foto", "image/webp")])

    # 9 -----------------------------------------------------------------
    def test_frames_del_original_disco_y_ffmpeg_simulados(self):
        con = self.memory_catalog()
        self.make_basic(con, "uuid-a")
        self.add_file(con, 1, 1, 1, name="clip.mp4", path="A\\clip.mp4", duration=60.0)
        self.add_file(con, 2, 1, 1, name="foto.jpg", path="A\\foto.jpg", kind="photo", duration=None)

        with mock.patch.object(drives, "list_volumes", return_value=[]):
            with self.assertRaises(DiskNotConnected) as cm:
                frames(con, 1, [5.0])
        self.assertEqual(
            str(cm.exception),
            "Conecta el disco «Disco A» para sacar ese fotograma; mientras, pide las miniaturas guardadas.",
        )

        with self.assertRaises(ValueError):
            frames(con, 2, [1.0])
        with self.assertRaises(ValueError):
            frames(con, 1, [1.0] * 7)
        with self.assertRaises(ValueError):
            frames(con, 1, [-1.0])
        with self.assertRaises(ValueError):
            frames(con, 1, [60.0])

        volume = FakeVolume("X:", "uuid-a")
        list_mock = mock.Mock(return_value=[volume])
        seen_args = []

        def fake_run(args):
            seen_args.append(list(args))
            output = Path(args[-1])
            output.write_bytes(b"\xff\xd8\xff\xe0jpeg")
            return SimpleNamespace(returncode=0)

        with mock.patch.object(drives, "list_volumes", list_mock):
            with mock.patch.object(media, "_run", side_effect=fake_run):
                result = frames(con, 1, [1.5, 2.0])
        list_mock.assert_called_once_with(with_bus=False)
        self.assertEqual(len(result), 2)
        self.assertEqual([f.second for f in result], [1.5, 2.0])
        self.assertTrue(all(f.idx is None for f in result))
        self.assertTrue(all(f.approximate is False for f in result))
        self.assertTrue(all(f.mime == "image/jpeg" for f in result))
        self.assertTrue(all(f.data == b"\xff\xd8\xff\xe0jpeg" for f in result))
        self.assertEqual([f.file_id for f in result], [1, 1])
        self.assertEqual(len(seen_args), 2)
        self.assertIn("960", " ".join(seen_args[0]))
        self.assertIn("-nostdin", seen_args[0])
        self.assertTrue(str(paths.FFMPEG) in seen_args[0])
        self.assertEqual(list(self.tmp_dir.iterdir()), [])

        def failing_run(args):
            Path(args[-1]).write_bytes(b"resto")
            raise RuntimeError("ffmpeg falla")

        with mock.patch.object(drives, "list_volumes", return_value=[volume]):
            with mock.patch.object(media, "_run", side_effect=failing_run):
                with self.assertRaises(RuntimeError):
                    frames(con, 1, [3.0])
        self.assertEqual(list(self.tmp_dir.iterdir()), [])

        def error_run(args):
            Path(args[-1]).write_bytes(b"a medias")
            return SimpleNamespace(returncode=1)

        with mock.patch.object(drives, "list_volumes", return_value=[volume]):
            with mock.patch.object(media, "_run", side_effect=error_run):
                with self.assertRaisesRegex(ValueError, "segundo 4"):
                    frames(con, 1, [4.0])
        self.assertEqual(list(self.tmp_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
