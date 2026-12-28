"""Pruebas de deep_query: filtros, agrupación, cobertura, conjuntos y cruces."""
from __future__ import annotations

import sqlite3
import unittest

from pydantic import ValidationError

from diogenes.core import db
from diogenes.core.deep_query import (
    GROUPS,
    Filters,
    NotAllowed,
    SetStore,
    UnknownSet,
    combine,
    coverage,
    fuse,
    group,
    select_ids,
)
from diogenes.core.model_access import Access, DATA_KINDS
from diogenes.core.util import norm


class DeepQueryTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        self.con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        self.addCleanup(self.con.close)
        self.sets = SetStore()

    # ------------------------------------------------------------------ auxiliares
    def allow(self, *folder_ids: int) -> None:
        self.con.executemany(
            "INSERT INTO scope(folder_id) VALUES(?)", [(folder_id,) for folder_id in folder_ids]
        )

    def add_disk(self, disk_id: int, name: str = "Disco", **extra) -> None:
        cols = {"id": disk_id, "name": name, **extra}
        names = ",".join(cols)
        marks = ",".join("?" * len(cols))
        self.con.execute(f"INSERT INTO disks({names}) VALUES({marks})", list(cols.values()))

    def add_collection(self, collection_id: int, name: str) -> None:
        self.con.execute("INSERT INTO collections(id, name) VALUES(?, ?)", (collection_id, name))

    def add_folder(self, folder_id: int, disk_id: int, parent_id: int | None, path: str) -> None:
        name = path.rsplit("\\", 1)[-1] if path else ""
        self.con.execute(
            "INSERT INTO folders(id, disk_id, parent_id, name, path) VALUES(?, ?, ?, ?, ?)",
            (folder_id, disk_id, parent_id, name, path),
        )

    def add_file(
        self,
        file_id: int,
        disk_id: int,
        folder_id: int,
        name: str,
        kind: str = "video",
        folder_path: str = "",
        **extra,
    ) -> None:
        path = extra.pop("path", f"{folder_path}\\{name}" if folder_path else name)
        cols = {
            "id": file_id,
            "disk_id": disk_id,
            "folder_id": folder_id,
            "name": name,
            "kind": kind,
            "path": path,
            "norm": norm(path),
            "size": 0,
            "duration": 0,
            "rating": 0,
            "notes": "",
            "tr_state": 0,
            "emb_state": 0,
            **extra,
        }
        names = ",".join(cols)
        marks = ",".join("?" * len(cols))
        self.con.execute(f"INSERT INTO files({names}) VALUES({marks})", list(cols.values()))
        self.con.execute(
            "INSERT INTO files_fts(rowid, name, path) VALUES(?, ?, ?)",
            (file_id, norm(name), norm(folder_path)),
        )

    def access(self, *disabled: str) -> Access:
        data = frozenset(kind for kind in DATA_KINDS if kind not in disabled)
        return Access(enabled=True, data=data)

    def ids(self, *args, **kwargs):
        return select_ids(self.con, self.access(), Filters(*args, **kwargs), self.sets)

    # 1 ------------------------------------------------------------------
    def test_1_fuera_de_scope_no_aparece_en_nada(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_folder(2, 1, 1, "Permitida")
        self.add_folder(3, 1, 1, "Prohibida")
        self.add_file(1, 1, 2, "a.mp4", folder_path="Permitida",
                      shoot_date="2019-03-14 10:00:00", duration=10)
        self.add_file(2, 1, 3, "b.mp4", folder_path="Prohibida",
                      shoot_date="2019-03-15 10:00:00", duration=20)
        self.allow(1, 2)
        name = self.sets.put([1, 2], "mezcla")

        self.assertEqual(select_ids(self.con, self.access(), Filters(),
                                    self.sets, "fecha"), [1])
        grouped = group(self.con, self.access(), [1, 2], "carpeta")
        self.assertEqual(sum(row["ficheros"] for row in grouped), 1)
        self.assertTrue(all(row["carpeta_id"] == 2 for row in grouped))
        self.assertEqual(coverage(self.con, [1, 2])["ficheros"], 1)
        self.assertEqual(combine(self.con, self.sets, [name], "o", "fichero"), [1])
        self.assertEqual(combine(self.con, self.sets, [name], "o", "carpeta"), [1])
        self.assertEqual(combine(self.con, self.sets, [name], "o", "dia"), [1])

    # 2 ------------------------------------------------------------------
    def test_2_texto_todas_alguna_ninguna_tildes_mayusculas_dos_letras(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_folder(2, 1, 1, "Rodajes HD")
        self.add_folder(3, 1, 1, "Otros")
        self.add_file(1, 1, 2, "Playa TV.mp4", folder_path="Rodajes HD")
        self.add_file(2, 1, 2, "Playa.mp4", folder_path="Rodajes HD")
        self.add_file(3, 1, 2, "Montaña TV.mp4", folder_path="Rodajes HD")
        self.add_file(4, 1, 2, "Playa Montaña.mp4", folder_path="Rodajes HD")
        self.add_file(5, 1, 3, "Playa TV.mp4", folder_path="Otros")
        self.allow(1, 2, 3)

        self.assertEqual(set(self.ids(todas=["playa"])), {1, 2, 4, 5})
        self.assertEqual(set(self.ids(todas=["MONTAÑA"])), {3, 4})
        self.assertEqual(set(self.ids(todas=["montana"])), {3, 4})
        self.assertEqual(set(self.ids(alguna=["playa", "montana"])), {1, 2, 3, 4, 5})
        self.assertEqual(set(self.ids(todas=["tv"])), {1, 3, 5})
        self.assertEqual(set(self.ids(todas=["hd"])), {1, 2, 3, 4})
        self.assertEqual(set(self.ids(todas=["PLAYÁ", "tv"], alguna=["montana", "playa"],
                                      ninguna=["montaña"])), {1, 5})
        self.assertEqual(set(self.ids(ninguna=["TV"])), {2, 4})

    # 3 ------------------------------------------------------------------
    def test_3_hasta_mes_incluye_ultimo_dia_a_ultima_hora(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(1, 1, 1, "marzo.mp4", shoot_date="2019-03-31 23:59:59")
        self.add_file(2, 1, 1, "abril.mp4", shoot_date="2019-04-01 00:00:00")
        self.add_file(3, 1, 1, "principio.mp4", shoot_date="2019-03-01 00:00:00")
        self.allow(1)

        self.assertEqual(set(self.ids(hasta="2019-03")), {1, 3})
        self.assertEqual(set(self.ids(desde="2019-03-31", hasta="2019-03")), {1})
        with self.assertRaises(ValueError):
            self.ids(hasta="2019-13")

    # 4 ------------------------------------------------------------------
    def test_4_hora_cruza_medianoche(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(1, 1, 1, "a.mp4", shoot_date="2019-03-14 20:00:00")
        self.add_file(2, 1, 1, "b.mp4", shoot_date="2019-03-15 06:59:59")
        self.add_file(3, 1, 1, "c.mp4", shoot_date="2019-03-15 07:00:00")
        self.add_file(4, 1, 1, "d.mp4", shoot_date="2019-03-14 19:59:59")
        self.allow(1)

        self.assertEqual(set(self.ids(hora_desde=20, hora_hasta=6)), {1, 2})
        with self.assertRaises(ValueError):
            self.ids(hora_desde=24)

    # 5 ------------------------------------------------------------------
    def test_5_domingo_conocido(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(1, 1, 1, "domingo.mp4", shoot_date="2019-03-17 10:00:00")
        self.add_file(2, 1, 1, "lunes.mp4", shoot_date="2019-03-18 10:00:00")
        self.allow(1)

        self.assertEqual(self.ids(dias_semana=[7]), [1])
        with self.assertRaises(ValueError):
            self.ids(dias_semana=[8])

    # 6 ------------------------------------------------------------------
    def test_6_carpeta_incluye_nietas_y_fuera_de_permiso_es_vacia(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_folder(2, 1, 1, "A")
        self.add_folder(3, 1, 2, "B")
        self.add_folder(4, 1, 3, "C")
        self.add_folder(5, 1, 1, "Oculta")
        self.add_file(1, 1, 2, "a.mp4", folder_path="A")
        self.add_file(2, 1, 3, "b.mp4", folder_path="A\\B")
        self.add_file(3, 1, 4, "c.mp4", folder_path="A\\B\\C")
        self.add_file(4, 1, 5, "oculta.mp4", folder_path="Oculta")
        self.allow(1, 2, 3, 4)

        self.assertEqual(set(self.ids(carpeta_id=2)), {1, 2, 3})
        self.assertEqual(self.ids(carpeta_id=5), self.ids(carpeta_id=999))
        self.assertEqual(self.ids(carpeta_id=5), [])

    # 7 ------------------------------------------------------------------
    def test_7_camaras_union_y_camara_mas_duracion_interseccion(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(1, 1, 1, "a.mp4", camera="Canon", duration=10)
        self.add_file(2, 1, 1, "b.mp4", camera="Sony", duration=10)
        self.add_file(3, 1, 1, "c.mp4", camera="Canon", duration=100)
        self.allow(1)

        self.assertEqual(set(self.ids(camaras=["Canon", "Sony"])), {1, 2, 3})
        self.assertEqual(self.ids(camaras=["Canon"], duracion_min=50), [3])

    # 8 ------------------------------------------------------------------
    def test_8_camaras_sin_technical_no_ejecuta_consulta(self):
        class SinConsulta:
            def execute(self, *args, **kwargs):
                raise AssertionError("no debía ejecutar SQL")

        con = SinConsulta()
        access = self.access("technical")
        with self.assertRaises(NotAllowed) as cm:
            select_ids(con, access, Filters(camaras=["Canon"]), SetStore())
        self.assertEqual(
            str(cm.exception),
            "Los datos técnicos no están permitidos en Preferencias de Diogenes; quita: camaras.",
        )
        with self.assertRaises(NotAllowed):
            group(con, access, [], "camara")

    def test_cada_campo_exige_su_categoria(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.allow(1)
        fields = {
            "technical": {"camaras": ["x"], "resoluciones": ["4k"], "fps_min": 1, "fps_max": 1, "codecs": ["x"]},
            "speech": {"con_transcripcion": False},
            "marks": {"etiquetas": ["x"], "valoracion_min": 1, "cesta": "x", "notas": "x"},
        }
        for category, values in fields.items():
            for name, value in values.items():
                with self.subTest(name):
                    filters = Filters(**{name: value})
                    with self.assertRaisesRegex(NotAllowed, name):
                        select_ids(self.con, self.access(category), filters, self.sets)
                    self.assertEqual(select_ids(self.con, self.access(), filters, self.sets), [])

    def test_mayusculas_con_tilde_en_nombres_y_notas(self):
        self.add_collection(1, "ÉPOCA")
        self.add_disk(1, "ÁFRICA", collection_id=1)
        self.add_folder(1, 1, None, "")
        self.allow(1)
        self.add_file(1, 1, 1, "a.mp4", notes="ÉXODO rural")
        self.con.execute("INSERT INTO tags(id, name) VALUES(1, 'ÑANDÚ')")
        self.con.execute("INSERT INTO taglinks(tag_id, obj_type, obj_id) VALUES(1, 'file', 1)")
        self.con.execute("INSERT INTO baskets(id, name) VALUES(1, 'ÚLTIMA')")
        self.con.execute("INSERT INTO basket_items(basket_id, file_id) VALUES(1, 1)")
        for filters in ({"discos": ["áfrica"]}, {"colecciones": ["epoca"]}, {"notas": "éxodo"},
                        {"etiquetas": ["ñandú"]}, {"cesta": "ultima"}):
            with self.subTest(filters):
                self.assertEqual(select_ids(self.con, self.access(), Filters(**filters), self.sets), [1])

    def test_cobertura_distingue_sin_voz_de_sin_transcribir(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.allow(1)
        for file_id, state in enumerate((0, 1, 2, 3), start=1):
            self.add_file(file_id, 1, 1, f"{file_id}.mp4", tr_state=state)
        self.add_file(5, 1, 1, "foto.jpg", kind="photo")
        result = coverage(self.con, [1, 2, 3, 4, 5])
        self.assertEqual((result["con_transcripcion"], result["sin_transcribir"]), (1, 2))

    # 9 ------------------------------------------------------------------
    def test_9_combine_y_por_dia_entre_discos(self):
        self.add_disk(1, "A")
        self.add_disk(2, "B")
        self.add_folder(1, 1, None, "")
        self.add_folder(2, 2, None, "")
        self.add_file(1, 1, 1, "plano.mp4", shoot_date="2019-03-14 10:00:00")
        self.add_file(2, 2, 2, "entrevista.mp4", shoot_date="2019-03-14 11:00:00")
        self.add_file(3, 1, 1, "suelto-a.mp4", shoot_date="2019-03-15 10:00:00")
        self.add_file(4, 2, 2, "suelto-b.mp4", shoot_date="2019-03-16 10:00:00")
        self.allow(1, 2)
        self.sets.put([1, 3], "planos")
        self.sets.put([2, 4], "entrevistas")

        result = combine(self.con, self.sets, ["c1", "c2"], "y", "dia")
        self.assertEqual(result, [1, 2])

    # 10 -----------------------------------------------------------------
    def test_10_combine_menos_por_carpeta_y_fichero(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_folder(2, 1, 1, "Uno")
        self.add_folder(3, 1, 1, "Dos")
        self.add_file(1, 1, 2, "a.mp4", folder_path="Uno", shoot_date="2019-03-01 10:00:00")
        self.add_file(2, 1, 2, "b.mp4", folder_path="Uno", shoot_date="2019-03-02 10:00:00")
        self.add_file(3, 1, 3, "c.mp4", folder_path="Dos", shoot_date="2019-03-03 10:00:00")
        self.allow(1, 2, 3)
        self.sets.put([1, 2, 3], "A")
        self.sets.put([2], "B")

        self.assertEqual(combine(self.con, self.sets, ["c1", "c2"], "menos", "fichero"), [1, 3])
        self.assertEqual(combine(self.con, self.sets, ["c1", "c2"], "menos", "carpeta"), [3])

    # 11 -----------------------------------------------------------------
    def test_11_fuse_rrf(self):
        a1, b1, x1, x2 = ("A", 1), ("B", 1), ("X", 1), ("X", 2)
        result = fuse([[a1, x1], [b1, x2]], key=lambda item: item[0])
        self.assertEqual(result[0], x1)
        self.assertEqual(set(item[0] for item in result), {"A", "B", "X"})
        self.assertEqual(len(result), 3)

    # 12 -----------------------------------------------------------------
    def test_12_conjunto_grande_y_limite_de_conjuntos(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(25000, 1, 1, "objetivo.mp4")
        self.allow(1)
        big = SetStore()
        name = big.put(list(range(1, 50001)), "grande")
        self.assertEqual(name, "c1")
        self.assertEqual(select_ids(self.con, self.access(), Filters(en_conjunto=name),
                                    big), [25000])

        store = SetStore()
        for i in range(200):
            self.assertEqual(store.put([i], f"l{i}"), f"c{i + 1}")
        self.assertEqual(store.get("c1"), [0])
        self.assertEqual(store.put([999], "nuevo"), "c201")
        with self.assertRaises(UnknownSet) as cm:
            store.get("c1")
        self.assertEqual(
            str(cm.exception),
            "No existe el conjunto c1; los conjuntos se pierden al cerrar la sesión. "
            "Repite la búsqueda.",
        )
        self.assertEqual(store.get("c201"), [999])

    # 13 -----------------------------------------------------------------
    def test_13_campo_desconocido_en_filters(self):
        with self.assertRaises(ValidationError) as cm:
            Filters(camara="Canon")
        self.assertIn("camara", str(cm.exception))

    # 14 -----------------------------------------------------------------
    def test_14_comillas_porcentajes_y_guion_bajo_literales(self):
        self.add_disk(1)
        self.add_folder(1, 1, None, "")
        self.add_file(1, 1, 1, "100% seguro.mp4")
        self.add_file(2, 1, 1, "1000 seguro.mp4")
        self.add_file(3, 1, 1, "a_b.mp4")
        self.add_file(4, 1, 1, "axb.mp4")
        self.add_file(5, 1, 1, 'cita "final".mp4')
        self.add_file(6, 1, 1, "O'Brien.mp4")
        self.allow(1)

        self.assertEqual(self.ids(todas=["100%"]), [1])
        self.assertEqual(self.ids(todas=["a_b"]), [3])
        self.assertEqual(self.ids(todas=['"final"']), [5])
        self.assertEqual(self.ids(todas=["o'brien"]), [6])
        self.assertEqual(set(self.ids(ninguna=["100%"])), {2, 3, 4, 5, 6})


if __name__ == "__main__":
    unittest.main()
