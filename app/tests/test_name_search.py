"""Pruebas de la búsqueda rápida por nombre: catálogo, diálogo y página Biblioteca."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sqlite3
import unittest
from unittest import mock

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QDialog, QListWidgetItem

from diogenes.core import db
from diogenes.core.library import Library
from diogenes.core.util import norm
from diogenes.gui import library_page as library_page_mod
from diogenes.gui.library_page import LibraryPage
from diogenes.gui.name_search import NameSearchDialog


class SearchFixture(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        db.migrate_catalog(self.con)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        self.addCleanup(self.con.close)

    def disk(self, name):
        return self.con.execute("INSERT INTO disks(name) VALUES(?)", (name,)).lastrowid

    def folder(self, did, name, path, file_count=0, date_hint=None, total_size=0, media_seconds=0):
        return self.con.execute(
            "INSERT INTO folders(disk_id,name,path,date_hint,file_count,total_size,media_seconds) "
            "VALUES(?,?,?,?,?,?,?)",
            (did, name, path, date_hint, file_count, total_size, media_seconds)).lastrowid

    def file(self, did, fid, name, path, kind="video", shoot_date="2024-01-02"):
        file_id = self.con.execute(
            "INSERT INTO files(disk_id,folder_id,name,path,norm,kind,shoot_date) VALUES(?,?,?,?,?,?,?)",
            (did, fid, name, path, norm(path), kind, shoot_date)).lastrowid
        self.con.execute("INSERT INTO files_fts(rowid,name,path) VALUES(?,?,?)",
                         (file_id, norm(name), norm(path.rsplit("\\", 1)[0] if "\\" in path else "")))
        return file_id


class TestFoldersByName(SearchFixture):
    def test_ignora_mayusculas_y_acentos_y_exige_todos_los_terminos(self):
        d = self.disk("Disco A")
        self.folder(d, "Manifestación en la calle", "Manifestación")
        self.folder(d, "Otra manifestación", "Otra")
        self.folder(d, "Solo calle", "Otra2")
        found = self.lib.find_folders_by_name("MANIFESTACION calle")
        self.assertEqual([r["name"] for r in found], ["Manifestación en la calle"])

    def test_excluye_raiz_y_nombre_vacio(self):
        d = self.disk("Disco A")
        self.folder(d, "raiz", "")
        self.folder(d, "", "Vacia")
        self.folder(d, "Visible", "Visible")
        self.assertEqual([r["name"] for r in self.lib.find_folders_by_name("raiz")], [])
        self.assertEqual([r["name"] for r in self.lib.find_folders_by_name("vacia")], [])
        self.assertEqual([r["name"] for r in self.lib.find_folders_by_name("vis")], ["Visible"])

    def test_orden_inicio_mas_corto_normalizado_y_disco(self):
        d1 = self.disk("Disco B")
        d2 = self.disk("Disco A")
        self.folder(d1, "xRod", "a")
        self.folder(d1, "Rod", "b")
        self.folder(d1, "Rodaje largo", "c")
        self.folder(d2, "Rod", "d")
        found = self.lib.find_folders_by_name("rod")
        self.assertEqual([(r["name"], r["disk_name"]) for r in found], [
            ("Rod", "Disco A"),
            ("Rod", "Disco B"),
            ("Rodaje largo", "Disco B"),
            ("xRod", "Disco B"),
        ])

    def test_filas_con_campos_y_datos_del_disco(self):
        d = self.disk("Disco A")
        self.folder(d, "Rodaje", "Rodaje", file_count=7, date_hint="2024-03-01",
                    total_size=1000, media_seconds=12.5)
        row = self.lib.find_folders_by_name("rodaje")[0]
        self.assertEqual(set(row.keys()), {
            "id", "disk_id", "name", "path", "date_hint", "file_count",
            "total_size", "media_seconds", "disk_name"})
        self.assertEqual(row["disk_id"], d)
        self.assertEqual(row["disk_name"], "Disco A")
        self.assertEqual(row["file_count"], 7)
        self.assertEqual(row["total_size"], 1000)
        self.assertEqual(row["media_seconds"], 12.5)
        self.assertEqual(row["date_hint"], "2024-03-01")

    def test_vacio_y_solo_espacios_y_limite(self):
        d = self.disk("Disco A")
        for i in range(4):
            self.folder(d, f"Rodaje {i}", f"r{i}")
        self.assertEqual(self.lib.find_folders_by_name(""), [])
        self.assertEqual(self.lib.find_folders_by_name("   "), [])
        self.assertEqual(len(self.lib.find_folders_by_name("rodaje", limit=2)), 2)


class TestFilesByName(SearchFixture):
    def test_termino_largo_usa_fts_por_nombre_sin_acentos_ni_mayusculas(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "Manifestación.mp4", "Carpeta\\Manifestación.mp4")
        self.file(d, f, "otro.mp4", "Manifestación\\otro.mp4")
        found = self.lib.find_files_by_name("manifestacion")
        self.assertEqual([r["name"] for r in found], ["Manifestación.mp4"])

    def test_termino_corto_usa_like_y_norm(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "Cañon HD.mp4", "Carpeta\\Cañon HD.mp4")
        self.file(d, f, "Café.mp4", "Carpeta\\Café.mp4")
        self.file(d, f, "Árbol.mp4", "Carpeta\\Árbol.mp4")
        self.file(d, f, "otro.mp4", "Carpeta\\otro.mp4")
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("cañon")],
                         ["Cañon HD.mp4"])
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("on")],
                         ["Cañon HD.mp4"])
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("HD")],
                         ["Cañon HD.mp4"])
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("fe")],
                         ["Café.mp4"])
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("ar")],
                         ["Árbol.mp4"])

    def test_terminos_largos_y_cortos_mezclados(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "Manifestación hd.mp4", "Carpeta\\Manifestación hd.mp4")
        self.file(d, f, "Manifestación sd.mp4", "Carpeta\\Manifestación sd.mp4")
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("manifestacion hd")],
                         ["Manifestación hd.mp4"])

    def test_excluye_sidecar_y_card(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "Rodaje.mp4", "Carpeta\\Rodaje.mp4", kind="video")
        self.file(d, f, "Rodaje.xmp", "Carpeta\\Rodaje.xmp", kind="sidecar")
        self.file(d, f, "Rodaje.tarjeta", "Carpeta\\Rodaje.tarjeta", kind="card")
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name("rodaje")],
                         ["Rodaje.mp4"])

    def test_orden_por_nombre_nocase_y_ruta(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "beta.mp4", "z\\beta.mp4")
        self.file(d, f, "a.mp4", "b\\a.mp4")
        self.file(d, f, "A.mp4", "a\\A.mp4")
        found = self.lib.find_files_by_name("a")
        self.assertEqual([(r["name"], r["path"]) for r in found], [
            ("A.mp4", "a\\A.mp4"),
            ("a.mp4", "b\\a.mp4"),
            ("beta.mp4", "z\\beta.mp4"),
        ])

    def test_filas_con_campos_y_datos_del_disco(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, "rodaje.mp4", "Carpeta\\rodaje.mp4", shoot_date="2024-05-06")
        row = self.lib.find_files_by_name("rodaje")[0]
        self.assertEqual(set(row.keys()), {
            "id", "folder_id", "disk_id", "name", "path", "kind", "shoot_date", "disk_name"})
        self.assertEqual(row["folder_id"], f)
        self.assertEqual(row["disk_id"], d)
        self.assertEqual(row["kind"], "video")
        self.assertEqual(row["shoot_date"], "2024-05-06")
        self.assertEqual(row["disk_name"], "Disco A")

    def test_vacio_espacios_y_limite(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        for i in range(4):
            self.file(d, f, f"Rodaje {i}.mp4", f"Carpeta\\Rodaje {i}.mp4")
        self.assertEqual(self.lib.find_files_by_name(""), [])
        self.assertEqual(self.lib.find_files_by_name("   "), [])
        self.assertEqual(len(self.lib.find_files_by_name("rodaje", limit=2)), 2)

    def test_error_de_fts_se_propaga(self):
        self.con.execute("DROP TABLE files_fts")
        with self.assertRaises(sqlite3.OperationalError):
            self.lib.find_files_by_name("manifestacion")

    def test_comillas_dobles_del_termino_se_escapan(self):
        d = self.disk("Disco A")
        f = self.folder(d, "Carpeta", "Carpeta")
        self.file(d, f, 'x a"b y.mp4', 'Carpeta\\x a"b y.mp4')
        self.assertEqual([r["name"] for r in self.lib.find_files_by_name('a"b')],
                         ['x a"b y.mp4'])


class FakeLib:
    def __init__(self, folders=(), files=()):
        self.folders = list(folders)
        self.files = list(files)
        self.calls = []

    def find_folders_by_name(self, text, limit=200):
        self.calls.append(("folders", text))
        return self.folders

    def find_files_by_name(self, text, limit=200):
        self.calls.append(("files", text))
        return self.files


class FakeState(QObject):
    files_changed = Signal(object)
    connected_changed = Signal()
    catalog_changed = Signal()
    open_folder_requested = Signal(int)

    def __init__(self, lib):
        super().__init__()
        self.lib = lib
        self.settings = {"history": [], "show_aux": False, "view": "grid", "thumb_size": 200}
        self.connected = set()
        self.open_result = True
        self.opened = []
        self.folder_requests = []
        self.open_folder_requested.connect(self.folder_requests.append)

    def open_file(self, row):
        self.opened.append(row)
        return self.open_result

    def source_root(self, disk_id):
        return None


def folder_row(fid=1, name="Rodaje", disk_name="Disco A", file_count=12, path="2024\\Rodaje"):
    return {"id": fid, "disk_id": 1, "name": name, "path": path, "date_hint": None,
            "file_count": file_count, "total_size": 0, "media_seconds": 0, "disk_name": disk_name}


def file_row(fid=2, name="clip.mp4", disk_name="Disco A", path="2024\\Rodaje\\clip.mp4"):
    return {"id": fid, "folder_id": 1, "disk_id": 1, "name": name, "path": path, "kind": "video",
            "shoot_date": None, "disk_name": disk_name}


class GuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])


class TestNameSearchDialog(GuiCase):
    def dialog(self, folders=(), files=(), text=""):
        state = FakeState(FakeLib(folders, files))
        dlg = NameSearchDialog(state)
        dlg.edit.setText(text)
        dlg.refresh()
        return dlg, state

    def test_texto_placeholder_y_pista(self):
        dlg, _ = self.dialog()
        self.assertEqual(dlg.edit.placeholderText(), "Nombre de fichero o carpeta…")
        self.assertEqual(dlg.hint.text(), "Doble clic o Enter para abrir · Esc para cerrar")
        self.assertEqual(dlg.timer.interval(), 120)
        self.assertTrue(dlg.timer.isSingleShot())
        self.assertTrue(dlg.isModal())

    def test_debounce_al_cambiar_texto(self):
        dlg, state = self.dialog()
        state.lib.calls.clear()
        dlg.edit.setText("rod")
        self.assertTrue(dlg.timer.isActive())
        self.assertEqual(state.lib.calls, [])
        dlg.timer.timeout.emit()
        self.assertEqual(state.lib.calls, [("folders", "rod"), ("files", "rod")])

    def test_secciones_filas_y_datos(self):
        fr = folder_row()
        fi = file_row()
        dlg, _ = self.dialog([fr], [fi], "clip")
        items = [dlg.listw.item(i) for i in range(dlg.listw.count())]
        self.assertEqual([i.text() for i in items], [
            "Carpetas (1)",
            "Rodaje · Disco A · 12 ficheros",
            "Ficheros (1)",
            "clip.mp4 · Disco A · 2024\\Rodaje",
        ])
        self.assertFalse(bool(items[0].flags() & Qt.ItemFlag.ItemIsSelectable))
        self.assertFalse(bool(items[2].flags() & Qt.ItemFlag.ItemIsSelectable))
        self.assertEqual(items[1].toolTip(), "2024\\Rodaje")
        self.assertEqual(items[1].data(Qt.ItemDataRole.UserRole), ("folder", fr))
        self.assertEqual(items[3].data(Qt.ItemDataRole.UserRole), ("file", fi))

    def test_carpeta_sin_ficheros_no_muestra_recuento(self):
        fr = folder_row(file_count=0)
        dlg, _ = self.dialog([fr], [], "rodaje")
        self.assertEqual(dlg.listw.item(1).text(), "Rodaje · Disco A")

    def test_sin_coincidencias_y_texto_vacio(self):
        dlg, _ = self.dialog([], [], "nada")
        self.assertEqual(dlg.listw.count(), 1)
        item = dlg.listw.item(0)
        self.assertEqual(item.text(), "Sin coincidencias")
        self.assertFalse(bool(item.flags() & Qt.ItemFlag.ItemIsSelectable))
        dlg, _ = self.dialog([], [], "   ")
        self.assertEqual(dlg.listw.count(), 0)

    def test_activar_carpeta_emite_y_acepta(self):
        fr = folder_row(fid=42)
        dlg, state = self.dialog([fr], [], "rodaje")
        item = dlg.listw.item(1)
        dlg.listw.itemActivated.emit(item)
        self.assertEqual(state.folder_requests, [42])
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_activar_fichero_conectado_abre_y_acepta(self):
        fi = file_row()
        dlg, state = self.dialog([], [fi], "clip")
        item = dlg.listw.item(1)
        dlg._activate(item)
        self.assertEqual(state.opened, [fi])
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_activar_fichero_desconectado_avisa_y_no_cierra(self):
        fi = file_row(disk_name="Disco B")
        dlg, state = self.dialog([], [fi], "clip")
        state.open_result = False
        item = dlg.listw.item(1)
        dlg._activate(item)
        self.assertEqual(dlg.status.text(), "«Disco B» no está conectado.")
        self.assertNotEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_activar_seccion_o_mensaje_no_hace_nada(self):
        dlg, state = self.dialog([], [], "nada")
        dlg._activate(dlg.listw.item(0))
        self.assertEqual(state.opened, [])
        self.assertEqual(state.folder_requests, [])

    def test_refresh_selecciona_el_primer_resultado(self):
        dlg, _ = self.dialog([folder_row(fid=7)], [file_row()], "clip")
        current = dlg.listw.currentItem()
        self.assertIsNotNone(current)
        self.assertEqual(current.data(Qt.ItemDataRole.UserRole), ("folder", folder_row(fid=7)))

    def test_enter_abre_carpeta_si_no_hay_actual_o_es_seccion(self):
        fr = folder_row(fid=42)
        dlg, state = self.dialog([fr], [], "rodaje")
        dlg.listw.setCurrentItem(dlg.listw.item(0))
        dlg.edit.returnPressed.emit()
        self.assertEqual(state.folder_requests, [42])
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_enter_abre_fichero(self):
        fi = file_row()
        dlg, state = self.dialog([], [fi], "clip")
        dlg.edit.returnPressed.emit()
        self.assertEqual(state.opened, [fi])
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)

    def test_error_de_busqueda_se_muestra_en_status(self):
        lib = FakeLib()
        lib.find_folders_by_name = lambda text, limit=200: []
        lib.find_files_by_name = lambda text, limit=200: (_ for _ in ()).throw(
            sqlite3.OperationalError("no such table: files_fts"))
        state = FakeState(lib)
        dlg = NameSearchDialog(state)
        dlg.edit.setText("manifestacion")
        dlg.refresh()
        self.assertIn("Error al buscar", dlg.status.text())
        self.assertIn("files_fts", dlg.status.text())


class FakeInfo:
    def __init__(self):
        self.highlight = []

    def refresh(self):
        pass

    def _add_tag(self):
        pass


class TestLibraryPageNameSearch(GuiCase):
    def page(self):
        lib = FakeLib()
        lib.disks = lambda: []
        lib.tag_names = lambda: []
        lib.rows = lambda ids: {}
        state = FakeState(lib)
        return LibraryPage(state, FakeInfo())

    def test_boton_nombre_con_texto_y_ayuda(self):
        page = self.page()
        self.assertEqual(page.name_btn.text(), "Nombre")
        self.assertEqual(page.name_btn.toolTip(),
                         "Buscar rápido por nombre de fichero o carpeta (Ctrl+F)")

    def test_ctrl_f_abre_el_dialogo(self):
        page = self.page()
        shortcut = next(s for s in page.findChildren(object)
                        if hasattr(s, "key") and s.key() == QKeySequence("Ctrl+F"))
        with mock.patch.object(library_page_mod, "NameSearchDialog") as dlg:
            shortcut.activated.emit()
            dlg.assert_called_once_with(page.state, page)
            dlg.return_value.exec.assert_called_once_with()

    def test_boton_nombre_abre_el_dialogo(self):
        page = self.page()
        with mock.patch.object(library_page_mod, "NameSearchDialog") as dlg:
            page.name_btn.click()
            dlg.assert_called_once_with(page.state, page)
            dlg.return_value.exec.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
