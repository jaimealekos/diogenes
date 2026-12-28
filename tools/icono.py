"""Genera skins/libro/logo/diogenes.ico, el icono del programa y del lanzador, con el retrato del logotipo.

Uso, desde la raíz del proyecto:  runtime\\python.exe -I tools\\icono.py
Después hay que recompilar Diogenes.exe (tools/compilar.ps1) para que el lanzador lo lleve dentro.
"""
import sys
from pathlib import Path

from PIL import Image

LOGO = Path(__file__).resolve().parent.parent / "skins" / "libro" / "logo"
ICO = LOGO / "diogenes.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)
DETAIL_FROM = 128              # desde este tamaño, el retrato con todo su detalle


def render(size: int) -> Image.Image:
    source = LOGO / ("retrato.webp" if size >= DETAIL_FROM else "medio.webp")
    return Image.open(source).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def main() -> int:
    images = [render(s) for s in SIZES]
    images[-1].save(ICO, format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    print(f"{ICO} ({', '.join(map(str, SIZES))} px)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
