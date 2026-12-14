"""Capturas del README: la ventana real de Diogenes sobre el disco de ejemplo.

Uso, desde la raíz del repositorio:
    runtime\\python.exe -I img\\disco_demo.py <demo>
    runtime\\python.exe -I img\\catalogo_demo.py <demo> <datos>
    runtime\\python.exe -I img\\hacer_capturas.py <demo> <datos>

Monta los discos de ejemplo (subst) para que salgan conectados, abre la ventana
sin mostrarla (WA_DontShowOnScreen) y guarda las capturas en img/.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent
SIZE = (1600, 960)
SETTLE_S = 2.0          # tiempo para que la ventana termine de pintar
VISUAL_S = 900.0        # espera máxima del bloque de búsqueda visual (arrancar CLIP desde la unidad de red tarda ~7 min)


def main(demo: Path, data: Path) -> None:
    os.environ["DIOGENES_DATA"] = str(data)
    sys.path.insert(0, str(ROOT / "app"))
    sys.path.insert(0, str(OUT))
    from catalogo_demo import LETTERS, mount, unmount

    for disk, letter in LETTERS.items():
        mount(letter, demo / disk)
    try:
        shoot()
    finally:
        for letter in LETTERS.values():
            unmount(letter)
    os._exit(0)  # Qt deja hilos del servidor visual vivos: salida inmediata


def shoot() -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    from diogenes.gui import skin as S
    sk = S.load()
    app.setStyleSheet(sk.stylesheet())
    app.setFont(sk.font())
    from diogenes.gui.advanced_search import AdvancedSearchDialog
    from diogenes.gui.jobs import Job
    from diogenes.gui.mainwindow import MainWindow

    w = MainWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.resize(*SIZE)
    w.show()

    def pump(seconds: float, until=None) -> None:
        end = time.time() + seconds
        while time.time() < end:
            app.processEvents()
            if until and until():
                return
            time.sleep(0.02)

    def select(name_part: str) -> None:
        model, view = w.library.model, w.library.grid
        for row in range(model.rowCount()):
            entry = model.entry(row)
            if entry and entry[0] == "file" and name_part in str(w.library.lib.file(entry[1])["name"]):
                view.setCurrentIndex(model.index(row, 0))
                return
        raise RuntimeError(f"No aparece {name_part} en los resultados")

    def save(name: str, widget=None) -> None:
        pump(SETTLE_S)
        (widget or w).grab().save(str(OUT / f"{name}.png"))
        print(f"img/{name}.png", flush=True)

    pump(SETTLE_S * 2)
    lib = w.library
    # 1. biblioteca: todo el catálogo, un vídeo 4K seleccionado
    lib.run_query("")
    pump(SETTLE_S)
    select("A001_L10")
    save("biblioteca")

    # 2. búsqueda única: «perro» no está en ningún nombre; lo encuentra la búsqueda visual
    lib.run_query("perro")
    pump(VISUAL_S, until=lambda: lib.model.rowCount() > 0)
    if not lib.model.rowCount():
        raise RuntimeError("La búsqueda visual no devolvió nada a tiempo")
    save("busqueda")

    # 3. transcripción: lo que se dice en los vídeos
    lib.run_query("--dice farol")
    pump(SETTLE_S)
    select("L03")
    save("transcripcion")

    # 4. trabajo en curso: la lámina de la transcripción se imprime con el avance
    fake = Job(1, "whisper", 1, "RODAJE-CORINTO", state="activo", phase=1, label="transcribiendo audio",
               done=63, total=100)
    panel = w.sidebar.mascot
    jobs_fn = panel.jobs_fn
    panel.jobs_fn = lambda: [fake]
    panel._tick()
    save("trabajo")
    panel.jobs_fn = jobs_fn

    # 5. jornadas
    w.show_page(1)
    save("jornadas")
    w.show_page(0)

    # 6. búsqueda avanzada
    dlg = AdvancedSearchDialog(lib.lib, "--res >=2160 --dice sol", w)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dlg.show()
    save("avanzada", dlg)
    dlg.close()

    # 7. cabecera animada: el panel de la lámina pasando por varios momentos del guion
    gif(w, pump, Job)


GIF_FPS = 8
GIF_COLORS = 96
GIF_WIDTH = 360


def gif(w, pump, Job) -> None:
    """Graba el panel real de la lámina siguiendo un trozo del guion y lo guarda como GIF."""
    from PIL import Image

    panel = w.sidebar.mascot
    jobs_fn = panel.jobs_fn
    scan = Job(2, "scan", 1, "RODAJE-CORINTO", state="activo", phase=1)
    thumbs = Job(3, "scan", 1, "RODAJE-CORINTO", state="activo", phase=2, label="miniaturas", total=100)
    whisper = Job(4, "whisper", 1, "RODAJE-CORINTO", state="activo", phase=1, label="transcribiendo audio",
                  total=100)
    mirror = Job(5, "mirror-copy", 1, "RODAJE-CORINTO", state="activo", label="copiando lo que falta", total=100)
    # (segundos, trabajos, evento, avance que recorre el trabajo durante el plano)
    script = [(3.0, [], None, None), (3.0, [], "conectado", None), (3.0, [scan], None, None),
              (4.5, [thumbs], None, thumbs), (3.5, [whisper], None, None), (4.5, [mirror], None, mirror)]
    frames = []
    for seconds, jobs, event, progress in script:
        panel.events.clear()
        panel.jobs_fn = lambda jobs=jobs: jobs
        if event:
            panel.event_(event)
        whisper.done = 41
        for n in range(int(seconds * GIF_FPS)):
            if progress:
                progress.done = int(100 * n / (seconds * GIF_FPS - 1))
            panel._tick()
            pump(1 / GIF_FPS)
            img = panel.grab().toImage()
            frames.append(Image.fromqimage(img).convert("RGB"))
    panel.jobs_fn = jobs_fn
    w0 = GIF_WIDTH
    small = [f.resize((w0, f.height * w0 // f.width), Image.LANCZOS) for f in frames]
    palette = small[0].quantize(GIF_COLORS)
    out = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in small]
    out[0].save(OUT / "laminas.gif", save_all=True, append_images=out[1:], duration=1000 // GIF_FPS, loop=0,
                optimize=True)
    print("img/laminas.gif", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
