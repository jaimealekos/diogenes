"""Genera docs/assets/wordmark.svg y wordmark-dark.svg: el retrato animado y el nombre, para el README.

Uso, desde la carpeta app:  runtime\\python.exe -I tools\\letrero.py
El SVG no depende de ningún fichero: lleva dentro los fotogramas del programa (skins/libro/logo) y el nombre
en trazos (skins/libro/titulo.svg).
"""
import base64
import io
import re
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SKIN = ROOT / "skins" / "libro"
OUT = ROOT.parent / "docs" / "assets"
COLORS = {"wordmark.svg": "#14181f", "wordmark-dark.svg": "#f2f0ea"}
FRAMES, COLUMNS = 30, 6            # hoja de fotogramas del programa (app/diogenes/gui/logo.py)
CELL = 176                         # píxeles de cada fotograma: el doble de lo que mide en el README
SCENE_S, CYCLE_S = 2.5, 9.0        # escena y ciclo completo, con su pausa
LOGO, GAP, ASCENT = 1100, 200, 714  # en milésimas del cuerpo, como en la caja de título


def strip() -> str:
    """Tira en base64: dibujo quieto, los fotogramas de la escena y otra vez el dibujo quieto."""
    still = Image.open(SKIN / "logo" / "medio.webp").convert("RGBA").resize((CELL, CELL), Image.Resampling.LANCZOS)
    sheet = Image.open(SKIN / "logo" / "escena-media.webp").convert("RGBA")
    side = sheet.width // COLUMNS
    out = Image.new("RGBA", (CELL * (FRAMES + 2), CELL))
    for i in range(FRAMES + 2):
        img = still
        if 0 < i <= FRAMES:
            row, col = divmod(i - 1, COLUMNS)
            box = (col * side, row * side, (col + 1) * side, (row + 1) * side)
            img = sheet.crop(box).resize((CELL, CELL), Image.Resampling.LANCZOS)
        out.paste(img, (i * CELL, 0))
    data = io.BytesIO()
    out.save(data, "WEBP", quality=82, method=6)
    return base64.b64encode(data.getvalue()).decode("ascii")


def wordmark(color: str, image: str) -> str:
    title = (SKIN / "titulo.svg").read_text(encoding="utf-8")
    name_width = int(re.search(r'viewBox="0 -714 (\d+) ', title).group(1))
    path = re.search(r'<path d="[^"]+"', title).group(0)
    width = LOGO + GAP + name_width
    steps = FRAMES + 1
    top = -(ASCENT + LOGO) // 2
    end = round(100 * SCENE_S / CYCLE_S, 2)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -1000 {width} 1300" width="{width}" height="1300" role="img" aria-label="Diogenes">
<style>
.diogenes-strip {{ animation: diogenes-scene {CYCLE_S:g}s var(--wordmark-start, 1000ms) var(--wordmark-repeat, infinite) both; }}
@keyframes diogenes-scene {{
  0% {{ transform: translateX(0); animation-timing-function: steps({steps}); }}
  {end}%, 100% {{ transform: translateX(-{LOGO * steps}px); }}
}}
@media (prefers-reduced-motion: reduce) {{ .diogenes-strip {{ animation: none; }} }}
</style>
<svg x="0" y="{top}" width="{LOGO}" height="{LOGO}" viewBox="0 0 {LOGO} {LOGO}" overflow="hidden">
<image class="diogenes-strip" width="{LOGO * (FRAMES + 2)}" height="{LOGO}" href="data:image/webp;base64,{image}"/>
</svg>
<g fill="{color}" transform="translate({LOGO + GAP} 0)">{path}/></g>
</svg>
'''


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    image = strip()
    for name, color in COLORS.items():
        (OUT / name).write_text(wordmark(color, image), encoding="utf-8", newline="\n")
        print(OUT / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
