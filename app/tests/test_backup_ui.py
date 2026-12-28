"""Pruebas de la interfaz de copias de seguridad: funciones puras y flujo de asignación."""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from diogenes.core import drives
from diogenes.core.drives import DRIVE_REMOVABLE, Volume
from diogenes.core.mirror import SPACE_MARGIN
from diogenes.gui.backup_dialogs import (MIN_CAPACITY, AssignBackupDialog, BackupSection,
                                         backup_actions, backup_candidates, backup_line,
                                         backups_by_disk)

TB = 10**12


def vol(letter: str, total: int, free: int, uuid: str | None = None, copy_of: str | None = None,
        label: str = "COPIA", model: str = "") -> Volume:
    return Volume(letter, label, "SER", "exFAT", total, free, DRIVE_REMOVABLE, uuid=uuid,
                  copy_of=copy_of, product=model)


def disk(uuid: str = "aaaa", total: int = 2 * TB, free: int = TB // 2, name: str = "A") -> dict:
    return {"id": 1, "uuid": uuid, "total_bytes": total, "free_bytes": free, "name": name, "closed": 0, "backup_offsite": ""}


class TestBackupCandidates(unittest.TestCase):
    def test_volumen_pequeno_no_vale(self):
        small = vol("H:", int(1.8 * TB), int(1.8 * TB))
        [c] = backup_candidates([], disk(total=2 * TB), [small], None)
        self.assertFalse(c.ok)
        self.assertIn("demasiado pequeño", c.reason)
        self.assertIn("1,8 TB", c.reason)

    def test_capacidad_995_por_ciento_vale(self):
        b = vol("H:", int(MIN_CAPACITY * 2 * TB) + TB // 200, 2 * TB)   # 99,5 % de A
        [c] = backup_candidates([], disk(total=2 * TB), [b], None)
        self.assertTrue(c.ok)
        self.assertEqual(c.reason, "")

    def test_a_casi_lleno_y_b_al_995_sin_sitio(self):
        filled = disk(total=2 * TB, free=TB // 500)     # A ocupa 1,998 TB
        b = vol("H:", int(1.99 * TB), int(1.99 * TB))   # 99,5 % de A: no es «demasiado pequeño»
        [c] = backup_candidates([], filled, [b], None)
        self.assertFalse(c.ok)
        self.assertIn("no cabe", c.reason)
        self.assertGreater(2 * TB - TB // 500, b.total - SPACE_MARGIN)

    def test_uuid_de_a_en_otra_letra_es_clon(self):
        b = vol("H:", 2 * TB, 2 * TB, uuid="aaaa")
        [c] = backup_candidates([b], disk(), [], None)
        self.assertTrue(c.clone)
        self.assertEqual(c.vol.letter, "H:")

    def test_dos_volumenes_con_el_uuid_de_a_son_los_dos_clon(self):
        a = vol("G:", 2 * TB, TB, uuid="aaaa")
        b = vol("H:", 2 * TB, 2 * TB, uuid="aaaa")
        cands = backup_candidates([a, b], disk(), [], "G:")
        self.assertEqual({c.vol.letter for c in cands}, {"G:", "H:"})
        self.assertTrue(all(c.clone for c in cands))

    def test_un_solo_volumen_en_la_letra_de_a_no_es_candidato(self):
        a = vol("G:", 2 * TB, TB, uuid="aaaa")
        self.assertEqual(backup_candidates([a], disk(), [], "G:"), [])

    def test_desconocido_no_es_clon(self):
        b = vol("H:", 2 * TB, 2 * TB)
        [c] = backup_candidates([], disk(), [b], None)
        self.assertFalse(c.clone)
        self.assertTrue(c.ok)

    def test_ok_primero_y_por_letra(self):
        bad = vol("A:", int(1.5 * TB), TB)
        good_z = vol("Z:", 2 * TB, 2 * TB)
        good_h = vol("H:", 2 * TB, 2 * TB)
        cands = backup_candidates([], disk(), [bad, good_z, good_h], None)
        self.assertEqual([c.vol.letter for c in cands], ["H:", "Z:", "A:"])
        self.assertEqual([c.ok for c in cands], [True, True, False])


class TestBackupActions(unittest.TestCase):
    def test_con_los_dos_discos(self):
        a = backup_actions({"trash_bytes": 0, "mirror_dir": "", "state": "ok"}, True, True)
        self.assertTrue(a["check"] and a["copy"] and a["verify"])
        self.assertFalse(a["empty_trash"])
        self.assertFalse(a["promote"])
        self.assertTrue(a["remove"])

    def test_sin_a_con_copia_al_dia_y_completa(self):
        a = backup_actions({"trash_bytes": 0, "mirror_dir": "", "state": "ok"}, False, True)
        self.assertFalse(a["check"] or a["copy"] or a["verify"])
        self.assertTrue(a["promote"])

    def test_promover_no_si_guarda_solo_una_carpeta(self):
        a = backup_actions({"trash_bytes": 0, "mirror_dir": "Rodajes\\", "state": "ok"}, False, True)
        self.assertFalse(a["promote"])

    def test_promover_no_si_no_esta_al_dia(self):
        a = backup_actions({"trash_bytes": 0, "mirror_dir": "", "state": "pending"}, False, True)
        self.assertFalse(a["promote"])

    def test_sin_copia_conectada(self):
        a = backup_actions({"trash_bytes": 10, "mirror_dir": "", "state": "ok"}, True, False)
        self.assertFalse(a["check"] or a["copy"] or a["verify"] or a["empty_trash"] or a["promote"])
        self.assertTrue(a["remove"])

    def test_vaciar_solo_con_retirados(self):
        a = backup_actions({"trash_bytes": TB, "mirror_dir": "", "state": "ok"}, False, True)
        self.assertTrue(a["empty_trash"])


class TestBackupLine(unittest.TestCase):
    def setUp(self):
        self.backup = {
            "label": "COPIA", "state": "pending", "missing_files": 2, "missing_bytes": 3 * 10**9,
            "extra_files": 1, "trash_bytes": 4 * 10**9, "last_check": "2024-03-12 10:00:00",
            "last_sync": "2024-03-01 09:00:00", "message": "2 carpetas no se pudieron leer",
        }

    def test_contiene_etiqueta_letra_y_estado(self):
        line = backup_line(self.backup, "H:", "◐")
        self.assertTrue(line.startswith("◐"))
        self.assertIn("COPIA", line)
        self.assertIn("(H:)", line)
        self.assertIn("comprobada 12/03/2024", line)
        self.assertIn("última copia completa 01/03/2024", line)

    def test_contiene_lo_que_falta_sobrantes_retirados_y_mensaje(self):
        line = backup_line(self.backup, "H:", "◐")
        self.assertIn("faltan 2 ficheros", line)
        self.assertIn("sobrantes se apartarán", line)
        self.assertIn("retirados", line)
        self.assertIn("2 carpetas no se pudieron leer", line)

    def test_desconectada(self):
        line = backup_line(self.backup, None, "◐")
        self.assertIn("desconectada", line)
        self.assertNotIn("(H:)", line)

    def test_sin_fechas_ni_pendientes(self):
        line = backup_line({"label": "B", "state": "ok", "trash_bytes": 0}, "G:", "◆")
        self.assertIn("B (G:)", line)
        self.assertNotIn("comprobada", line)
        self.assertNotIn("faltan", line)


class _Sig:
    """Señal mínima: los widgets solo necesitan connect/disconnect/emit."""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        if slot in self.slots:
            self.slots.remove(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


def drive_row(**kw) -> dict:
    row = {"id": 1, "uuid": "aaaa", "total_bytes": 2 * TB, "free_bytes": TB, "name": "A", "closed": 0, "backup_offsite": ""}
    row.update(kw)
    return row


def backup_row(**kw) -> dict:
    row = {"id": 5, "disk_id": 1, "label": "COPIA", "state": "ok", "mirror_dir": "",
           "trash_bytes": 0, "missing_files": 0, "missing_bytes": 0, "extra_files": 0,
           "last_check": "", "last_sync": "", "message": ""}
    row.update(kw)
    return row


class _FakeLib:
    def __init__(self, disk_row, rows):
        self.disk_row = disk_row
        self.rows = rows
        self.added = None
        self.closed = None

    def disk(self, _did):
        return self.disk_row

    def backups(self, _did=None):
        return list(self.rows)

    def backup_by_uuid(self, _uuid):
        return None

    def add_backup(self, did, vol, uuid, mirror_dir=""):
        self.added = (did, vol, uuid, mirror_dir)
        return 7

    def set_closed(self, did, closed):
        self.closed = (did, closed)

    def set_backup_offsite(self, did, on):
        self.offsite = (did, on)

    def remove_backup(self, bid):
        self.rows = [b for b in self.rows if b["id"] != bid]


class _FakeState:
    def __init__(self, lib, letter=None):
        self.lib = lib
        self.connected_changed = _Sig()
        self.catalog_changed = _Sig()
        self.volumes = []
        self.backups_connected = {}
        self.polls = 0
        self._letter = letter

    def letter(self, _did):
        return self._letter

    def via_backup(self, _did):
        return False

    def source_root(self, _did):
        return None

    def unknown_volumes(self):
        return list(self.volumes)

    def poll(self, force=False):
        self.polls += 1


class _FakeJobs:
    def __init__(self):
        self.finished = _Sig()
        self.added = []

    def add(self, kind, did, name, backup_id=0):
        self.added.append((kind, did, name, backup_id))
        return SimpleNamespace(state="activo")


class _GuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])


class TestBackupsByDisk(unittest.TestCase):
    def test_agrupa_por_disco(self):
        lib = SimpleNamespace(backups=lambda: [backup_row(id=1, disk_id=3), backup_row(id=2, disk_id=3),
                                               backup_row(id=3, disk_id=4)])
        grouped = backups_by_disk(lib)
        self.assertEqual([b["id"] for b in grouped[3]], [1, 2])
        self.assertEqual([b["id"] for b in grouped[4]], [3])


class TestBackupSection(_GuiCase):
    def _section(self, rows):
        lib = _FakeLib(drive_row(), rows)
        state = _FakeState(lib)
        section = BackupSection(state, _FakeJobs(), 1)
        section.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        return section, lib

    def test_casilla_fuera_de_casa_guarda_la_marca(self):
        section, lib = self._section([])
        section.offsite.setChecked(True)
        self.assertEqual(lib.offsite, (1, True))
        section.detach()

    def test_refrescar_no_deja_botones_huerfanos(self):
        section, lib = self._section([backup_row()])
        self.assertEqual(len(section.body.findChildren(QPushButton)), 6)
        lib.rows = []
        section.refresh()
        self.app.processEvents()
        self.assertEqual(section.body.findChildren(QPushButton), [])
        section.detach()

    def test_refrescar_con_otra_copia_no_acumula_botones(self):
        section, lib = self._section([backup_row(id=5)])
        lib.rows = [backup_row(id=6)]
        section.refresh()
        self.app.processEvents()
        self.assertEqual(len(section.body.findChildren(QPushButton)), 6)
        section.detach()


class TestAssignBackupFlow(_GuiCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _dialog(self, vol, lib, letter=None):
        state = _FakeState(lib, letter)
        state.volumes = [vol]
        dlg = AssignBackupDialog(state, _FakeJobs(), 1)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        return dlg

    def test_asignar_escribe_el_id_con_copy_of(self):
        root = self.tmp.name
        b = vol(root, 2 * TB, 2 * TB)
        lib = _FakeLib(drive_row(), [])
        dlg = self._dialog(b, lib)
        dlg._candidate = backup_candidates([b], drive_row(), [b], None)[0]
        with patch("diogenes.gui.backup_dialogs.drives.list_volumes", return_value=[b]):
            dlg._assign("")
        info = drives.read_id_info(root)
        self.assertEqual(info["rol"], "copia")
        self.assertEqual(info["copia_de"], "aaaa")
        self.assertEqual(info["nombre"], "copia de A")
        self.assertEqual(lib.added[0], 1)
        self.assertIs(lib.added[1], b)
        self.assertEqual(lib.added[2], info["uuid"])
        self.assertEqual(lib.added[3], "")
        self.assertEqual(dlg.result_bid, 7)

    def test_no_escribe_en_el_volumen_de_a(self):
        b = vol("H:", 2 * TB, 2 * TB)
        lib = _FakeLib(drive_row(), [])
        dlg = self._dialog(b, lib, letter="H:")
        dlg._candidate = backup_candidates([b], drive_row(), [b], "G:")[0]
        with patch("diogenes.gui.backup_dialogs.QMessageBox.warning") as warn:
            dlg._assign("")
        warn.assert_called_once()
        self.assertIn("Ese es el disco «A»", warn.call_args[0][2])
        self.assertIsNone(lib.added)
        self.assertIsNone(dlg.result_bid)

    def test_si_no_se_puede_leer_b_avisa_y_no_asigna(self):
        root = os.path.join(self.tmp.name, "no-existe")
        b = vol(root, 2 * TB, 2 * TB)
        lib = _FakeLib(drive_row(), [])
        dlg = self._dialog(b, lib)
        self.assertEqual(dlg.list.count(), 1)
        dlg.list.setCurrentRow(0)
        with patch("diogenes.gui.backup_dialogs.QMessageBox.warning") as warn:
            dlg._next()
        warn.assert_called_once()
        self.assertIn("No se pudo leer", warn.call_args[0][2])
        self.assertIsNone(lib.added)


if __name__ == "__main__":
    unittest.main()
