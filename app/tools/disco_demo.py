"""Disco de ejemplo para las capturas: un rodaje documental ficticio sobre Diógenes.

Genera dos carpetas que hacen de discos de rodaje a partir de las láminas del
skin: vídeos con movimiento de cámara y narración en castellano (voz de Windows),
fotos con EXIF y una entrevista solo en audio. Así la transcripción y la búsqueda
visual trabajan sobre contenido real sin usar datos de nadie.

Uso, desde la raíz del repositorio:
    runtime\\python.exe -I tools\\disco_demo.py <carpeta>

Exige bin\\ffmpeg.exe (lo descarga Diogenes al arrancar) y una voz es-ES de Windows.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = ROOT / "bin" / "ffmpeg.exe"
PLATES = ROOT / "skins" / "libro" / "laminas"
NO_WINDOW = 0x08000000
FPS = 25
CLIP_SECONDS = 12

# Una frase de narración por lámina: es lo que la transcripción encontrará.
NARRATION = {
    "L01": "Diógenes toma el sol a la puerta de su tonel mientras el perro duerme a sus pies.",
    "L02": "De noche duerme dentro del tonel, con el farol encendido a su lado.",
    "L03": "A pleno día recorre el ágora con un farol en la mano. Busco a un hombre, dice.",
    "L04": "Un forastero llega a Corinto y Diógenes le alumbra la cara con el farol.",
    "L05": "Su perro vuelve corriendo por el camino de los cipreses.",
    "L06": "Cuenta las columnas del pórtico tocándolas una a una con el bastón.",
    "L07": "Ordena las tablillas de cera sobre el suelo de la plaza.",
    "L08": "Interrumpe la lección de un filósofo levantando el dedo.",
    "L09": "Ve a un muchacho beber con las manos en la fuente y tira su cuenco.",
    "L10": "Pide limosna a una estatua para acostumbrarse a que le digan que no.",
    "L11": "Alejandro le ofrece lo que quiera. Apártate, que me tapas el sol.",
    "L12": "Espera sentado en el camino a que vuelva alguien.",
    "L13": "Guarda sus pocas cosas en una alforja.",
    "L14": "Lee la hora junto al reloj de sol de la plaza.",
}

# disco -> jornada -> [(lámina, tipo, resolución)]; tipo: video, foto o audio
DISKS = {
    "RODAJE-CORINTO": {
        "2019-06-03_Corinto_puerto": [("L01", "video", "1080"), ("L02", "video", "1080"), ("L01", "foto", ""),
                                      ("L02", "foto", "")],
        "2021-09-14_Corinto_agora": [("L03", "video", "2160"), ("L04", "video", "1080"), ("L03", "foto", ""),
                                     ("L04", "audio", "")],
        "2024-05-14_Corinto_porticos": [("L06", "video", "2160"), ("L07", "video", "1080"), ("L06", "foto", ""),
                                        ("L07", "foto", "")],
        "2024-05-15_Corinto_fuente": [("L09", "video", "1080"), ("L08", "video", "1080"), ("L09", "foto", "")],
    },
    "RODAJE-ATENAS": {
        "2022-03-08_Atenas_camino": [("L05", "video", "1080"), ("L12", "video", "1080"), ("L05", "foto", ""),
                                     ("L12", "audio", "")],
        "2025-10-21_Atenas_plaza": [("L10", "video", "2160"), ("L11", "video", "1080"), ("L14", "video", "1080"),
                                    ("L13", "foto", ""), ("L11", "foto", "")],
    },
}

CAMERAS = {"video": "A", "foto": "IMG", "audio": "ZOOM"}


def run(cmd: list[str]) -> None:
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NO_WINDOW)
    if done.returncode != 0:
        raise RuntimeError(f"Falló {Path(cmd[0]).name}: {done.stderr[-800:]}")


def speak(text: str, wav: Path) -> None:
    """Narración con la voz es-ES de Windows (System.Speech)."""
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'es-ES' } | "
              "Select-Object -First 1; if (-not $v) { throw 'Falta una voz es-ES de Windows' }; "
              "$s.SelectVoice($v.VoiceInfo.Name); $s.Rate = -1; "
              f"$s.SetOutputToWaveFile('{wav}'); $s.Speak($env:NARRACION); $s.Dispose()")
    env = dict(os.environ, NARRACION=text)
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                          env=env, creationflags=NO_WINDOW)
    if done.returncode != 0 or not wav.is_file():
        raise RuntimeError(f"No se pudo sintetizar la narración: {done.stderr[-400:]}")


def video(plate: Path, wav: Path, out: Path, res: str, when: datetime, zoom_in: bool) -> None:
    w, h = (3840, 2160) if res == "2160" else (1920, 1080)
    frames = FPS * CLIP_SECONDS
    z = "min(1+0.0012*on,1.3)" if zoom_in else "max(1.3-0.0012*on,1)"
    vf = (f"scale={w}:-2,crop={w}:{h}:0:(ih-{h})*0.35,"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={FPS}")
    run([str(FFMPEG), "-y", "-loglevel", "error", "-loop", "1", "-i", str(plate), "-i", str(wav),
         "-filter_complex", f"[0:v]{vf}[v];[1:a]apad[a]", "-map", "[v]", "-map", "[a]",
         "-t", str(CLIP_SECONDS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "96k", "-metadata", f"creation_time={when.isoformat()}Z", str(out)])


def audio(wav: Path, out: Path) -> None:
    run([str(FFMPEG), "-y", "-loglevel", "error", "-i", str(wav), "-af", "apad=pad_dur=2",
         "-c:a", "pcm_s16le", "-ar", "48000", str(out)])


def photo(plate: Path, out: Path, when: datetime, index: int) -> None:
    img = Image.open(plate).convert("RGB")
    w, h = img.size
    box = (0, int(h * 0.15), w, int(h * 0.15) + int(w * 2 / 3)) if index % 2 else (0, 0, w, h)
    shot = img.crop(box).resize((3000, 2000) if index % 2 else (2000, 3000), Image.LANCZOS)
    exif = Image.Exif()
    exif[0x010F] = "Ejemplo"  # Make (EXIF solo admite ASCII)
    exif[0x0110] = "EX-1"  # Model
    exif[0x0132] = when.strftime("%Y:%m:%d %H:%M:%S")  # DateTime
    shot.save(out, "JPEG", quality=88, exif=exif.tobytes())


def build(target: Path) -> None:
    if not FFMPEG.is_file():
        raise SystemExit("Falta bin\\ffmpeg.exe: abre Diogenes una vez para que lo descargue.")
    tmp = target / "_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    for disk, days in DISKS.items():
        for day, items in days.items():
            folder = target / disk / day
            folder.mkdir(parents=True, exist_ok=True)
            base = datetime.strptime(day[:10], "%Y-%m-%d").replace(hour=9)
            for n, (plate_id, kind, res) in enumerate(items, start=1):
                when = base.replace(hour=9 + n, minute=7 * n)
                plate = PLATES / f"{plate_id}.jpg"
                ext = {"video": "MP4", "foto": "JPG", "audio": "WAV"}[kind]
                out = folder / f"{CAMERAS[kind]}{n:03d}_{plate_id}.{ext}"
                if out.exists():
                    continue
                wav = tmp / f"{plate_id}.wav"
                if kind != "foto" and not wav.exists():
                    speak(NARRATION[plate_id], wav)
                if kind == "video":
                    video(plate, wav, out, res, when, zoom_in=n % 2 == 1)
                elif kind == "audio":
                    audio(wav, out)
                else:
                    photo(plate, out, when, n)
                stamp = when.timestamp()
                os.utime(out, (stamp, stamp))
                print(f"{disk}/{day}/{out.name}", flush=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
