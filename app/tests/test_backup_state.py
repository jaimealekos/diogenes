"""Estado de los discos de copia en la interfaz y trabajos de copia.

`drives.list_volumes`/`drives.quick_signature` se sustituyen por volúmenes falsos y la biblioteca es una
`Library` real sobre una BD `:memory:`. Sin procesos ni ventanas: `QApplication` se crea solo para las señales.
"""
from __future__ import annotations

import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from diogenes.core import db, drives
from diogenes.core.library import Library
from diogenes.gui import state as state_module
from diogenes.gui.jobs import MIRROR_KINDS, Job, JobManager

app = QApplication.instance() or QApplication([])

STATE = "diogenes.gui.state"


def volume(letter: str = "G:", uuid: str | None = None, copy_of: str | None = None) -> drives.Volume:
    return drives.Volume(letter=letter, label="Volumen", serial="SERIAL", fs="NTFS", total=1000, free=500,
                         drive_type=drives.DRIVE_REMOVABLE, uuid=uuid, copy_of=copy_of)


class AppStateTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        db.migrate_catalog(self.con)
        self.addCleanup(self.con.close)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        self.con.execute("INSERT INTO disks(name, uuid, serial, total_bytes) VALUES('Disco A', 'uuid-a', 'S1', 1000)")
        self.vols: list[drives.Volume] = []
        self.appeared: list[tuple] = []
        self.ready: list[tuple] = []
        self.changed = 0

        patchers = [mock.patch.object(state_module, "Library", return_value=self.lib),
                    mock.patch.object(state_module, "Settings",
                                      return_value=SimpleNamespace(data={"max_parallel": 1})),
                    mock.patch.object(state_module.drives, "quick_signature", return_value=("firma",)),
                    mock.patch.object(state_module.drives, "list_volumes",
                                      side_effect=lambda with_bus=False: list(self.vols))]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        self.state = state_module.AppState()
        self.addCleanup(self.state.timer.stop)
        self.state.volume_appeared.connect(lambda v, d: self.appeared.append((v, d)))
        self.state.backup_pair_ready.connect(lambda did, bid: self.ready.append((did, bid)))
        self.state.connected_changed.connect(self._on_changed)

    def _on_changed(self):
        self.changed += 1

    def add_backup(self, mirror_dir: str = "", state: str = "ok") -> int:
        bid = self.lib.add_backup(1, volume("H:", uuid="uuid-b"), "uuid-b", mirror_dir)
        self.lib.update_backup(bid, state=state)
        return bid

    def poll(self, *vols: drives.Volume):
        self.vols = list(vols)
        self.state.poll(force=True)

    # 1 -----------------------------------------------------------------
    def test_volumen_de_copia_no_es_disco_ni_volumen_nuevo(self):
        bid = self.add_backup()
        self.poll()  # primera pasada: solo para fijar los volúmenes anteriores
        self.poll(volume("H:", uuid="uuid-b"))
        self.assertEqual(set(self.state.backups_connected), {bid})
        self.assertEqual(self.state.connected, {})
        self.assertEqual(self.appeared, [])

    # 2 -----------------------------------------------------------------
    def test_copia_de_otro_catalogo_se_ignora(self):
        self.poll()
        self.poll(volume("I:", uuid="uuid-x", copy_of="uuid-desconocido"))
        self.assertEqual(self.state.backups_connected, {})
        self.assertEqual(self.state.connected, {})
        self.assertEqual(self.appeared, [])
        self.assertEqual(self.state.unknown_volumes(), [])

    # 3 -----------------------------------------------------------------
    def test_par_listo_una_vez_y_otra_vez_al_reconectar(self):
        bid = self.add_backup()
        a = volume("G:", uuid="uuid-a")
        b = volume("H:", uuid="uuid-b")
        self.poll(a, b)
        self.assertEqual(self.ready, [(1, bid)])
        self.poll(a, b)
        self.assertEqual(self.ready, [(1, bid)])
        self.poll(a)
        self.poll(a, b)
        self.assertEqual(self.ready, [(1, bid), (1, bid)])

    # 4 -----------------------------------------------------------------
    def test_source_root_usa_a_o_la_copia_al_dia(self):
        bid = self.add_backup("Rodajes")
        a = volume("G:", uuid="uuid-a")
        b = volume("H:", uuid="uuid-b")
        self.poll(a)
        self.assertEqual(self.state.source_root(1), "G:\\")
        self.assertFalse(self.state.via_backup(1))
        self.poll(b)
        self.assertEqual(self.state.backup_root(bid), "H:\\")
        self.assertEqual(self.state.source_root(1), "H:\\Rodajes\\")
        self.assertTrue(self.state.via_backup(1))
        self.assertEqual(self.state.abs_path({"disk_id": 1, "path": "fotos\\a.jpg"}), "H:\\Rodajes\\fotos\\a.jpg")
        self.lib.update_backup(bid, state="pending")
        self.assertIsNone(self.state.source_root(1))
        self.assertFalse(self.state.via_backup(1))
        self.assertIsNone(self.state.abs_path({"disk_id": 1, "path": "fotos\\a.jpg"}))

    def test_unknown_volumes_solo_los_externos_sin_dueno(self):
        self.poll()
        libre = volume("J:")
        conocido = volume("G:", uuid="uuid-a")
        sistema = volume("C:")
        sistema.is_system = True
        self.poll(conocido, sistema, libre)
        self.assertEqual(self.state.unknown_volumes(), [libre])

    def test_cambia_el_conjunto_de_copias_avisa(self):
        self.add_backup()
        self.poll()
        antes = self.changed
        self.poll(volume("H:", uuid="uuid-b"))
        self.assertEqual(self.changed, antes + 1)


def manager_state(letter="G:", backup="H:\\", max_parallel=1) -> SimpleNamespace:
    return SimpleNamespace(settings={"max_parallel": max_parallel}, letter=lambda did: letter,
                           backup_root=lambda bid: backup,
                           catalog_changed=mock.Mock(), files_changed=mock.Mock())


class JobAddTest(unittest.TestCase):
    # 5 -----------------------------------------------------------------
    def test_el_deduplicado_exige_la_misma_copia(self):
        mgr = JobManager(manager_state())
        mgr._schedule = lambda: None
        primero = mgr.add("mirror-copy", 1, "A", backup_id=7)
        segundo = mgr.add("mirror-copy", 1, "A", backup_id=7)
        otra = mgr.add("mirror-copy", 1, "A", backup_id=8)
        self.assertIs(segundo, primero)
        self.assertIsNot(otra, primero)
        self.assertEqual(otra.backup_id, 8)
        self.assertEqual(len(mgr.jobs), 2)


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.roots = {"letter": "G:", "backup": "H:\\"}
        self.state = manager_state()
        self.state.letter = lambda did: self.roots["letter"]
        self.state.backup_root = lambda bid: self.roots["backup"]
        self.started: list[tuple] = []
        self.mgr = JobManager(self.state)
        self.mgr._start = self._fake_start

    def _fake_start(self, j: Job):
        self.started.append((j.kind, j.root, j.backup_id))
        j.state = "activo"

    def add(self, kind="mirror-copy") -> Job:
        return self.mgr.add(kind, 1, "A", backup_id=7)

    # 6 -----------------------------------------------------------------
    def test_sin_copia_no_arranca_y_avisa(self):
        self.roots["backup"] = None
        j = self.add()
        self.assertEqual(j.state, "en cola")
        self.assertEqual(j.message, "conecta el disco y su copia")
        self.assertEqual(self.started, [])

    def test_sin_disco_a_no_arranca_y_avisa(self):
        self.roots["letter"] = None
        j = self.add()
        self.assertEqual(j.state, "en cola")
        self.assertEqual(j.message, "conecta el disco y su copia")
        self.assertEqual(self.started, [])

    def test_con_disco_y_copia_arranca(self):
        j = self.add()
        self.assertEqual(j.state, "activo")
        self.assertEqual(j.message, "")
        self.assertEqual(j.root, "G:")
        self.assertEqual(self.started, [("mirror-copy", "G:", 7)])

    def test_escaneo_activo_del_mismo_disco_lo_bloquea(self):
        self.mgr.jobs.append(Job(1, "scan", 1, "A", state="activo"))
        j = self.add()
        self.assertEqual(j.state, "en cola")
        self.assertEqual(self.started, [])

    def test_vaciar_retirados_no_necesita_el_disco_a(self):
        self.roots["letter"] = None
        j = self.add("mirror-empty-trash")
        self.assertEqual(j.state, "activo")
        self.assertEqual(j.root, None)
        self.assertEqual(self.started, [("mirror-empty-trash", None, 7)])

    def manager(self, max_parallel: int) -> JobManager:
        state = manager_state(max_parallel=max_parallel)
        state.letter = lambda did: self.roots["letter"]
        state.backup_root = lambda bid: self.roots["backup"]
        mgr = JobManager(state)
        mgr._start = self._fake_start
        return mgr

    def test_a_dos_a_la_vez_un_escaneo_del_mismo_disco_lo_bloquea(self):
        mgr = self.manager(2)
        mgr.jobs.append(Job(1, "scan", 1, "A", state="activo"))
        j = mgr.add("mirror-copy", 1, "A", backup_id=7)
        self.assertEqual(j.state, "en cola")
        self.assertEqual(self.started, [])

    def test_a_dos_a_la_vez_un_escaneo_de_otro_disco_no_lo_bloquea(self):
        mgr = self.manager(2)
        mgr.jobs.append(Job(1, "scan", 2, "B", state="activo"))
        j = mgr.add("mirror-copy", 1, "A", backup_id=7)
        self.assertEqual(j.state, "activo")
        self.assertEqual(self.started, [("mirror-copy", "G:", 7)])

    def test_a_dos_a_la_vez_dos_trabajos_de_disco_lo_dejan_en_cola(self):
        mgr = self.manager(2)
        mgr.jobs.append(Job(1, "scan", 2, "B", state="activo"))
        mgr.jobs.append(Job(2, "analyze", 3, "C", state="activo"))
        j = mgr.add("mirror-copy", 1, "A", backup_id=7)
        self.assertEqual(j.state, "en cola")
        self.assertEqual(self.started, [])

    def test_el_limite_de_dos_trabajos_de_disco_lo_deja_en_cola(self):
        mgr = self.manager(3)
        mgr.jobs.append(Job(1, "scan", 2, "B", state="activo"))
        mgr.jobs.append(Job(2, "analyze", 3, "C", state="activo"))
        j = mgr.add("mirror-copy", 1, "A", backup_id=7)
        self.assertEqual(j.state, "en cola")
        self.assertEqual(self.started, [])

    def test_a_dos_a_la_vez_vaciar_retirados_no_lleva_raiz(self):
        mgr = self.manager(2)
        j = mgr.add("mirror-empty-trash", 1, "A", backup_id=7)
        self.assertEqual(j.state, "activo")
        self.assertIsNone(j.root)
        self.assertEqual(self.started, [("mirror-empty-trash", None, 7)])


class LineTest(unittest.TestCase):
    def setUp(self):
        self.state = manager_state()
        self.mgr = JobManager(self.state)

    def job(self, kind: str) -> Job:
        return Job(1, kind, 1, "A", backup_id=5)

    # 7 -----------------------------------------------------------------
    def test_evento_de_comprobar_pendiente(self):
        j = self.job("mirror-check")
        ev = {"ev": "mirror", "kind": "check", "state": "pending", "missing_files": 2, "missing_bytes": 2048}
        self.mgr._on_line(j, json.dumps(ev))
        self.assertEqual(j.result, ev)
        self.assertTrue(j.message.startswith("faltan 2 ficheros"), j.message)
        self.state.catalog_changed.emit.assert_called_once()

    def test_comprobar_al_dia(self):
        j = self.job("mirror-check")
        self.mgr._on_line(j, json.dumps({"ev": "mirror", "kind": "check", "state": "ok"}))
        self.assertEqual(j.message, "todo al día")

    def test_copia_con_fallidos(self):
        j = self.job("mirror-copy")
        ev = {"ev": "mirror", "kind": "copy", "copied": 3, "copied_bytes": 2048, "retired": 1, "failed": 2}
        self.mgr._on_line(j, json.dumps(ev))
        self.assertIn("2 fallidos", j.message)

    def test_resumenes_de_copia_verificacion_y_vaciado(self):
        cases = (("mirror-copy", {"copied": 3, "copied_bytes": 2048, "retired": 1, "failed": 0},
                  ("3 copiados", "1 retirados"), "fallidos"),
                 ("mirror-verify", {"checked": 5, "repaired": 2}, ("5 comprobados", "2 reparados"), None),
                 ("mirror-empty-trash", {"freed": 4096}, ("liberados",), None))
        for kind, ev, includes, excludes in cases:
            with self.subTest(kind=kind):
                j = self.job(kind)
                self.mgr._on_line(j, json.dumps(dict(ev, ev="mirror", kind=kind.removeprefix("mirror-"))))
                for text in includes:
                    self.assertIn(text, j.message)
                if excludes:
                    self.assertNotIn(excludes, j.message)


class BusyTest(unittest.TestCase):
    # 8 -----------------------------------------------------------------
    def test_copia_activa_ocupa_el_disco(self):
        mgr = JobManager(manager_state())
        mgr.jobs.append(Job(1, "mirror-copy", 1, "A", state="activo"))
        self.assertTrue(mgr.busy_disk(1))

    def test_vaciar_retirados_no_ocupa_el_disco(self):
        mgr = JobManager(manager_state())
        mgr.jobs.append(Job(1, "mirror-empty-trash", 1, "A", state="activo"))
        self.assertFalse(mgr.busy_disk(1))


class MirrorKindsTest(unittest.TestCase):
    def test_los_cuatro_trabajos_de_copia_estan_declarados(self):
        self.assertEqual(MIRROR_KINDS, ("mirror-check", "mirror-copy", "mirror-verify", "mirror-empty-trash"))


if __name__ == "__main__":
    unittest.main()
