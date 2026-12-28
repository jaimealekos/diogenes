"""Pruebas del servidor MCP por stdio con el cliente del SDK."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from diogenes import paths
from diogenes.core import db
from diogenes.core.model_access import DATA_KINDS
from diogenes.core.passages import SCHEMA as PASSAGES_SCHEMA
from diogenes.core.util import norm


EXPECTED_TOOLS = {
    "panorama", "buscar_ficheros", "buscar_dicho", "buscar_imagen", "combinar",
    "agrupar", "explorar", "ver_ficha", "leer_transcripcion", "ver_fotogramas",
    "crear_cesta", "anadir_a_cesta",
}
BASKET_TOOLS = {"crear_cesta", "anadir_a_cesta"}
READ_TOOLS = EXPECTED_TOOLS - BASKET_TOOLS


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.catalog = self.data / "catalog.db"
        self.thumbs = self.data / "thumbs.db"
        self.passages = self.data / "passages.db"
        self.vectors = self.data / "vectors.db"
        self.settings = self.data / "settings.json"
        self.write_catalog()
        self.write_settings()

    def write_settings(self, enabled: bool = True, baskets: bool = True):
        access = {
            "enabled": enabled,
            "baskets": baskets,
            "data": list(DATA_KINDS),
            "rules": {},
            "new_disks": True,
        }
        self.settings.write_text(json.dumps({"mcp": access}), encoding="utf-8")

    def write_catalog(self):
        con = sqlite3.connect(str(self.catalog), isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.executescript(db.CATALOG_SCHEMA)
            con.execute("INSERT INTO disks(id, name, uuid) VALUES(1, 'Disco A', 'uuid-a')")
            con.execute(
                "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(1, 1, NULL, '', '')"
            )
            for index in (1, 2):
                name = f"clip{index}.mp4"
                path = name
                con.execute(
                    "INSERT INTO files(id, disk_id, folder_id, name, path, norm, kind, size, "
                    "duration, shoot_date, shoot_src, nthumbs, tr_state, emb_state, rating, notes) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (index, 1, 1, name, path, norm(path), "video", 100, 60.0,
                     f"2024-05-0{index} 10:00:00", "meta", 1, 0, 0, 0, ""),
                )
                con.execute(
                    "INSERT INTO files_fts(rowid, name, path) VALUES(?, ?, ?)",
                    (index, norm(name), norm("")),
                )
            con.execute(
                "INSERT INTO transcripts(file_id, lang, text, segments, created) "
                "VALUES(1, 'es', 'playa', ?, '2024')",
                (json.dumps([{"start": 0.0, "end": 2.0, "text": "playa"}]),),
            )
            con.execute(
                "INSERT INTO baskets(id, name, created, notes, origin) "
                "VALUES(1, 'Cesta del usuario', '2024', '', '')"
            )
            con.execute(
                "INSERT INTO basket_items(basket_id, file_id, added) VALUES(1, 1, '2024')"
            )
        finally:
            con.close()

        thumbs = sqlite3.connect(str(self.thumbs), isolation_level=None)
        try:
            thumbs.executescript(db.THUMBS_SCHEMA)
            thumbs.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(1, 0, ?)", (b"webp0",))
            thumbs.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(1, 1, ?)", (b"webp1",))
        finally:
            thumbs.close()

        passages = sqlite3.connect(str(self.passages), isolation_level=None)
        try:
            passages.executescript(PASSAGES_SCHEMA)
            passages.execute(
                "INSERT INTO passages(id, file_id, start, end, text, vec) VALUES(1, 1, 0, 2, 'playa', NULL)"
            )
            passages.execute("INSERT INTO sources(file_id, created, length) VALUES(1, '2024', 5)")
        finally:
            passages.close()

        vectors = sqlite3.connect(str(self.vectors), isolation_level=None)
        try:
            vectors.executescript(db.VECTORS_SCHEMA)
        finally:
            vectors.close()

    def parameters(self, volume: Path | None = None) -> StdioServerParameters:
        """Orden de arranque. `volume`: carpeta que el servidor verá como el Disco A conectado."""
        app_dir = str(paths.ROOT / "app")
        bootstrap = (
            "import runpy, sys; "
            f"sys.path.insert(0, {app_dir!r}); "
            "sys.argv = ['diogenes', 'mcp']; "
            + (f"import types; from diogenes.core import drives; "
               f"disk = types.SimpleNamespace(uuid='uuid-a', copy_of=None, letter='', root={str(volume)!r}); "
               "drives.list_volumes = lambda **_: [disk]; " if volume else "") +
            "runpy.run_module('diogenes', run_name='__main__')"
        )
        return StdioServerParameters(
            command=sys.executable,
            args=["-I", "-u", "-c", bootstrap],
            cwd=app_dir,
            env={"DIOGENES_DATA": str(self.data)},
        )

    def run_async(self, coroutine):
        return asyncio.run(asyncio.wait_for(coroutine, timeout=30))

    async def _call(self, client: Client, name: str, arguments: dict):
        return await client.call_tool(name, arguments)

    def text_of(self, result) -> str:
        return "".join(
            getattr(block, "text", "") for block in result.content
            if getattr(block, "type", "") == "text"
        )

    # 1/2/12 -------------------------------------------------------------
    def test_herramientas_permiso_apagado_y_encendido_sin_reiniciar(self):
        self.write_settings(enabled=False)

        async def scenario():
            started = time.monotonic()
            async with Client(self.parameters(), read_timeout_seconds=10) as client:
                listed = await client.list_tools()
                tools = {tool.name: tool for tool in listed.tools}
                self.assertEqual(set(tools), EXPECTED_TOOLS)
                for name, tool in tools.items():
                    self.assertTrue(tool.description and tool.description.strip(), name)
                    self.assertIsNotNone(tool.annotations)
                    if name in BASKET_TOOLS:
                        self.assertFalse(tool.annotations.read_only_hint)
                        self.assertFalse(tool.annotations.destructive_hint)
                    else:
                        self.assertTrue(tool.annotations.read_only_hint)

                arguments = {
                    "panorama": {},
                    "buscar_ficheros": {},
                    "buscar_dicho": {"consultas": ["playa"]},
                    "buscar_imagen": {"descripciones": ["playa"]},
                    "combinar": {"conjuntos": []},
                    "agrupar": {"por": "dia"},
                    "explorar": {},
                    "ver_ficha": {"ids": []},
                    "leer_transcripcion": {"id": 1},
                    "ver_fotogramas": {"ids": []},
                    "crear_cesta": {"nombre": "x", "ids": [1]},
                    "anadir_a_cesta": {"cesta_id": 1, "ids": [1]},
                }
                messages = []
                for name in sorted(EXPECTED_TOOLS):
                    result = await self._call(client, name, arguments[name])
                    self.assertTrue(result.is_error, name)
                    messages.append(self.text_of(result))
                fixed = "El acceso de los modelos está apagado. En Diogenes: Preferencias, modelos (MCP)."
                self.assertTrue(all(fixed in message for message in messages), messages)

                self.write_settings(enabled=True)
                result = await self._call(client, "panorama", {})
                self.assertFalse(result.is_error, self.text_of(result))
                data = json.loads(self.text_of(result))
                self.assertEqual(data["ficheros"], 2)
            elapsed = time.monotonic() - started
            return elapsed

        self.run_async(scenario())

    # 9 ------------------------------------------------------------------
    def test_ver_fotogramas_con_tipo_de_imagen_y_limite(self):
        async def scenario():
            async with Client(self.parameters(), read_timeout_seconds=10) as client:
                result = await self._call(client, "ver_fotogramas", {"ids": [1]})
                self.assertFalse(result.is_error, self.text_of(result))
                images = [block for block in result.content
                          if getattr(block, "type", "") == "image"]
                self.assertEqual(len(images), 2)
                self.assertTrue(all(image.mime_type == "image/webp" for image in images))
                self.assertTrue(result.content[0].type == "text")
                self.assertIn("clip1.mp4", result.content[0].text)

                too_many = await self._call(client, "ver_fotogramas", {"ids": [1] * 13})
                self.assertTrue(too_many.is_error)
                self.assertIn("12", self.text_of(too_many))

        self.run_async(scenario())

    # 10: el ffmpeg que lanza el servidor no debe quedarse esperando la entrada del protocolo
    @unittest.skipUnless(paths.FFMPEG.exists(), "falta ffmpeg en bin")
    def test_fotograma_del_original_con_el_servidor_en_marcha(self):
        disk = self.root / "disco"
        disk.mkdir()
        subprocess.run([str(paths.FFMPEG), "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
                        "testsrc=duration=2:size=320x180:rate=10", "-c:v", "mpeg4", str(disk / "clip1.mp4")],
                       check=True, timeout=20, stdin=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)

        async def scenario():
            async with Client(self.parameters(disk), read_timeout_seconds=15) as client:
                result = await self._call(client, "ver_fotogramas", {"ids": [1], "segundos": [1.0]})
                self.assertFalse(result.is_error, self.text_of(result))
                images = [block for block in result.content if getattr(block, "type", "") == "image"]
                self.assertEqual([image.mime_type for image in images], ["image/jpeg"])

        self.run_async(scenario())

    # 11 -----------------------------------------------------------------
    def table_snapshot(self) -> dict:
        con = sqlite3.connect(str(self.catalog))
        try:
            tables = ("meta", "collections", "disks", "backups", "folders", "files",
                      "tags", "taglinks", "baskets", "basket_items", "saved_searches",
                      "transcripts")
            return {
                table: con.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                for table in tables
            }
        finally:
            con.close()

    def test_lectura_no_cambia_nada_y_cestas_solo_tocan_sus_tablas(self):
        before_tables = self.table_snapshot()
        before_thumbs = self.thumbs.read_bytes()
        before_passages = self.passages.read_bytes()
        before_vectors = self.vectors.read_bytes()

        async def read_scenario():
            async with Client(self.parameters(), read_timeout_seconds=10) as client:
                calls = (
                    ("panorama", {}),
                    ("buscar_ficheros", {"limite": 5}),
                    ("buscar_dicho", {"consultas": ["playa"], "modo": "literal"}),
                    ("buscar_imagen", {"descripciones": ["playa"]}),
                    ("combinar", {"conjuntos": []}),
                    ("agrupar", {"por": "dia"}),
                    ("explorar", {"carpeta_id": 1}),
                    ("ver_ficha", {"ids": [1]}),
                    ("leer_transcripcion", {"id": 1}),
                    ("ver_fotogramas", {"ids": [1]}),
                )
                for name, arguments in calls:
                    result = await self._call(client, name, arguments)
                    if name == "buscar_imagen":
                        self.assertTrue(result.is_error)
                    else:
                        self.assertFalse(result.is_error, f"{name}: {self.text_of(result)}")

        self.run_async(read_scenario())
        self.assertEqual(self.table_snapshot(), before_tables)
        self.assertEqual(self.thumbs.read_bytes(), before_thumbs)
        self.assertEqual(self.passages.read_bytes(), before_passages)
        self.assertEqual(self.vectors.read_bytes(), before_vectors)

        async def basket_scenario():
            async with Client(self.parameters(), read_timeout_seconds=10) as client:
                created = await self._call(client, "crear_cesta", {"nombre": "Mia", "ids": [2]})
                self.assertFalse(created.is_error, self.text_of(created))
                data = json.loads(self.text_of(created))
                self.assertEqual(data["anadidos"], 1)
                self.assertEqual(data["no_encontrados"], 0)
                added = await self._call(
                    client, "anadir_a_cesta",
                    {"cesta_id": data["cesta_id"], "ids": [2]},
                )
                self.assertFalse(added.is_error, self.text_of(added))
                self.assertEqual(json.loads(self.text_of(added))["ya_estaban"], 1)

        self.run_async(basket_scenario())
        after_tables = self.table_snapshot()
        for table in before_tables:
            if table in ("baskets", "basket_items"):
                self.assertNotEqual(after_tables[table], before_tables[table], table)
            else:
                self.assertEqual(after_tables[table], before_tables[table], table)
        self.assertEqual(self.thumbs.read_bytes(), before_thumbs)
        self.assertEqual(self.vectors.read_bytes(), before_vectors)

    # 12 -----------------------------------------------------------------
    def test_cerrar_cliente_termina_el_proceso_en_menos_de_cinco_segundos(self):
        async def scenario():
            async with stdio_client(self.parameters()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("panorama", {})
                    self.assertFalse(result.is_error)
                before = time.monotonic()
            return time.monotonic() - before

        elapsed = asyncio.run(asyncio.wait_for(scenario(), timeout=20))
        self.assertLess(elapsed, 5.0)


if __name__ == "__main__":
    unittest.main()
