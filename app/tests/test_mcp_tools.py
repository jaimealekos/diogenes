"""Pruebas de las herramientas MCP sin SDK: permisos, catálogo temporal y límites."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from diogenes import paths
from diogenes.core import componentes, db, drives, media, model_baskets
from diogenes.core.deep_query import Filters, NotAllowed
from diogenes.core.meaning import MeaningUnavailable
from diogenes.core.model_access import DATA_KINDS
from diogenes.core.passages import SCHEMA as PASSAGES_SCHEMA
from diogenes.core.util import norm
from diogenes.modelserver import connect
from diogenes.modelserver.tools import (
    ACCESS_OFF_MESSAGE,
    BASKETS_OFF_MESSAGE,
    CATEGORY_MESSAGES,
    ToolDenied,
    Tools,
)


class McpToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        patches = {
            "DATA": self.data,
            "CATALOG_DB": self.data / "catalog.db",
            "THUMBS_DB": self.data / "thumbs.db",
            "VECTORS_DB": self.data / "vectors.db",
            "PASSAGES_DB": self.data / "passages.db",
            "SETTINGS": self.data / "settings.json",
            "TMP": self.data / "tmp",
        }
        for attr, value in patches.items():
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

    # ------------------------------------------------------------------ auxiliares
    def write_access(self, **overrides):
        access = {
            "enabled": True,
            "baskets": False,
            "data": list(DATA_KINDS),
            "rules": {},
            "new_disks": True,
        }
        access.update(overrides)
        paths.SETTINGS.write_text(json.dumps({"mcp": access}), encoding="utf-8")

    def add_disk(self, disk_id: int, name: str, uuid: str):
        self.con.execute("INSERT INTO disks(id, name, uuid) VALUES(?, ?, ?)",
                         (disk_id, name, uuid))

    def add_folder(self, folder_id: int, disk_id: int, parent_id: int | None,
                   name: str, path: str):
        self.con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(?, ?, ?, ?, ?)",
            (folder_id, disk_id, parent_id, name, path),
        )

    def add_file(self, file_id: int, disk_id: int, folder_id: int, folder_path: str,
                 name: str, **fields):
        values = {
            "id": file_id,
            "disk_id": disk_id,
            "folder_id": folder_id,
            "name": name,
            "path": f"{folder_path}\\{name}" if folder_path else name,
            "norm": norm(f"{folder_path}\\{name}" if folder_path else name),
            "kind": "video",
            "size": 100,
            "duration": 60.0,
            "shoot_src": "meta",
            "tr_state": 0,
            "emb_state": 0,
            "rating": 0,
            "notes": "",
            "nthumbs": 0,
        }
        values.update(fields)
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        self.con.execute(f"INSERT INTO files({columns}) VALUES({marks})", list(values.values()))
        self.con.execute(
            "INSERT INTO files_fts(rowid, name, path) VALUES(?, ?, ?)",
            (file_id, norm(name), norm(folder_path)),
        )

    def basic_catalog(self, file_count: int = 3):
        self.add_disk(1, "Disco A", "uuid-a")
        self.add_folder(1, 1, None, "", "")
        for index in range(1, file_count + 1):
            self.add_file(
                index, 1, 1, "", f"clip{index}.mp4",
                shoot_date=f"2024-05-0{min(index, 9)} 10:00:00",
            )

    def make_passages(self, rows):
        con = sqlite3.connect(str(paths.PASSAGES_DB), isolation_level=None)
        try:
            con.executescript(PASSAGES_SCHEMA)
            for passage_id, file_id, start, end, text, vec in rows:
                con.execute(
                    "INSERT INTO passages(id, file_id, start, end, text, vec) VALUES(?, ?, ?, ?, ?, ?)",
                    (passage_id, file_id, start, end, text, vec),
                )
                # su transcripción, y la marca que las une: sin ella el pasaje se da por viejo
                self.con.execute("INSERT OR IGNORE INTO transcripts(file_id, lang, text, segments, created) "
                                 "VALUES(?, 'es', ?, '[]', '2024')", (file_id, text))
                length = self.con.execute("SELECT length(text) FROM transcripts WHERE file_id=?",
                                          (file_id,)).fetchone()[0]
                con.execute("INSERT OR REPLACE INTO sources(file_id, created, length) VALUES(?, '2024', ?)",
                            (file_id, length))
        finally:
            con.close()

    def make_thumbs(self, rows):
        con = sqlite3.connect(str(paths.THUMBS_DB), isolation_level=None)
        try:
            con.executescript(db.THUMBS_SCHEMA)
            for file_id, idx, data in rows:
                con.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(?, ?, ?)",
                            (file_id, idx, data))
        finally:
            con.close()

    def test_panorama_no_nombra_cestas_con_todo_su_material_excluido(self):
        self.basic_catalog(1)
        self.add_folder(2, 1, 1, "Privado", "Privado")
        self.add_file(9, 1, 2, "Privado", "secreto.mp4")
        for basket_id, name, file_id in ((1, "Vacía", None), (2, "Normal", 1), (3, "Fuente X", 9)):
            self.con.execute("INSERT INTO baskets(id, name, created, notes, origin) VALUES(?, ?, '', '', '')",
                             (basket_id, name))
            if file_id:
                self.con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(?, ?, '')",
                                 (basket_id, file_id))
        self.write_access(rules={"uuid-a": {"": True, "Privado": False}})
        tools = Tools()
        self.addCleanup(tools.close)
        self.assertEqual({row["nombre"] for row in tools.panorama()["cestas"]}, {"Vacía", "Normal"})

    def session(self, **access) -> Tools:
        self.write_access(**access)
        tools = Tools()
        self.addCleanup(tools.close)
        return tools

    def test_cobertura_calla_las_categorias_desmarcadas(self):
        self.basic_catalog(1)
        tools = self.session(data=["technical", "marks"])
        for stats in (tools.panorama()["cobertura"], tools.buscar_ficheros()["cobertura"]):
            self.assertEqual(set(stats), {"ficheros", "fecha_dudosa"})

    def test_fichero_nuevo_no_hereda_las_frases_de_uno_borrado(self):
        self.basic_catalog(1)
        self.make_passages([(1, 1, 0, 4, "frase del borrado", None)])
        self.con.execute("DELETE FROM transcripts WHERE file_id=1")
        tools = self.session()
        self.assertEqual(tools.buscar_dicho(["borrado"], modo="literal")["total"], 0)
        self.con.execute("INSERT INTO transcripts(file_id, lang, text, segments, created) "
                         "VALUES(1, 'es', 'otra cosa', '[]', '2026')")
        self.assertEqual(tools.buscar_dicho(["borrado"], modo="literal")["total"], 0)

    def test_pendientes_de_carpetas_excluidas_no_avisan(self):
        self.basic_catalog(1)
        self.add_folder(2, 1, 1, "Privado", "Privado")
        self.add_file(9, 1, 2, "Privado", "secreto.mp4")
        self.con.execute("INSERT INTO transcripts(file_id, lang, text, segments, created) "
                         "VALUES(9, 'es', 'x', '[]', '2024')")
        tools = self.session(rules={"uuid-a": {"": True, "Privado": False}})
        self.assertNotIn("pendientes", " ".join(tools.panorama()["avisos"]))
        self.write_access()
        self.assertIn("pendientes", " ".join(tools.panorama()["avisos"]))

    def test_cesta_de_modelo_con_todo_excluido_no_se_nombra(self):
        self.basic_catalog(1)
        self.add_folder(2, 1, 1, "Privado", "Privado")
        self.add_file(9, 1, 2, "Privado", "secreto.mp4")
        self.con.execute("INSERT INTO baskets(id, name, created, notes, origin) VALUES(1, 'X', '', '', ?)",
                         (model_baskets.MODEL_ORIGIN,))
        self.con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(1, 9, '')")
        tools = self.session(baskets=True, data=["speech"], rules={"uuid-a": {"": True, "Privado": False}})
        self.assertEqual(tools.panorama()["cestas"], [])

    def test_recorte_de_pasajes_avisa(self):
        self.basic_catalog(3)
        self.make_passages([(i, i, 0, 4, "playa", None) for i in (1, 2, 3)])
        tools = self.session()
        with mock.patch("diogenes.modelserver.tools.MAX_SPEECH_FILES", 2):
            self.assertIn("recortado", " ".join(tools.buscar_dicho(["playa"], modo="literal")["avisos"]))
        self.assertNotIn("recortado", " ".join(tools.buscar_dicho(["playa"], modo="literal")["avisos"]))

    def test_orden_por_tamano_exige_datos_tecnicos(self):
        self.basic_catalog(1)
        tools = self.session(data=["speech"])
        with self.assertRaises(NotAllowed):
            tools.buscar_ficheros(orden="-tamaño")

    def test_combinar_pagina(self):
        self.basic_catalog(3)
        tools = self.session()
        name = tools.buscar_ficheros()["conjunto"]
        first = tools.combinar([name, name], limite=2)
        second = tools.combinar([name, name], limite=2, desde_resultado=first["siguiente"])
        self.assertEqual([r["id"] for r in first["resultados"] + second["resultados"]], [1, 2, 3])

    def test_carpeta_grande_avisa_del_recorte(self):
        self.basic_catalog(3)
        tools = self.session()
        self.assertFalse(any("Se listan" in a for a in tools.explorar(carpeta_id=1)["avisos"]))
        with mock.patch("diogenes.core.clip_detail.MAX_FOLDER_FILES", 2):
            self.assertTrue(any("Se listan 2 de 3" in a for a in tools.explorar(carpeta_id=1)["avisos"]))

    def test_avisos_solo_cuentan_lo_que_se_puede_transcribir(self):
        self.basic_catalog(1)
        self.con.execute("UPDATE files SET tr_state=2, emb_state=1")
        self.add_file(5, 1, 1, "", "nota.txt", kind="doc")
        self.write_access()
        tools = Tools()
        self.addCleanup(tools.close)
        self.assertFalse([a for a in tools.panorama()["avisos"] if "sin transcribir" in a or "huella" in a])
        self.add_file(6, 1, 1, "", "nuevo.mp4")
        avisos = " ".join(tools.panorama()["avisos"])
        self.assertIn("1 vídeos o audios", avisos)
        self.assertIn("1 vídeos o fotos", avisos)

    def test_referencia_visual_vale_fuera_del_filtro_pero_no_fuera_del_permiso(self):
        self.basic_catalog(2)
        self.add_folder(2, 1, 1, "Privado", "Privado")
        self.add_file(9, 1, 2, "Privado", "secreto.mp4")
        self.write_access(rules={"uuid-a": {"": True, "Privado": False}})
        tools = Tools()
        self.addCleanup(tools.close)
        tools._visual = mock.Mock()
        tools._visual.search.return_value = []
        tools.buscar_imagen(parecido_a="1:0", filtros=Filters(desde="2024-05-02"))
        call = tools._visual.search.call_args
        self.assertEqual(call.args[3], {2})
        self.assertEqual(call.kwargs["similar_allowed"], {1, 2})

    def test_pasajes_solapados_se_unen_en_su_orden(self):
        self.basic_catalog(1)
        self.make_passages([(1, 1, 0, 6, "primero la carga", None), (2, 1, 5, 9, "después los vecinos", None)])
        self.write_access()
        tools = Tools()
        self.addCleanup(tools.close)
        found = tools.buscar_dicho(["vecinos", "carga"], modo="literal")["resultados"]
        self.assertEqual([item["texto"] for item in found], ["primero la carga después los vecinos"])

    # 2 -----------------------------------------------------------------
    def test_acceso_apagado_no_toca_catalogo_y_se_enciende_sin_reiniciar(self):
        self.con.close()
        paths.CATALOG_DB.unlink()
        self.write_access(enabled=False)
        tools = Tools()
        with self.assertRaises(ToolDenied) as cm:
            tools.panorama()
        self.assertEqual(str(cm.exception), ACCESS_OFF_MESSAGE)

        self.write_access(enabled=True)
        self.con = sqlite3.connect(str(paths.CATALOG_DB), isolation_level=None)
        self.addCleanup(self.con.close)
        self.con.executescript(db.CATALOG_SCHEMA)
        self.basic_catalog(2)
        result = tools.panorama()
        self.assertEqual(result["ficheros"], 2)

    # 5 -----------------------------------------------------------------
    def test_cada_categoria_desmarcada_bloquea_herramienta_filtros_y_campos(self):
        self.basic_catalog(1)
        cases = (
            ("speech", lambda tools: tools.buscar_dicho(["playa"]),
             "leer_transcripcion", lambda tools: tools.leer_transcripcion(1),
             lambda tools: tools.buscar_ficheros(
                 filtros=Filters(con_transcripcion=True)),
             "tiene_transcripcion"),
            ("images", lambda tools: tools.buscar_imagen(["playa"]),
             "ver_fotogramas", lambda tools: tools.ver_fotogramas([1]),
             lambda tools: tools.buscar_ficheros(), "miniaturas"),
            ("technical", None, None, None,
             lambda tools: tools.buscar_ficheros(filtros=Filters(camaras=["Canon"])),
             "technical"),
            ("marks", None, None, None,
             lambda tools: tools.buscar_ficheros(filtros=Filters(etiquetas=["x"])),
             "marks"),
        )
        for disabled, first_call, second_name, second_call, filter_call, field in cases:
            with self.subTest(category=disabled):
                self.write_access(data=[k for k in DATA_KINDS if k != disabled])
                tools = Tools()
                expected = CATEGORY_MESSAGES[disabled]
                if first_call is not None:
                    with self.assertRaises(ToolDenied) as cm:
                        first_call(tools)
                    self.assertEqual(str(cm.exception), expected)
                    with self.assertRaises(ToolDenied) as cm:
                        second_call(tools)
                    self.assertEqual(str(cm.exception), expected)
                if disabled == "speech":
                    with self.assertRaises(NotAllowed):
                        filter_call(tools)
                elif disabled == "images":
                    self.assertIsNotNone(filter_call(tools))
                else:
                    with self.assertRaises(NotAllowed):
                        filter_call(tools)
                fichas = tools.ver_ficha([1])["fichas"][0]
                self.assertNotIn(field, fichas)

    # 3 -----------------------------------------------------------------
    def test_carpeta_excluida_no_aparece_en_resultados_ni_errores(self):
        self.add_disk(1, "Disco A", "uuid-a")
        self.add_folder(1, 1, None, "", "")
        self.add_folder(777, 1, 1, "CarpetaUnica", "CarpetaUnica")
        self.add_file(1, 1, 1, "", "visible.mp4", shoot_date="2024-05-01 10:00:00")
        self.add_file(
            2, 1, 777, "CarpetaUnica", "PlayaSecreta.mp4",
            shoot_date="2024-05-01 11:00:00",
        )
        self.write_access(rules={
            "uuid-a": {"": True, "CarpetaUnica": False},
        })
        self.make_passages([(1, 2, 0.0, 4.0, "palabrasecreta", None)])
        self.con.execute(
            "INSERT OR REPLACE INTO transcripts(file_id, lang, text, segments, created) VALUES(?,?,?,?,?)",
            (2, "es", "palabrasecreta", json.dumps([
                {"start": 0.0, "end": 4.0, "text": "palabrasecreta"}
            ]), "2024"),
        )
        tools = Tools()
        outputs = [
            tools.panorama(),
            tools.buscar_ficheros(),
            tools.buscar_ficheros(filtros=Filters(todas=["PlayaSecreta"])),
            tools.buscar_dicho(["palabrasecreta"], modo="literal"),
            tools.explorar(),
            tools.agrupar("carpeta"),
        ]
        encoded = json.dumps(outputs, ensure_ascii=False)
        for forbidden in ("CarpetaUnica", "PlayaSecreta", "palabrasecreta", "777"):
            self.assertNotIn(forbidden, encoded)
        with self.assertRaises(Exception) as cm:
            tools.ver_ficha([2])
        self.assertNotIn("CarpetaUnica", str(cm.exception))
        self.assertNotIn("PlayaSecreta", str(cm.exception))

    # 4 -----------------------------------------------------------------
    def test_excluir_carpeta_ya_incluida_en_conjunto_la_quita_de_todo(self):
        self.add_disk(1, "Disco A", "uuid-a")
        self.add_folder(1, 1, None, "", "")
        self.add_folder(2, 1, 1, "Uno", "Uno")
        self.add_folder(3, 1, 1, "Dos", "Dos")
        self.add_file(1, 1, 2, "Uno", "a.mp4", shoot_date="2024-05-01 10:00:00")
        self.add_file(2, 1, 3, "Dos", "b.mp4", shoot_date="2024-05-01 11:00:00")
        self.write_access()
        tools = Tools()
        found = tools.buscar_ficheros(limite=10)
        self.assertEqual(found["total"], 2)
        set_name = found["conjunto"]

        self.write_access(rules={"uuid-a": {"": True, "Uno": True, "Dos": False}})
        searched = tools.buscar_ficheros(filtros=Filters(en_conjunto=set_name))
        self.assertEqual([item["id"] for item in searched["resultados"]], [1])
        combined = tools.combinar([set_name])
        self.assertEqual([item["id"] for item in combined["resultados"]], [1])
        grouped = tools.agrupar("carpeta")
        self.assertEqual([row["valor"] for row in grouped["grupos"]], ["Uno"])
        self.assertNotIn("Dos", json.dumps(combined, ensure_ascii=False))

    # 6 -----------------------------------------------------------------
    def test_buscar_dicho_dos_consultas_prioriza_el_hallado_por_ambas(self):
        self.add_disk(1, "Disco A", "uuid-a")
        self.add_folder(1, 1, None, "", "")
        self.add_file(1, 1, 1, "", "uno.mp4", shoot_date="2024-05-01 10:00:00")
        self.add_file(2, 1, 1, "", "dos.mp4", shoot_date="2024-05-01 11:00:00")
        self.write_access()
        self.make_passages([
            (1, 1, 0.0, 4.0, "playa montaña", None),
            (2, 2, 0.0, 4.0, "playa sola", None),
        ])
        tools = Tools()
        result = tools.buscar_dicho(["playa", "montaña"], modo="literal")
        self.assertEqual(result["resultados"][0]["id"], 1)
        self.assertEqual(result["resultados"][0]["encontrado_por"], ["literal"])
        self.assertTrue(all(item["encontrado_por"] == ["literal"]
                            for item in result["resultados"]))

    # 7 -----------------------------------------------------------------
    def test_sin_modelo_de_significado_ambos_avisa_y_significado_falla(self):
        self.basic_catalog(1)
        self.write_access()
        self.make_passages([(1, 1, 0.0, 4.0, "playa grande", None)])
        tools = Tools()
        result = tools.buscar_dicho(["playa"], modo="ambos")
        self.assertEqual(result["resultados"][0]["id"], 1)
        self.assertTrue(any("significado" in aviso for aviso in result["avisos"]))
        with self.assertRaises(MeaningUnavailable):
            tools.buscar_dicho(["playa"], modo="significado")

    # 8 -----------------------------------------------------------------
    def test_paginacion_sin_repetir_y_conjunto_con_todo(self):
        self.basic_catalog(5)
        self.write_access()
        tools = Tools()
        first = tools.buscar_ficheros(limite=2, desde_resultado=0)
        second = tools.buscar_ficheros(limite=2, desde_resultado=2)
        self.assertEqual(first["total"], 5)
        self.assertEqual(first["mostrados"], 2)
        self.assertEqual(first["siguiente"], 2)
        self.assertEqual(second["siguiente"], 4)
        ids_first = {item["id"] for item in first["resultados"]}
        ids_second = {item["id"] for item in second["resultados"]}
        self.assertEqual(ids_first & ids_second, set())
        self.assertEqual(len(tools._sets.get(first["conjunto"])), 5)
        with self.assertRaises(ValueError):
            tools.buscar_ficheros(limite=201)

    # 9 -----------------------------------------------------------------
    def test_ver_fotogramas_tipos_y_limite_de_doce(self):
        self.basic_catalog(1)
        self.write_access()
        self.make_thumbs([(1, 0, b"webp0"), (1, 1, b"webp1")])
        tools = Tools()
        info, frames = tools.ver_fotogramas([1])
        self.assertEqual(info["total"], 2)
        self.assertEqual([frame.mime for frame in frames], ["image/webp", "image/webp"])
        self.assertEqual(info["imagenes"][0]["id"], 1)
        with self.assertRaises(ValueError) as cm:
            tools.ver_fotogramas(list(range(1, 14)))
        self.assertIn("12", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            tools.ver_fotogramas([1], [1.0] * 13)
        self.assertIn("12", str(cm.exception))

    def test_ver_fotogramas_del_original_pasa_por_ffmpeg_sin_stdin(self):
        self.basic_catalog(1)
        self.con.execute(
            "UPDATE files SET path = 'clip1.mp4', duration = 60.0 WHERE id = 1"
        )
        self.write_access()
        volume = SimpleNamespace(uuid="uuid-a", root="X:\\", copy_of=None, letter="X:")
        seen = []

        def fake_run(args):
            seen.append(list(args))
            Path(args[-1]).write_bytes(b"\xff\xd8jpeg")
            return SimpleNamespace(returncode=0)

        tools = Tools()
        with mock.patch.object(drives, "list_volumes", return_value=[volume]):
            with mock.patch.object(media, "_run", side_effect=fake_run):
                info, frames = tools.ver_fotogramas([1], [1.5])
        self.assertEqual(info["total"], 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].second, 1.5)
        self.assertEqual(frames[0].mime, "image/jpeg")
        self.assertEqual(info["imagenes"][0]["segundo"], 1.5)
        self.assertTrue(seen and "-nostdin" in seen[0])

    # 14/15 -------------------------------------------------------------
    def test_cestas_sin_pagador_y_filtrado_sin_distinguir(self):
        self.add_disk(1, "Disco A", "uuid-a")
        self.add_folder(1, 1, None, "", "")
        self.add_folder(2, 1, 1, "Oculta", "Oculta")
        self.add_file(1, 1, 1, "", "ok.mp4", shoot_date="2024-05-01 10:00:00")
        self.add_file(2, 1, 2, "Oculta", "fuera.mp4", shoot_date="2024-05-01 11:00:00")
        self.write_access(baskets=False)
        tools = Tools()
        with mock.patch.object(model_baskets, "open_writer") as writer:
            with self.assertRaises(ToolDenied) as cm:
                tools.crear_cesta("Mia", ids=[1])
            self.assertEqual(str(cm.exception), BASKETS_OFF_MESSAGE)
            with self.assertRaises(ToolDenied):
                tools.anadir_a_cesta(1, ids=[1])
            writer.assert_not_called()

        self.write_access(baskets=True, rules={"uuid-a": {"": True, "Oculta": False}})
        result = tools.crear_cesta("Mia", ids=[1, 2, 999])
        self.assertEqual(result["anadidos"], 1)
        self.assertEqual(result["no_encontrados"], 2)
        self.assertTrue(result["cesta_id"] > 0)
        self.assertEqual(result["nombre"], "Mia")

        added = tools.anadir_a_cesta(result["cesta_id"], ids=[1, 2, 999])
        self.assertEqual(added["anadidos"], 0)
        self.assertEqual(added["ya_estaban"], 1)
        self.assertEqual(added["no_encontrados"], 2)

    # 13 ----------------------------------------------------------------
    def test_connect_con_ruta_con_espacios(self):
        root = Path("C:/Program Files/Diogenes")
        with mock.patch.object(paths, "ROOT", root):
            command = connect.claude_code_command()
            config = json.loads(connect.json_config())
        python_path = str(root / "runtime" / "python.exe")
        self.assertIn(f'"{python_path}"', command)
        self.assertTrue(command.startswith("claude mcp add --scope user diogenes -- "))
        self.assertEqual(config["mcpServers"]["diogenes"]["command"], python_path)
        self.assertEqual(config["mcpServers"]["diogenes"]["args"],
                         ["-I", "-u", "-m", "diogenes", "mcp"])


if __name__ == "__main__":
    unittest.main()
