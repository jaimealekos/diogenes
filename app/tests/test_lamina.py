"""Guion de láminas del skin «libro»: qué lámina toca en cada momento."""
import unittest
from types import SimpleNamespace as J

from diogenes.gui.lamina import IDLE_SLEEP_S, choose

NOW = 10_000.0


def job(kind, phase=2, state="activo", message="", frac=0.5, total=10):
    return J(kind=kind, phase=phase, state=state, message=message, frac=frac, total=total,
             disk_name="RAW-1", label="clips")


def pick(events=None, jobs=(), hour=12, idle=0, page=0, empty=False):
    return choose(events or {}, list(jobs), NOW, hour, idle, page, empty)


class ChooseTest(unittest.TestCase):
    def test_reposo_de_dia_al_sol(self):
        self.assertEqual(pick().plate, "sol")

    def test_noche_o_inactividad_duerme(self):
        self.assertEqual(pick(hour=23).plate, "dormido")
        self.assertEqual(pick(hour=6).plate, "dormido")
        self.assertEqual(pick(idle=IDLE_SLEEP_S).plate, "dormido")

    def test_trabajos(self):
        self.assertEqual(pick(jobs=[job("scan", phase=1)]).plate, "columnas")
        self.assertEqual(pick(jobs=[job("scan")]).plate, "tablillas")
        self.assertEqual(pick(jobs=[job("whisper")]).plate, "leccion")
        self.assertEqual(pick(jobs=[job("visual")]).plate, "muchacho")
        self.assertEqual(pick(jobs=[job("scan", message="disco desconectado · esperando a que vuelva…")]).plate,
                         "camino")

    def test_trabajos_de_copia(self):
        self.assertEqual(pick(jobs=[job("mirror-check")]).plate, "calaveras")
        self.assertEqual(pick(jobs=[job("mirror-copy")]).plate, "faroles")
        self.assertEqual(pick(jobs=[job("mirror-verify")]).plate, "monedas")
        self.assertEqual(pick(jobs=[job("mirror-empty-trash")]).plate, "muchacho")
        self.assertEqual(pick(jobs=[job("mirror-copy", frac=0.3)]).frac, 0.3)

    def test_avisos_de_copia(self):
        self.assertEqual(pick(events={"copia_pendiente": NOW, "conectado": NOW}).plate, "alforja")
        self.assertEqual(pick(events={"copia_al_dia": NOW}).state, "Copia al día")

    def test_progreso_solo_con_total(self):
        self.assertEqual(pick(jobs=[job("whisper", frac=0.4)]).frac, 0.4)
        self.assertIsNone(pick(jobs=[job("whisper", total=0)]).frac)

    def test_trabajos_en_cola_o_hechos_no_cuentan(self):
        self.assertEqual(pick(jobs=[job("scan", state="en cola"), job("scan", state="hecho")]).plate, "sol")

    def test_eventos_recientes_mandan_y_caducan(self):
        self.assertEqual(pick(events={"duda": NOW - 1}, jobs=[job("scan")]).plate, "alejandro")
        self.assertEqual(pick(events={"duda": NOW - 100}).plate, "sol")
        self.assertEqual(pick(events={"sin_resultados": NOW, "buscando": NOW}).plate, "estatua")

    def test_jornadas_y_catalogo_vacio(self):
        self.assertEqual(pick(page=1).plate, "reloj")
        self.assertEqual(pick(empty=True).state, "Catálogo vacío")


if __name__ == "__main__":
    unittest.main()
