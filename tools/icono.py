"""Genera launcher/diogenes.ico a partir de skins/libro/icons/app.svg (todos los tamaños de Windows).

Uso, desde la raíz del proyecto:  runtime\\python.exe -I tools\\icono.py
Después hay que recompilar Diogenes.exe (tools/preparar.ps1) para que el lanzador lo lleve dentro.
"""
import sys
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "skins" / "libro" / "icons" / "app.svg"
ICO = ROOT / "launcher" / "diogenes.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(renderer: QSvgRenderer, size: int) -> Image.Image:
    img = QImage(size, size, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    data = bytes(img.constBits())[: img.sizeInBytes()]
    return Image.frombuffer("RGBA", (size, size), data, "raw", "RGBA", img.bytesPerLine(), 1).copy()


def main() -> int:
    QGuiApplication(sys.argv)
    renderer = QSvgRenderer(str(SVG))
    if not renderer.isValid():
        print(f"No se puede leer {SVG}: comprueba que existe y es un SVG válido.")
        return 1
    images = [render(renderer, s) for s in SIZES]
    images[-1].save(ICO, format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    print(f"{ICO} ({', '.join(map(str, SIZES))} px)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
