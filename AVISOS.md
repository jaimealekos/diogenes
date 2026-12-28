# Avisos de terceros

Diogenes usa software y modelos de otros autores. Salvo las letras y los iconos (abajo), ninguno va dentro
de este repositorio: el lanzador y el propio programa los descargan de sus orígenes oficiales la primera vez que se abre
(ver `app/diogenes/componentes.json` y `requirements/`). Cada uno conserva su licencia.

## Programas

| Componente | Uso en Diogenes | Licencia | Origen |
|---|---|---|---|
| Python 3.12 (embebido) | intérprete | PSF License | python.org |
| FFmpeg (compilación LGPL) | miniaturas, duración, audio para transcribir | LGPL-2.1 o posterior | github.com/BtbN/FFmpeg-Builds (código fuente: ffmpeg.org) |
| PySide6 / Shiboken6 (Qt) | interfaz | LGPL-3.0 | qt.io |
| NumPy | cálculo | BSD-3-Clause | numpy.org |
| Pillow | imágenes | MIT-CMU | python-pillow.org |
| rawpy (incluye LibRaw) | fotos RAW | MIT (rawpy); LGPL-2.1 o CDDL-1.0 (LibRaw) | github.com/letmaik/rawpy |
| openpyxl | exportar a Excel | MIT | openpyxl.readthedocs.io |
| huggingface_hub, transformers, tokenizers, safetensors | descarga y carga de modelos | Apache-2.0 | huggingface.co |
| PyTorch | búsqueda visual | BSD-3-Clause | pytorch.org |
| sentence-transformers | búsqueda visual | Apache-2.0 | sbert.net |
| mcp (Model Context Protocol, SDK de Python) | acceso para modelos | MIT | github.com/modelcontextprotocol/python-sdk |
| faster-whisper, CTranslate2 | transcripción | MIT | github.com/SYSTRAN/faster-whisper |

Las librerías que estas instalan a su vez conservan sus propias licencias; `pip show <paquete>`
dentro de `runtime\` las muestra.

## Modelos

| Modelo | Uso | Licencia |
|---|---|---|
| Whisper large-v3 (OpenAI), conversión Systran/faster-whisper-large-v3 | transcripción | Apache-2.0 (modelo original); MIT (conversión) |
| CLIP ViT-B/32 (OpenAI), sentence-transformers/clip-ViT-B-32 | búsqueda visual (imágenes) | MIT (repositorio openai/CLIP) |
| sentence-transformers/clip-ViT-B-32-multilingual-v1 | búsqueda visual (textos) | Apache-2.0 |
| intfloat/multilingual-e5-base | búsqueda por significado en las transcripciones (opcional) | MIT |

## Ilustraciones

Las 17 láminas de `skins/libro/laminas/` son ilustraciones generadas con IA (OpenAI GPT Image)
para este proyecto, a la manera de los grabados del siglo XVI, y retocadas a mano. Se inspiran en
el grabado de Gian Giacomo Caraglio *Diógenes* (h. 1525, dominio público, Metropolitan Museum of
Art, CC0), que no se incluye.

## Tipografías

Geist y Geist Mono (Vercel), SIL Open Font License 1.1: van en `skins/libro/fonts/`, con su licencia en `OFL-Geist.txt`.

## Iconos

Lucide, licencia ISC: van en `skins/libro/icons/`, con su licencia en `LICENSE-lucide.txt`.
