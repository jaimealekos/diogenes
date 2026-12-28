"""Escáner de discos. Se ejecuta en un proceso aparte (ver workers/run.py).

Fase 1: recorre carpetas y ficheros (rápido, solo cabeceras del sistema de ficheros). Incremental.
Fase 2: metadatos técnicos y miniaturas de los ficheros multimedia pendientes.
Fase 3: estadísticas de carpetas y disco.
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait
from datetime import datetime, timedelta
from typing import Callable

from . import db, excludes, media
from .reconnect import DiskRoot
from .util import MEDIA_KINDS, date_from_name, kind_for_ext, norm, now_iso

JUNK_DIRS = {"$recycle.bin", "system volume information", ".spotlight-v100", ".trashes", ".fseventsd",
             ".temporaryitems", "recycler", "$windows.~bt", "found.000", ".documentrevisions-v100"}
JUNK_FILES = {"thumbs.db", "desktop.ini", ".ds_store", ".diogenes_id", "ehthumbs.db", "icon\r", ".localized"}
CARD_DIRS = {"thmbnl", "sub", "general", "avf_info", "playlist", "clipinf", "backup", "auxiliary", "canonmsc",
             "misc", "take", "proxy"}


class Control:
    """Pausa/parada controladas desde el proceso de la interfaz."""

    def __init__(self):
        self.run = threading.Event()
        self.run.set()
        self.stop = False

    def wait(self):
        while not self.run.is_set() and not self.stop:
            time.sleep(0.2)


def _from_ts(ts: float) -> datetime:
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError):
        return datetime(1970, 1, 1) + timedelta(seconds=ts)


def _provisional_date(rel_dir: str, name: str, mtime: float) -> tuple[str, str]:
    """Fecha provisional (hasta leer los metadatos): la de la carpeta o la del fichero."""
    t = _from_ts(mtime)
    fd = media.folder_date_for(rel_dir) if rel_dir else None
    if fd:
        d = datetime.strptime(fd, "%Y-%m-%d")
        if abs((t.date() - d.date()).days) > 3:
            return d.replace(hour=t.hour, minute=t.minute, second=t.second).strftime("%Y-%m-%d %H:%M:%S"), "carpeta"
    return t.strftime("%Y-%m-%d %H:%M:%S"), "mtime"


def _is_junk_file(name: str) -> bool:
    n = name.lower()
    return n in JUNK_FILES or n.startswith("._") or n.startswith("~$")


def _card_kind(rel_dir_lower_parts: list[str], ext: str, kind: str) -> str:
    """Ficheros de estructura de tarjeta (no son clips) -> 'card'."""
    parts = rel_dir_lower_parts
    if "m4root" in parts or "xdroot" in parts:
        if parts and parts[-1] in CARD_DIRS or ext in ("bin", "xml", "smi", "bim", "cpi", "mpl", "dat"):
            if not (parts and parts[-1] == "clip" and kind in MEDIA_KINDS):
                return "card" if kind != "sidecar" else "sidecar"
    if "bdmv" in parts and (not parts or parts[-1] != "stream"):
        return "card"
    if parts and parts[-1] in ("canonmsc", "misc") and kind not in MEDIA_KINDS:
        return "card"
    return kind


def scan_disk(disk_id: int, root: str, emit: Callable[[dict], None], ctl: Control, threads: int = 3,
              structure_only: bool = False) -> None:
    con = db.catalog()
    disk = con.execute("SELECT * FROM disks WHERE id=?", (disk_id,)).fetchone()
    if disk is None:
        emit({"ev": "error", "msg": "Disco no encontrado en el catálogo"})
        return
    gen = (disk["gen"] or 0) + 1
    try:
        omitted = excludes.enabled_names(disk["opt_exclude"])
    except (IndexError, KeyError):
        omitted = set()
    root = root if root.endswith("\\") else root + "\\"
    dr = DiskRoot(root, disk, emit, ctl)
    if not dr.ok():
        emit({"ev": "error", "msg": "El disco no está disponible; conéctalo y vuelve a escanear. "
                                     "No se ha escrito nada en el catálogo."})
        return
    try:
        with os.scandir(root) as it:
            next(it, None)
    except OSError as ex:
        if dr.ok():
            emit({"ev": "error", "msg": f"No se puede leer la carpeta raíz del disco ({root}): {ex}. "
                                         "No se ha borrado nada del catálogo."})
        else:
            emit({"ev": "error", "msg": "El disco no está disponible; conéctalo y vuelve a escanear. "
                                         "No se ha escrito nada en el catálogo."})
        return
    con.execute("UPDATE disks SET scan_state='escaneando' WHERE id=?", (disk_id,))

    # ------------------------------------------------------------------ fase 1
    emit({"ev": "phase", "phase": 1, "label": "recorriendo carpetas"})
    old_files = {r["path"]: (r["id"], r["size"], r["mtime"]) for r in
                 con.execute("SELECT id, path, size, mtime FROM files WHERE disk_id=?", (disk_id,))}
    old_folders = {r["path"]: r["id"] for r in con.execute("SELECT id, path FROM folders WHERE disk_id=?", (disk_id,))}
    seen_files: set[int] = set()
    seen_folders: set[int] = set()
    unreadable: list[str] = []
    counters = {"files": 0, "dirs": 0, "bytes": 0, "new": 0, "changed": 0}
    last_emit = [0.0]
    incomplete = False
    root_failed = False

    tx_open = False
    pending = [0]

    def ensure_tx():
        nonlocal tx_open
        if not tx_open:
            con.execute("BEGIN IMMEDIATE")
            tx_open = True

    def commit_tx():
        nonlocal tx_open
        if tx_open:
            con.execute("COMMIT")
            tx_open = False

    def commit_maybe(force: bool = False):
        pending[0] += 1
        if force or pending[0] >= 2000:
            commit_tx()
            pending[0] = 0

    def mark_unreadable(rel: str, ex: OSError):
        if rel not in unreadable:
            unreadable.append(rel)
            emit({"ev": "log", "msg": f"no se ha podido leer «{rel or root}» ({ex}); se conserva en el catálogo"})

    def folder_id_for(rel: str, parent_id: int | None, name: str, st) -> int:
        ensure_tx()
        fid = old_folders.get(rel)
        dh = date_from_name(name) if name else None
        ct = getattr(st, "st_birthtime", None) if st else None
        mt = st.st_mtime if st else None
        if fid is None:
            cur = con.execute("INSERT INTO folders(disk_id,parent_id,name,path,date_hint,ctime,mtime,gen) "
                              "VALUES(?,?,?,?,?,?,?,?)", (disk_id, parent_id, name, rel, dh, ct, mt, gen))
            fid = cur.lastrowid
            old_folders[rel] = fid
        else:
            con.execute("UPDATE folders SET parent_id=?, name=?, date_hint=?, ctime=?, mtime=?, gen=? WHERE id=?",
                        (parent_id, name, dh, ct, mt, gen, fid))
        seen_folders.add(fid)
        commit_maybe()
        return fid

    root_id = folder_id_for("", None, "", None)

    stack: list[tuple[str, int]] = [("", root_id)]
    while stack:
        if ctl.stop:
            break
        if not ctl.run.is_set():
            commit_tx()
            ctl.wait()
        if ctl.stop:
            break
        rel_dir, dir_id = stack.pop()
        abs_dir = dr.root + rel_dir
        rel_parts_lower = [p.lower() for p in rel_dir.split("\\") if p]
        try:
            entries = list(os.scandir(abs_dir))
        except OSError as ex:
            if not dr.ok():
                commit_tx()
                if dr.wait():
                    stack.append((rel_dir, dir_id))
                    continue
                incomplete = True
                break
            if rel_dir == "":
                root_failed = True
                emit({"ev": "error", "msg": f"No se puede leer la carpeta raíz del disco ({root}): {ex}. "
                                             "No se ha borrado nada del catálogo."})
                break
            mark_unreadable(rel_dir, ex)
            continue
        entries.sort(key=lambda e: e.name.lower())
        subdirs = []
        lost = False
        for e in entries:
            rel = (rel_dir + "\\" + e.name) if rel_dir else e.name
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError as ex:
                if not dr.ok():
                    lost = True
                    break
                mark_unreadable(rel, ex)
                continue
            try:
                if is_dir:
                    if (e.name.lower() in JUNK_DIRS or e.name.startswith(".")
                            or e.name.casefold() in omitted):
                        continue
                    try:
                        st = e.stat()
                    except OSError as ex:
                        if not dr.ok():
                            lost = True
                            break
                        mark_unreadable(rel, ex)
                        continue
                    sub_id = folder_id_for(rel, dir_id, e.name, st)
                    counters["dirs"] += 1
                    subdirs.append((rel, sub_id))
                else:
                    try:
                        is_file = e.is_file(follow_symlinks=False)
                    except OSError as ex:
                        if not dr.ok():
                            lost = True
                            break
                        mark_unreadable(rel, ex)
                        continue
                    if not is_file:
                        continue
                    if _is_junk_file(e.name) or e.name.casefold() in omitted:
                        continue
                    try:
                        st = e.stat()
                    except OSError as ex:
                        if not dr.ok():
                            lost = True
                            break
                        mark_unreadable(rel, ex)
                        continue
                    ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
                    kind = _card_kind(rel_parts_lower, ext, kind_for_ext(ext))
                    size = st.st_size
                    mtime = st.st_mtime
                    ctime = getattr(st, "st_birthtime", st.st_ctime)
                    counters["files"] += 1
                    counters["bytes"] += size
                    old = old_files.get(rel)
                    ensure_tx()
                    if old is None:
                        prov, psrc = _provisional_date(rel_dir, e.name, mtime)
                        cur = con.execute(
                            "INSERT INTO files(disk_id,folder_id,name,ext,path,norm,size,ctime,mtime,kind,gen,probe,"
                            "shoot_date,shoot_src) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (disk_id, dir_id, e.name, ext, rel, norm(rel), size, ctime, mtime, kind, gen,
                             0 if kind in MEDIA_KINDS else 3, prov, psrc))
                        fid = cur.lastrowid
                        old_files[rel] = (fid, size, mtime)
                        con.execute("INSERT INTO files_fts(rowid,name,path) VALUES(?,?,?)",
                                    (fid, norm(e.name), norm(rel_dir)))
                        counters["new"] += 1
                    else:
                        fid, osize, omtime = old
                        if osize != size or abs((omtime or 0) - mtime) > 2:
                            con.execute("UPDATE files SET size=?, mtime=?, ctime=?, kind=?, folder_id=?, gen=?, "
                                        "probe=?, nthumbs=0, tr_state=0, emb_state=0 WHERE id=?",
                                        (size, mtime, ctime, kind, dir_id, gen,
                                         0 if kind in MEDIA_KINDS else 3, fid))
                            counters["changed"] += 1
                        else:
                            con.execute("UPDATE files SET gen=?, folder_id=? WHERE id=?", (gen, dir_id, fid))
                    seen_files.add(fid)
                    commit_maybe()
            except OSError as ex:
                if not dr.ok():
                    lost = True
                    break
                mark_unreadable(rel, ex)
                continue
        if lost:
            commit_tx()
            if dr.wait():
                stack.append((rel_dir, dir_id))  # repetir la carpeta entera (es idempotente)
                continue
            incomplete = True
            break
        if root_failed:
            break
        stack.extend(reversed(subdirs))
        now = time.time()
        if now - last_emit[0] > 0.25:
            last_emit[0] = now
            emit({"ev": "progress", "phase": 1, "files": counters["files"], "dirs": counters["dirs"],
                  "bytes": counters["bytes"], "current": rel_dir})
    commit_maybe(force=True)
    commit_tx()

    if root_failed:
        con.execute("UPDATE disks SET scan_state='' WHERE id=?", (disk_id,))
        return
    if ctl.stop or incomplete:
        con.execute("UPDATE disks SET scan_state='interrumpido' WHERE id=?", (disk_id,))
        if incomplete:
            emit({"ev": "error", "msg": "El disco se desconectó y no volvió. No se ha borrado nada del catálogo; "
                                        "vuelve a escanear cuando esté conectado."})
        else:
            emit({"ev": "stopped"})
        return
    if not dr.ok():
        emit({"ev": "error", "msg": "El disco no está disponible al terminar; no se borra nada del catálogo."})
        return

    def protected(rel: str) -> bool:
        for u in unreadable:
            if not u:
                return True
            if rel == u or rel.startswith(u + "\\") or u.startswith(rel + "\\"):
                return True
        return False

    # borrar lo que ya no existe
    gone_files = [fid for path, (fid, _, _) in old_files.items()
                  if fid not in seen_files and not protected(path)]
    gone_folders = [fid for path, fid in old_folders.items()
                    if fid not in seen_folders and not protected(path)]
    if gone_files or gone_folders:
        with db.Tx(con):
            db.purge(con, gone_files, gone_folders)
        if gone_files:
            db.purge_media(gone_files)

    link_sidecars(con, disk_id)
    backfill_dates(con, disk_id)
    compute_stats(con, disk_id)
    con.execute("UPDATE disks SET gen=?, last_scan=?, last_seen=? WHERE id=?", (gen, now_iso(), now_iso(), disk_id))
    emit({"ev": "phase_done", "phase": 1, "files": counters["files"], "dirs": counters["dirs"],
          "new": counters["new"], "changed": counters["changed"], "removed": len(gone_files),
          "unreadable": len(unreadable)})

    if structure_only:
        con.execute("UPDATE disks SET scan_state='' WHERE id=?", (disk_id,))
        emit({"ev": "done"})
        return

    # ------------------------------------------------------------------ fase 2
    analyze_pending(con, disk_id, dr.root, emit, ctl, threads, dr)
    if ctl.stop:
        con.execute("UPDATE disks SET scan_state='interrumpido' WHERE id=?", (disk_id,))
        emit({"ev": "stopped"})
        return

    # ------------------------------------------------------------------ fase 3
    emit({"ev": "phase", "phase": 3, "label": "calculando estadísticas"})
    compute_stats(con, disk_id)
    con.execute("UPDATE disks SET scan_state='' WHERE id=?", (disk_id,))
    try:
        con.execute("INSERT INTO files_fts(files_fts) VALUES('optimize')")
    except Exception:
        pass
    emit({"ev": "done"})


def analyze_pending(con, disk_id: int, root: str, emit, ctl: Control, threads: int = 3,
                    dr: DiskRoot | None = None) -> None:
    if dr is None:
        dr = DiskRoot(root, con.execute("SELECT * FROM disks WHERE id=?", (disk_id,)).fetchone(), emit, ctl)
    wait_lock = threading.Lock()
    rows = con.execute(
        "SELECT f.id, f.path, f.kind, f.mtime, f.size FROM files f WHERE f.disk_id=? AND f.probe=0 "
        "AND f.kind IN ('video','audio','photo','raw') ORDER BY f.path", (disk_id,)).fetchall()
    total = len(rows)
    total_bytes = sum(r["size"] or 0 for r in rows)
    emit({"ev": "phase", "phase": 2, "label": "miniaturas y metadatos", "total": total})
    if not total:
        return
    thc = db.thumbs()
    done = 0
    done_bytes = 0
    t0 = time.time()
    last = 0.0
    batch: list[tuple] = []

    def work(r):
        ctl.wait()
        if ctl.stop:
            return r, None, None
        for attempt in range(3):
            absp = dr.root + r["path"]
            try:
                info, th = media.analyze_file(absp, r["kind"], r["mtime"] or 0, media.folder_date_for(r["path"]))
            except Exception as ex:  # nunca tumbar el escaneo por un fichero raro
                info, th = {"probe": 2, "_only_probe": True}, []
                emit({"ev": "log", "msg": f"error en {r['path']}: {ex}"})
            failed = info.get("probe") == 2 or (r["kind"] == "video" and not th)
            if not failed or dr.ok():
                return r, info, th
            # fallo por desconexión: esperar al disco (un solo hilo espera, el resto se queda en cola)
            with wait_lock:
                if not dr.wait():
                    ctl.stop = True
                    return r, None, None
        return r, info, th

    def flush():
        if not batch:
            return
        skip_thumbs = {fid for fid, info in batch if info.get("_only_probe")}
        with db.Tx(con):
            for fid, info in ((b[0], b[1]) for b in batch):
                if info.get("_only_probe"):
                    con.execute("UPDATE files SET probe=? WHERE id=?", (info.get("probe", 2), fid))
                    continue
                cols = ["duration", "width", "height", "fps", "interlaced", "vcodec", "acodec", "bitrate",
                        "achannels", "asr", "timecode", "camera", "extra", "shoot_date", "shoot_src", "probe"]
                vals = [info.get(c) for c in cols]
                vals[cols.index("probe")] = info.get("probe", 1)
                sets = ", ".join(f"{c}=?" for c in cols) + ", nthumbs=?"
                con.execute(f"UPDATE files SET {sets} WHERE id=?", vals + [len(batch_thumbs.get(fid, [])), fid])
        with db.Tx(thc):
            for fid, ths in batch_thumbs.items():
                if fid in skip_thumbs:
                    continue
                thc.execute("DELETE FROM thumbs WHERE file_id=?", (fid,))
                for i, data in enumerate(ths):
                    thc.execute("INSERT INTO thumbs(file_id, idx, data) VALUES(?,?,?)", (fid, i, data))
        batch.clear()
        batch_thumbs.clear()

    batch_thumbs: dict[int, list[bytes]] = {}
    warned_tools: set[str] = set()
    it = iter(rows)
    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = set()
        for _ in range(threads * 2):
            r = next(it, None)
            if r is None:
                break
            futs.add(ex.submit(work, r))
        while futs:
            dn, futs = wait(futs, return_when=FIRST_COMPLETED)
            for fu in dn:
                r, info, th = fu.result()
                if info is not None:
                    warn = info.get("warn")
                    if warn and warn not in warned_tools:
                        warned_tools.add(warn)
                        emit({"ev": "log", "msg": warn})
                    batch.append((r["id"], info))
                    batch_thumbs[r["id"]] = th or []
                    done += 1
                    done_bytes += r["size"] or 0
                if not ctl.stop:
                    nr = next(it, None)
                    if nr is not None:
                        futs.add(ex.submit(work, nr))
                now = time.time()
                if len(batch) >= 25 or now - last > 2:
                    flush()
                if now - last > 0.4:
                    last = now
                    el = now - t0
                    rate = done / el if el > 0 else 0
                    eta = (total - done) / rate if rate > 0 else None
                    emit({"ev": "progress", "phase": 2, "done": done, "total": total,
                          "mbps": done_bytes / el / 1e6 if el > 0 else 0, "eta": eta, "current": r["path"]})
    flush()
    thc.close()


def backfill_dates(con, disk_id: int) -> None:
    rows = con.execute("SELECT id, path, mtime FROM files WHERE disk_id=? AND shoot_date IS NULL", (disk_id,)).fetchall()
    if not rows:
        return
    with db.Tx(con):
        for r in rows:
            rel_dir = r["path"].rsplit("\\", 1)[0] if "\\" in r["path"] else ""
            d, src = _provisional_date(rel_dir, "", r["mtime"] or 0)
            con.execute("UPDATE files SET shoot_date=?, shoot_src=? WHERE id=?", (d, src, r["id"]))


def link_sidecars(con, disk_id: int) -> None:
    """Asocia THM/XMP/XML/LRV a su clip (mismo nombre base en la misma carpeta)."""
    media_rows = con.execute(
        "SELECT id, folder_id, name FROM files WHERE disk_id=? AND kind IN ('video','audio','photo','raw')",
        (disk_id,)).fetchall()
    by_stem: dict[tuple[int, str], int] = {}
    for r in media_rows:
        stem = r["name"].rsplit(".", 1)[0].upper()
        by_stem.setdefault((r["folder_id"], stem), r["id"])
    side = con.execute("SELECT id, folder_id, name FROM files WHERE disk_id=? AND kind IN ('sidecar','card')",
                       (disk_id,)).fetchall()
    with db.Tx(con):
        for r in side:
            stem = r["name"].rsplit(".", 1)[0].upper()
            target = by_stem.get((r["folder_id"], stem))
            if target is None and stem.endswith("M01"):
                target = by_stem.get((r["folder_id"], stem[:-3]))
            if target is None and "." in stem:  # foto.CR2.xmp
                target = by_stem.get((r["folder_id"], stem.rsplit(".", 1)[0]))
            con.execute("UPDATE files SET sidecar_of=?, kind=CASE WHEN ? IS NOT NULL THEN 'sidecar' ELSE kind END "
                        "WHERE id=?", (target, target, r["id"]))


def compute_stats(con, disk_id: int) -> None:
    """Totales recursivos por carpeta y resumen del disco."""
    folders = {r["id"]: [r["parent_id"], 0, 0, 0.0] for r in
               con.execute("SELECT id, parent_id FROM folders WHERE disk_id=?", (disk_id,))}
    for r in con.execute("SELECT folder_id, COUNT(*) c, SUM(size) s, SUM(COALESCE(duration,0)) d FROM files "
                         "WHERE disk_id=? AND kind NOT IN ('sidecar','card') GROUP BY folder_id", (disk_id,)):
        fid = r["folder_id"]
        seen = set()
        while fid is not None and fid in folders and fid not in seen:
            seen.add(fid)
            folders[fid][1] += r["c"]
            folders[fid][2] += r["s"] or 0
            folders[fid][3] += r["d"] or 0
            fid = folders[fid][0]
    with db.Tx(con):
        for fid, (_, c, s, d) in folders.items():
            con.execute("UPDATE folders SET file_count=?, total_size=?, media_seconds=? WHERE id=?", (c, s, d, fid))
        st = con.execute(
            "SELECT COUNT(*) c, SUM(size) s, SUM(CASE WHEN kind IN ('video','audio','photo','raw') THEN 1 ELSE 0 END) m, "
            "SUM(COALESCE(duration,0)) d, MIN(shoot_date) a, MAX(shoot_date) b FROM files "
            "WHERE disk_id=? AND kind NOT IN ('sidecar','card')", (disk_id,)).fetchone()
        cams = con.execute("SELECT camera, COUNT(*) c FROM files WHERE disk_id=? AND camera IS NOT NULL "
                           "GROUP BY camera ORDER BY c DESC LIMIT 6", (disk_id,)).fetchall()
        cam_txt = ", ".join(f"{r['camera']} ({r['c']})" for r in cams)
        con.execute("UPDATE disks SET file_count=?, total_size=?, media_count=?, media_seconds=?, date_min=?, "
                    "date_max=?, cameras=? WHERE id=?",
                    (st["c"] or 0, st["s"] or 0, st["m"] or 0, st["d"] or 0, st["a"], st["b"], cam_txt, disk_id))
