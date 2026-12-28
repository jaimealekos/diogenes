"""Capturas del README: la ventana real de Diogenes sobre el disco de ejemplo.

Uso, desde la carpeta app del repositorio:
    runtime\\python.exe -I tools\\disco_demo.py <demo>
    runtime\\python.exe -I tools\\catalogo_demo.py <demo> <datos>
    runtime\\python.exe -I tools\\hacer_capturas.py <demo> <datos> [captura…]

Monta los discos de ejemplo (subst) para que salgan conectados y hace cada
captura en un proceso aparte, todas a la vez y cada una con su copia de los
datos. La ventana se pinta sin mostrarla (WA_DontShowOnScreen). Las capturas
y el panel animado de las láminas van a docs/screenshots/.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
OUT = ROOT.parent / "docs" / "screenshots"
SHOTS = ("01-biblioteca", "02-busqueda-visual", "03-transcripcion", "04-jornadas", "05-modelos", "laminas")
SIZE = (1600, 960)
SCALE = "1.25"          # 2000 px de ancho: el texto se lee al ampliar la captura
APPEARANCE = "day"
SETTLE_S = 2.0          # tiempo para que la ventana termine de pintar
DEMO_DISKS = 2
DISKS_S = 30.0          # espera máxima a que aparezcan conectados
VISUAL_S = 90.0         # espera máxima de la búsqueda visual (carga el modelo CLIP)
SHOT_TIMEOUT_S = 150
NO_WINDOW = 0x08000000
VEIL_ALPHA = 110        # velo sobre la ventana cuando se captura un diálogo

GIF_FPS = 8
GIF_ZONE_COLORS = 16     # colores de la paleta por cada zona del panel
GIF_EXACT_COLORS = 4     # y, de cada zona, los más frecuentes sin aproximar (papel, ocre)
GIF_WIDTH = 300


def main(demo: Path, data: Path, shots: tuple[str, ...]) -> int:
    sys.path[:0] = [str(ROOT / "app"), str(TOOLS)]
    from catalogo_demo import LETTERS, mount, unmount

    OUT.mkdir(parents=True, exist_ok=True)
    for disk, letter in LETTERS.items():
        mount(letter, demo / disk)
    try:
        with tempfile.TemporaryDirectory(dir=data.parent, ignore_cleanup_errors=True) as tmp:
            running = {}
            for shot in shots:
                own = Path(tmp) / shot
                shutil.copytree(data, own)
                env = dict(os.environ, DIOGENES_DATA=str(own), QT_SCALE_FACTOR=SCALE, PYTHONIOENCODING="utf-8")
                running[shot] = subprocess.Popen(
                    [sys.executable, "-I", __file__, "--una", shot], env=env, creationflags=NO_WINDOW,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            failed = 0
            for shot, process in running.items():
                try:
                    output = process.communicate(timeout=SHOT_TIMEOUT_S)[0]
                except subprocess.TimeoutExpired:
                    process.kill()
                    output = process.communicate()[0] + "\ntiempo agotado"
                if process.returncode:
                    failed += 1
                    print(f"{shot}: falló\n{output[-1500:]}", flush=True)
                else:
                    print(f"{shot}: hecha", flush=True)
            return 1 if failed else 0
    finally:
        for letter in LETTERS.values():
            unmount(letter)


class Stage:
    """La ventana del programa, abierta sin mostrarse, y lo necesario para prepararla y retratarla."""

    def __init__(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        self.app = QApplication(sys.argv[:1])
        self.app.setStyle("Fusion")
        from diogenes.gui.appearance import Appearance
        from diogenes.gui.mainwindow import MainWindow

        self.hidden = Qt.WidgetAttribute.WA_DontShowOnScreen
        self.appearance = Appearance(self.app, APPEARANCE)
        self.window = MainWindow(self.appearance)
        self.window.setAttribute(self.hidden)
        self.window.resize(*SIZE)
        self.window.show()
        self.pump(DISKS_S, until=lambda: len(self.window.state.connected) == DEMO_DISKS)
        if len(self.window.state.connected) != DEMO_DISKS:
            raise RuntimeError("Los discos de ejemplo no aparecen conectados")
        self.pump(SETTLE_S * 2)

    def pump(self, seconds: float, until=None) -> None:
        end = time.time() + seconds
        while time.time() < end:
            self.app.processEvents()
            if until and until():
                return
            time.sleep(0.02)

    def select(self, file_id: int) -> None:
        library = self.window.library
        for row in range(library.model.rowCount()):
            entry = library.model.entry(row)
            if entry and entry[0] == "file" and entry[1] == file_id:
                library.grid.setCurrentIndex(library.model.index(row, 0))
                library.grid.setFocus()
                return
        raise RuntimeError(f"El fichero {file_id} no está en los resultados")

    def file_id(self, name_part: str) -> int:
        row = self.window.state.lib.con.execute(
            "SELECT id FROM files WHERE name LIKE ?", (f"%{name_part}%",)).fetchone()
        return row["id"]

    def save(self, name: str, dialog=None) -> None:
        self.pump(SETTLE_S)
        picture = self.window.grab()
        if dialog is not None:
            self._over(picture, dialog)
        if not picture.save(str(OUT / f"{name}.png")):
            raise RuntimeError(f"No se pudo guardar {name}.png")

    def _over(self, picture, dialog) -> None:
        """El diálogo centrado sobre la ventana, con el programa detrás de un velo."""
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QPainter
        from diogenes.gui import skin as S

        painter = QPainter(picture)
        painter.fillRect(self.window.rect(), QColor(0, 0, 0, VEIL_ALPHA))
        corner = QPointF((self.window.width() - dialog.width()) // 2, (self.window.height() - dialog.height()) // 2)
        painter.drawPixmap(corner, dialog.grab())
        painter.setPen(QColor(S.current().hex("rule-strong")))
        painter.drawRect(QRectF(corner.x(), corner.y(), dialog.width(), dialog.height()))
        painter.end()


def biblioteca(stage: Stage) -> None:
    lib = stage.window.state.lib
    clip = stage.file_id("_L03.MP4")
    lib.set_rating(clip, 5)
    for tag in ("farol", "plano secuencia"):
        lib.add_tag("file", [clip], tag)
    lib.set_notes("file", clip, "Buena luz. Vale para el arranque.")
    stage.window.library.run_query("")
    stage.pump(SETTLE_S)
    stage.select(clip)
    stage.save("01-biblioteca")


def busqueda_visual(stage: Stage) -> None:
    library = stage.window.library
    library.run_query("--parece perro")
    stage.pump(VISUAL_S, until=lambda: library._pending_visual is None)
    if library._pending_visual or not library.model.file_ids():
        raise RuntimeError("La búsqueda visual no devolvió nada a tiempo")
    stage.select(library.model.file_ids()[0])
    stage.save("02-busqueda-visual")


def transcripcion(stage: Stage) -> None:
    stage.window.library.run_query("--dice farol")
    stage.pump(SETTLE_S)
    stage.select(stage.file_id("_L03.MP4"))
    stage.save("03-transcripcion")


def jornadas(stage: Stage) -> None:
    stage.window.show_page(1)
    stage.save("04-jornadas")


def modelos(stage: Stage) -> None:
    from diogenes.gui.dialogs import SettingsDialog

    dialog = SettingsDialog(stage.window.state, stage.window.jobs, stage.window)
    dialog.setAttribute(stage.hidden)
    dialog.tabs.setCurrentIndex(1)
    dialog.models.master.setChecked(True)
    dialog.models.baskets.setChecked(True)
    dialog.show()
    stage.save("05-modelos", dialog)


def laminas(stage: Stage) -> None:
    """Graba el panel real de la lámina siguiendo un trozo del guion y lo guarda como GIF."""
    from PIL import Image
    from PySide6.QtCore import QPoint, QRect
    from diogenes.gui.jobs import Job
    from diogenes.gui.lamina import TITLE_BOTTOM

    panel = stage.window.sidebar.mascot
    # Recortado de la ventana, que es quien pinta el papel de fondo, y sin el nombre: solo lámina y pie.
    corner = panel.mapTo(stage.window, QPoint(0, 0))
    area = QRect(corner.x(), TITLE_BOTTOM + 1, panel.width(), corner.y() + panel.height() - TITLE_BOTTOM - 1)
    scan = Job(2, "scan", 1, "RODAJE-CORINTO", state="activo", phase=1)
    thumbs = Job(3, "scan", 1, "RODAJE-CORINTO", state="activo", phase=2, label="miniaturas", total=100)
    whisper = Job(4, "whisper", 1, "RODAJE-CORINTO", state="activo", phase=1, label="transcribiendo audio",
                  done=41, total=100)
    mirror = Job(5, "mirror-copy", 1, "RODAJE-CORINTO", state="activo", label="copiando lo que falta", total=100)
    # (segundos, trabajos, evento, trabajo cuyo avance recorre el plano)
    script = [(3.0, [], None, None), (3.0, [], "conectado", None), (3.0, [scan], None, None),
              (4.5, [thumbs], None, thumbs), (3.5, [whisper], None, None), (4.5, [mirror], None, mirror)]
    frames = []
    for seconds, jobs, event, progress in script:
        panel.events.clear()
        panel.jobs_fn = lambda jobs=jobs: jobs
        if event:
            panel.event_(event)
        for n in range(int(seconds * GIF_FPS)):
            if progress:
                progress.done = int(100 * n / (seconds * GIF_FPS - 1))
            panel._tick()
            stage.pump(1 / GIF_FPS)
            frames.append(Image.fromqimage(stage.window.grab(area).toImage()).convert("RGB"))
    small = [f.resize((GIF_WIDTH, f.height * GIF_WIDTH // f.width), Image.LANCZOS) for f in frames]
    palette = gif_palette(small)
    out = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in small]
    out[0].save(OUT / "laminas.gif", save_all=True, append_images=out[1:], duration=1000 // GIF_FPS, loop=0,
                optimize=True)


def gif_palette(frames: list):
    """Paleta común con colores de cada zona: lámina impresa, papel sin imprimir y pie.

    Repartida por zonas, el papel y el ocre del pie conservan su color aunque la lámina ocupe casi todo.
    """
    from PIL import Image

    width, height = frames[0].size
    foot = int(height * 0.85)
    unprinted = frames[len(frames) * 3 // 4 + 4]     # al empezar a imprimir la última lámina
    zones = (frames[0].crop((0, 0, width, foot)), unprinted.crop((0, height // 2, width, foot)),
             unprinted.crop((0, foot, width, height)))
    colors = []
    for zone in zones:
        common = sorted(zone.getcolors(zone.width * zone.height), reverse=True)[:GIF_EXACT_COLORS]
        colors += [channel for _, color in common for channel in color]
        colors += zone.quantize(GIF_ZONE_COLORS).getpalette()[:GIF_ZONE_COLORS * 3]
    palette = Image.new("P", (1, 1))
    palette.putpalette(colors)
    return palette


TAKES = dict(zip(SHOTS, (biblioteca, busqueda_visual, transcripcion, jornadas, modelos, laminas)))


if __name__ == "__main__":
    if sys.argv[1] == "--una":
        sys.path.insert(0, str(ROOT / "app"))
        stage = Stage()
        TAKES[sys.argv[2]](stage)
        stage.window.close()    # como al salir del programa: para el buscador visual y sus hilos
        sys.exit(0)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), tuple(sys.argv[3:]) or SHOTS))
