"""Lectura de metadatos técnicos y extracción de miniaturas.

- Vídeo/audio: ffprobe + lectura directa de la cabecera MP4/MOV (modelo de cámara y fecha real)
- Sidecar XML de Sony (M4ROOT/CLIP/C0001M01.XML) si existe
- Fotos: EXIF con Pillow; RAW: rawpy (miniatura embebida) + EXIF
- WAV: cabeceras BWF (bext) e iXML de grabadoras
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone

from .. import paths
from .util import camera_name, date_from_name

THUMB_W = 320
THUMB_QUALITY = 68
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def _run(args: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
    # stdin=DEVNULL es imprescindible: si el hijo heredase nuestra entrada estándar (la tubería por la
    # que la interfaz manda pausa/parar, que otro hilo está leyendo), Windows se bloquea al duplicarla.
    return subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                          stdin=subprocess.DEVNULL)


# ----------------------------------------------------------------------------- ffprobe
_TOOL_OPTION_ERRORS = ("unrecognized option", "unknown option", "option not found", "invalid option",
                       "not recognized")


def _probe(path: str) -> tuple[dict | None, str | None]:
    """Devuelve (datos, problema de la herramienta). `problema` es None si falló el fichero."""
    if not os.path.isfile(str(paths.FFPROBE)):
        return None, ("falta ffprobe (bin/ffprobe.exe): no se pueden leer vídeos ni audios; "
                      "instálalo o vuelve a ejecutar la instalación de componentes")
    try:
        r = _run([str(paths.FFPROBE), "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                  path], timeout=90)
    except subprocess.TimeoutExpired:
        return None, None
    except OSError as ex:
        return None, (f"no se pudo ejecutar ffprobe ({ex}): instálalo o vuelve a ejecutar la instalación "
                      "de componentes")
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").lower()
        if any(key in err for key in _TOOL_OPTION_ERRORS):
            return None, ("ffprobe parece una versión caducada (no entiende sus opciones); "
                          "instala la versión actual")
        return None, None
    try:
        return json.loads(r.stdout.decode("utf-8", "replace") or "{}"), None
    except ValueError:
        return None, None


def ffprobe(path: str) -> dict | None:
    data, problem = _probe(path)
    return None if problem else data


def _ratio(s: str | None) -> float | None:
    if not s or s in ("0/0", "0"):
        return None
    try:
        if "/" in s:
            a, b = s.split("/")
            b = float(b)
            return float(a) / b if b else None
        return float(s)
    except Exception:
        return None


def _parse_iso(s: str) -> datetime | None:
    s = s.strip()
    if not s:
        return None
    try:
        s2 = s.replace("Z", "+00:00")
        # fracciones de segundo largas
        s2 = re.sub(r"\.(\d{6})\d+", r".\1", s2)
        return datetime.fromisoformat(s2)
    except Exception:
        pass
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt)
        except Exception:
            continue
    return None


# ----------------------------------------------------------------------------- MP4/MOV boxes
_RX_MODEL = [
    re.compile(rb'modelName="([^"]{2,40})"'),
    re.compile(rb"(Canon EOS[ \w.\-]{1,30}?)\x00"),
    re.compile(rb"(ILCE-\w{1,6}|ILME-\w{1,6}|PXW-\w{1,6}|DSC-\w{1,8}|ZV-\w{1,5})"),
    re.compile(rb"(NIKON (?:D|Z ?)\w{1,6})"),
    re.compile(rb"(Panasonic DC-\w{2,8}|DC-GH\w{1,3})"),
    re.compile(rb"(GoPro [\w ]{2,20}?)\x00"),
    re.compile(rb"(DJI [\w ]{2,20}?)\x00"),
]
_RX_CDATE = re.compile(rb'CreationDate value="([^"]+)"')
_RX_TC = re.compile(rb'LtcChangeTable[^>]*>\s*<LtcChange frameCount="0" value="(\d{8})"')


def _scan_container(path: str, limit: int = 24 * 1024 * 1024) -> dict:
    """Recorre las cajas de nivel superior de un MP4/MOV y busca en moov/uuid/meta
    el modelo de cámara y la fecha de creación (XML NRT de Sony, atoms de Canon)."""
    out: dict = {}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            pos = 0
            blobs: list[bytes] = []
            for _ in range(64):
                if pos + 8 > size:
                    break
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsize, btype = struct.unpack(">I4s", hdr[:8])
                hlen = 8
                if bsize == 1:
                    bsize = struct.unpack(">Q", hdr[8:16])[0]
                    hlen = 16
                elif bsize == 0:
                    bsize = size - pos
                if bsize < 8:
                    break
                if btype in (b"moov", b"uuid", b"meta", b"udta", b"XMP_"):
                    f.seek(pos + hlen)
                    blobs.append(f.read(min(bsize - hlen, limit)))
                pos += bsize
            data = b"".join(blobs)
    except Exception:
        return out
    if not data:
        return out
    for rx in _RX_MODEL:
        m = rx.search(data)
        if m:
            out["camera"] = m.group(1).decode("ascii", "ignore").strip()
            break
    m = _RX_CDATE.search(data)
    if m:
        out["xml_date"] = m.group(1).decode("ascii", "ignore")
    m = _RX_TC.search(data)
    if m:
        v = m.group(1).decode()
        # valor BCD en orden ffssmmhh
        out["timecode"] = f"{v[6:8]}:{v[4:6]}:{v[2:4]}:{v[0:2]}"
    return out


def _sony_sidecar(path: str) -> dict:
    """C0001.MP4 -> C0001M01.XML en la misma carpeta."""
    base, _ = os.path.splitext(path)
    for cand in (base + "M01.XML", base + "M01.xml"):
        if os.path.exists(cand):
            try:
                with open(cand, "rb") as f:
                    data = f.read(256 * 1024)
                out = {}
                m = _RX_MODEL[0].search(data)
                if m:
                    out["camera"] = m.group(1).decode("ascii", "ignore")
                m = _RX_CDATE.search(data)
                if m:
                    out["xml_date"] = m.group(1).decode("ascii", "ignore")
                m = _RX_TC.search(data)
                if m:
                    v = m.group(1).decode()
                    out["timecode"] = f"{v[6:8]}:{v[4:6]}:{v[2:4]}:{v[0:2]}"
                return out
            except Exception:
                return {}
    return {}


# ----------------------------------------------------------------------------- fechas
def _from_ts(ts: float) -> datetime:
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError):
        return datetime(1970, 1, 1) + timedelta(seconds=ts)


def resolve_date(meta_dt: datetime | None, meta_is_utc_ambiguous: bool, mtime: float, folder_date: str | None,
                 duration: float | None, src: str) -> tuple[str, str]:
    """Decide la fecha real de rodaje.

    meta_dt: fecha de metadatos. Si viene con zona horaria se convierte a local.
    meta_is_utc_ambiguous: QuickTime creation_time (puede ser UTC real o la hora local
    escrita como si fuera UTC, depende de la cámara). Se desambigua con la fecha de
    modificación del fichero, que la cámara escribe en hora local.
    """
    local: datetime | None = None
    if meta_dt is not None and meta_dt.year >= 2000:
        if meta_dt.tzinfo is not None and not meta_is_utc_ambiguous:
            local = meta_dt.astimezone().replace(tzinfo=None)
        elif meta_is_utc_ambiguous:
            naive = meta_dt.replace(tzinfo=None)
            as_utc_local = naive.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
            mt = _from_ts(mtime)
            # la cámara cierra el fichero al terminar: mtime ≈ inicio + duración
            d = timedelta(seconds=duration or 0)
            e_utc = abs((as_utc_local + d - mt).total_seconds())
            e_loc = abs((naive + d - mt).total_seconds())
            if min(e_utc, e_loc) > 2 * 86400:
                local = as_utc_local
            else:
                local = as_utc_local if e_utc <= e_loc else naive
        else:
            local = meta_dt
    if local is None:
        local = _from_ts(mtime)
        src = "mtime"
    # la fecha de la carpeta manda si la cámara tenía el reloj mal
    if folder_date:
        try:
            fd = datetime.strptime(folder_date, "%Y-%m-%d")
            if abs((local.date() - fd.date()).days) > 3:
                local = fd.replace(hour=local.hour, minute=local.minute, second=local.second)
                src = "carpeta"
        except Exception:
            pass
    return local.strftime("%Y-%m-%d %H:%M:%S"), src


# ----------------------------------------------------------------------------- análisis
def analyze_av(path: str, mtime: float, folder_date: str | None, kind: str) -> dict:
    info: dict = {"probe": 2}
    pr, problem = _probe(path)
    if problem:
        return {"probe": 0, "_only_probe": True, "warn": problem}
    if not pr:
        info["shoot_date"], info["shoot_src"] = resolve_date(None, False, mtime, folder_date, None, "mtime")
        return info
    fmt = pr.get("format", {}) or {}
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    dur = _ratio(fmt.get("duration"))
    vs = next((s for s in pr.get("streams", []) if s.get("codec_type") == "video"
               and not (s.get("disposition") or {}).get("attached_pic")), None)
    as_ = next((s for s in pr.get("streams", []) if s.get("codec_type") == "audio"), None)
    extra: dict = {}
    if vs and kind == "video":
        w, h = vs.get("width"), vs.get("height")
        rot = 0
        for sd in vs.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(sd.get("rotation") or 0)
        vtags = {k.lower(): v for k, v in (vs.get("tags") or {}).items()}
        if "rotate" in vtags:
            try:
                rot = int(vtags["rotate"])
            except Exception:
                pass
        if abs(rot) in (90, 270) and w and h:
            w, h = h, w
        info["width"], info["height"] = w, h
        info["fps"] = _ratio(vs.get("avg_frame_rate")) or _ratio(vs.get("r_frame_rate"))
        fo = (vs.get("field_order") or "").lower()
        info["interlaced"] = 1 if fo in ("tt", "bb", "tb", "bt") else 0
        info["vcodec"] = vs.get("codec_name")
        prof = vs.get("profile")
        if prof:
            extra["perfil"] = prof
        if vs.get("pix_fmt"):
            extra["pix_fmt"] = vs.get("pix_fmt")
        if vs.get("color_transfer"):
            extra["transfer"] = vs.get("color_transfer")
        if not dur:
            dur = _ratio(vs.get("duration"))
        if vtags.get("timecode"):
            info["timecode"] = vtags["timecode"]
    if as_:
        info["acodec"] = as_.get("codec_name")
        info["achannels"] = as_.get("channels")
        try:
            info["asr"] = int(as_.get("sample_rate") or 0) or None
        except Exception:
            pass
        if as_.get("bits_per_raw_sample") or as_.get("bits_per_sample"):
            extra["bits"] = as_.get("bits_per_raw_sample") or as_.get("bits_per_sample")
    for s in pr.get("streams", []):
        st = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        if s.get("codec_type") == "data" and st.get("timecode") and not info.get("timecode"):
            info["timecode"] = st["timecode"]
    if tags.get("timecode") and not info.get("timecode"):
        info["timecode"] = tags["timecode"]
    info["duration"] = dur
    try:
        info["bitrate"] = int(fmt.get("bit_rate") or 0) or None
    except Exception:
        pass
    if tags.get("encoder"):
        extra["encoder"] = tags["encoder"]

    # cámara y fecha
    cam = tags.get("com.apple.quicktime.model") or tags.get("model")
    make = tags.get("com.apple.quicktime.make") or tags.get("make")
    meta_dt, ambiguous, src = None, False, "meta"
    if tags.get("com.apple.quicktime.creationdate"):
        meta_dt = _parse_iso(tags["com.apple.quicktime.creationdate"])
    container = {}
    sidecar = {}
    if kind == "video" and path.lower().endswith((".mp4", ".mov", ".m4v", ".3gp")):
        sidecar = _sony_sidecar(path)
        container = _scan_container(path)
    c2 = sidecar.get("camera") or container.get("camera")
    if c2:
        cam = c2
    if make and cam and not cam.lower().startswith(make.lower().split()[0]):
        cam = f"{make} {cam}"
    xml_date = sidecar.get("xml_date") or container.get("xml_date")
    if xml_date:
        meta_dt = _parse_iso(xml_date) or meta_dt
        src = "cámara"
    if not info.get("timecode") and (sidecar.get("timecode") or container.get("timecode")):
        info["timecode"] = sidecar.get("timecode") or container.get("timecode")
    if meta_dt is None and tags.get("creation_time"):
        meta_dt = _parse_iso(tags["creation_time"])
        ambiguous = True
    if meta_dt is None and tags.get("date"):
        meta_dt = _parse_iso(tags["date"])
    if kind == "audio" and path.lower().endswith((".wav", ".bwf")):
        bw = parse_wav(path)
        if bw.get("date"):
            meta_dt = _parse_iso(bw["date"])
            src = "bwf"
        if bw.get("timecode") and not info.get("timecode"):
            info["timecode"] = bw["timecode"]
        for k in ("descripcion", "origen", "escena", "toma", "nota", "proyecto"):
            if bw.get(k):
                extra[k] = bw[k]
        if bw.get("origen") and not cam:
            cam = bw["origen"]
    info["camera"] = camera_name(cam)
    info["shoot_date"], info["shoot_src"] = resolve_date(meta_dt, ambiguous, mtime, folder_date, dur, src)
    info["extra"] = json.dumps(extra, ensure_ascii=False) if extra else None
    info["probe"] = 1
    return info


def analyze_photo(path: str, mtime: float, folder_date: str | None, kind: str) -> tuple[dict, list[bytes]]:
    from PIL import Image, ImageOps

    info: dict = {"probe": 2}
    thumbs: list[bytes] = []
    meta_dt = None
    cam = None
    extra: dict = {}
    img = None
    orient = 1
    try:
        if kind == "raw":
            try:
                import rawpy
                with rawpy.imread(path) as raw:
                    sz = raw.sizes
                    info["width"] = sz.crop_width or sz.width
                    info["height"] = sz.crop_height or sz.height
                    try:
                        t = raw.extract_thumb()
                        if t.format == rawpy.ThumbFormat.JPEG:
                            img = Image.open(io.BytesIO(t.data))
                        else:
                            img = Image.fromarray(t.data)
                    except Exception:
                        img = None
            except Exception:
                pass
            try:
                with Image.open(path) as tif:
                    ex = tif.getexif()
                    orient = _exif_orientation(ex)
                    cam, meta_dt = _exif_cam_date(ex)
            except Exception:
                pass
            if img is not None and meta_dt is None:
                ex2 = img.getexif()
                cam2, dt2 = _exif_cam_date(ex2)
                o2 = _exif_orientation(ex2)
                if o2 != 1:
                    orient = o2
                cam = cam or cam2
                meta_dt = dt2
        else:
            img = Image.open(path)
            info["width"], info["height"] = img.size
            try:
                ex = img.getexif()
                orient = _exif_orientation(ex)
                cam, meta_dt = _exif_cam_date(ex)
            except Exception:
                pass
            if img.format == "JPEG":
                img.draft("RGB", (THUMB_W * 2, THUMB_W * 2))
        if orient in (5, 6, 7, 8) and info.get("width") and info.get("height"):
            info["width"], info["height"] = info["height"], info["width"]
        if img is not None:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            if kind == "raw" and img.width < img.height and info.get("width", 0) > info.get("height", 0):
                info["width"], info["height"] = info["height"], info["width"]
            thumbs.append(to_webp(img))
        info["probe"] = 1
    except Exception:
        return {"probe": 2, "_only_probe": True}, []
    info["camera"] = camera_name(cam)
    info["shoot_date"], info["shoot_src"] = resolve_date(meta_dt, False, mtime, folder_date, None, "exif")
    info["extra"] = json.dumps(extra, ensure_ascii=False) if extra else None
    return info, thumbs


def _exif_orientation(ex) -> int:
    try:
        return int(ex.get(0x0112) or 1)
    except Exception:
        return 1


def _exif_cam_date(ex) -> tuple[str | None, datetime | None]:
    if not ex:
        return None, None
    make = ex.get(0x010F)
    model = ex.get(0x0110)
    dt = None
    try:
        sub = ex.get_ifd(0x8769)
        dt = sub.get(0x9003) or sub.get(0x9004)
    except Exception:
        pass
    dt = dt or ex.get(0x0132)
    cam = None
    if model:
        model = str(model).strip("\x00 ")
        make = str(make or "").strip("\x00 ")
        cam = model if (not make or model.lower().startswith(make.lower().split()[0])) else f"{make} {model}"
        if cam.upper().startswith("NIKON CORPORATION"):
            cam = cam.replace("NIKON CORPORATION", "Nikon")
    d = None
    if dt:
        try:
            d = datetime.strptime(str(dt).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
        except Exception:
            d = None
    return cam, d


def to_webp(img, width: int = THUMB_W) -> bytes:
    from PIL import Image

    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if img.width > width:
        h = max(1, round(img.height * width / img.width))
        img = img.resize((width, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=THUMB_QUALITY, method=4)
    return buf.getvalue()


# ----------------------------------------------------------------------------- WAV / BWF
def parse_wav(path: str) -> dict:
    out: dict = {}
    try:
        with open(path, "rb") as f:
            hdr = f.read(12)
            if hdr[:4] not in (b"RIFF", b"RF64") or hdr[8:12] != b"WAVE":
                return out
            for _ in range(64):
                ch = f.read(8)
                if len(ch) < 8:
                    break
                cid, csize = struct.unpack("<4sI", ch)
                if cid == b"bext":
                    data = f.read(min(csize, 4096))
                    f.seek(csize - len(data) + (csize & 1), 1)
                    desc = data[0:256].split(b"\x00")[0].decode("latin-1", "ignore").strip()
                    orig = data[256:288].split(b"\x00")[0].decode("latin-1", "ignore").strip()
                    dte = data[320:330].decode("ascii", "ignore")
                    tme = data[330:338].decode("ascii", "ignore")
                    tref = struct.unpack("<Q", data[338:346])[0] if len(data) >= 346 else 0
                    if desc:
                        out["descripcion"] = desc[:200]
                    if orig:
                        out["origen"] = orig
                    if re.match(r"\d{4}.\d{2}.\d{2}", dte):
                        out["date"] = dte[:4] + "-" + dte[5:7] + "-" + dte[8:10] + " " + tme.replace("-", ":").replace(".", ":")
                    out["_tref"] = tref
                elif cid == b"fmt ":
                    data = f.read(csize)
                    if csize & 1:
                        f.seek(1, 1)
                    out["_sr"] = struct.unpack("<I", data[4:8])[0]
                elif cid == b"iXML":
                    data = f.read(min(csize, 65536))
                    f.seek(csize - len(data) + (csize & 1), 1)
                    txt = data.decode("utf-8", "ignore")
                    for tag, key in (("SCENE", "escena"), ("TAKE", "toma"), ("NOTE", "nota"), ("PROJECT", "proyecto")):
                        m = re.search(rf"<{tag}>([^<]+)</{tag}>", txt)
                        if m and m.group(1).strip():
                            out[key] = m.group(1).strip()
                elif cid == b"data":
                    break
                else:
                    f.seek(csize + (csize & 1), 1)
        if out.get("_tref") and out.get("_sr"):
            secs = out["_tref"] / out["_sr"]
            h, r = divmod(int(secs), 3600)
            m, s = divmod(r, 60)
            out["timecode"] = f"{h:02d}:{m:02d}:{s:02d}:00"
    except Exception:
        pass
    out.pop("_tref", None)
    out.pop("_sr", None)
    return out


# ----------------------------------------------------------------------------- miniaturas de vídeo
def frame_times(duration: float | None) -> list[float]:
    if not duration or duration <= 0:
        return [0.0]
    if duration < 3:
        return [duration * 0.4]
    if duration < 10:
        return [duration * p for p in (0.15, 0.5, 0.85)]
    return [duration * p for p in (0.08, 0.28, 0.5, 0.72, 0.92)]


def video_thumbs(path: str, duration: float | None, tmpdir: str) -> list[bytes]:
    """Extrae varios fotogramas en una sola llamada a ffmpeg (búsqueda por fotograma clave)."""
    from PIL import Image

    times = frame_times(duration)
    args = [str(paths.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for t in times:
        args += ["-skip_frame", "nokey", "-ss", f"{t:.3f}", "-noaccurate_seek", "-i", path]
    outs = []
    vf = f"scale='if(gte(iw,ih),{THUMB_W},-2)':'if(gte(iw,ih),-2,{THUMB_W})',format=yuvj420p"
    for i in range(len(times)):
        o = os.path.join(tmpdir, f"f{i}.jpg")
        outs.append(o)
        args += ["-map", f"{i}:v:0", "-frames:v", "1", "-vf", vf, "-q:v", "3", o]
    res: list[bytes] = []
    try:
        _run(args, timeout=180)
    except Exception:
        pass
    for o in outs:
        try:
            if os.path.exists(o) and os.path.getsize(o) > 0:
                with Image.open(o) as im:
                    im.load()
                    res.append(to_webp(im))
                os.remove(o)
        except Exception:
            pass
    if not res and times != [0.0]:
        # reintento simple al principio del clip
        o = os.path.join(tmpdir, "f0.jpg")
        try:
            _run([str(paths.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", path,
                  "-frames:v", "1", "-vf", vf, "-q:v", "3", o], timeout=120)
            if os.path.exists(o):
                with Image.open(o) as im:
                    im.load()
                    res.append(to_webp(im))
                os.remove(o)
        except Exception:
            pass
    return res


# Forma de onda de los audios: tinta y papel del skin «libro» (skins/libro/skin.json, fg y bg).
WAVE_INK = "2a2117"
WAVE_PAPER = (0xf3, 0xec, 0xdc)


def audio_wave(path: str, tmpdir: str, color: str = WAVE_INK) -> list[bytes]:
    from PIL import Image

    o = os.path.join(tmpdir, "w.png")
    try:
        _run([str(paths.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-t", "600", "-i", path,
              "-filter_complex",
              f"aformat=channel_layouts=mono,showwavespic=s=640x360:colors=0x{color}:scale=sqrt,"
              f"pad=640:360:0:0:color=0x{bytes(WAVE_PAPER).hex()}",
              "-frames:v", "1", o], timeout=180)
        if os.path.exists(o):
            with Image.open(o) as im:
                im.load()
                wave = im.convert("RGBA")
                bg = Image.new("RGB", im.size, WAVE_PAPER)
                bg.paste(wave, mask=wave.getchannel("A"))
                data = to_webp(bg)
            os.remove(o)
            return [data]
    except Exception:
        pass
    return []


def analyze_file(abs_path: str, kind: str, mtime: float, folder_date: str | None) -> tuple[dict, list[bytes]]:
    """Punto de entrada: devuelve (campos para la tabla files, miniaturas webp)."""
    if kind in ("photo", "raw"):
        return analyze_photo(abs_path, mtime, folder_date, kind)
    info = analyze_av(abs_path, mtime, folder_date, kind)
    if info.get("probe") == 0:
        return info, []
    thumbs: list[bytes] = []
    with tempfile.TemporaryDirectory(dir=str(paths.TMP)) as td:
        if kind == "video":
            thumbs = video_thumbs(abs_path, info.get("duration"), td)
        elif kind == "audio":
            thumbs = audio_wave(abs_path, td)
    return info, thumbs


def folder_date_for(rel_path: str) -> str | None:
    """Fecha en el nombre de la carpeta más cercana (de dentro hacia fuera)."""
    parts = rel_path.replace("/", "\\").split("\\")
    for p in reversed(parts):
        d = date_from_name(p)
        if d:
            return d
    return None
