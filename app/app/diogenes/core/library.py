"""API de alto nivel del catálogo. La interfaz (cualquier skin) habla solo con esta capa."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass

from . import db, excludes, query as Q
from .util import MEDIA_KINDS, VISUAL_KINDS_SQL, now_iso, norm


@dataclass
class SearchResult:
    ids: list[int]
    query: Q.Query
    elapsed: float
    disks: int = 0


class Library:
    def __init__(self):
        self.con = db.catalog()
        self.thc = db.thumbs()

    # ------------------------------------------------------------------ colecciones
    def collections(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM collections ORDER BY sort, name COLLATE NOCASE").fetchall()

    def add_collection(self, name: str) -> int:
        name = name.strip()
        r = self.con.execute("SELECT id FROM collections WHERE name=?", (name,)).fetchone()
        if r:
            return r["id"]
        n = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM collections").fetchone()[0]
        return self.con.execute("INSERT INTO collections(name, sort, created) VALUES(?,?,?)",
                                (name, n, now_iso())).lastrowid

    def rename_collection(self, cid: int, name: str) -> None:
        self.con.execute("UPDATE collections SET name=? WHERE id=?", (name.strip(), cid))

    def delete_collection(self, cid: int) -> bool:
        if self.con.execute("SELECT 1 FROM disks WHERE collection_id=?", (cid,)).fetchone():
            return False
        self.con.execute("DELETE FROM collections WHERE id=?", (cid,))
        return True

    # ------------------------------------------------------------------ discos
    def disks(self, collection_id: int | None = None) -> list[sqlite3.Row]:
        if collection_id is None:
            return self.con.execute("SELECT * FROM disks ORDER BY name COLLATE NOCASE").fetchall()
        return self.con.execute("SELECT * FROM disks WHERE collection_id=? ORDER BY name COLLATE NOCASE",
                                (collection_id,)).fetchall()

    def disk(self, did: int) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM disks WHERE id=?", (did,)).fetchone()

    def find_disk_for_volume(self, vol) -> sqlite3.Row | None:
        # Una copia clonada sector a sector tiene el mismo serial que A: no debe confundirse.
        if getattr(vol, "copy_of", None) is not None:
            return None
        if vol.uuid:
            if self.con.execute("SELECT 1 FROM backups WHERE uuid=?", (vol.uuid,)).fetchone():
                return None
            r = self.con.execute("SELECT * FROM disks WHERE uuid=?", (vol.uuid,)).fetchone()
            if r:
                return r
        r = self.con.execute("SELECT * FROM disks WHERE serial=? AND serial<>''", (vol.serial,)).fetchall()
        if len(r) == 1:
            return r[0]
        for x in r:
            if (x["total_bytes"] or 0) == vol.total:
                return x
        return None

    def add_disk(self, vol, name: str, collection_id: int, opt_whisper: bool, opt_visual: bool,
                 disk_uuid: str | None, opt_exclude: str | None = None) -> int:
        return self.con.execute(
            "INSERT INTO disks(collection_id,name,label,serial,uuid,fs,model,total_bytes,free_bytes,added,last_seen,"
            "last_letter,opt_whisper,opt_visual,opt_exclude) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (collection_id, name.strip(), vol.label, vol.serial, disk_uuid, vol.fs, vol.model, vol.total, vol.free,
             now_iso(), now_iso(), vol.letter, int(opt_whisper), int(opt_visual),
             excludes.DEFAULT_JSON if opt_exclude is None else opt_exclude)).lastrowid

    def update_disk(self, did: int, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE disks SET {sets} WHERE id=?", list(fields.values()) + [did])

    def touch_disk(self, did: int, vol) -> None:
        self.con.execute("UPDATE disks SET last_seen=?, last_letter=?, free_bytes=?, total_bytes=? WHERE id=?",
                         (now_iso(), vol.letter, vol.free, vol.total, did))

    def delete_disk(self, did: int) -> None:
        ids = [r[0] for r in self.con.execute("SELECT id FROM files WHERE disk_id=?", (did,))]
        folder_ids = [r[0] for r in self.con.execute("SELECT id FROM folders WHERE disk_id=?", (did,))]
        with db.Tx(self.con):
            db.purge(self.con, ids, folder_ids)
            self.con.execute("DELETE FROM backups WHERE disk_id=?", (did,))
            self.con.execute("DELETE FROM disks WHERE id=?", (did,))
        db.purge_media(ids)

    def disk_breakdown(self, did: int) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT kind, COUNT(*) c, SUM(size) s, SUM(COALESCE(duration,0)) d FROM files WHERE disk_id=? "
            "GROUP BY kind ORDER BY s DESC", (did,)).fetchall()

    def disk_live(self, did: int) -> dict:
        """Totales calculados al momento (válidos aunque el análisis siga en marcha)."""
        r = self.con.execute(
            "SELECT COUNT(*) c, SUM(size) s, SUM(COALESCE(duration,0)) d, MIN(shoot_date) a, MAX(shoot_date) b "
            "FROM files WHERE disk_id=? AND kind NOT IN ('sidecar','card')", (did,)).fetchone()
        cams = self.con.execute("SELECT camera, COUNT(*) c FROM files WHERE disk_id=? AND camera IS NOT NULL "
                                "GROUP BY camera ORDER BY c DESC LIMIT 6", (did,)).fetchall()
        return {"files": r["c"] or 0, "size": r["s"] or 0, "secs": r["d"] or 0, "date_min": r["a"],
                "date_max": r["b"], "cameras": ", ".join(f"{x['camera']} ({x['c']})" for x in cams)}

    def disk_pending(self, did: int) -> dict:
        media = ", ".join(f"'{k}'" for k in MEDIA_KINDS)
        r = self.con.execute(
            f"SELECT SUM(CASE WHEN probe=0 AND kind IN ({media}) THEN 1 ELSE 0 END) pend, "
            "SUM(CASE WHEN kind IN ('video','audio') AND tr_state=0 AND duration>=5 THEN 1 ELSE 0 END) tr, "
            f"SUM(CASE WHEN nthumbs>0 AND emb_state=0 AND kind IN ({VISUAL_KINDS_SQL}) THEN 1 ELSE 0 END) emb "
            "FROM files WHERE disk_id=?", (did,)).fetchone()
        return {"probe": r["pend"] or 0, "whisper": r["tr"] or 0, "visual": r["emb"] or 0}

    # ------------------------------------------------------------------ copias
    def backups(self, disk_id: int | None = None) -> list[sqlite3.Row]:
        if disk_id is None:
            return self.con.execute("SELECT * FROM backups ORDER BY id").fetchall()
        return self.con.execute("SELECT * FROM backups WHERE disk_id=? ORDER BY id", (disk_id,)).fetchall()

    def backup(self, bid: int) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM backups WHERE id=?", (bid,)).fetchone()

    def backup_by_uuid(self, uuid: str) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM backups WHERE uuid=?", (uuid,)).fetchone()

    def add_backup(self, disk_id: int, vol, disk_uuid: str, mirror_dir: str = "") -> int:
        if self.backup_by_uuid(disk_uuid):
            raise ValueError(f"el uuid {disk_uuid} ya está registrado como copia")
        if self.con.execute("SELECT 1 FROM disks WHERE uuid=?", (disk_uuid,)).fetchone():
            raise ValueError(f"el uuid {disk_uuid} es el de un disco")
        mirror_dir = (mirror_dir or "").strip()
        if mirror_dir and not mirror_dir.endswith("\\"):
            mirror_dir += "\\"
        now = now_iso()
        return self.con.execute(
            "INSERT INTO backups(disk_id,uuid,serial,label,fs,model,total_bytes,free_bytes,mirror_dir,"
            "added,last_seen,last_letter) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (disk_id, disk_uuid, vol.serial, vol.label, vol.fs, vol.model, vol.total, vol.free,
             mirror_dir, now, now, vol.letter)).lastrowid

    def update_backup(self, bid: int, **fields) -> None:
        if not fields:
            return
        cols = {r["name"] for r in self.con.execute("PRAGMA table_info(backups)")}
        bad = sorted(set(fields) - cols)
        if bad:
            raise ValueError(f"columnas desconocidas en backups: {', '.join(bad)}")
        sets = ", ".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE backups SET {sets} WHERE id=?", list(fields.values()) + [bid])

    def touch_backup(self, bid: int, vol) -> None:
        self.con.execute("UPDATE backups SET last_seen=?, last_letter=?, free_bytes=?, total_bytes=? WHERE id=?",
                         (now_iso(), vol.letter, vol.free, vol.total, bid))

    def remove_backup(self, bid: int) -> None:
        self.con.execute("DELETE FROM backups WHERE id=?", (bid,))

    def promote_backup(self, bid: int, vol, new_uuid: str) -> None:
        row = self.backup(bid)
        if row is None:
            raise ValueError(f"no existe la copia {bid}")
        if (row["mirror_dir"] or "") != "":
            raise ValueError("la copia guarda solo una carpeta, no el disco entero")
        with db.Tx(self.con):
            self.con.execute(
                "UPDATE disks SET uuid=?, serial=?, label=?, fs=?, model=?, total_bytes=?, free_bytes=?, "
                "last_letter=?, last_seen=? WHERE id=?",
                (new_uuid, vol.serial, vol.label, vol.fs, vol.model, vol.total, vol.free, vol.letter,
                 now_iso(), row["disk_id"]))
            self.con.execute("DELETE FROM backups WHERE id=?", (bid,))

    def set_closed(self, did: int, closed: bool) -> None:
        self.con.execute("UPDATE disks SET closed=? WHERE id=?", (int(bool(closed)), did))

    def set_backup_offsite(self, did: int, on: bool) -> None:
        """Marca a mano que el disco tiene una copia correcta guardada fuera (vacío = sin marca)."""
        self.con.execute("UPDATE disks SET backup_offsite=? WHERE id=?", (now_iso() if on else "", did))

    # ------------------------------------------------------------------ totales
    def totals(self) -> dict:
        r = self.con.execute("SELECT COUNT(*) disks, SUM(total_bytes) cap FROM disks").fetchone()
        f = self.con.execute("SELECT COUNT(*) n, SUM(size) s, SUM(duration) d FROM files "
                             "WHERE kind NOT IN ('sidecar','card')").fetchone()
        cols = self.con.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
        return {"disks": r["disks"] or 0, "files": f["n"] or 0, "size": f["s"] or 0,
                "secs": f["d"] or 0, "collections": cols, "capacity": r["cap"] or 0}

    # ------------------------------------------------------------------ búsqueda
    def search(self, text: str, extra_ids: list[int] | None = None) -> SearchResult:
        t0 = time.perf_counter()
        q = Q.parse(text)
        sql, args = Q.build_sql(q)
        try:
            ids = [r[0] for r in self.con.execute(sql, args)]
        except sqlite3.OperationalError as ex:
            q.errors.append(f"error de búsqueda: {ex}")
            ids = []
        if extra_ids is not None:
            allowed = set(ids)
            ids = [i for i in extra_ids if i in allowed]
        disk_ids: set[int] = set()
        for i in range(0, len(ids), 800):
            chunk = ids[i:i + 800]
            marks = ",".join("?" * len(chunk))
            disk_ids.update(r[0] for r in self.con.execute(
                f"SELECT DISTINCT disk_id FROM files WHERE id IN ({marks})", chunk))
        disks = len(disk_ids)
        return SearchResult(ids=ids, query=q, elapsed=time.perf_counter() - t0, disks=disks)

    FILE_COLS = ("f.id, f.disk_id, f.folder_id, f.name, f.ext, f.path, f.size, f.ctime, f.mtime, f.kind, "
                 "f.shoot_date, f.shoot_src, f.duration, f.width, f.height, f.fps, f.interlaced, f.vcodec, "
                 "f.acodec, f.bitrate, f.achannels, f.asr, f.timecode, f.camera, f.extra, f.rating, f.notes, "
                 "f.nthumbs, f.probe, f.tr_state, f.emb_state, d.name AS disk_name, d.last_letter, d.serial, d.uuid")

    def rows(self, ids: list[int]) -> dict[int, sqlite3.Row]:
        out: dict[int, sqlite3.Row] = {}
        for i in range(0, len(ids), 800):
            chunk = ids[i:i + 800]
            for r in self.con.execute(
                    f"SELECT {self.FILE_COLS} FROM files f JOIN disks d ON d.id=f.disk_id "
                    f"WHERE f.id IN ({','.join('?' * len(chunk))})", chunk):
                out[r["id"]] = r
        return out

    def file(self, fid: int) -> sqlite3.Row | None:
        return self.rows([fid]).get(fid)

    def sidecars(self, fid: int) -> list[sqlite3.Row]:
        return self.con.execute("SELECT id, name, path, size FROM files WHERE sidecar_of=?", (fid,)).fetchall()

    # ------------------------------------------------------------------ explorador
    def folder(self, fid: int) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM folders WHERE id=?", (fid,)).fetchone()

    def root_folder(self, did: int) -> sqlite3.Row | None:
        return self.con.execute("SELECT * FROM folders WHERE disk_id=? AND path=''", (did,)).fetchone()

    def subfolders(self, fid: int) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM folders WHERE parent_id=? ORDER BY name COLLATE NOCASE",
                                (fid,)).fetchall()

    def folder_files(self, fid: int, show_aux: bool = False) -> list[int]:
        cond = "" if show_aux else " AND kind NOT IN ('sidecar','card')"
        return [r[0] for r in self.con.execute(
            f"SELECT id FROM files WHERE folder_id=?{cond} ORDER BY name COLLATE NOCASE", (fid,))]

    def folder_chain(self, fid: int) -> list[sqlite3.Row]:
        chain = []
        seen = set()
        while fid is not None and fid not in seen:
            seen.add(fid)
            r = self.folder(fid)
            if r is None:
                break
            chain.append(r)
            fid = r["parent_id"]
        return list(reversed(chain))

    def find_folders_by_name(self, text: str, limit: int = 200) -> list[sqlite3.Row]:
        terms = norm(text).split()
        if not terms:
            return []
        rows = self.con.execute(
            "SELECT fo.id, fo.disk_id, fo.name, fo.path, fo.date_hint, fo.file_count, fo.total_size, "
            "fo.media_seconds, d.name AS disk_name FROM folders fo JOIN disks d ON d.id=fo.disk_id "
            "WHERE fo.path<>'' AND fo.name IS NOT NULL AND fo.name<>''").fetchall()
        hits = [r for r in rows if all(t in norm(r["name"]) for t in terms)]
        hits.sort(key=lambda r: (0 if norm(r["name"]).startswith(terms[0]) else 1,
                                 len(r["name"]), norm(r["name"]), norm(r["disk_name"] or "")))
        return hits[:limit]

    def find_files_by_name(self, text: str, limit: int = 200) -> list[sqlite3.Row]:
        terms = norm(text).split()
        if not terms:
            return []
        long_terms = [t for t in terms if len(t) >= 3]
        short_terms = [t for t in terms if len(t) < 3]
        sql = ("SELECT f.id, f.folder_id, f.disk_id, f.name, f.path, f.kind, f.shoot_date, "
               "d.name AS disk_name FROM files f JOIN disks d ON d.id=f.disk_id "
               "WHERE f.kind NOT IN ('sidecar','card') AND f.name IS NOT NULL AND f.name<>''")
        args: list[object] = []
        if long_terms:
            match = " AND ".join(f'name : "{t.replace(chr(34), chr(34) * 2)}"' for t in long_terms)
            sql += " AND f.id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?)"
            args.append(match)
        for t in short_terms:
            sql += " AND f.norm LIKE ?"
            args.append(f"%{t}%")
        sql += " ORDER BY f.name COLLATE NOCASE, f.path"
        rows = self.con.execute(sql, args).fetchall()
        hits = [r for r in rows if all(t in norm(r["name"]) for t in terms)]
        return hits[:limit]

    # ------------------------------------------------------------------ miniaturas
    def thumb(self, fid: int, idx: int = 0) -> bytes | None:
        r = self.thc.execute("SELECT data FROM thumbs WHERE file_id=? AND idx=?", (fid, idx)).fetchone()
        return r[0] if r else None

    # ------------------------------------------------------------------ edición
    def set_rating(self, ids, v: int) -> None:
        if isinstance(ids, int):
            ids = [ids]
        else:
            ids = list(ids)
        if not ids:
            return
        stars = max(0, min(5, int(v)))
        with db.Tx(self.con):
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                self.con.execute(f"UPDATE files SET rating=? WHERE id IN ({marks})", [stars] + chunk)

    def selection_totals(self, ids) -> dict:
        uniq = list(dict.fromkeys(ids))
        size = 0
        seconds = 0.0
        disks: set[str] = set()
        for i in range(0, len(uniq), 800):
            chunk = uniq[i:i + 800]
            marks = ",".join("?" * len(chunk))
            row = self.con.execute(
                f"SELECT COALESCE(SUM(size),0), COALESCE(SUM(duration),0) FROM files WHERE id IN ({marks})",
                chunk).fetchone()
            size += row[0] or 0
            seconds += row[1] or 0
            for name, in self.con.execute(
                    f"SELECT DISTINCT d.name FROM files f JOIN disks d ON d.id=f.disk_id "
                    f"WHERE f.id IN ({marks})", chunk):
                disks.add(name)
        return {"size": size, "seconds": seconds,
                "disks": sorted(disks, key=lambda s: (s or "").casefold())}

    def set_notes(self, obj_type: str, oid: int, text: str) -> None:
        table = {"file": "files", "folder": "folders", "disk": "disks"}[obj_type]
        self.con.execute(f"UPDATE {table} SET notes=? WHERE id=?", (text, oid))

    # ------------------------------------------------------------------ etiquetas
    def tags(self) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT t.id, t.name, t.color, COUNT(tl.obj_id) n FROM tags t LEFT JOIN taglinks tl ON tl.tag_id=t.id "
            "GROUP BY t.id ORDER BY t.name COLLATE NOCASE").fetchall()

    def tags_for(self, obj_type: str, oid: int) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT t.name FROM taglinks tl JOIN tags t ON t.id=tl.tag_id WHERE tl.obj_type=? AND tl.obj_id=? "
            "ORDER BY t.name COLLATE NOCASE", (obj_type, oid))]

    def _tag_id(self, name: str) -> int:
        name = name.strip().lstrip("#").lower()
        r = self.con.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
        if r:
            return r[0]
        return self.con.execute("INSERT INTO tags(name) VALUES(?)", (name,)).lastrowid

    def add_tag(self, obj_type: str, oids: list[int], name: str) -> None:
        if not name.strip().lstrip("#"):
            return
        tid = self._tag_id(name)
        with db.Tx(self.con):
            for oid in oids:
                self.con.execute("INSERT OR IGNORE INTO taglinks(tag_id,obj_type,obj_id) VALUES(?,?,?)",
                                 (tid, obj_type, oid))

    def remove_tag(self, obj_type: str, oid: int, name: str) -> None:
        self.con.execute("DELETE FROM taglinks WHERE obj_type=? AND obj_id=? AND tag_id=(SELECT id FROM tags "
                         "WHERE name=?)", (obj_type, oid, name.lower()))

    def rename_tag(self, tid: int, name: str) -> None:
        name = name.strip().lstrip("#").lower()
        other = self.con.execute("SELECT id FROM tags WHERE name=? AND id<>?", (name, tid)).fetchone()
        with db.Tx(self.con):
            if other:  # fusionar
                self.con.execute("UPDATE OR IGNORE taglinks SET tag_id=? WHERE tag_id=?", (other[0], tid))
                self.con.execute("DELETE FROM taglinks WHERE tag_id=?", (tid,))
                self.con.execute("DELETE FROM tags WHERE id=?", (tid,))
            else:
                self.con.execute("UPDATE tags SET name=? WHERE id=?", (name, tid))

    def delete_tag(self, tid: int) -> None:
        with db.Tx(self.con):
            self.con.execute("DELETE FROM taglinks WHERE tag_id=?", (tid,))
            self.con.execute("DELETE FROM tags WHERE id=?", (tid,))

    def tag_names(self) -> list[str]:
        return [r[0] for r in self.con.execute("SELECT name FROM tags ORDER BY name")]

    # ------------------------------------------------------------------ cestas
    def baskets(self) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT b.*, COUNT(bi.file_id) n FROM baskets b LEFT JOIN basket_items bi ON bi.basket_id=b.id "
            "GROUP BY b.id ORDER BY b.created DESC").fetchall()

    def add_basket(self, name: str) -> int:
        return self.con.execute("INSERT INTO baskets(name, created) VALUES(?,?)", (name.strip(), now_iso())).lastrowid

    def rename_basket(self, bid: int, name: str) -> None:
        with db.Tx(self.con):
            self.con.execute("UPDATE baskets SET name=?, origin='' WHERE id=?", (name.strip(), bid))

    def delete_basket(self, bid: int) -> None:
        with db.Tx(self.con):
            self.con.execute("DELETE FROM basket_items WHERE basket_id=?", (bid,))
            self.con.execute("DELETE FROM baskets WHERE id=?", (bid,))

    def basket_add(self, bid: int, fids: list[int]) -> None:
        with db.Tx(self.con):
            if fids:
                self.con.execute("UPDATE baskets SET origin='' WHERE id=?", (bid,))
            for f in fids:
                self.con.execute("INSERT OR IGNORE INTO basket_items(basket_id,file_id,added) VALUES(?,?,?)",
                                 (bid, f, now_iso()))

    def basket_remove(self, bid: int, fids: list[int]) -> None:
        with db.Tx(self.con):
            if fids:
                self.con.execute("UPDATE baskets SET origin='' WHERE id=?", (bid,))
            for f in fids:
                self.con.execute("DELETE FROM basket_items WHERE basket_id=? AND file_id=?", (bid, f))

    def basket_files(self, bid: int) -> list[int]:
        return [r[0] for r in self.con.execute(
            "SELECT bi.file_id FROM basket_items bi JOIN files f ON f.id=bi.file_id WHERE bi.basket_id=? "
            "ORDER BY f.shoot_date", (bid,))]

    def basket_disks(self, bid: int) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT d.*, COUNT(*) n, SUM(f.size) s FROM basket_items bi JOIN files f ON f.id=bi.file_id "
            "JOIN disks d ON d.id=f.disk_id WHERE bi.basket_id=? GROUP BY d.id ORDER BY d.name", (bid,)).fetchall()

    # ------------------------------------------------------------------ búsquedas guardadas
    def saved(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM saved_searches ORDER BY name COLLATE NOCASE").fetchall()

    def save_search(self, name: str, text: str) -> None:
        self.con.execute("INSERT INTO saved_searches(name, query, created) VALUES(?,?,?)", (name, text, now_iso()))

    def delete_saved(self, sid: int) -> None:
        self.con.execute("DELETE FROM saved_searches WHERE id=?", (sid,))

    # ------------------------------------------------------------------ jornadas
    def days(self, collection_id: int | None = None, disk_id: int | None = None) -> dict[str, tuple[int, float]]:
        cond, args = ["f.kind IN ('video','audio','photo','raw')", "f.shoot_date IS NOT NULL"], []
        if disk_id:
            cond.append("f.disk_id=?")
            args.append(disk_id)
        elif collection_id:
            cond.append("f.disk_id IN (SELECT id FROM disks WHERE collection_id=?)")
            args.append(collection_id)
        out = {}
        for r in self.con.execute(
                f"SELECT substr(f.shoot_date,1,10) d, COUNT(*) c, SUM(COALESCE(f.duration,0)) s FROM files f "
                f"WHERE {' AND '.join(cond)} GROUP BY d", args):
            out[r["d"]] = (r["c"], r["s"] or 0)
        return out

    def day_detail(self, day: str) -> list[sqlite3.Row]:
        """Carpetas (jornadas) con material grabado ese día."""
        return self.con.execute(
            "SELECT fo.id folder_id, fo.path, fo.name, d.name disk_name, d.id disk_id, COUNT(*) c, "
            "SUM(COALESCE(f.duration,0)) s, GROUP_CONCAT(DISTINCT f.camera) cams "
            "FROM files f JOIN folders fo ON fo.id=f.folder_id JOIN disks d ON d.id=f.disk_id "
            "WHERE f.shoot_date >= ? AND f.shoot_date < ? AND f.kind IN ('video','audio','photo','raw') "
            "GROUP BY fo.id ORDER BY d.name, fo.path", (day, day + "~")).fetchall()

    def jornadas(self, collection_id: int | None = None, limit: int = 5000) -> list[sqlite3.Row]:
        """Carpetas con fecha en el nombre: la forma natural de organizar jornadas de rodaje."""
        cond, args = ["fo.date_hint IS NOT NULL", "fo.file_count > 0"], []
        if collection_id:
            cond.append("d.collection_id=?")
            args.append(collection_id)
        return self.con.execute(
            f"SELECT fo.*, d.name disk_name FROM folders fo JOIN disks d ON d.id=fo.disk_id "
            f"WHERE {' AND '.join(cond)} AND NOT EXISTS (SELECT 1 FROM folders p WHERE p.id=fo.parent_id "
            f"AND p.date_hint=fo.date_hint) ORDER BY fo.date_hint DESC, fo.name LIMIT ?", args + [limit]).fetchall()

    # ------------------------------------------------------------------ transcripciones
    def transcript(self, fid: int) -> dict | None:
        r = self.con.execute("SELECT * FROM transcripts WHERE file_id=?", (fid,)).fetchone()
        if not r:
            return None
        try:
            segs = json.loads(r["segments"] or "[]")
        except Exception:
            segs = []
        return {"text": r["text"], "segments": segs, "lang": r["lang"]}

    def facets(self) -> dict[str, list[str]]:
        cams = [r[0] for r in self.con.execute(
            "SELECT camera FROM files WHERE camera IS NOT NULL GROUP BY camera ORDER BY COUNT(*) DESC LIMIT 30")]
        return {"cameras": cams}
