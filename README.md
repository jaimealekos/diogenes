<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
    <img alt="Diogenes" src="docs/assets/wordmark.svg" width="433">
  </picture>
</h1>

<p align="center">
  <a href="docs/CHANGELOG.md"><img alt="Versión" src="https://img.shields.io/github/v/release/jaimealekos/diogenes"></a>
  <a href="LICENSE"><img alt="Licencia: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <img alt="Plataforma: Windows" src="https://img.shields.io/badge/platform-Windows-lightgrey">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776ab">
</p>

<p align="center"><strong><!-- SINOPSIS_PROGRAMA -->Catálogo de discos de rodaje que se consulta sin conectarlos<!-- /SINOPSIS_PROGRAMA --></strong></p>

<p align="center"><!-- DESARROLLO_PROGRAMA -->Recorre los discos de un archivo audiovisual y guarda sus carpetas, los datos técnicos,<br>una miniatura de cada clip y la transcripción de lo que&nbsp;se&nbsp;dice<br><br>Busca por nombre, por palabras dichas o por lo que se ve en&nbsp;la&nbsp;imagen<br><br>Mantiene y verifica las copias de seguridad de&nbsp;cada&nbsp;disco<!-- /DESARROLLO_PROGRAMA --></p>

<p align="center"><a href="https://github.com/jaimealekos/diogenes/releases/latest"><strong>Descargar para Windows</strong></a>: descomprimir en un disco local y abrir&nbsp;<code>Diogenes.exe</code></p>

![Biblioteca](docs/screenshots/01-biblioteca.png)

## Funciones

### Catálogo
- Discos agrupados en colecciones. Cada disco se identifica por un fichero oculto `.diogenes_id` en su raíz, aunque cambie de letra.
- Escaneo en dos fases: estructura de carpetas (minutos) y, en segundo plano, miniaturas y datos técnicos (≈ 1 s por clip).
- Datos técnicos con ffprobe: resolución, fps, códec, duración, cámara, fecha de rodaje leída del fichero (no la de la copia).
- Vídeo: mov, mp4, m4v, mts, m2ts, mxf, avi, mkv, wmv, flv, mpg, mpeg, 3gp, webm, dv, vob, mod, tod, ts, r3d, braw, insv, 360. Foto: jpg, png, tif, heic, bmp, gif, webp. RAW: cr2, cr3, nef, arw, dng, raf, orf, rw2, srw, pef, nrw, crw. Audio: wav, mp3, aac, m4a, flac, aif, aiff, ogg, wma, bwf, opus.
- Ficheros auxiliares (proxies, .xml de cámara, miniaturas de tarjeta) asociados a su clip y ocultos por defecto.
- Re-escaneo de solo los cambios. Si un disco se desconecta a mitad de un trabajo, el trabajo espera a que vuelva; nunca se borra nada del catálogo por un disco ausente.
- Navegación por las carpetas de cualquier disco catalogado sin tenerlo conectado.

### Copias de seguridad de discos
- Cada disco del catálogo puede tener uno o varios discos de copia (capacidad igual o mayor). Se asignan una vez desde el índice de colecciones o desde la ficha del disco; el disco de copia lleva su propio `.diogenes_id` y no aparece en el catálogo.
- Con el disco y su copia conectados a la vez, el programa los compara solo (ruta, tamaño y fecha) y, si falta algo, propone completar la copia con un botón. Opción para completarla sin preguntar.
- El disco original nunca se escribe. Lo que sobra o ha cambiado en la copia no se borra: pasa a `.diogenes_backup\retirados` dentro de la copia y se vacía a mano.
- Copias hechas antes a mano: al asignarlas se reconocen (también si están en una carpeta) y solo se copia lo que falta.
- Verificación a fondo (relee los dos discos y repara lo que no coincide), registro de operaciones y copia del catálogo dentro de cada disco de copia.
- Marca del estado de la copia en el índice, resumen en la barra inferior, aviso al conectar un disco cuya copia no está al día y discos «completados».
- Si el disco no está conectado pero su copia al día sí, los ficheros se abren desde la copia. Si el disco se pierde, la copia puede pasar a ocupar su lugar.

### Búsqueda
- Línea de órdenes con opciones (tabla más abajo), historial, autocompletado y búsquedas guardadas.
- Búsqueda rápida por nombre (botón «Nombre» o Ctrl+F): lista carpetas y ficheros por nombre, sin acentos ni mayúsculas; Enter o doble clic abre el resultado.
- Búsqueda única: unas palabras sueltas buscan en nombres, rutas y notas y, a la vez, por contenido visual. Los resultados visuales llegan después, en un bloque aparte, sin repetir ficheros.
- Diálogo de búsqueda avanzada que compone la orden y la muestra mientras se edita.
- Resultados en cuadrícula (recorrido del clip al pasar el ratón) o lista ordenable. Ficha del fichero con datos técnicos, etiquetas, estrellas, notas y transcripción.

### Transcripción
- faster-whisper con Whisper large-v3, en la GPU NVIDIA (float16) o en el procesador (int8).
- Silencios de 0,7 s o más saltados; frases de alucinación típicas de Whisper descartadas.
- Segmentos con su tiempo, buscables con `--dice`.

### Búsqueda visual
- CLIP ViT-B/32 para las imágenes y su versión multilingüe para el texto: se busca en castellano.
- `--parece "plano aéreo de playa"` o simplemente palabras sueltas.

### Organización
- Etiquetas, estrellas y notas en ficheros y carpetas.
- Cestas: clips de varios discos para un proyecto, con la lista de discos que hay que conectar, exportación del listado y copia a una carpeta de trabajo.
- Jornadas: mapa de los días de rodaje por año y lista de carpetas de jornada.
- Exportación a CSV, Excel con miniaturas o PDF de hoja de contactos. Etiqueta imprimible por disco con el índice de carpetas.

### General
- Trabajos en segundo plano con cola, pausa y reanudación, también entre sesiones.
- Copia de seguridad del catálogo cada 7 días, con carpeta adicional opcional.
- Panel de láminas grabadas que sigue el estado del programa (ver más abajo).
- Aspecto claro u oscuro, según Windows o fijado en Preferencias.
- Sin red después de la primera ejecución. Ningún dato sale del equipo, salvo que se permita el acceso de los modelos (apartado siguiente).

| Búsqueda por lo que se ve | Búsqueda por lo que se dice |
|---|---|
| ![Búsqueda por lo que se ve](docs/screenshots/02-busqueda-visual.png) | ![Búsqueda por lo que se dice](docs/screenshots/03-transcripcion.png) |
| **Jornadas de rodaje** | **Permisos para modelos** |
| ![Jornadas de rodaje](docs/screenshots/04-jornadas.png) | ![Permisos para modelos](docs/screenshots/05-modelos.png) |

Las capturas son de un disco de ejemplo generado con `app/tools/disco_demo.py` (vídeos y fotos hechos a partir de las láminas, narración con la voz de Windows), catalogado con los trabajos reales del programa.

## Acceso para modelos (MCP)

Un modelo de lenguaje puede consultar el catálogo mediante un servidor MCP local. Viene apagado; se enciende en Preferencias, pestaña «Modelos (MCP)». El cliente arranca el servidor, que funciona aunque Diogenes esté cerrado. Lo que el servidor responde llega al proveedor del modelo que se use.

- **Permisos**: casillas para los tipos de dato (transcripciones, imágenes, datos técnicos, etiquetas y notas) y para cada disco y carpeta, con «Marcar todo» y «Desmarcar todo». Los cambios valen desde la consulta siguiente.
- **Consultas**: nombre y datos técnicos, frases literales o por significado, contenido visual, transcripciones con su código de tiempo, fotogramas y cruces de resultados por fichero, carpeta o día.
- **Escritura**: ninguna, salvo crear cestas y añadirles clips si se marca su casilla. Las cestas del usuario no se tocan.

Conexión con Claude Code: el botón «Orden para Claude Code» copia la orden completa, `claude mcp add --scope user diogenes -- "<carpeta>\runtime\python.exe" -I -u -m diogenes mcp`. Para otros clientes, «Configuración JSON».

La búsqueda por significado necesita el modelo multilingual-e5-base (1,1 GB), que se descarga al pulsar «Preparar». Sin él, la búsqueda en las transcripciones es literal.

## Sintaxis de búsqueda

Las palabras se buscan en nombres de ficheros y carpetas, sin distinguir acentos ni mayúsculas. `"frase exacta"`, `-palabra` excluye, `#etiqueta`. F1 muestra la ayuda en el programa.

| Opción | Ejemplo | Filtra por |
|---|---|---|
| `--res` | `4k` · `fhd` · `hd` · `sd` · `>=1080` · `1920x1080` | resolución |
| `--desde` / `--hasta` | `2019` · `2019-03` · `14/03/2019` | fecha de rodaje |
| `--fecha` | `2021-03-14` · `03/2021` · `2014` | día, mes o año |
| `--dur` | `>5m` · `<30s` · `1m-10m` | duración |
| `--fps` | `25` · `50` · `>30` | fotogramas por segundo |
| `--cam` | `canon` · `a7s` · `5d` | cámara |
| `--codec` | `h264` · `hevc` · `prores` | códec de vídeo |
| `--tipo` | `video` · `foto` · `raw` · `audio` · `doc` · `otro` · `todo` | tipo de fichero |
| `--ext` | `mov` · `mp4` · `cr2` | extensión |
| `--disco` / `--col` | nombre | disco o colección |
| `--tag` | `entrevista` (o `#entrevista`) | etiqueta |
| `--est` | `>=3` · `5` | estrellas |
| `--tam` | `>1gb` · `<100mb` | tamaño |
| `--dice` | `"texto"` | transcripción |
| `--parece` | `"plano aéreo de playa"` | contenido visual |
| `--cesta` | nombre | clips de una cesta |
| `--notas` | `"texto"` | notas |
| `--orden` | `fecha` · `+fecha` · `nombre` · `tam` · `dur` · `res` | orden (`+` ascendente) |

Ejemplo: `entrevista --cam canon --dur >30s --desde 2021 --dice "vivienda"`.

## Instalación

No hay instalador. Se descarga la versión, se descomprime en un disco local y se abre `Diogenes.exe`. La primera vez necesita red:

```
1. Lanzador (Diogenes.exe), ventana de progreso
   Python 3.12 embebido      python.org
   librerías base            pip, versiones de requirements/base.txt

2. Programa, como trabajo en la cola («componentes»)
   ffmpeg (LGPL)             API de GitHub (BtbN/FFmpeg-Builds), huella sha256; reserva: gyan.dev
   librerías de IA           pip, requirements/ia-gpu.txt o ia-cpu.txt según haya GPU NVIDIA
   Whisper large-v3          API de Hugging Face, sha256 de cada fichero; reserva: hf-mirror.com
   CLIP imagen y texto       ídem
```

Ninguna dirección de descarga está fija: se resuelven en cada descarga contra las API de origen (`app/diogenes/componentes.json`). Las descargas se reanudan si se cortan. Los trabajos que necesitan un componente esperan en la cola a que esté. Total: unos 7 GB con GPU NVIDIA, unos 5 GB sin ella.

## Ficheros

Todo vive en la carpeta del programa.

```
Diogenes.exe    lanzador
app\            código (Python, PySide6)
skins\libro\    hoja de estilo, letras, iconos, láminas y su movimiento (movimiento.json)
requirements\   versiones exactas de las librerías
runtime\        Python y librerías (se crea solo)
bin\            ffmpeg, ffprobe (se descargan solos)
models\         whisper, clip-image, clip-text (se descargan solos), phrases (al pulsar «Preparar»)
data\           catalog.db, thumbs.db, vectors.db, passages.db, settings.json, backups\
```

`data\` es lo único personal. `DIOGENES_DATA` cambia su ubicación.

| Clave de `settings.json` | Por defecto | Descripción |
|---|---|---|
| `scan_threads` | `3` | Hilos de lectura por escaneo. |
| `max_parallel` | `1` | Trabajos de disco simultáneos. |
| `whisper_lang` | `es` | Idioma de la transcripción; `auto` para detectarlo. |
| `use_gpu` | `true` | Transcripción y búsqueda visual en la GPU NVIDIA. |
| `auto_backup_days` | `7` | Días entre copias del catálogo. |
| `backup_dir` | vacío | Carpeta adicional para las copias. |
| `auto_rescan` | `false` | Re-escanear los cambios al conectar un disco conocido. |
| `view` | `grid` | `grid` o `list`. |
| `thumb_size` | `200` | Tamaño de las miniaturas en la cuadrícula (px). |
| `show_aux` | `false` | Mostrar los ficheros auxiliares. |
| `appearance` | `system` | Aspecto: `system` (el de Windows), `day` o `night`. |
| `mcp` | apagado | Permisos de los modelos; se editan en Preferencias. |

## Requisitos

- Windows 10 u 11 de 64 bits.
- Opcional: GPU NVIDIA para transcripción y búsqueda visual rápidas.
- Unos 12 GB libres para el programa y sus componentes, más el catálogo.

## Desarrollo

El programa entero está en `app/`; las órdenes se lanzan desde esa carpeta.

```
runtime\python.exe -I -m unittest discover -s app\tests -t app
powershell -ExecutionPolicy Bypass -File tools\compilar.ps1
runtime\python.exe -I tools\icono.py
runtime\python.exe -I tools\letrero.py
```

Pruebas sin red. `compilar.ps1` compila el lanzador (`launcher\Launcher.cs`, csc de .NET Framework) con el icono de `skins\libro\logo\diogenes.ico`, que genera `icono.py`. `letrero.py` genera el letrero animado de este documento. Capturas: `tools\disco_demo.py`, `tools\catalogo_demo.py` y `tools\hacer_capturas.py`, en ese orden.

## Láminas

[![Panel de la lámina](docs/screenshots/laminas.gif)](https://jaimealekos.github.io/diogenes/)

El panel izquierdo muestra una de diecisiete láminas grabadas según lo que hace el programa: reposo, escaneo, transcripción, búsqueda, copias de discos, fallos, espera de un disco. Las láminas son fijas; el movimiento (llama del farol, agua, viento, respiración, la sombra de un reloj de sol que marca la hora real) se dibuja encima en cada fotograma. Los trabajos con avance imprimen la lámina de arriba abajo. Guion completo, láminas y movimiento en [jaimealekos.github.io/diogenes](https://jaimealekos.github.io/diogenes/).

## Licencia

MIT. Ver [LICENSE](LICENSE). Componentes de terceros en [AVISOS.md](app/AVISOS.md).
