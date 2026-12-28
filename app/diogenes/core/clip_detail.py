"""Ficha, vecinos, carpeta, transcripción y fotogramas de un clip permitido."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import paths
from . import db, drives, media
from .model_access import Access

_MEDIA_FILTER = "f.kind NOT IN ('sidecar', 'card')"


@dataclass(frozen=True)
class Frame:
    file_id: int
    idx: int | None
    second: float | None
    approximate: bool
    data: bytes
    mime: str


class ClipNotFound(Exception):
    pass


class DiskNotConnected(Exception):
    pass


MAX_FOLDER_FILES = 200


def _not_found(file_id: int) -> ClipNotFound:
    return ClipNotFound(f"No hay ningún fichero {file_id} a la vista.")


def _file_row(con: sqlite3.Connection, file_id: int):
    row = con.execute(
        "SELECT f.*, d.name AS disk_name, d.uuid AS disk_uuid, d.serial AS disk_serial "
        "FROM files f JOIN disks d ON d.id = f.disk_id "
        "WHERE f.id = ? AND f.folder_id IN (SELECT folder_id FROM temp.scope)",
        (file_id,),
    ).fetchone()
    if row is None:
        raise _not_found(file_id)
    return row


def _base_sheet(row) -> dict:
    return {
        "id": row["id"],
        "nombre": row["name"],
        "disco": row["disk_name"],
        "ruta": row["path"],
        "carpeta_id": row["folder_id"],
        "fecha": row["shoot_date"],
        "fecha_origen": row["shoot_src"],
        "fecha_dudosa": row["shoot_src"] == "mtime",
        "tipo": row["kind"],
        "duracion": row["duration"],
    }


def _parse_extra(raw):
    if raw is None or raw == "":
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def _find_volume(disk_uuid: str | None, volumes):
    if not disk_uuid:
        return None
    for vol in volumes:
        if getattr(vol, "copy_of", None) is not None:
            continue
        if getattr(vol, "uuid", None) == disk_uuid:
            return vol
    return None


def _volume_root(vol) -> str:
    root = getattr(vol, "root", None)
    if root:
        return str(root)
    letter = getattr(vol, "letter", "")
    if not letter:
        return ""
    text = str(letter)
    return text if text.endswith("\\") else f"{text}\\"


def _has_transcript(con: sqlite3.Connection, row) -> bool:
    if int(row["tr_state"] or 0) == 1:
        return True
    return con.execute("SELECT 1 FROM transcripts WHERE file_id = ?", (row["id"],)).fetchone() is not None


def _tags_for(con: sqlite3.Connection, file_id: int, folder_id: int | None) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT DISTINCT t.name FROM taglinks tl JOIN tags t ON t.id = tl.tag_id "
        "WHERE (tl.obj_type = 'file' AND tl.obj_id = ?) "
        "OR (tl.obj_type = 'folder' AND tl.obj_id = ?) "
        "ORDER BY t.name COLLATE NOCASE",
        (file_id, folder_id),
    )]


def _baskets_for(con: sqlite3.Connection, file_id: int) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT b.name FROM baskets b JOIN basket_items bi ON bi.basket_id = b.id "
        "WHERE bi.file_id = ? ORDER BY b.name COLLATE NOCASE",
        (file_id,),
    )]


def _duplicates_for(con: sqlite3.Connection, row) -> list[int]:
    if row["name"] is None or row["size"] is None:
        return []
    return [r[0] for r in con.execute(
        "SELECT id FROM files WHERE name = ? AND size = ? AND id <> ? "
        "AND folder_id IN (SELECT folder_id FROM temp.scope) ORDER BY id",
        (row["name"], row["size"], row["id"]),
    )]


def _technical_for(con: sqlite3.Connection, row, volumes) -> dict:
    width, height = row["width"], row["height"]
    technical = {
        "camara": row["camera"],
        "resolucion": f"{width}x{height}" if width and height else None,
        "fps": row["fps"],
        "vcodec": row["vcodec"],
        "acodec": row["acodec"],
        "tamano": row["size"],
        "codigo_tiempo": row["timecode"],
        "extra": _parse_extra(row["extra"]),
        "copias": con.execute("SELECT COUNT(*) FROM backups WHERE disk_id = ? AND last_sync IS NOT NULL",
                              (row["disk_id"],)).fetchone()[0],
    }
    vol = _find_volume(row["disk_uuid"], volumes)
    if vol is not None:
        technical["letra"] = str(getattr(vol, "letter", ""))
    return technical


def _marks_for(con: sqlite3.Connection, row) -> dict:
    return {
        "etiquetas": _tags_for(con, row["id"], row["folder_id"]),
        "notas": row["notes"] or "",
        "valoracion": row["rating"] or 0,
        "cestas": _baskets_for(con, row["id"]),
    }


def sheet(con: sqlite3.Connection, access: Access, ids: list[int]) -> list[dict]:
    rows = [_file_row(con, file_id) for file_id in ids]
    data = access.data
    volumes = drives.list_volumes(with_bus=False) if ("technical" in data and rows) else []
    out: list[dict] = []
    for row in rows:
        item = _base_sheet(row)
        if "speech" in data:
            item["tiene_transcripcion"] = _has_transcript(con, row)
        if "images" in data:
            item["miniaturas"] = int(row["nthumbs"] or 0)
        if "technical" in data:
            item["technical"] = _technical_for(con, row, volumes)
        if "marks" in data:
            item["marks"] = _marks_for(con, row)
        item["posibles_duplicados"] = _duplicates_for(con, row)
        out.append(item)
    return out


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def neighbours(con: sqlite3.Connection, file_id: int, count: int = 10) -> list[dict]:
    target = _file_row(con, file_id)
    if not target["shoot_date"] or count <= 0:
        return []
    day = target["shoot_date"][:10]
    rows = con.execute(
        "SELECT f.*, d.name AS disk_name, d.uuid AS disk_uuid, d.serial AS disk_serial "
        "FROM files f JOIN disks d ON d.id = f.disk_id "
        "WHERE f.folder_id IN (SELECT folder_id FROM temp.scope) "
        "AND f.shoot_date IS NOT NULL AND substr(f.shoot_date, 1, 10) = ? "
        f"AND {_MEDIA_FILTER} ORDER BY f.shoot_date, f.id",
        (day,),
    ).fetchall()
    position = next((i for i, row in enumerate(rows) if row["id"] == file_id), None)
    if position is not None:
        before = rows[:position]
        after = rows[position + 1:]
    else:
        before = [r for r in rows if (r["shoot_date"], r["id"]) < (target["shoot_date"], target["id"])]
        after = [r for r in rows if (r["shoot_date"], r["id"]) > (target["shoot_date"], target["id"])]
    selected = before[-count:] + after[:count]
    target_dt = _parse_iso(target["shoot_date"])
    out: list[dict] = []
    for row in selected:
        dt = _parse_iso(row["shoot_date"])
        item = _base_sheet(row)
        item["desfase_segundos"] = (dt - target_dt).total_seconds() if dt and target_dt else None
        item["misma_carpeta"] = row["folder_id"] == target["folder_id"]
        out.append(item)
    return out


def _in_scope(con: sqlite3.Connection, folder_id: int) -> bool:
    return con.execute("SELECT 1 FROM temp.scope WHERE folder_id = ?", (folder_id,)).fetchone() is not None


def _has_allowed_descendant(con: sqlite3.Connection, folder_id: int) -> bool:
    return con.execute(
        "WITH RECURSIVE sub(id) AS ("
        "SELECT id FROM folders WHERE parent_id = ? "
        "UNION ALL SELECT f.id FROM folders f JOIN sub ON f.parent_id = sub.id"
        ") SELECT 1 FROM sub JOIN temp.scope s ON s.folder_id = sub.id LIMIT 1",
        (folder_id,),
    ).fetchone() is not None


def _folder_counts(con: sqlite3.Connection, folder_id: int) -> dict:
    row = con.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(duration), 0) d "
        "FROM files WHERE folder_id = ? AND kind NOT IN ('sidecar', 'card')",
        (folder_id,),
    ).fetchone()
    return {"ficheros": row["n"], "segundos": row["d"]}


def _folder_files(con: sqlite3.Connection, folder_id: int) -> list[dict]:
    rows = con.execute(
        "SELECT f.*, d.name AS disk_name, d.uuid AS disk_uuid, d.serial AS disk_serial "
        "FROM files f JOIN disks d ON d.id = f.disk_id "
        "WHERE f.folder_id = ? AND f.kind NOT IN ('sidecar', 'card') "
        "ORDER BY f.name COLLATE NOCASE LIMIT ?",
        (folder_id, MAX_FOLDER_FILES),
    ).fetchall()
    return [_base_sheet(row) for row in rows]


def _folder_entry(con: sqlite3.Connection, row) -> dict:
    allowed = _in_scope(con, row["id"])
    entry = {"id": row["id"], "nombre": row["name"], "permitida": allowed}
    if allowed:
        entry["recuentos"] = _folder_counts(con, row["id"])
    return entry


def _folder_route(con: sqlite3.Connection, folder_id: int) -> list[dict]:
    steps: list[dict] = []
    seen: set[int] = set()
    current = folder_id
    while current is not None and current not in seen:
        seen.add(current)
        row = con.execute("SELECT id, name, parent_id FROM folders WHERE id = ?", (current,)).fetchone()
        if row is None:
            break
        steps.append({"id": row["id"], "nombre": row["name"], "permitida": _in_scope(con, row["id"])})
        current = row["parent_id"]
    return list(reversed(steps))


def folder(con: sqlite3.Connection, folder_id: int | None) -> dict:
    if folder_id is None:
        disks = con.execute(
            "SELECT DISTINCT d.id, d.name FROM disks d JOIN folders f ON f.disk_id = d.id "
            "WHERE f.id IN (SELECT folder_id FROM temp.scope) ORDER BY d.name COLLATE NOCASE"
        ).fetchall()
        out = []
        for disk in disks:
            root = con.execute(
                "SELECT id FROM folders WHERE disk_id = ? AND "
                "(parent_id IS NULL OR parent_id NOT IN (SELECT id FROM folders WHERE disk_id = ?)) "
                "ORDER BY length(COALESCE(path, '')), id LIMIT 1",
                (disk["id"], disk["id"]),
            ).fetchone()
            out.append({"id": disk["id"], "nombre": disk["name"],
                        "carpeta_id": root["id"] if root else None})
        return {"discos": out}

    row = con.execute(
        "SELECT fo.*, d.name AS disk_name FROM folders fo JOIN disks d ON d.id = fo.disk_id WHERE fo.id = ?",
        (folder_id,),
    ).fetchone()
    if row is None:
        raise _not_found(folder_id)
    allowed = _in_scope(con, folder_id)
    if not allowed and not _has_allowed_descendant(con, folder_id):
        raise _not_found(folder_id)

    children = con.execute(
        "SELECT id, name FROM folders WHERE parent_id = ? ORDER BY name COLLATE NOCASE",
        (folder_id,),
    ).fetchall()
    subfolders: list[dict] = []
    for child in children:
        is_allowed = _in_scope(con, child["id"])
        if not is_allowed and not _has_allowed_descendant(con, child["id"]):
            continue
        subfolders.append(_folder_entry(con, child))

    result = {
        "id": row["id"],
        "nombre": row["name"],
        "disco": row["disk_name"],
        "permitida": allowed,
        "ruta": _folder_route(con, folder_id),
        "subcarpetas": subfolders,
    }
    if allowed:
        result["recuentos"] = _folder_counts(con, folder_id)
        result["ficheros"] = _folder_files(con, folder_id)
        total = result["recuentos"]["ficheros"]
        if total > MAX_FOLDER_FILES:
            result["avisos"] = [f"Se listan {MAX_FOLDER_FILES} de {total} ficheros; "
                                "el resto, con buscar_ficheros y el filtro de carpeta."]
    return result


def _segment_bounds(segment) -> tuple[float, float, str]:
    return float(segment["start"]), float(segment["end"]), str(segment["text"])


def transcript(con: sqlite3.Connection, file_id: int, start: float, end: float | None,
               max_chars: int, access: Access | None = None) -> dict:
    row = _file_row(con, file_id)
    record = con.execute("SELECT lang, segments FROM transcripts WHERE file_id = ?", (file_id,)).fetchone()
    if record is None:
        return {"idioma": None, "segmentos": [], "sigue_en": None}
    try:
        bounds = [_segment_bounds(segment) for segment in json.loads(record["segments"] or "[]")]
    except (TypeError, ValueError, KeyError) as ex:
        raise ValueError(f"La transcripción guardada del fichero {file_id} está dañada: vuelve a transcribirlo "
                         "en Diogenes.") from ex
    candidates = [b for b in bounds
                  if (b[1] > start or b[0] >= start) and (end is None or b[0] < end)]

    chosen: list[tuple[float, float, str]] = []
    total = 0
    sigue_en = None
    for seg_start, seg_end, text in candidates:
        if chosen and total + len(text) > max_chars:
            sigue_en = seg_start
            break
        chosen.append((seg_start, seg_end, text))
        total += len(text)

    show_timecode = access is None or "technical" in access.data
    segments = []
    for seg_start, seg_end, text in chosen:
        segment = {"inicio": seg_start, "fin": seg_end, "texto": text}
        if show_timecode:
            segment["codigo_tiempo"] = timecode_at(row["timecode"], row["fps"], seg_start)
        segments.append(segment)
    return {"idioma": record["lang"], "segmentos": segments, "sigue_en": sigue_en}


def _parse_timecode(timecode: str | None, fps: int) -> tuple[int, int, int, int] | None:
    if not timecode:
        return None
    parts = timecode.split(":")
    if len(parts) != 4 or any(not part.strip().isdigit() for part in parts):
        return None
    hours, minutes, seconds, frames = (int(part) for part in parts)
    if hours >= 24 or minutes >= 60 or seconds >= 60 or frames >= fps:
        return None
    return hours, minutes, seconds, frames


def timecode_at(timecode: str | None, fps: float | None, second: float) -> str | None:
    if fps is None or isinstance(fps, bool):
        return None
    integer_fps = int(round(fps))
    if abs(fps - integer_fps) > 0.01 or not (24 <= integer_fps <= 100):
        return None
    parsed = _parse_timecode(timecode, integer_fps)
    if parsed is None:
        return None
    hours, minutes, seconds, frames = parsed
    total_frames = ((hours * 3600 + minutes * 60 + seconds) * integer_fps) + frames
    total_frames += int(round(second * integer_fps))
    day_frames = 24 * 3600 * integer_fps
    total_frames %= day_frames
    frames_out = total_frames % integer_fps
    total_seconds = total_frames // integer_fps
    seconds_out = total_seconds % 60
    minutes_out = (total_seconds // 60) % 60
    hours_out = (total_seconds // 3600) % 24
    return f"{hours_out:02d}:{minutes_out:02d}:{seconds_out:02d}:{frames_out:02d}"


def stored_frame_times(row) -> list[float] | None:
    """Segundos de las miniaturas guardadas si están completas, con la misma condición `mapped`."""
    if row["kind"] != "video":
        return None
    times = media.frame_times(row["duration"])
    thumbs_path = Path(paths.THUMBS_DB)
    if not thumbs_path.is_file():
        return None
    thc = db.open_readonly(thumbs_path)
    try:
        count = thc.execute("SELECT COUNT(*) FROM thumbs WHERE file_id = ?", (row["id"],)).fetchone()[0]
    finally:
        thc.close()
    return times if count >= len(times) else None


def _stored_frames(con: sqlite3.Connection, row) -> list[Frame]:
    thumbs_path = Path(paths.THUMBS_DB)
    if not thumbs_path.is_file():
        return []
    thc = db.open_readonly(thumbs_path)
    try:
        rows = thc.execute(
            "SELECT idx, data FROM thumbs WHERE file_id = ? ORDER BY idx", (row["id"],)
        ).fetchall()
    finally:
        thc.close()
    kind = row["kind"]
    times = media.frame_times(row["duration"]) if kind == "video" else []
    mapped = kind == "video" and len(rows) >= len(times)
    out: list[Frame] = []
    for position, thumb in enumerate(rows):
        index = thumb["idx"]
        second = None
        if kind == "video" and mapped and 0 <= index < len(times):
            second = round(times[index], 3)
        out.append(Frame(
            file_id=row["id"],
            idx=index,
            second=second,
            approximate=kind == "video",
            data=bytes(thumb["data"]),
            mime="image/webp",
        ))
    return out


def _ffmpeg_args(source: str, second: float, output: str) -> list[str]:
    scale = "scale='if(gte(iw,ih),960,-2)':'if(gte(iw,ih),-2,960)'"
    return [
        str(paths.FFMPEG), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{second:.3f}", "-i", source, "-frames:v", "1", "-vf", scale,
        "-q:v", "3", output,
    ]


def _extract_frames(con: sqlite3.Connection, row, seconds: list[float]) -> list[Frame]:
    if row["kind"] != "video":
        raise ValueError("Solo se pueden sacar fotogramas de un vídeo.")
    if len(seconds) > 6:
        raise ValueError("No se pueden pedir más de seis fotogramas.")
    duration = row["duration"]
    for second in seconds:
        if second is None or second < 0 or (duration is not None and second >= duration):
            raise ValueError(f"El segundo {second} está fuera del clip.")
    if not seconds:
        return []

    volume = _find_volume(row["disk_uuid"], drives.list_volumes(with_bus=False))
    if volume is None:
        raise DiskNotConnected(
            f"Conecta el disco «{row['disk_name']}» para sacar ese fotograma; "
            "mientras, pide las miniaturas guardadas."
        )
    source = os.path.join(_volume_root(volume), str(row["path"]).replace("/", "\\"))
    Path(paths.TMP).mkdir(parents=True, exist_ok=True)
    out: list[Frame] = []
    with tempfile.TemporaryDirectory(dir=str(paths.TMP)) as tmpdir:
        for position, second in enumerate(seconds):
            output = os.path.join(tmpdir, f"frame_{position}.jpg")
            try:
                result = media._run(_ffmpeg_args(source, second, output))
                failed = result.returncode != 0
            except subprocess.TimeoutExpired:
                failed = True
            if failed or not os.path.exists(output) or os.path.getsize(output) == 0:
                raise ValueError(f"No se pudo sacar el segundo {second:g} del fichero {row['id']}: puede haberse "
                                 "movido o estar dañado. Pide las miniaturas guardadas.")
            with open(output, "rb") as handle:
                data = handle.read()
            out.append(Frame(
                file_id=row["id"],
                idx=None,
                second=second,
                approximate=False,
                data=data,
                mime="image/jpeg",
            ))
    return out


def frames(con: sqlite3.Connection, file_id: int, seconds: list[float] | None) -> list[Frame]:
    row = _file_row(con, file_id)
    if seconds is None:
        return _stored_frames(con, row)
    return _extract_frames(con, row, list(seconds))
