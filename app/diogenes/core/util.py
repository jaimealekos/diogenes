"""Utilidades comunes: normalización de texto, formato de tamaños/duraciones, fechas."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime

_ws = re.compile(r"\s+")


def norm(text: str) -> str:
    """Minúsculas sin acentos ni diacríticos (para buscar)."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return t.lower()


def fmt_size(n: int | float | None, dec: int = 1) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1000 or unit == "PB":
            if unit in ("B", "KB"):
                return f"{n:.0f} {unit}"
            return f"{n:.{dec}f} {unit}".replace(".", ",")
        n /= 1000.0
    return f"{n}"


def fmt_dur(sec: float | None, long: bool = False) -> str:
    if sec is None or sec <= 0:
        return "—"
    s = int(round(sec))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    if long:
        if h:
            return f"{h} h {m:02d} min"
        if m:
            return f"{m} min {s:02d} s"
        return f"{s} s"
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_hours(sec: float | None) -> str:
    if not sec:
        return "0 h"
    h = sec / 3600
    if h >= 10:
        return f"{h:,.0f} h".replace(",", ".")
    return f"{h:.1f} h".replace(".", ",")


def fmt_missing(n: int | None, size: int | None) -> str:
    """«falta 1 fichero (20 B)» / «faltan 1.234 ficheros (320,0 GB)»."""
    n = int(n or 0)
    return (f"falta{'' if n == 1 else 'n'} {fmt_int(n)} fichero{'' if n == 1 else 's'} "
            f"({fmt_size(size or 0)})")


def fmt_int(n: int | None) -> str:
    if n is None:
        return "0"
    return f"{int(n):,}".replace(",", ".")


def fmt_date(iso: str | None, with_time: bool = False) -> str:
    """'2021-03-14 10:42:00' -> '14/03/2021' (o con hora)."""
    if not iso:
        return "—"
    try:
        d = iso[:10].split("-")
        out = f"{d[2]}/{d[1]}/{d[0]}"
        if with_time and len(iso) >= 16:
            out += " " + iso[11:16]
        return out
    except Exception:
        return iso


def fmt_fps(fps: float | None, interlaced: bool = False) -> str:
    if not fps:
        return "—"
    suffix = "i" if interlaced else "p"
    for std in (23.976, 29.97, 59.94, 119.88):
        if abs(fps - std) < 0.01:
            return f"{std:g}{suffix}".replace(".", ",")
    if abs(fps - round(fps)) < 0.02:
        return f"{int(round(fps))}{suffix}"
    return f"{fps:.2f}{suffix}".replace(".", ",")


def res_label(w: int | None, h: int | None) -> str:
    if not w or not h:
        return ""
    long_, short = max(w, h), min(w, h)
    if long_ >= 7600:
        return "8K"
    if long_ >= 5700:
        return "6K"
    if long_ >= 3800:
        return "4K"
    if long_ >= 2500:
        return "2.7K" if short < 1500 else "2K"
    if short >= 1080 or long_ >= 1900:
        return "FHD"
    if short >= 720:
        return "HD"
    return "SD"


DATE_PATTERNS = [
    # 2014-01-14, 2021.01.08, 2014_01_14, 20140114
    re.compile(r"(?<!\d)((?:19|20)\d{2})[-._ ]?(0[1-9]|1[0-2])[-._ ]?(0[1-9]|[12]\d|3[01])(?!\d)"),
    # 14-01-2014, 14.01.2014, 14/01/2014
    re.compile(r"(?<!\d)(0[1-9]|[12]\d|3[01])[-._/](0[1-9]|1[0-2])[-._/]((?:19|20)\d{2})(?!\d)"),
]


def date_from_name(name: str) -> str | None:
    """Intenta extraer una fecha AAAA-MM-DD de un nombre de carpeta/fichero."""
    for i, pat in enumerate(DATE_PATTERNS):
        m = pat.search(name)
        if m:
            if i == 0:
                y, mo, d = m.group(1), m.group(2), m.group(3)
            else:
                d, mo, y = m.group(1), m.group(2), m.group(3)
            try:
                date(int(y), int(mo), int(d))
            except ValueError:
                continue
            return f"{y}-{mo}-{d}"
    return None


def iso_local(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


VIDEO_EXT = {"mov", "mp4", "m4v", "mts", "m2ts", "mxf", "avi", "mkv", "wmv", "flv", "mpg", "mpeg",
             "3gp", "webm", "dv", "vob", "mod", "tod", "ts", "r3d", "braw", "insv", "360"}
AUDIO_EXT = {"wav", "mp3", "aac", "m4a", "flac", "aif", "aiff", "ogg", "wma", "bwf", "opus"}
PHOTO_EXT = {"jpg", "jpeg", "png", "tif", "tiff", "heic", "heif", "bmp", "gif", "webp"}
RAW_EXT = {"cr2", "cr3", "nef", "arw", "dng", "raf", "orf", "rw2", "srw", "pef", "nrw", "crw"}
DOC_EXT = {"pdf", "doc", "docx", "odt", "txt", "rtf", "xls", "xlsx", "ods", "ppt", "pptx", "md",
           "prproj", "fcpxml", "aep", "drp", "srt", "csv", "pages", "key", "numbers", "zip", "rar", "7z"}
SIDECAR_EXT = {"thm", "xmp", "xml", "lrv", "cpi", "bim", "smi", "bdm", "mpl", "ppn", "sav", "lrf", "bup", "ifo"}

KIND_LABEL = {
    "video": "vídeo", "audio": "audio", "photo": "foto", "raw": "raw", "doc": "documento",
    "other": "otro", "sidecar": "auxiliar", "card": "tarjeta",
}


def kind_for_ext(ext: str) -> str:
    e = ext.lower()
    if e in VIDEO_EXT:
        return "video"
    if e in AUDIO_EXT:
        return "audio"
    if e in PHOTO_EXT:
        return "photo"
    if e in RAW_EXT:
        return "raw"
    if e in DOC_EXT:
        return "doc"
    if e in SIDECAR_EXT:
        return "sidecar"
    return "other"


MEDIA_KINDS = ("video", "audio", "photo", "raw")
# Tipos con huella visual (CLIP sobre las miniaturas); el audio tiene miniatura de onda, pero no huella.
VISUAL_KINDS = ("video", "photo", "raw")
VISUAL_KINDS_SQL = ", ".join(f"'{k}'" for k in VISUAL_KINDS)

CAMERA_NAMES = {
    "ILCE-7M2": "Sony A7 II", "ILCE-7M3": "Sony A7 III", "ILCE-7M4": "Sony A7 IV",
    "ILCE-7S": "Sony A7S", "ILCE-7SM2": "Sony A7S II", "ILCE-7SM3": "Sony A7S III",
    "ILCE-7RM2": "Sony A7R II", "ILCE-7RM3": "Sony A7R III", "ILCE-7RM4": "Sony A7R IV",
    "ILCE-7RM5": "Sony A7R V", "ILCE-7C": "Sony A7C", "ILCE-7CM2": "Sony A7C II",
    "ILCE-9": "Sony A9", "ILCE-1": "Sony A1", "ILCE-6000": "Sony A6000", "ILCE-6300": "Sony A6300",
    "ILCE-6400": "Sony A6400", "ILCE-6500": "Sony A6500", "ILCE-6600": "Sony A6600",
    "ILCE-6700": "Sony A6700", "ILME-FX3": "Sony FX3", "ILME-FX30": "Sony FX30",
    "ILME-FX6V": "Sony FX6", "ILME-FX6": "Sony FX6", "ILME-FR7": "Sony FR7",
    "ZV-E10": "Sony ZV-E10", "ZV-E1": "Sony ZV-E1", "DSC-RX100M5": "Sony RX100 V",
    "PXW-FS7": "Sony FS7", "PXW-FS5": "Sony FS5", "PXW-Z90": "Sony Z90", "PXW-Z150": "Sony Z150",
    "PXW-Z190": "Sony Z190", "PXW-Z280": "Sony Z280", "PXW-X70": "Sony X70",
}


def camera_name(raw: str | None) -> str | None:
    if not raw:
        return None
    r = raw.strip().strip("\x00").strip()
    if not r:
        return None
    up = r.upper()
    for pre in ("SONY ", "SONY CORPORATION "):
        if up.startswith(pre) and up[len(pre):] in CAMERA_NAMES:
            return CAMERA_NAMES[up[len(pre):]]
    if up in CAMERA_NAMES:
        return CAMERA_NAMES[up]
    if up.startswith("NIKON CORPORATION"):
        return "Nikon" + r[17:]
    if r.lower().startswith("canon eos"):
        return "Canon EOS" + r[9:]
    return r
