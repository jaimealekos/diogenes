"""Total de capacidades de cada colección: cuadra con las cifras que se ven y solo sale si hay suma."""
import unittest

from diogenes.gui.sidebar import capacity_tenths, fmt_tenths


def disk(tb):
    return {"total_bytes": None if tb is None else int(tb * 1e12)}


class TestTotal(unittest.TestCase):
    def test_suma_lo_que_se_ensena(self):
        disks = [disk(4.04), disk(4.04), disk(4.04)]
        self.assertEqual([fmt_tenths(capacity_tenths(d)) for d in disks], ["4 TB"] * 3)
        self.assertEqual(fmt_tenths(sum(map(capacity_tenths, disks))), "12 TB")

    def test_decimales_con_coma(self):
        self.assertEqual(fmt_tenths(capacity_tenths(disk(1.5))), "1,5 TB")

    def test_disco_sin_capacidad_conocida(self):
        self.assertEqual(fmt_tenths(capacity_tenths(disk(None))), "")


if __name__ == "__main__":
    unittest.main()
