"""Pruebas del trabajo de espejo (core/mirror_job.py). Carpetas temporales, sin red."""
from __future__ import annotations

import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from diogenes.core import db, mirror, mirror_job
from diogenes.core.drives import write_id_file
from diogenes.core.library import Library

T = 1_700_000_000.0


class Ctl:
    """Control mínimo: sin pausa; puede empezar ya parado."""

    def __init__(self, stop: bool = False):
        self.stop = stop

    def wait(self):
        pass


def write(path: str, data: bytes = b"", mtime: float | None = None) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def fake_backup(dest_root=None, keep=5):
    """Sustituye a la copia real del catálogo: solo crea la carpeta de destino."""
    dest_root.mkdir(parents=True, exist_ok=True)
    return dest_root


class MirrorJobCase(unittest.TestCase):
    """Dos «volúmenes» temporales, un catálogo en memoria y un Library sobre él."""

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
        write_id_file(self.a_root, "uuid-a", "Disco A")
        self.roots = mirror.Roots(self.a_root, self.b_root)

    def volume(self, uuid: str, label: str = "Copia", root: str | None = None) -> SimpleNamespace:
        root = self.b_root if root is None else root
        return SimpleNamespace(uuid=uuid, root=root, letter=root[:2], label=label,
                               serial="SERIAL-B", fs="NTFS", model="Marca X",
                               total=10**12, free=10**12)

    def a_volume(self) -> SimpleNamespace:
        return self.volume("uuid-a", label="Disco A", root=self.a_root)

    def run_job(self, kind: str, root: str | None = None, ctl: Ctl | None = None,
                volumes=None) -> int:
        return mirror_job.run(kind, self.bid, self.a_root if root is None else root,
                              self.events.append, ctl or Ctl(), lib=self.lib,
                              volumes=self.volumes if volumes is None else volumes,
                              _roots=self.roots)

    def backup_dir(self) -> str:
        return os.path.join(self.b_root, mirror_job.BACKUP_DIR)

    def events_of(self, name: str) -> list[dict]:
        return [e for e in self.events if e.get("ev") == name]


class TestInterfaz(MirrorJobCase):
    def test_constantes(self):
        self.assertEqual(mirror_job.KINDS, ("check", "copy", "verify", "empty-trash"))
        self.assertEqual(mirror_job.BACKUP_DIR, ".diogenes_backup")
        self.assertEqual(mirror_job.TRASH_DIR, ".diogenes_backup\\retirados")
        self.assertEqual(mirror_job.CATALOG_DIR, ".diogenes_backup\\catalogo")
        self.assertEqual(mirror_job.LOG_FILE, ".diogenes_backup\\registro.txt")
        self.assertEqual(mirror_job.CATALOG_KEEP, 3)
        self.assertEqual(mirror_job.MAX_RESTARTS, 5)

    def test_find_backup_root(self):
        row = self.lib.backup(self.bid)
        self.assertEqual(mirror_job.find_backup_root(row, self.volumes), self.b_root)
        self.assertIsNone(mirror_job.find_backup_root(row, []))
        self.assertIsNone(mirror_job.find_backup_root(row, [self.volume("otro-uuid")]))

    def test_trash_bytes(self):
        self.assertEqual(mirror_job.trash_bytes(self.b_root), 0)
        trash = os.path.join(self.b_root, mirror_job.TRASH_DIR)
        write(os.path.join(trash, "a.bin"), b"x" * 3)
        write(os.path.join(trash, "sub", "b.bin"), b"y" * 7)
        self.assertEqual(mirror_job.trash_bytes(self.b_root), 10)

    def test_trash_bytes_con_b_desconectada(self):
        with mock.patch.object(mirror_job.os, "walk", side_effect=OSError("sin acceso")), \
                mock.patch.object(mirror, "_volume_alive", return_value=False):
            with self.assertRaises(mirror.DiskLost) as ctx:
                mirror_job.trash_bytes(self.b_root)
        self.assertEqual(ctx.exception.side, "B")


class TestCheck(MirrorJobCase):
    def test_check_con_b_identico(self):
        for rel, data in (("a.bin", b"uno"), ("sub\\b.bin", b"dosdos")):
            write(os.path.join(self.a_root, rel), data, T)
            write(os.path.join(self.b_root, rel), data, T)
        with mock.patch.object(mirror_job, "backup", side_effect=fake_backup):
            code = self.run_job("check")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "ok")
        self.assertTrue(row["last_check"])
        self.assertTrue(row["last_sync"])
        self.assertEqual(row["missing_files"], 0)
        self.assertEqual(len(self.events_of("mirror")), 1)
        self.assertEqual(self.events_of("mirror")[0]["kind"], "check")

    def test_check_con_dos_faltantes(self):
        write(os.path.join(self.a_root, "a.bin"), b"1234", T)
        write(os.path.join(self.a_root, "b.bin"), b"567890", T)
        code = self.run_job("check")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["missing_files"], 2)
        self.assertEqual(row["missing_bytes"], 10)
        self.assertIsNone(row["last_sync"])
        self.assertEqual(os.listdir(self.b_root), [mirror_job.BACKUP_DIR])
        self.assertFalse(os.path.exists(os.path.join(self.b_root, "a.bin")))
        self.assertFalse(os.path.exists(os.path.join(self.b_root, "b.bin")))


class TestCopy(MirrorJobCase):
    def test_copy_espeja_registra_y_copia_catalogo(self):
        write(os.path.join(self.a_root, "x.bin"), b"xxx", T)
        write(os.path.join(self.a_root, "sub", "y.bin"), b"yyyy", T)
        calls: list[tuple] = []

        def record(dest_root=None, keep=5):
            calls.append((dest_root, keep))
            return fake_backup(dest_root, keep)

        with mock.patch.object(mirror_job, "backup", side_effect=record):
            code = self.run_job("copy")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertEqual((row["state"], row["missing_files"], row["missing_bytes"]), ("ok", 0, 0))
        self.assertTrue(row["last_sync"])
        for rel, data in (("x.bin", b"xxx"), ("sub\\y.bin", b"yyyy")):
            with open(os.path.join(self.b_root, rel), "rb") as f:
                self.assertEqual(f.read(), data, rel)
        log = os.path.join(self.b_root, mirror_job.LOG_FILE)
        with open(log, "r", encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        self.assertEqual(len(calls), 1)
        dest, keep = calls[0]
        self.assertEqual(dest, Path(self.b_root) / mirror_job.CATALOG_DIR)
        self.assertEqual(keep, mirror_job.CATALOG_KEEP)

    def test_copy_sin_espacio(self):
        write(os.path.join(self.a_root, "grande.bin"), b"x" * 10, T)
        with mock.patch.object(mirror, "free_bytes", return_value=10):
            code = self.run_job("copy")
        self.assertEqual(code, 1)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertIn("Falta espacio", row["message"])
        errors = self.events_of("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("Falta espacio", errors[0]["msg"])
        self.assertFalse(os.path.exists(os.path.join(self.b_root, "grande.bin")))

    def test_copy_con_ficheros_fallidos(self):
        write(os.path.join(self.a_root, "x.bin"), b"x", T)
        res = mirror.ApplyResult(0, 0, 0, [("x.bin", "error simulado")], False)
        with mock.patch.object(mirror, "apply", return_value=res), \
                mock.patch.object(mirror_job, "backup", side_effect=fake_backup):
            code = self.run_job("copy")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["missing_files"], 1)
        self.assertIn("1 ficheros no se pudieron copiar: x.bin", row["message"])
        self.assertEqual(self.events_of("mirror")[0]["failed"], 1)
        self.assertIn({"ev": "log", "msg": "x.bin: error simulado"}, self.events)

    def test_copy_compare_parado_no_guarda(self):
        plan = mirror.Plan([], [], [], [], 0, 0, 0, 0, [], stopped=True)
        with mock.patch.object(mirror, "compare", return_value=plan):
            code = self.run_job("copy")
        self.assertEqual(code, 2)
        row = self.lib.backup(self.bid)
        self.assertEqual((row["state"], row["last_check"]), ("", None))
        self.assertEqual(self.events[-1], {"ev": "stopped"})

    def test_copy_parada_a_mitad(self):
        write(os.path.join(self.a_root, "x.bin"), b"x", T)
        ctl = Ctl()

        def apply_stop(*args, **kwargs):
            ctl.stop = True
            return mirror.ApplyResult(0, 0, 0, [], True)

        with mock.patch.object(mirror, "apply", side_effect=apply_stop), \
                mock.patch.object(mirror_job, "backup", side_effect=fake_backup):
            code = self.run_job("copy", ctl=ctl)
        self.assertEqual(code, 2)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["message"], "copia parada a medias")
        self.assertEqual(self.events[-1], {"ev": "stopped"})


class TestVerify(MirrorJobCase):
    def test_verify_repara_y_avisa(self):
        write(os.path.join(self.a_root, "f.bin"), b"AAAA", T)
        write(os.path.join(self.b_root, "f.bin"), b"BBBB", T)
        code = self.run_job("verify")
        self.assertEqual(code, 0)
        row = self.lib.backup(self.bid)
        self.assertIn("1 ficheros comprobados, 1 reparados", row["message"])
        self.assertTrue(row["last_check"])
        with open(os.path.join(self.b_root, "f.bin"), "rb") as f:
            self.assertEqual(f.read(), b"AAAA")
        self.assertEqual(self.events_of("mirror")[0]["kind"], "verify")


class TestErrores(MirrorJobCase):
    def test_b_no_conectado(self):
        code = self.run_job("check", volumes=[])
        self.assertEqual(code, 1)
        self.assertEqual(self.lib.backup(self.bid)["state"], "")
        errors = self.events_of("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("No se encuentra el disco de copia", errors[0]["msg"])

    def test_a_no_es_el_disco(self):
        write_id_file(self.a_root, "otro-uuid", "Otro disco")
        code = self.run_job("check")
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.backup_dir()))
        errors = self.events_of("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("no es el disco Disco A", errors[0]["msg"])

    def test_b_con_otro_uuid_no_se_toca(self):
        write_id_file(self.b_root, "otro-uuid", "Otro disco")
        code = self.run_job("check")
        self.assertEqual(code, 1)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "error")
        self.assertIn("no volvió", row["message"])
        self.assertEqual(os.listdir(self.b_root), [".diogenes_id"])

    def test_discos_iguales(self):
        code = self.run_job("check", root=self.b_root)
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.backup_dir()))
        self.assertIn("no pueden ser el mismo", self.events_of("error")[0]["msg"])


class TestEmptyTrash(MirrorJobCase):
    def test_vaciar_retirados(self):
        trash = os.path.join(self.b_root, mirror_job.TRASH_DIR)
        write(os.path.join(trash, "viejo.bin"), b"x" * 5)
        self.lib.update_backup(self.bid, trash_bytes=123)
        code = self.run_job("empty-trash", root="")
        self.assertEqual(code, 0)
        self.assertEqual(os.listdir(trash), [])
        self.assertEqual(self.lib.backup(self.bid)["trash_bytes"], 0)
        self.assertEqual(self.events_of("mirror")[0]["kind"], "empty-trash")


class TestDesconexion(MirrorJobCase):
    def test_disk_lost_reintenta_y_termina(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        real_compare = mirror.compare
        calls = {"n": 0}

        def fake_compare(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise mirror.DiskLost("B")
            return real_compare(*args, **kwargs)

        with mock.patch.object(mirror, "compare", side_effect=fake_compare), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=True), \
                mock.patch.object(mirror_job.drives, "list_volumes", return_value=self.volumes), \
                mock.patch.object(mirror_job, "backup", side_effect=fake_backup):
            code = self.run_job("check")
        self.assertEqual(code, 0)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(self.events_of("done")), 1)
        self.assertTrue(self.lib.backup(self.bid)["last_check"])

    def test_disk_lost_a_reintenta(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        real_compare = mirror.compare
        calls = {"n": 0}

        def fake_compare(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise mirror.DiskLost("A")
            return real_compare(*args, **kwargs)

        with mock.patch.object(mirror, "compare", side_effect=fake_compare), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=True), \
                mock.patch.object(mirror_job.drives, "list_volumes",
                                  return_value=[self.a_volume()] + self.volumes):
            code = self.run_job("check")
        self.assertEqual(code, 0)
        self.assertEqual(calls["n"], 2)

    def test_disk_lost_relocaliza_b_en_otra_letra(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        b2 = os.path.join(self.base, "B2") + "\\"
        os.makedirs(b2)
        write_id_file(b2, "uuid-b", "Copia")
        real_compare = mirror.compare
        calls = {"n": 0}

        def fake_compare(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise mirror.DiskLost("B")
            return real_compare(*args, **kwargs)

        with mock.patch.object(mirror, "compare", side_effect=fake_compare), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=True), \
                mock.patch.object(mirror_job.drives, "list_volumes",
                                  return_value=[self.volume("uuid-b", root=b2)]):
            code = self.run_job("check")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isdir(os.path.join(b2, mirror_job.BACKUP_DIR)))

    def test_disk_lost_sin_vuelta(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        with mock.patch.object(mirror, "compare", side_effect=mirror.DiskLost("B")), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=False):
            code = self.run_job("check")
        self.assertEqual(code, 1)
        row = self.lib.backup(self.bid)
        self.assertEqual(row["state"], "error")
        self.assertIn("no volvió", row["message"])

    def test_max_restarts(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        calls = {"n": 0}

        def fake_compare(*args, **kwargs):
            calls["n"] += 1
            raise mirror.DiskLost("B")

        with mock.patch.object(mirror, "compare", side_effect=fake_compare), \
                mock.patch.object(mirror_job.DiskRoot, "wait", return_value=True), \
                mock.patch.object(mirror_job.drives, "list_volumes", return_value=self.volumes):
            code = self.run_job("check")
        self.assertEqual(code, 1)
        self.assertEqual(calls["n"], mirror_job.MAX_RESTARTS + 1)
        self.assertEqual(self.lib.backup(self.bid)["state"], "error")

    def test_stop_durante_la_espera(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        ctl = Ctl()

        def wait_stop():
            ctl.stop = True
            return False

        with mock.patch.object(mirror, "compare", side_effect=mirror.DiskLost("B")), \
                mock.patch.object(mirror_job.DiskRoot, "wait", side_effect=wait_stop):
            code = self.run_job("check", ctl=ctl)
        self.assertEqual(code, 2)
        self.assertEqual(self.events[-1], {"ev": "stopped"})
        self.assertEqual(self.lib.backup(self.bid)["state"], "")


class TestParada(MirrorJobCase):
    def test_stop_devuelve_dos(self):
        write(os.path.join(self.a_root, "a.bin"), b"x", T)
        code = self.run_job("check", ctl=Ctl(stop=True))
        self.assertEqual(code, 2)
        self.assertEqual(self.events[-1], {"ev": "stopped"})


if __name__ == "__main__":
    unittest.main()
