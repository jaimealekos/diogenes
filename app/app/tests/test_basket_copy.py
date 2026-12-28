"""Copia de cestas: plan sin escribir y ejecución que nunca pisa un fichero existente."""
from __future__ import annotations

import errno
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from diogenes.core import basket_copy
from diogenes.core.basket_copy import Item, plan, run


class BasketCopyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.src_root = self.base / "src"
        self.dest = self.base / "dest"
        self.src_root.mkdir()

    def write(self, rel: str, data: bytes = b"data", mtime: float | None = None) -> str:
        path = self.src_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return str(path)

    def item(self, rel: str, disk: str = "Disco:1", root: str | None = None) -> Item:
        return Item(str(self.src_root / rel), disk, rel, root if root is not None else str(self.src_root))

    def files(self, root: Path) -> list[str]:
        if not root.exists():
            return []
        return sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file())

    def test_conserva_disco_saneado_y_auxiliar_junto_al_clip(self):
        self.write(r"Rodaje\a.mov", b"video", mtime=1_700_000_000)
        self.write(r"Rodaje\a.mov.smi", b"aux", mtime=1_700_000_000)
        p = plan([self.item(r"Rodaje\a.mov"), self.item(r"Rodaje\a.mov.smi")], str(self.dest))
        r = run(p)
        self.assertEqual((r.copied, r.skipped, r.renamed, r.failed, r.cancelled), (2, 0, 0, [], False))
        self.assertEqual(self.files(self.dest), ["Disco_1/Rodaje/a.mov", "Disco_1/Rodaje/a.mov.smi"])
        self.assertEqual((self.dest / "Disco_1/Rodaje/a.mov").read_bytes(), b"video")
        self.assertEqual((self.dest / "Disco_1/Rodaje/a.mov.smi").read_bytes(), b"aux")
        self.assertAlmostEqual(os.path.getmtime(self.dest / "Disco_1/Rodaje/a.mov"), 1_700_000_000, delta=2)

    def test_existente_con_mismo_tamano_y_fecha_se_omite(self):
        self.write(r"c\a.mov", b"igual", mtime=1_700_000_000)
        first = run(plan([self.item(r"c\a.mov")], str(self.dest)))
        self.assertEqual(first.copied, 1)
        second = run(plan([self.item(r"c\a.mov")], str(self.dest)))
        self.assertEqual((second.copied, second.skipped, second.renamed, second.failed), (0, 1, 0, []))
        self.assertEqual(self.files(self.dest), ["Disco_1/c/a.mov"])

    def test_existente_distinto_se_copia_con_dos_y_nunca_se_pisa(self):
        self.write(r"c\a.mov", b"NUEVO", mtime=1_700_000_000)
        target = self.dest / "Disco_1/c/a.mov"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"VIEJO")
        os.utime(target, (1_600_000_000, 1_600_000_000))
        second = self.dest / "Disco_1/c/a (2).mov"
        second.write_bytes(b"OTRO")
        os.utime(second, (1_600_000_000, 1_600_000_000))
        r = run(plan([self.item(r"c\a.mov")], str(self.dest)))
        self.assertEqual((r.copied, r.skipped, r.renamed, r.failed), (0, 0, 1, []))
        self.assertEqual(target.read_bytes(), b"VIEJO")
        self.assertEqual(second.read_bytes(), b"OTRO")
        self.assertEqual((self.dest / "Disco_1/c/a (3).mov").read_bytes(), b"NUEVO")

    def test_repetir_la_copia_no_crea_otro_duplicado(self):
        self.write(r"c\a.mov", b"NUEVO", mtime=1_700_000_000)
        target = self.dest / "Disco_1/c/a.mov"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"VIEJO")
        self.assertEqual(run(plan([self.item(r"c\a.mov")], str(self.dest))).renamed, 1)
        again = run(plan([self.item(r"c\a.mov")], str(self.dest)))
        self.assertEqual((again.renamed, again.skipped), (0, 1))
        self.assertEqual(self.files(self.dest), ["Disco_1/c/a (2).mov", "Disco_1/c/a.mov"])

    def test_destino_dentro_del_disco_de_origen_se_rechaza(self):
        self.write("a.mov")
        with self.assertRaises(ValueError):
            plan([self.item("a.mov")], str(self.src_root / "salida"))
        with self.assertRaises(ValueError):
            plan([self.item("a.mov")], str(self.src_root))

    def test_cancelar_borra_el_parcial_y_no_deja_el_destino(self):
        self.write("a.mov", b"0123456789")
        p = plan([self.item("a.mov")], str(self.dest))
        calls = {"n": 0}

        def progress(*_args):
            calls["n"] += 1

        def cancelled():
            return calls["n"] >= 2

        old_chunk = basket_copy.CHUNK
        basket_copy.CHUNK = 4
        self.addCleanup(setattr, basket_copy, "CHUNK", old_chunk)
        r = run(p, progress, cancelled)
        self.assertTrue(r.cancelled)
        self.assertEqual((r.copied, r.renamed, r.failed), (0, 0, []))
        self.assertEqual(self.files(self.dest), [])
        self.assertEqual([p for p in self.dest.rglob("*") if p.name.endswith(".parcial")], [])

    def test_fallo_borra_el_parcial_y_sigue_con_los_demas(self):
        self.write("a.mov", b"aaa")
        self.write("b.mov", b"bbb")
        p = plan([self.item("a.mov"), self.item("b.mov")], str(self.dest))
        real_copystat = shutil.copystat
        count = {"n": 0}

        def flaky(src, dst):
            count["n"] += 1
            if count["n"] == 1:
                raise OSError("no se pueden copiar las fechas")
            return real_copystat(src, dst)

        with mock.patch.object(basket_copy.shutil, "copystat", side_effect=flaky):
            r = run(p)
        self.assertEqual((r.copied, r.renamed, len(r.failed)), (1, 0, 1))
        self.assertIn("a.mov", r.failed[0][0])
        self.assertEqual(self.files(self.dest), ["Disco_1/b.mov"])
        self.assertEqual([p for p in self.dest.rglob("*") if p.name.endswith(".parcial")], [])

    def test_disco_lleno_para_y_borra_el_parcial(self):
        self.write("a.mov", b"aaa")
        self.write("b.mov", b"bbb")
        p = plan([self.item("a.mov"), self.item("b.mov")], str(self.dest))
        with mock.patch.object(basket_copy.os, "write",
                               side_effect=OSError(errno.ENOSPC, "No queda espacio en el disco")):
            r = run(p)
        self.assertEqual((r.copied, r.renamed, len(r.failed)), (0, 0, 1))
        self.assertIn("lleno", r.failed[0][1].lower())
        self.assertEqual(self.files(self.dest), [])
        self.assertEqual([p for p in self.dest.rglob("*") if p.name.endswith(".parcial")], [])

    @unittest.skipUnless(os.name == "nt", "prefijo \\\\?\\ solo en Windows")
    def test_ruta_larga_con_prefijo(self):
        self.write("a.mov", b"larga")
        long_dest = self.base.joinpath(*(["carpeta" * 8] * 6))
        p = plan([self.item("a.mov")], str(long_dest))
        r = run(p)
        self.assertEqual((r.copied, r.failed), (1, []))
        out = str(long_dest / "Disco_1" / "a.mov")
        prefixed = basket_copy.long_path(out)
        self.assertTrue(prefixed.startswith("\\\\?\\"))
        self.assertTrue(os.path.exists(prefixed))
        self.assertGreater(len(out), 260)


if __name__ == "__main__":
    unittest.main()
