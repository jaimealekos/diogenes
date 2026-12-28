"""Copias de discos: casos límite.

Carpetas temporales, sin red ni ventanas visibles. Para la interfaz se usa un `QApplication`
mínimo, como en test_backup_ui, y se parchean todos los cuadros de diálogo.
"""
from __future__ import annotations

import builtins
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from diogenes.core import backup as backup_module
from diogenes.core import db, drives, locks, mirror, mirror_job, reconnect
from diogenes.core.drives import DRIVE_REMOVABLE, Volume
from diogenes.core.library import Library
from diogenes.core.util import fmt_size
from diogenes.gui import backup_dialogs
from diogenes.gui.backup_dialogs import AssignBackupDialog, BackupSection, Candidate

T = 1_700_000_000.0
TB = 10**12


def norm(path) -> str:
    """Ruta normalizada sin el prefijo \\\\?\\."""
    text = os.path.normcase(os.path.abspath(str(path)))
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def write(path: str, data: bytes = b"", mtime: float | None = None) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(mirror.long_path(path), "wb") as f:
        f.write(data)
    if mtime is not None:
        os.utime(mirror.long_path(path), (mtime, mtime))


def read(path: str) -> bytes:
    with open(mirror.long_path(path), "rb") as f:
        return f.read()


def rels(entries) -> list[str]:
    return [e.rel for e in entries]


class Ctl:
    def __init__(self, stop: bool = False, stop_after: int | None = None):
        self.stop = stop
        self.calls = 0
        self.stop_after = stop_after

    def wait(self):
        self.calls += 1
        if self.stop_after is not None and self.calls >= self.stop_after:
            self.stop = True


class _AliasEntry:
    """Entrada de scandir con otro nombre (para simular choques o enlaces)."""

    def __init__(self, entry, name=None, *, symlink=False, junction=False):
        self._entry = entry
        self.name = entry.name if name is None else name
        self._symlink = symlink
        self._junction = junction

    def is_symlink(self):
        return self._symlink

    def is_junction(self):
        return self._junction

    def is_dir(self, *args, **kwargs):
        return self._entry.is_dir(*args, **kwargs)

    def is_file(self, *args, **kwargs):
        return self._entry.is_file(*args, **kwargs)

    def stat(self, *args, **kwargs):
        return self._entry.stat(*args, **kwargs)


class _ScandirWrapper:
    def __init__(self, real, rename):
        self._real = real
        self._rename = rename

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc):
        return self._real.__exit__(*exc)

    def __iter__(self):
        for entry in self._real:
            yield self._rename(entry)

    def close(self):
        self._real.close()


class MirrorCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        self.svol = os.path.join(self.base, "A") + "\\"
        self.dvol = os.path.join(self.base, "B") + "\\"
        os.makedirs(self.svol)
        os.makedirs(self.dvol)
        self.src = self.svol
        self.dst = self.dvol
        self.trash = os.path.join(self.dvol, ".diogenes_backup", "retirados", "2026-12-13_1830") + "\\"
        self.roots = mirror.Roots(self.svol, self.dvol)
        self.events: list[dict] = []

    def compare(self, ctl=None):
        return mirror.compare(self.src, self.dst, self.events.append, ctl or Ctl(), self.roots)

    def apply(self, plan, ctl=None):
        return mirror.apply(plan, self.src, self.dst, self.trash, self.events.append,
                            ctl or Ctl(), self.roots)

    def verify(self, ctl=None):
        return mirror.verify(self.src, self.dst, self.trash, self.events.append,
                             ctl or Ctl(), self.roots)

    def logs(self) -> list[str]:
        return [e["msg"] for e in self.events if e.get("ev") == "log"]


class MirrorJobCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name
        self.a_root = os.path.join(self.base, "A") + "\\"
        self.b_root = os.path.join(self.base, "B") + "\\"
        os.makedirs(self.a_root)
        os.makedirs(self.b_root)
        self.con = sqlite3.connect(":memory:", isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(db.CATALOG_SCHEMA)
        self.addCleanup(self.con.close)
        self.lib = Library.__new__(Library)
        self.lib.con = self.con
        did = self.con.execute(
            "INSERT INTO disks(name, serial, uuid) VALUES('Disco A', 'SERIAL-A', 'uuid-a')").lastrowid
        self.did = did
        self.bid = self.lib.add_backup(did, self.volume("uuid-b", label="Copia"), "uuid-b")
        self.volumes = [self.volume("uuid-b", label="Copia")]
        self.events: list[dict] = []
        drives.write_id_file(self.a_root, "uuid-a", "Disco A")
        self.roots = mirror.Roots(self.a_root, self.b_root)

    def volume(self, uuid: str, label: str = "Copia", root: str | None = None) -> SimpleNamespace:
        root = self.b_root if root is None else root
        return SimpleNamespace(uuid=uuid, root=root, letter=root[:2], label=label,
                               serial="SERIAL-B", fs="NTFS", model="Marca X",
                               total=10**12, free=10**12)

    def run_job(self, kind: str, root: str | None = None, ctl: Ctl | None = None,
                volumes=None) -> int:
        return mirror_job.run(kind, self.bid, self.a_root if root is None else root,
                              self.events.append, ctl or Ctl(), lib=self.lib,
                              volumes=self.volumes if volumes is None else volumes,
                              _roots=self.roots)

    def events_of(self, name: str) -> list[dict]:
        return [e for e in self.events if e.get("ev") == name]


def fake_catalog_backup(dest_root=None, keep=5):
    dest_root.mkdir(parents=True, exist_ok=True)
    return dest_root


# --------------------------------------------------------------------------- 1 y eventos
class TestPunto1Check(MirrorJobCase):
    def test_check_con_ilegible_es_pending_sin_last_sync_ni_catalogo(self):
        plan = mirror.Plan([], [], [], [], 1, 4, 1, 4, ["A:sub"])
        with mock.patch.object(mirror, "compare", return_value=plan), \
                mock.patch.object(mirror_job, "backup") as catalog:
            code = self.run_job("check")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["last_sync"])
        self.assertIn("1", row["message"])
        self.assertEqual(self.events_of("mirror")[0]["state"], "pending")
        catalog.assert_not_called()


class TestEventosShare(MirrorJobCase):
    def test_copy_emite_state_y_failed(self):
        write(os.path.join(self.a_root, "x.bin"), b"x", T)
        res = mirror.ApplyResult(0, 0, 0, [("x.bin", "error")], False)
        with mock.patch.object(mirror, "apply", return_value=res), \
                mock.patch.object(mirror_job, "backup", side_effect=fake_catalog_backup):
            code = self.run_job("copy")
        self.assertEqual(code, 0)
        ev = self.events_of("mirror")[0]
        self.assertEqual((ev["kind"], ev["state"], ev["failed"]), ("copy", "pending", 1))

    def test_verify_emite_state_y_failed(self):
        write(os.path.join(self.a_root, "f.bin"), b"AAAA", T)
        write(os.path.join(self.b_root, "f.bin"), b"AAAA", T)
        code = self.run_job("verify")
        self.assertEqual(code, 0)
        ev = self.events_of("mirror")[0]
        self.assertEqual((ev["kind"], ev["state"], ev["failed"]), ("verify", "ok", 0))


# --------------------------------------------------------------------------- 2 verify
class TestPunto2VerifyReparacion(MirrorCase):
    def test_si_falla_leer_a_al_reparar_conserva_el_viejo_de_b(self):
        write(os.path.join(self.src, "f.bin"), b"AAAA", T)
        write(os.path.join(self.dst, "f.bin"), b"BBBB", T)
        src_file = os.path.join(self.src, "f.bin")
        real_open = builtins.open
        opened = {"n": 0}

        def fake_open(path, *args, **kwargs):
            if norm(path) == norm(src_file) and "b" in str(args[0] if args else kwargs.get("mode", "r")):
                opened["n"] += 1
                if opened["n"] >= 2:
                    raise OSError("fallo al leer A para reparar")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            res = self.verify()
        self.assertEqual([rel for rel, _ in res.failed], ["f.bin"])
        self.assertEqual(res.repaired, [])
        with open(self.dst + "f.bin", "rb") as f:
            self.assertEqual(f.read(), b"BBBB")
        self.assertFalse(os.path.exists(self.trash + "f.bin"))
        self.assertEqual([n for n in os.listdir(mirror.long_path(self.dst))
                          if n.endswith(mirror.PARTIAL_SUFFIX)], [])

    def test_verify_anota_faltan_sobran_y_cambiados(self):
        os.makedirs(os.path.join(self.src, "sub"))
        os.makedirs(os.path.join(self.dst, "sub"))
        write(os.path.join(self.src, "sub", "falta.bin"), b"1", T)
        write(os.path.join(self.dst, "sub", "sobra.bin"), b"2", T)
        write(os.path.join(self.src, "sub", "cambia.bin"), b"nuevo", T)
        write(os.path.join(self.dst, "sub", "cambia.bin"), b"viejo", T + 5)
        write(os.path.join(self.src, "igual.bin"), b"igual", T)
        write(os.path.join(self.dst, "igual.bin"), b"igual", T)
        res = self.verify()
        self.assertEqual((res.missing, res.extra, res.changed), (1, 1, 1))
        self.assertEqual(res.checked, 1)


class TestPunto2VerifyJob(MirrorJobCase):
    def test_pending_con_diferencias(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        code = self.run_job("verify")
        self.assertEqual(code, 0)
        self.assertEqual(self.lib.backup(self.bid)["state"], "pending")
        self.assertEqual(self.events_of("mirror")[0]["state"], "pending")

    def test_pending_con_ilegible(self):
        res = mirror.VerifyResult(0, 0, [], [], False, unreadable=["B:sub"])
        with mock.patch.object(mirror, "verify", return_value=res):
            code = self.run_job("verify")
        self.assertEqual(code, 0)
        self.assertEqual(self.lib.backup(self.bid)["state"], "pending")
        self.assertEqual(self.events_of("mirror")[0]["state"], "pending")

    def test_pending_con_fallos(self):
        write(os.path.join(self.a_root, "f.bin"), b"AAAA", T)
        write(os.path.join(self.b_root, "f.bin"), b"BBBB", T)
        res = mirror.VerifyResult(1, 4, [], [("f.bin", "error simulado")], False)
        with mock.patch.object(mirror, "verify", return_value=res):
            self.run_job("verify")
        self.assertEqual(self.lib.backup(self.bid)["state"], "pending")
        ev = self.events_of("mirror")[0]
        self.assertEqual((ev["state"], ev["failed"]), ("pending", 1))

    def _stopped_from(self, previous, res):
        self.lib.con.execute("UPDATE backups SET state=? WHERE id=?", (previous, self.bid))
        self.lib.con.commit()
        with mock.patch.object(mirror, "verify", return_value=res):
            code = self.run_job("verify")
        self.assertEqual(code, 2)
        self.assertEqual(self.events[-1], {"ev": "stopped"})
        self.assertEqual(self.events_of("mirror")[-1]["state"], self.lib.backup(self.bid)["state"])
        return self.lib.backup(self.bid)["state"]

    def test_parada_sin_hallazgos_conserva_el_estado(self):
        for previous in ("ok", "pending"):
            with self.subTest(previous):
                res = mirror.VerifyResult(1, 4, ["f.bin"], [], True)
                self.assertEqual(self._stopped_from(previous, res), previous)

    def test_parada_con_diferencias_es_pending(self):
        res = mirror.VerifyResult(1, 4, [], [], True, missing=1)
        self.assertEqual(self._stopped_from("ok", res), "pending")


# --------------------------------------------------------------------------- 3 apply
class TestPunto3Apply(MirrorCase):
    def test_cambiado_si_falla_leer_a_conserva_la_version_vieja(self):
        write(os.path.join(self.src, "c.bin"), b"NUEVO", T)
        write(os.path.join(self.dst, "c.bin"), b"VIEJO", T + 5)
        plan = self.compare()
        self.assertEqual(rels(plan.changed), ["c.bin"])
        src_file = os.path.join(self.src, "c.bin")
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            if norm(path) == norm(src_file):
                raise OSError("fallo de lectura de A")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            res = self.apply(plan)
        self.assertEqual([rel for rel, _ in res.failed], ["c.bin"])
        self.assertEqual(read(os.path.join(self.dst, "c.bin")), b"VIEJO")
        self.assertFalse(os.path.exists(self.trash + "c.bin"))
        self.assertEqual([n for n in os.listdir(mirror.long_path(self.dst))
                          if n.endswith(mirror.PARTIAL_SUFFIX)], [])

    def test_cambiado_parcial_retirar_renombrar_y_espacio(self):
        write(os.path.join(self.src, "c.bin"), b"NUEVO", T)
        write(os.path.join(self.dst, "c.bin"), b"VIEJO", T + 5)
        plan = self.compare()
        needed = len(b"NUEVO")
        with mock.patch.object(mirror, "free_bytes", return_value=mirror.SPACE_MARGIN + needed - 1):
            with self.assertRaises(mirror.NotEnoughSpace) as ctx:
                self.apply(plan)
        self.assertEqual(ctx.exception.needed, needed)
        real_replace = os.replace
        seen: list[tuple[str, bool]] = []
        old = os.path.join(self.dst, "c.bin")
        partial = os.path.join(self.dst, mirror.PARTIAL_SUFFIX)

        def spy_replace(a, b, *args, **kwargs):
            if norm(a) == norm(old):
                seen.append(("old", os.path.exists(mirror.long_path(partial))))
            return real_replace(a, b, *args, **kwargs)

        with mock.patch.object(mirror, "free_bytes", return_value=mirror.SPACE_MARGIN + needed), \
                mock.patch("os.replace", side_effect=spy_replace):
            res = self.apply(plan)
        self.assertEqual((res.copied, res.retired), (1, 1))
        self.assertEqual(seen, [("old", True)])
        self.assertEqual(read(os.path.join(self.dst, "c.bin")), b"NUEVO")
        self.assertEqual(read(self.trash + "c.bin"), b"VIEJO")


# --------------------------------------------------------------------------- 4 copy
class TestPunto4Copy(MirrorJobCase):
    def test_copy_guarda_pending_antes_de_aplicar(self):
        write(os.path.join(self.a_root, "x.bin"), b"x", T)
        seen = {}
        real_apply = mirror.apply

        def spy(*args, **kwargs):
            seen["state"] = self.lib.backup(self.bid)["state"]
            return real_apply(*args, **kwargs)

        with mock.patch.object(mirror, "apply", side_effect=spy), \
                mock.patch.object(mirror_job, "backup", side_effect=fake_catalog_backup):
            code = self.run_job("copy")
        self.assertEqual(code, 0)
        self.assertEqual(seen["state"], "pending")
        self.assertEqual(self.lib.backup(self.bid)["state"], "ok")


# --------------------------------------------------------------------------- 5 y 6 interfaz
class _Sig:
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


class _FakeLib:
    def __init__(self, disk_row, rows=()):
        self.disk_row = disk_row
        self.rows = list(rows)
        self.added = None
        self.promoted = None
        self.offsite = None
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

    def promote_backup(self, bid, vol, new_uuid):
        self.promoted = (bid, vol, new_uuid)

    def set_closed(self, did, on):
        self.closed = (did, on)

    def set_backup_offsite(self, did, on):
        self.offsite = (did, on)

    def remove_backup(self, bid):
        self.rows = [r for r in self.rows if r["id"] != bid]


class _FakeState:
    def __init__(self, lib, letter=None):
        self.lib = lib
        self.connected_changed = _Sig()
        self.catalog_changed = _Sig()
        self.volumes = []
        self.connected: dict[int, object] = {}
        self.backups_connected: dict[int, object] = {}
        self.settings = SimpleNamespace()
        self._letter = letter
        self.polls = 0

    def letter(self, did):
        if self.connected.get(did) is not None:
            return self.connected[did].letter
        return self._letter

    def via_backup(self, _did):
        return False

    def source_root(self, _did):
        return None

    def unknown_volumes(self):
        return []

    def poll(self, force=False):
        self.polls += 1


class _FakeJobs:
    def __init__(self):
        self.finished = _Sig()
        self.added = []

    def add(self, kind, did, name, backup_id=0):
        self.added.append((kind, did, name, backup_id))
        return SimpleNamespace(state="activo")


def _disk_row(uuid="aaaa", name="A"):
    return {"id": 1, "uuid": uuid, "total_bytes": 2 * TB, "free_bytes": TB,
            "name": name, "closed": 0, "backup_offsite": ""}


def _backup_row(**kw):
    row = {"id": 5, "disk_id": 1, "label": "COPIA", "state": "ok", "mirror_dir": "",
           "trash_bytes": 0, "missing_files": 0, "missing_bytes": 0, "extra_files": 0,
           "last_check": "", "last_sync": "", "message": "", "uuid": "uuid-b"}
    row.update(kw)
    return row


def _volume(letter, *, uuid=None, serial="SER", total=2 * TB, free=2 * TB, label="COPIA"):
    return Volume(letter, label, serial, "NTFS", total, free, DRIVE_REMOVABLE, uuid=uuid)


class _GuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name

    def folder(self, name: str) -> str:
        path = os.path.join(self.base, name)
        os.makedirs(path)
        return path


class TestPunto5VolumenReleido(_GuiCase):
    def _dialog(self, state, lib):
        dlg = AssignBackupDialog(state, _FakeJobs(), 1)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        return dlg

    def test_assign_avisa_si_el_volumen_cambio_y_no_escribe_id(self):
        root = self.folder("vol")
        b = _volume(root)
        lib = _FakeLib(_disk_row(), [])
        state = _FakeState(lib)
        dlg = self._dialog(state, lib)
        dlg._candidate = Candidate(b, True, "", False)
        changed = _volume(root, serial="OTRO")
        with mock.patch.object(backup_dialogs.drives, "list_volumes", return_value=[changed]), \
                mock.patch.object(backup_dialogs.QMessageBox, "warning") as warn:
            dlg._assign("")
        warn.assert_called_once()
        self.assertIn("ya no es el elegido", warn.call_args[0][2])
        self.assertIsNone(lib.added)
        self.assertFalse(os.path.exists(os.path.join(root, drives.ID_FILE)))

    def test_promote_avisa_si_el_volumen_cambio_y_no_escribe_id(self):
        root = self.folder("vol")
        bvol = _volume(root, uuid="uuid-b")
        lib = _FakeLib(_disk_row(), [_backup_row()])
        state = _FakeState(lib)
        state.backups_connected = {5: bvol}
        section = BackupSection(state, _FakeJobs(), 1)
        section.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        changed = _volume(root, uuid="uuid-b", serial="OTRO")
        with mock.patch.object(backup_dialogs.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes), \
                mock.patch.object(backup_dialogs.drives, "list_volumes", return_value=[changed]), \
                mock.patch.object(backup_dialogs.QMessageBox, "warning") as warn:
            section._promote(_backup_row(), bvol)
        warn.assert_called_once()
        self.assertIn("ya no es el elegido", warn.call_args[0][2])
        self.assertIsNone(lib.promoted)
        self.assertFalse(os.path.exists(os.path.join(root, drives.ID_FILE)))

    def test_clon_pregunta_cual_es_el_original_y_fija_la_letra_de_a(self):
        root_a = self.folder("A")
        root_b = self.folder("B")
        a_vol = _volume(root_a, uuid="aaaa", serial="SER-A")
        b_vol = _volume(root_b, uuid="aaaa", serial="SER-B")
        lib = _FakeLib(_disk_row(uuid="aaaa"), [])
        state = _FakeState(lib, letter=b_vol.letter)   # suposición inicial: B es A
        state.volumes = [a_vol, b_vol]
        state._letter = b_vol.letter
        dlg = self._dialog(state, lib)
        dlg._candidate = Candidate(b_vol, True, "", True)

        with mock.patch.object(dlg, "_ask_original", return_value=a_vol) as ask, \
                mock.patch.object(backup_dialogs.drives, "list_volumes", return_value=[a_vol, b_vol]), \
                mock.patch.object(backup_dialogs.QMessageBox, "warning") as warn:
            dlg._assign("")
        ask.assert_called_once()
        warn.assert_not_called()
        self.assertIs(state.connected.get(1), a_vol)
        self.assertEqual(state.letter(1), a_vol.letter)
        self.assertIsNotNone(lib.added)
        self.assertIs(lib.added[1], b_vol)
        self.assertTrue(os.path.exists(os.path.join(root_b, drives.ID_FILE)))
        self.assertFalse(os.path.exists(os.path.join(root_a, drives.ID_FILE)))


class TestPunto6VaciarRetirados(_GuiCase):
    def test_avisa_si_la_copia_no_esta_ok(self):
        lib = _FakeLib(_disk_row(), [_backup_row(state="pending", trash_bytes=10)])
        state = _FakeState(lib)
        section = BackupSection(state, _FakeJobs(), 1)
        section.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        vol = _volume("H:", uuid="uuid-b")
        with mock.patch.object(backup_dialogs.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.No) as ask:
            section._action("empty_trash", _backup_row(state="pending", trash_bytes=10), vol)
        self.assertIn("única versión", ask.call_args[0][2])

    def test_no_avisa_si_la_copia_esta_ok(self):
        lib = _FakeLib(_disk_row(), [_backup_row(state="ok", trash_bytes=10)])
        state = _FakeState(lib)
        section = BackupSection(state, _FakeJobs(), 1)
        section.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        vol = _volume("H:", uuid="uuid-b")
        with mock.patch.object(backup_dialogs.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.No) as ask:
            section._action("empty_trash", _backup_row(state="ok", trash_bytes=10), vol)
        self.assertNotIn("única versión", ask.call_args[0][2])


# --------------------------------------------------------------------------- 7 rutas
class TestPunto7Rutas(MirrorCase):
    def test_long_path_prefija_tambien_las_cortas(self):
        corta = os.path.join(self.base, "a.bin")
        self.assertEqual(mirror.long_path(corta), "\\\\?\\" + corta)

    def test_nombres_con_punto_o_espacio_final_se_copian_y_verifican(self):
        names = ("termina.", "termina. ", "espacio ")
        for i, name in enumerate(names):
            write(os.path.join(self.src, name), b"x" * (i + 1), T)
        plan = self.compare()
        self.assertEqual(set(rels(plan.missing)), set(names))
        res = self.apply(plan)
        self.assertEqual(res.failed, [])
        for i, name in enumerate(names):
            self.assertEqual(read(os.path.join(self.dst, name)), b"x" * (i + 1))
        self.assertTrue(self.compare().ok)
        for name in names:
            self.addCleanup(mirror._remove_tree, os.path.join(self.src, name))
            self.addCleanup(mirror._remove_tree, os.path.join(self.dst, name))

    def test_trash_bytes_y_empty_dir_con_nombres_con_punto_o_espacio(self):
        trash = os.path.join(self.dvol, mirror_job.TRASH_DIR)
        write(os.path.join(trash, "viejo. "), b"12345")
        write(os.path.join(trash, "otro."), b"abc")
        self.assertEqual(mirror_job.trash_bytes(self.dvol), 8)
        self.assertEqual(mirror.empty_dir(trash), 8)
        self.assertEqual(os.listdir(mirror.long_path(trash)), [])


# --------------------------------------------------------------------------- 8 nombres
class TestPunto8Nombres(MirrorCase):
    def test_strasse_no_une_nombres_que_windows_distingue(self):
        write(os.path.join(self.src, "Straße.txt"), b"UNO", T)
        write(os.path.join(self.dst, "Strasse.txt"), b"UNO", T)
        plan = self.compare()
        self.assertEqual(rels(plan.missing), ["Straße.txt"])
        self.assertEqual(rels(plan.extra), ["Strasse.txt"])
        self.assertFalse(plan.ok)

    def test_si_aun_chocan_se_anota_como_fallo(self):
        write(os.path.join(self.src, "a.txt"), b"x", T)
        write(os.path.join(self.dst, "a.txt"), b"x", T)
        real_scandir = os.scandir
        raiz_a = norm(self.src)

        def fake_scandir(path=".", *args, **kwargs):
            it = real_scandir(path, *args, **kwargs)
            if norm(path) == raiz_a:
                def rename(e):
                    yield e
                    if e.name == "a.txt":
                        yield _AliasEntry(e, name="A.txt")

                class Wrapped(_ScandirWrapper):
                    def __iter__(self_inner):
                        for e in it:
                            yield from rename(e)

                return Wrapped(it, None)
            return it

        with mock.patch("os.scandir", side_effect=fake_scandir):
            plan = self.compare()
        self.assertTrue(plan.ok)
        self.assertEqual(plan.unreadable, ["A:A.txt"])
        self.assertTrue(any("chocan" in msg for msg in self.logs()))


# --------------------------------------------------------------------------- 9 enlaces
class TestPunto9Enlaces(MirrorCase):
    def test_no_entra_en_enlaces_y_los_anota_sin_impedir_ok(self):
        write(os.path.join(self.src, "enlace", "dentro.bin"), b"no", T)
        write(os.path.join(self.src, "junc", "dentro.bin"), b"no", T)
        write(os.path.join(self.src, "real.bin"), b"ok", T)
        write(os.path.join(self.dst, "real.bin"), b"ok", T)
        real_scandir = os.scandir
        raiz_a = norm(self.src)

        def fake_scandir(path=".", *args, **kwargs):
            it = real_scandir(path, *args, **kwargs)
            if norm(path) == raiz_a:
                def wrapped():
                    for e in it:
                        if e.name == "enlace":
                            yield _AliasEntry(e, symlink=True)
                        elif e.name == "junc":
                            yield _AliasEntry(e, junction=True)
                        else:
                            yield e

                class Wrapped(_ScandirWrapper):
                    def __iter__(self_inner):
                        yield from wrapped()

                return Wrapped(it, None)
            return it

        with mock.patch("os.scandir", side_effect=fake_scandir):
            plan = self.compare()
        self.assertTrue(plan.ok)
        self.assertEqual(plan.unreadable, [])
        messages = self.logs()
        self.assertTrue(any("A:enlace" in m and "enlace simbólico" in m for m in messages))
        self.assertTrue(any("A:junc" in m and "unión de carpetas" in m for m in messages))

    def test_union_de_b_sobre_carpeta_real_de_a_no_se_atraviesa_ni_da_ok(self):
        import _winapi
        fuera = os.path.join(os.path.dirname(self.dst.rstrip("\\")), "fuera")
        os.makedirs(fuera)
        write(os.path.join(self.src, "boda", "a.bin"), b"a", T)
        _winapi.CreateJunction(fuera, os.path.join(self.dst, "boda"))
        plan = self.compare()
        self.assertEqual(plan.unreadable, ["B:boda"])
        self.assertEqual((plan.missing, plan.dirs_missing), ([], []))
        self.assertEqual(os.listdir(fuera), [])


# --------------------------------------------------------------------------- 10 reconexión
class TestPunto10Reconnect(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "VOL")
        os.makedirs(self.root)
        self.events: list[dict] = []

    def test_ok_uuid_conocido_y_fallback_por_serie(self):
        dr = reconnect.DiskRoot(self.root, {"uuid": "u1", "serial": "SER1"},
                                self.events.append, Ctl())
        same = SimpleNamespace(root=self.root, serial="SER1", uuid=None, letter="H:")
        other = SimpleNamespace(root=self.root, serial="SER2", uuid=None, letter="H:")
        with mock.patch.object(reconnect.drives, "list_volumes", return_value=[other]):
            self.assertFalse(dr.ok())
        with mock.patch.object(reconnect.drives, "list_volumes", return_value=[same]):
            self.assertTrue(dr.ok())
        drives.write_id_file(self.root, "u2")
        with mock.patch.object(reconnect.drives, "list_volumes", return_value=[same]):
            self.assertFalse(dr.ok())
        drives.write_id_file(self.root, "u1")
        with mock.patch.object(reconnect.drives, "list_volumes", return_value=[other]):
            self.assertTrue(dr.ok())

    def test_wait_ignora_otro_disco_y_sigue_esperando(self):
        dr = reconnect.DiskRoot(self.root, {"uuid": "u1", "serial": "SER1"},
                                self.events.append, Ctl(), max_wait=10)
        clock = {"t": 0.0, "phase": 0}

        def fake_time():
            return clock["t"]

        def fake_sleep(sec):
            clock["t"] += sec
            if clock["phase"] == 0:
                clock["phase"] = 1

        def fake_volumes(with_bus=False):
            serial = "OTRO" if clock["phase"] == 0 else "SER1"
            return [SimpleNamespace(root=self.root + "\\", serial=serial, uuid=None, letter="H:")]

        with mock.patch.object(reconnect.drives, "list_volumes", side_effect=fake_volumes), \
                mock.patch.object(reconnect.time, "time", side_effect=fake_time), \
                mock.patch.object(reconnect.time, "sleep", side_effect=fake_sleep):
            self.assertTrue(dr.wait())
        self.assertEqual(dr.reconnects, 1)


# --------------------------------------------------------------------------- 11 escrituras atómicas
class TestPunto11EscriturasAtomicas(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name

    def test_write_id_file_fsync_y_replace_sin_temporales(self):
        calls = {"fsync": 0}
        real_fsync = os.fsync

        def spy_fsync(fd):
            calls["fsync"] += 1
            return real_fsync(fd)

        with mock.patch.object(drives.os, "fsync", side_effect=spy_fsync):
            ret = drives.write_id_file(self.base, "u1", "Disco", copy_of="p")
        self.assertEqual(ret, "u1")
        self.assertGreaterEqual(calls["fsync"], 1)
        info = drives.read_id_info(self.base)
        self.assertEqual((info["uuid"], info["copia_de"]), ("u1", "p"))
        self.assertEqual([n for n in os.listdir(self.base) if n.endswith(".tmp")], [])

    def test_write_id_file_si_falla_replace_no_deja_final_ni_temporal(self):
        with mock.patch.object(drives.os, "replace", side_effect=OSError("sin espacio")):
            ret = drives.write_id_file(self.base, "u1", "Disco")
        self.assertIsNone(ret)
        self.assertEqual(os.listdir(self.base), [])

    def test_locks_creacion_atomica_y_recupera_muerto(self):
        real_open = os.open
        flags_seen = []

        def spy_open(path, flags, *args, **kwargs):
            flags_seen.append(flags)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(locks.paths, "DATA", Path(self.base)):
            lock = locks.DiskLock(1)
            with mock.patch.object(locks.os, "open", side_effect=spy_open):
                self.assertTrue(lock.acquire())
            self.assertTrue(flags_seen and flags_seen[0] & os.O_EXCL and flags_seen[0] & os.O_CREAT)
            self.assertEqual(lock.path.read_text().strip(), str(os.getpid()))
            lock.release()

            lock.path.write_text("999999")
            with mock.patch.object(locks, "_alive", return_value=False):
                self.assertTrue(lock.acquire())
            self.assertEqual(lock.path.read_text().strip(), str(os.getpid()))
            lock.release()

            lock.path.write_text("12345")
            with mock.patch.object(locks, "_alive", side_effect=lambda pid: pid == 12345):
                self.assertFalse(lock.acquire())
            self.assertEqual(lock.path.read_text().strip(), "12345")

            lock.path.write_text("")
            self.assertTrue(lock.acquire())
            self.assertEqual(lock.path.read_text().strip(), str(os.getpid()))
            lock.release()

    def test_backup_escribe_en_temporal_y_no_cuenta_incompletas(self):
        root = Path(self.base) / "copias"
        root.mkdir()
        cat = Path(self.base) / "catalog.db"
        con = sqlite3.connect(str(cat))
        con.execute("CREATE TABLE t(x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
        con.close()
        settings = Path(self.base) / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        fake_paths = SimpleNamespace(
            ensure_dirs=lambda: None,
            BACKUPS=root,
            CATALOG_DB=cat,
            THUMBS_DB=Path(self.base) / "thumbs.db",
            VECTORS_DB=Path(self.base) / "vectors.db",
            SETTINGS=settings,
        )
        old = root / "diogenes_2020-01-01_0000"
        old.mkdir()
        (old / "viejo.txt").write_text("x", encoding="utf-8")
        incomplete = root / ".diogenes_tmp_resto"
        incomplete.mkdir()
        (incomplete / "a.tmp").write_text("x", encoding="utf-8")
        with mock.patch.object(backup_module, "paths", fake_paths):
            out = backup_module.backup(root, keep=1)
        self.assertTrue(out.is_dir())
        self.assertTrue((out / "catalog.db").exists())
        self.assertFalse(old.exists())
        self.assertTrue(incomplete.exists())
        completes = [p for p in root.iterdir() if p.is_dir() and p.name.startswith("diogenes_")]
        self.assertEqual(completes, [out])

    def test_backup_si_falla_no_deja_temporal_ni_carpeta_incompleta(self):
        root = Path(self.base) / "copias"
        root.mkdir()
        cat = Path(self.base) / "catalog.db"
        con = sqlite3.connect(str(cat))
        con.execute("CREATE TABLE t(x INTEGER)")
        con.commit()
        con.close()
        settings = Path(self.base) / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        fake_paths = SimpleNamespace(
            ensure_dirs=lambda: None,
            BACKUPS=root,
            CATALOG_DB=cat,
            THUMBS_DB=Path(self.base) / "thumbs.db",
            VECTORS_DB=Path(self.base) / "vectors.db",
            SETTINGS=settings,
        )
        with mock.patch.object(backup_module, "paths", fake_paths), \
                mock.patch.object(backup_module.shutil, "copy2", side_effect=OSError("disco lleno")):
            with self.assertRaises(OSError):
                backup_module.backup(root, keep=1)
        self.assertEqual(list(root.iterdir()), [])
        cat.write_bytes(b"esto no es una base de datos" * 200)
        with mock.patch.object(backup_module, "paths", fake_paths):
            with self.assertRaises(sqlite3.DatabaseError):
                backup_module.backup(root, keep=1)
        self.assertEqual(list(root.iterdir()), [])


# --------------------------------------------------------------------------- 12 fallos de carpeta y parciales
class TestPunto12CarpetasYParciales(MirrorCase):
    def test_carpeta_que_no_se_puede_crear_cuenta_como_fallo(self):
        os.makedirs(os.path.join(self.src, "nueva"))
        plan = self.compare()
        self.assertEqual(plan.dirs_missing, ["nueva"])
        real_makedirs = os.makedirs

        def fake_makedirs(path, *args, **kwargs):
            if str(path).endswith("nueva"):
                raise PermissionError("no se puede crear la carpeta")
            return real_makedirs(path, *args, **kwargs)

        with mock.patch.object(mirror.os, "makedirs", side_effect=fake_makedirs):
            res = self.apply(plan)
        self.assertEqual([rel for rel, _ in res.failed], ["nueva"])

    def test_parcial_con_nombre_corto_para_nombre_de_255(self):
        name = "a" * 255
        write(os.path.join(self.src, name), b"contenido", T)
        plan = self.compare()
        res = self.apply(plan)
        self.assertEqual(res.failed, [])
        self.assertEqual(read(os.path.join(self.dst, name)), b"contenido")
        self.assertTrue(self.compare().ok)

    def test_parcial_de_solo_lectura_se_quita_el_atributo(self):
        write(os.path.join(self.src, "x.bin"), b"nuevo", T)
        partial = os.path.join(self.dst, mirror.PARTIAL_SUFFIX)
        plan = self.compare()
        write(partial, b"viejo", T)
        os.chmod(mirror.long_path(partial), stat.S_IREAD)
        res = self.apply(plan)
        self.assertEqual(res.failed, [])
        self.assertEqual(read(os.path.join(self.dst, "x.bin")), b"nuevo")
        self.assertFalse(os.path.exists(mirror.long_path(partial)))


# --------------------------------------------------------------------------- 13 espacio y parada
class TestPunto13EspacioYParadas(MirrorJobCase):
    def test_sin_espacio_guarda_cifras_del_plan_y_mensaje_con_fmt_size(self):
        write(os.path.join(self.a_root, "grande.bin"), b"x" * 2048, T)
        with mock.patch.object(mirror, "free_bytes", return_value=100):
            code = self.run_job("copy")
        self.assertEqual(code, 1)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertEqual((row["missing_files"], row["missing_bytes"]), (1, 2048))
        self.assertIn(fmt_size(2048), row["message"])
        self.assertIn(fmt_size(100), row["message"])

    def test_copy_parada_no_copia_el_catalogo(self):
        write(os.path.join(self.a_root, "x.bin"), b"x", T)
        res = mirror.ApplyResult(0, 0, 0, [], True)
        with mock.patch.object(mirror, "apply", return_value=res), \
                mock.patch.object(mirror_job, "backup") as catalog:
            code = self.run_job("copy")
        self.assertEqual(code, 2)
        catalog.assert_not_called()
        self.assertEqual(self.lib.backup(self.bid)["message"], "copia parada a medias")

    def test_empty_dir_oserror_con_b_ausente_es_disklost(self):
        pap = os.path.join(self.base, "papelera")
        os.makedirs(pap)
        with mock.patch.object(mirror.os, "listdir", side_effect=OSError("sin acceso")), \
                mock.patch.object(mirror, "_volume_alive", return_value=False):
            with self.assertRaises(mirror.DiskLost) as ctx:
                mirror.empty_dir(pap)
        self.assertEqual(ctx.exception.side, "B")

    def test_crear_carpeta_interna_oserror_con_b_ausente_es_disklost(self):
        with mock.patch.object(mirror_job.os, "makedirs", side_effect=OSError("sin acceso")), \
                mock.patch.object(mirror, "_volume_alive", return_value=False), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=False):
            code = self.run_job("check")
        self.assertEqual(code, 1)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "error")
        self.assertIn("Se desconectó el disco de copia", row["message"])


if __name__ == "__main__":
    unittest.main()
