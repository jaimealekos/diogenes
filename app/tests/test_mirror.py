"""Pruebas del espejo de discos (core/mirror.py). Carpetas temporales, sin red."""
from __future__ import annotations

import builtins
import os
import stat
import tempfile
import unittest
from unittest import mock

from diogenes.core import mirror

T = 1_700_000_000.0


class Ctl:
    """Control mínimo: sin pausa; opcionalmente pone stop tras N llamadas a wait()."""

    def __init__(self, stop_after: int | None = None):
        self.stop = False
        self.calls = 0
        self.stop_after = stop_after

    def wait(self):
        self.calls += 1
        if self.stop_after is not None and self.calls >= self.stop_after:
            self.stop = True


def write(path: str, data: bytes = b"", mtime: float | None = None) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def rels(entries) -> list[str]:
    return [e.rel for e in entries]


class _BrokenEntry:
    """Entrada de scandir cuyo stat() falla (fichero ilegible)."""

    def __init__(self, entry):
        self.name = entry.name
        self.path = entry.path
        self._entry = entry

    def is_dir(self, *args, **kwargs):
        return self._entry.is_dir(*args, **kwargs)

    def is_file(self, *args, **kwargs):
        return self._entry.is_file(*args, **kwargs)

    def stat(self, *args, **kwargs):
        raise OSError("no se pudo leer el fichero")


class _Scandir:
    """Sustituto de os.scandir que envuelve una entrada concreta para que falle su stat."""

    def __init__(self, real, broken_name: str):
        self._real = real
        self._broken_name = broken_name

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *exc):
        return self._real.__exit__(*exc)

    def __iter__(self):
        for entry in self._real:
            if entry.name == self._broken_name:
                yield _BrokenEntry(entry)
            else:
                yield entry

    def close(self):
        self._real.close()


class MirrorCase(unittest.TestCase):
    """Dos «volúmenes» temporales y un control sin pausa."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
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

    def compare(self):
        return mirror.compare(self.src, self.dst, self.events.append, Ctl(), self.roots)

    def apply(self, plan, ctl=None):
        return mirror.apply(plan, self.src, self.dst, self.trash, self.events.append,
                            ctl or Ctl(), self.roots)

    def verify(self):
        return mirror.verify(self.src, self.dst, self.trash, self.events.append, Ctl(), self.roots)


class TestInterfaz(MirrorCase):
    def test_constantes_y_estructuras(self):
        self.assertEqual(mirror.MTIME_TOLERANCE, 2.0)
        self.assertEqual(mirror.CHUNK, 8 * 1024 * 1024)
        self.assertEqual(mirror.SPACE_MARGIN, 256 * 1024**2)
        self.assertEqual(mirror.PARTIAL_SUFFIX, ".diogenes_parcial")
        plan = mirror.Plan([], [], [], [], 0, 0, 0, 0, [])
        self.assertTrue(plan.ok)
        self.assertEqual(plan.copy_bytes, 0)
        err = mirror.NotEnoughSpace(10, 5)
        self.assertEqual((err.needed, err.free), (10, 5))
        self.assertIn("Falta espacio", str(err))
        self.assertEqual(mirror.DiskLost("B").side, "B")
        self.assertIn("disco B", str(mirror.DiskLost("B")))

    def test_falta_el_disco_al_empezar(self):
        self.src = os.path.join(self.base, "no_existe") + "\\"
        with self.assertRaises(FileNotFoundError) as ctx:
            self.compare()
        self.assertIn("disco A", str(ctx.exception))


class TestCompare(MirrorCase):
    def test_arboles_identicos(self):
        for rel, data in (("a.txt", b"uno"), ("sub\\b.bin", b"dosdos")):
            write(os.path.join(self.src, rel), data, T)
            write(os.path.join(self.dst, rel), data, T)
        plan = self.compare()
        self.assertTrue(plan.ok)
        self.assertEqual(plan.same, 2)
        self.assertEqual(plan.src_files, 2)
        self.assertEqual(plan.src_bytes, 9)
        self.assertEqual(plan.copy_bytes, 0)

    def test_missing_extra_changed_y_tolerancia(self):
        write(os.path.join(self.src, "solo_src.bin"), b"x" * 10, T)
        write(os.path.join(self.dst, "solo_dst.bin"), b"x" * 10, T)
        write(os.path.join(self.src, "tam.bin"), b"x" * 10, T)
        write(os.path.join(self.dst, "tam.bin"), b"x" * 20, T)
        write(os.path.join(self.src, "fecha15.bin"), b"y" * 10, T)
        write(os.path.join(self.dst, "fecha15.bin"), b"y" * 10, T + 1.5)
        write(os.path.join(self.src, "fecha3.bin"), b"z" * 10, T)
        write(os.path.join(self.dst, "fecha3.bin"), b"z" * 10, T + 3.0)
        plan = self.compare()
        self.assertEqual(rels(plan.missing), ["solo_src.bin"])
        self.assertEqual(rels(plan.extra), ["solo_dst.bin"])
        self.assertEqual(rels(plan.changed), ["fecha3.bin", "tam.bin"])
        self.assertEqual(plan.same, 1)
        self.assertFalse(plan.ok)

    def test_no_distingue_mayusculas(self):
        write(os.path.join(self.src, "Foto.JPG"), b"abc", T)
        write(os.path.join(self.dst, "foto.jpg"), b"abc", T)
        plan = self.compare()
        self.assertEqual(plan.same, 1)
        self.assertTrue(plan.ok)

    def test_exclusiones_de_la_raiz_del_volumen(self):
        write(os.path.join(self.dvol, ".diogenes_id"), b"id", T)
        write(os.path.join(self.dvol, ".diogenes_backup", "viejo.bin"), b"v", T)
        write(os.path.join(self.dvol, "sub", ".diogenes_id"), b"id2", T)
        write(os.path.join(self.dvol, "System Volume Information", "x.bin"), b"s", T)
        write(os.path.join(self.src, "System Volume Information", "y.bin"), b"s", T)
        write(os.path.join(self.src, "$RECYCLE.BIN", "z.bin"), b"s", T)
        write(os.path.join(self.src, "bueno.bin"), b"b", T)
        write(os.path.join(self.dst, "bueno.bin"), b"b", T)
        plan = self.compare()
        self.assertEqual(rels(plan.extra), ["sub\\.diogenes_id"])
        self.assertEqual(plan.src_files, 1)
        self.assertEqual(plan.same, 1)

    def test_parcial_en_dst_se_borra_y_el_fichero_sale_missing(self):
        write(os.path.join(self.src, "X.bin"), b"x" * 10, T)
        write(os.path.join(self.dst, "X.bin.diogenes_parcial"), b"x" * 10, T)
        plan = self.compare()
        self.assertEqual(rels(plan.missing), ["X.bin"])
        self.assertFalse(os.path.exists(os.path.join(self.dst, "X.bin.diogenes_parcial")))

    def test_carpetas_que_faltan(self):
        os.makedirs(os.path.join(self.src, "sub", "hondo"))
        plan = self.compare()
        self.assertEqual(plan.dirs_missing, ["sub", "sub\\hondo"])

    def test_carpeta_ilegible_en_el_origen_no_marca_extra(self):
        write(os.path.join(self.src, "sub", "a.bin"), b"x", T)
        write(os.path.join(self.dst, "sub", "a.bin"), b"x", T)
        real_scandir = os.scandir
        bloqueada = os.path.normcase(os.path.abspath(os.path.join(self.src, "sub")))

        def fake_scandir(path=".", *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))) == bloqueada:
                raise PermissionError("sin permisos")
            return real_scandir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=fake_scandir):
            plan = self.compare()
        self.assertEqual(plan.unreadable, ["A:sub"])
        self.assertEqual(plan.extra, [])

    def test_carpeta_ilegible_en_la_copia_no_marca_missing(self):
        write(os.path.join(self.src, "sub", "a.bin"), b"x", T)
        write(os.path.join(self.dst, "sub", "a.bin"), b"x", T)
        real_scandir = os.scandir
        bloqueada = os.path.normcase(os.path.abspath(os.path.join(self.dst, "sub")))

        def fake_scandir(path=".", *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))) == bloqueada:
                raise PermissionError("sin permisos")
            return real_scandir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=fake_scandir):
            plan = self.compare()
        self.assertEqual(plan.unreadable, ["B:sub"])
        self.assertEqual(plan.missing, [])

    def test_disco_perdido_al_listar(self):
        self.src = os.path.join(self.svol, "Rodajes") + "\\"
        os.makedirs(self.src)
        real_scandir = os.scandir
        real_isdir = os.path.isdir
        src_root = os.path.normcase(os.path.abspath(self.src))
        svol = os.path.normcase(os.path.abspath(self.svol)).rstrip("\\")

        def fake_scandir(path=".", *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))) == src_root:
                raise OSError("el disco se fue")
            return real_scandir(path, *args, **kwargs)

        def fake_isdir(path, *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))).rstrip("\\") == svol:
                return False
            return real_isdir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=fake_scandir), \
                mock.patch("os.path.isdir", side_effect=fake_isdir):
            with self.assertRaises(mirror.DiskLost) as ctx:
                self.compare()
        self.assertEqual(ctx.exception.side, "A")

    def test_fichero_ilegible_en_a_no_sale_extra_ni_se_retira(self):
        write(os.path.join(self.src, "ilegible.bin"), b"x", T)
        write(os.path.join(self.dst, "ilegible.bin"), b"x", T)
        write(os.path.join(self.src, "sano.bin"), b"y", T)
        write(os.path.join(self.dst, "sano.bin"), b"y", T)
        real_scandir = os.scandir
        raiz_a = os.path.normcase(os.path.abspath(self.src))

        def fake_scandir(path=".", *args, **kwargs):
            it = real_scandir(path, *args, **kwargs)
            if os.path.normcase(os.path.abspath(str(path))) == raiz_a:
                return _Scandir(it, "ilegible.bin")
            return it

        with mock.patch("os.scandir", side_effect=fake_scandir):
            plan = self.compare()
        self.assertEqual(plan.unreadable, ["A:ilegible.bin"])
        self.assertEqual(plan.extra, [])
        self.assertEqual(plan.same, 1)
        self.apply(plan)
        self.assertTrue(os.path.exists(os.path.join(self.dst, "ilegible.bin")))
        self.assertFalse(os.path.exists(self.trash + "ilegible.bin"))

    def test_id_en_la_raiz_de_una_copia_en_subcarpeta_es_extra(self):
        self.dst = os.path.join(self.dvol, "Rodajes") + "\\"
        os.makedirs(self.dst)
        write(os.path.join(self.dst, ".diogenes_id"), b"id", T)
        plan = self.compare()
        self.assertEqual(rels(plan.extra), [".diogenes_id"])
        self.assertFalse(plan.ok)

    def test_parada_al_escanear_devuelve_plan_vacio(self):
        write(os.path.join(self.src, "a.bin"), b"x", T)
        plan = mirror.compare(self.src, self.dst, self.events.append, Ctl(stop_after=1), self.roots)
        self.assertTrue(plan.stopped)
        self.assertEqual(plan.missing, [])


class TestApply(MirrorCase):
    def test_espeja_conserva_origen_y_llena_la_papelera(self):
        write(os.path.join(self.src, "igual.bin"), b"igual", T)
        write(os.path.join(self.dst, "igual.bin"), b"igual", T)
        write(os.path.join(self.src, "nuevo.bin"), b"nuevo!", T)
        write(os.path.join(self.dst, "sobra.bin"), b"viejo", T)
        write(os.path.join(self.src, "cambia.bin"), b"nuevo contenido", T)
        write(os.path.join(self.dst, "cambia.bin"), b"viejo", T + 1)
        before = {rel: os.stat(os.path.join(self.src, rel)).st_mtime
                  for rel in ("igual.bin", "nuevo.bin", "cambia.bin")}
        plan = self.compare()
        res = self.apply(plan)
        self.assertEqual(res.failed, [])
        self.assertFalse(res.stopped)
        self.assertEqual(res.copied, 2)
        self.assertEqual(res.retired, 2)
        self.assertTrue(self.compare().ok)
        for rel, mtime in before.items():
            self.assertAlmostEqual(os.stat(os.path.join(self.src, rel)).st_mtime, mtime, places=3)
        with open(os.path.join(self.dst, "cambia.bin"), "rb") as f:
            self.assertEqual(f.read(), b"nuevo contenido")
        for rel, data in (("igual.bin", b"igual"), ("nuevo.bin", b"nuevo!"),
                          ("cambia.bin", b"nuevo contenido")):
            with open(os.path.join(self.src, rel), "rb") as f:
                self.assertEqual(f.read(), data, rel)
        with open(self.trash + "sobra.bin", "rb") as f:
            self.assertEqual(f.read(), b"viejo")
        with open(self.trash + "cambia.bin", "rb") as f:
            self.assertEqual(f.read(), b"viejo")

    def test_carpeta_vacia_se_crea_y_carpeta_sobrante_se_borra(self):
        os.makedirs(os.path.join(self.src, "vacia"))
        write(os.path.join(self.dst, "temporal", "solo_aqui.bin"), b"x", T)
        plan = self.compare()
        self.assertEqual(plan.dirs_missing, ["vacia"])
        self.apply(plan)
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "vacia")))
        self.assertFalse(os.path.exists(os.path.join(self.dst, "temporal")))

    def test_la_papelera_no_pisa_lo_ya_retirado(self):
        write(os.path.join(self.dst, "sobra.bin"), b"nuevo", T)
        write(self.trash + "sobra.bin", b"antiguo", T)
        plan = self.compare()
        res = self.apply(plan)
        self.assertEqual(res.retired, 1)
        with open(self.trash + "sobra.bin", "rb") as f:
            self.assertEqual(f.read(), b"antiguo")
        with open(self.trash + "sobra (2).bin", "rb") as f:
            self.assertEqual(f.read(), b"nuevo")

    def test_sin_espacio_no_escribe_nada(self):
        write(os.path.join(self.src, "nuevo.bin"), b"x" * 10, T)
        plan = self.compare()
        with mock.patch.object(mirror, "free_bytes", return_value=10):
            with self.assertRaises(mirror.NotEnoughSpace) as ctx:
                self.apply(plan)
        self.assertEqual(ctx.exception.needed, 10)
        self.assertEqual(ctx.exception.free, 10)
        self.assertFalse(os.path.exists(os.path.join(self.dst, "nuevo.bin")))

    def test_parada_sin_dejar_parciales(self):
        for i in range(3):
            write(os.path.join(self.src, f"f{i}.bin"), b"x" * 10, T)
        plan = self.compare()
        res = self.apply(plan, Ctl(stop_after=5))
        self.assertTrue(res.stopped)
        self.assertEqual(res.copied, 1)
        self.assertTrue(os.path.exists(os.path.join(self.dst, "f0.bin")))
        self.assertFalse(os.path.exists(os.path.join(self.dst, "f1.bin")))
        self.assertEqual([n for n in os.listdir(self.dst) if n.endswith(mirror.PARTIAL_SUFFIX)], [])

    def test_error_de_lectura_va_a_failed_y_sigue(self):
        write(os.path.join(self.src, "malo.bin"), b"x" * 10, T)
        write(os.path.join(self.src, "bueno.bin"), b"y" * 10, T)
        plan = self.compare()
        real_open = builtins.open

        def fake_open(path, *args, **kwargs):
            if os.path.basename(str(path)) == "malo.bin":
                raise OSError("fallo simulado de lectura")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            res = self.apply(plan)
        self.assertEqual(rels_failed(res.failed), ["malo.bin"])
        self.assertIn("fallo simulado", res.failed[0][1])
        self.assertTrue(os.path.exists(os.path.join(self.dst, "bueno.bin")))
        self.assertFalse(os.path.exists(os.path.join(self.dst, "malo.bin")))

    def test_changed_que_no_se_puede_retirar_no_se_copia(self):
        write(os.path.join(self.src, "cambia.bin"), b"nuevo", T)
        write(os.path.join(self.dst, "cambia.bin"), b"viejo", T + 5)
        plan = self.compare()
        self.assertEqual(rels(plan.changed), ["cambia.bin"])
        real_replace = os.replace
        dst_file = os.path.join(self.dst, "cambia.bin")

        def fake_replace(a, b, *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(dst_file)):
                raise PermissionError("no se puede mover")
            return real_replace(a, b, *args, **kwargs)

        with mock.patch("os.replace", side_effect=fake_replace):
            res = self.apply(plan)
        self.assertEqual(rels_failed(res.failed), ["cambia.bin"])
        self.assertEqual(res.copied, 0)
        with open(dst_file, "rb") as f:
            self.assertEqual(f.read(), b"viejo")
        self.assertFalse(os.path.exists(dst_file + mirror.PARTIAL_SUFFIX))

    def test_no_pisa_un_final_que_ya_existe(self):
        write(os.path.join(self.src, "nuevo.bin"), b"nuevo", T)
        write(os.path.join(self.dst, "nuevo.bin"), b"viejo", T)
        entry = mirror.Entry("nuevo.bin", 5, T)
        plan = mirror.Plan([entry], [], [], [], 0, 0, 0, 0, [])
        res = self.apply(plan)
        self.assertEqual(rels_failed(res.failed), ["nuevo.bin"])
        self.assertEqual(res.copied, 0)
        with open(os.path.join(self.dst, "nuevo.bin"), "rb") as f:
            self.assertEqual(f.read(), b"viejo")

    def test_plan_parado_no_hace_nada(self):
        write(os.path.join(self.src, "nuevo.bin"), b"x", T)
        plan = mirror.Plan([], [], [], [], 0, 0, 0, 0, [], stopped=True)
        res = self.apply(plan)
        self.assertTrue(res.stopped)
        self.assertFalse(os.path.exists(os.path.join(self.dst, "nuevo.bin")))

    def test_se_retira_aunque_el_fichero_sea_de_solo_lectura(self):
        write(os.path.join(self.dst, "sobra.bin"), b"x", T)
        os.chmod(os.path.join(self.dst, "sobra.bin"), stat.S_IREAD)
        plan = self.compare()
        real_replace = os.replace

        def fake_replace(a, b, *args, **kwargs):
            if not os.access(str(a), os.W_OK):
                raise PermissionError("solo lectura")
            return real_replace(a, b, *args, **kwargs)

        with mock.patch("os.replace", side_effect=fake_replace):
            res = self.apply(plan)
        self.assertEqual(res.failed, [])
        self.assertEqual(res.retired, 1)
        self.assertTrue(os.path.exists(self.trash + "sobra.bin"))
        self.assertFalse(os.access(self.trash + "sobra.bin", os.W_OK))

    def test_parada_durante_retirar_deja_el_resto(self):
        write(os.path.join(self.dst, "a.bin"), b"a", T)
        write(os.path.join(self.dst, "b.bin"), b"b", T)
        plan = self.compare()
        self.assertEqual(rels(plan.extra), ["a.bin", "b.bin"])
        res = self.apply(plan, Ctl(stop_after=2))
        self.assertTrue(res.stopped)
        self.assertEqual(res.retired, 1)
        self.assertTrue(os.path.exists(os.path.join(self.dst, "b.bin")))
        self.assertTrue(os.path.exists(self.trash + "a.bin"))

    def test_parada_durante_crear_carpetas(self):
        os.makedirs(os.path.join(self.src, "d1"))
        os.makedirs(os.path.join(self.src, "d2"))
        plan = self.compare()
        self.assertEqual(plan.dirs_missing, ["d1", "d2"])
        res = self.apply(plan, Ctl(stop_after=2))
        self.assertTrue(res.stopped)
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "d1")))
        self.assertFalse(os.path.exists(os.path.join(self.dst, "d2")))

    def test_parada_durante_limpiar_carpetas(self):
        os.makedirs(os.path.join(self.dst, "sobra"))
        plan = self.compare()
        res = self.apply(plan, Ctl(stop_after=3))
        self.assertTrue(res.stopped)
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "sobra")))

    def test_disco_perdido_al_escribir(self):
        write(os.path.join(self.src, "nuevo.bin"), b"x" * 10, T)
        self.dst = os.path.join(self.dvol, "Rodajes") + "\\"
        os.makedirs(self.dst)
        plan = self.compare()
        real_isdir = os.path.isdir
        real_open = builtins.open
        dvol = os.path.normcase(os.path.abspath(self.dvol)).rstrip("\\")

        def fake_isdir(path, *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))).rstrip("\\") == dvol:
                return False
            return real_isdir(path, *args, **kwargs)

        def fake_open(path, mode="r", *args, **kwargs):
            if "b" in mode and "w" in mode:
                raise OSError("fallo simulado de escritura")
            return real_open(path, mode, *args, **kwargs)

        with mock.patch("os.path.isdir", side_effect=fake_isdir), \
                mock.patch("builtins.open", side_effect=fake_open):
            with self.assertRaises(mirror.DiskLost) as ctx:
                self.apply(plan)
        self.assertEqual(ctx.exception.side, "B")


def rels_failed(failed) -> list[str]:
    return [rel for rel, _msg in failed]


class TestVerify(MirrorCase):
    def test_contenido_distinto_se_repara(self):
        write(os.path.join(self.src, "f.bin"), b"AAAA", T)
        write(os.path.join(self.dst, "f.bin"), b"BBBB", T)
        plan = self.compare()
        self.assertEqual(plan.same, 1)
        res = self.verify()
        self.assertEqual(res.repaired, ["f.bin"])
        self.assertEqual(res.checked, 1)
        with open(os.path.join(self.dst, "f.bin"), "rb") as f:
            self.assertEqual(f.read(), b"AAAA")
        with open(self.trash + "f.bin", "rb") as f:
            self.assertEqual(f.read(), b"BBBB")

    def test_contenido_igual_no_se_toca(self):
        write(os.path.join(self.src, "f.bin"), b"AAAA", T)
        write(os.path.join(self.dst, "f.bin"), b"AAAA", T)
        res = self.verify()
        self.assertEqual(res.repaired, [])
        self.assertEqual(res.checked, 1)
        self.assertFalse(os.path.exists(self.trash))


class TestUtilidades(MirrorCase):
    def test_empty_dir(self):
        papelera = os.path.join(self.dst, "papelera")
        write(os.path.join(papelera, "a.bin"), b"x" * 100)
        write(os.path.join(papelera, "sub", "b.bin"), b"y" * 50)
        self.assertEqual(mirror.empty_dir(papelera), 150)
        self.assertEqual(os.listdir(papelera), [])
        self.assertEqual(mirror.empty_dir(os.path.join(papelera, "no_existe")), 0)
        write(os.path.join(papelera, "solo_lectura.bin"), b"z" * 10)
        os.chmod(os.path.join(papelera, "solo_lectura.bin"), stat.S_IREAD)
        self.assertEqual(mirror.empty_dir(papelera), 10)
        self.assertEqual(os.listdir(papelera), [])
        write(os.path.join(papelera, "hondo", "solo_lectura.bin"), b"w" * 7)
        os.chmod(os.path.join(papelera, "hondo", "solo_lectura.bin"), stat.S_IREAD)
        self.assertEqual(mirror.empty_dir(papelera), 7)
        self.assertEqual(os.listdir(papelera), [])

    def test_long_path(self):
        largo = os.path.join(self.base, "x" * 300)
        self.assertTrue(mirror.long_path(largo).startswith("\\\\?\\"))
        corto = os.path.join(self.base, "a.bin")
        self.assertEqual(mirror.long_path(corto), corto)

    def test_first_level_match(self):
        write(os.path.join(self.src, "f1.bin"), b"1", T)
        write(os.path.join(self.src, "f2.bin"), b"2", T)
        write(os.path.join(self.dvol, "Rodajes", "f1.bin"), b"1", T)
        write(os.path.join(self.dvol, "Rodajes", "f2.bin"), b"2", T)
        os.makedirs(os.path.join(self.dvol, ".diogenes_backup"))
        res = mirror.first_level_match(self.src, self.dvol)
        self.assertEqual(res[0], ("Rodajes\\", 2, 2))
        self.assertNotIn(".diogenes_backup\\", [c[0] for c in res])

    def test_first_level_match_en_la_raiz(self):
        write(os.path.join(self.src, "f1.bin"), b"1", T)
        write(os.path.join(self.src, "f2.bin"), b"2", T)
        write(os.path.join(self.dvol, "f1.bin"), b"1", T)
        write(os.path.join(self.dvol, "f2.bin"), b"2", T)
        res = mirror.first_level_match(self.src, self.dvol)
        self.assertEqual(res[0], ("", 2, 2))

    def test_first_level_match_propaga_error_de_la_raiz(self):
        write(os.path.join(self.src, "f1.bin"), b"1", T)
        real_scandir = os.scandir
        raiz_b = os.path.normcase(os.path.abspath(self.dvol))

        def fake_scandir(path=".", *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))) == raiz_b:
                raise PermissionError("el disco B no está")
            return real_scandir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=fake_scandir):
            with self.assertRaises(PermissionError):
                mirror.first_level_match(self.src, self.dvol)

    def test_first_level_match_salta_subcarpeta_ilegible(self):
        write(os.path.join(self.src, "f1.bin"), b"1", T)
        write(os.path.join(self.dvol, "Rodajes", "f1.bin"), b"1", T)
        write(os.path.join(self.dvol, "Rotos", "f1.bin"), b"1", T)
        real_scandir = os.scandir
        rotos = os.path.normcase(os.path.abspath(os.path.join(self.dvol, "Rotos")))

        def fake_scandir(path=".", *args, **kwargs):
            if os.path.normcase(os.path.abspath(str(path))) == rotos:
                raise PermissionError("sin permisos")
            return real_scandir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=fake_scandir):
            res = mirror.first_level_match(self.src, self.dvol)
        self.assertIn(("Rodajes\\", 1, 1), res)
        self.assertNotIn("Rotos\\", [c[0] for c in res])


if __name__ == "__main__":
    unittest.main()
