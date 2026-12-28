"""Base de datos SQLite del catálogo.

Tres ficheros:
  catalog.db  -> colecciones, discos, carpetas, ficheros, etiquetas, cestas, transcripciones, FTS
  thumbs.db   -> miniaturas (blobs WebP), separado para que el catálogo sea ligero y rápido
  vectors.db  -> huellas de búsqueda visual (CLIP)
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from .. import paths
from . import util

SCHEMA_VERSION = 1
_MIGRATION_CATALOG = 1       # huérfanos del catálogo y FTS de transcripciones
_MIGRATION_MEDIA = 2         # huérfanos de thumbs y emb
_log = logging.getLogger(__name__)

CATALOG_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);

CREATE TABLE IF NOT EXISTS collections(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  sort INTEGER DEFAULT 0,
  created TEXT
);

CREATE TABLE IF NOT EXISTS disks(
  id INTEGER PRIMARY KEY,
  collection_id INTEGER REFERENCES collections(id),
  name TEXT NOT NULL,
  label TEXT, serial TEXT, uuid TEXT, fs TEXT, model TEXT,
  total_bytes INTEGER, free_bytes INTEGER,
  added TEXT, last_scan TEXT, last_seen TEXT, last_letter TEXT,
  notes TEXT DEFAULT '',
  opt_whisper INTEGER DEFAULT 0, opt_visual INTEGER DEFAULT 0,
  opt_exclude TEXT DEFAULT '[{"name": "proxies", "enabled": true}]',
  gen INTEGER DEFAULT 0,
  scan_state TEXT DEFAULT '',
  file_count INTEGER DEFAULT 0, media_count INTEGER DEFAULT 0,
  total_size INTEGER DEFAULT 0, media_seconds REAL DEFAULT 0,
  date_min TEXT, date_max TEXT, cameras TEXT,
  closed INTEGER DEFAULT 0,
  backup_offsite TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS disks_serial ON disks(serial);
CREATE INDEX IF NOT EXISTS disks_uuid ON disks(uuid);

CREATE TABLE IF NOT EXISTS backups(
  id INTEGER PRIMARY KEY,
  disk_id INTEGER NOT NULL,          -- disco A
  uuid TEXT NOT NULL UNIQUE,         -- uuid del .diogenes_id de B
  serial TEXT, label TEXT, fs TEXT, model TEXT,
  total_bytes INTEGER, free_bytes INTEGER,
  mirror_dir TEXT DEFAULT '',        -- '' = raíz de B; o 'Carpeta\' (con \ final)
  added TEXT, last_seen TEXT, last_letter TEXT,
  last_check TEXT,                   -- última comparación terminada (now_iso)
  last_sync TEXT,                    -- última vez que quedó al día (comparación ok o copia sin fallos)
  state TEXT DEFAULT '',             -- '' nunca comprobada | 'ok' | 'pending' | 'error'
  missing_files INTEGER DEFAULT 0, missing_bytes INTEGER DEFAULT 0,   -- missing + changed de la última comparación
  extra_files INTEGER DEFAULT 0,
  trash_bytes INTEGER DEFAULT 0,     -- lo que ocupa .diogenes_backup\retirados
  message TEXT DEFAULT ''            -- último error o aviso, en castellano
);
CREATE INDEX IF NOT EXISTS backups_disk ON backups(disk_id);

CREATE TABLE IF NOT EXISTS folders(
  id INTEGER PRIMARY KEY,
  disk_id INTEGER NOT NULL,
  parent_id INTEGER,
  name TEXT, path TEXT,
  date_hint TEXT,
  file_count INTEGER DEFAULT 0, total_size INTEGER DEFAULT 0, media_seconds REAL DEFAULT 0,
  ctime REAL, mtime REAL,
  notes TEXT DEFAULT '',
  gen INTEGER,
  UNIQUE(disk_id, path)
);
CREATE INDEX IF NOT EXISTS folders_parent ON folders(parent_id);
CREATE INDEX IF NOT EXISTS folders_date ON folders(date_hint);

CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY,
  disk_id INTEGER NOT NULL,
  folder_id INTEGER,
  name TEXT, ext TEXT, path TEXT, norm TEXT,
  size INTEGER, ctime REAL, mtime REAL,
  kind TEXT,
  sidecar_of INTEGER,
  shoot_date TEXT, shoot_src TEXT,
  duration REAL, width INTEGER, height INTEGER, fps REAL, interlaced INTEGER DEFAULT 0,
  vcodec TEXT, acodec TEXT, bitrate INTEGER, achannels INTEGER, asr INTEGER,
  timecode TEXT, camera TEXT, extra TEXT,
  rating INTEGER DEFAULT 0, notes TEXT DEFAULT '',
  nthumbs INTEGER DEFAULT 0,
  probe INTEGER DEFAULT 0,
  tr_state INTEGER DEFAULT 0,
  emb_state INTEGER DEFAULT 0,
  gen INTEGER,
  UNIQUE(disk_id, path)
);
CREATE INDEX IF NOT EXISTS files_folder ON files(folder_id);
CREATE INDEX IF NOT EXISTS files_date ON files(shoot_date);
CREATE INDEX IF NOT EXISTS files_kind_date ON files(kind, shoot_date);
CREATE INDEX IF NOT EXISTS files_disk_probe ON files(disk_id, probe);
CREATE INDEX IF NOT EXISTS files_camera ON files(camera);
CREATE INDEX IF NOT EXISTS files_dur ON files(duration);
CREATE INDEX IF NOT EXISTS files_sidecar ON files(sidecar_of);
CREATE INDEX IF NOT EXISTS files_name_size ON files(name, size);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
  name, path, content='', contentless_delete=1, tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS tags(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, color TEXT
);
CREATE TABLE IF NOT EXISTS taglinks(
  tag_id INTEGER NOT NULL, obj_type TEXT NOT NULL, obj_id INTEGER NOT NULL,
  PRIMARY KEY(tag_id, obj_type, obj_id)
);
CREATE INDEX IF NOT EXISTS taglinks_obj ON taglinks(obj_type, obj_id);

CREATE TABLE IF NOT EXISTS baskets(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created TEXT, notes TEXT DEFAULT '', origin TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS basket_items(
  basket_id INTEGER NOT NULL, file_id INTEGER NOT NULL, added TEXT,
  PRIMARY KEY(basket_id, file_id)
);

CREATE TABLE IF NOT EXISTS saved_searches(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, query TEXT NOT NULL, created TEXT
);

CREATE TABLE IF NOT EXISTS transcripts(
  file_id INTEGER PRIMARY KEY, lang TEXT, text TEXT, segments TEXT, created TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS transcripts_fts USING fts5(
  text, content='transcripts', content_rowid='file_id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS tr_ai AFTER INSERT ON transcripts BEGIN
  INSERT INTO transcripts_fts(rowid, text) VALUES (new.file_id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS tr_ad AFTER DELETE ON transcripts BEGIN
  INSERT INTO transcripts_fts(transcripts_fts, rowid, text) VALUES('delete', old.file_id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS tr_au AFTER UPDATE ON transcripts BEGIN
  INSERT INTO transcripts_fts(transcripts_fts, rowid, text) VALUES('delete', old.file_id, old.text);
  INSERT INTO transcripts_fts(rowid, text) VALUES (new.file_id, new.text);
END;
"""

THUMBS_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS thumbs(
  file_id INTEGER NOT NULL, idx INTEGER NOT NULL, data BLOB,
  PRIMARY KEY(file_id, idx)
) WITHOUT ROWID;
"""

# Tabla normal (con rowid): cada huella de 1 KB cabe dentro de la página. Con WITHOUT ROWID cada
# fila de ~1 KB se iba a una página de desbordamiento de 4 KB y el fichero ocupaba 4-5 veces más.
VECTORS_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS emb(
  file_id INTEGER NOT NULL, idx INTEGER NOT NULL, vec BLOB,
  UNIQUE(file_id, idx)
);
"""


_NETWORK: bool | None = None


def on_network_drive() -> bool:
    """SQLite en modo WAL no es fiable en unidades de red: allí usamos el diario clásico."""
    global _NETWORK
    if _NETWORK is None:
        try:
            p = str(paths.DATA.resolve())
            if p.startswith("\\\\"):
                _NETWORK = True
            else:
                import ctypes
                _NETWORK = ctypes.windll.kernel32.GetDriveTypeW(p[:3]) == 4
        except Exception:
            _NETWORK = False
    return _NETWORK


def _connect(path: Path, schema: str, readonly: bool = False) -> sqlite3.Connection:
    paths.ensure_dirs()
    con = sqlite3.connect(str(path), timeout=60, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    tune(con)
    if not readonly:
        con.executescript(schema)
    return con


def _sql_norm(text) -> str:
    return "" if text is None else util.norm(str(text))


def tune(con: sqlite3.Connection, set_journal: bool = True) -> None:
    """Ajustes de SQLite según el disco. `set_journal=False` para conexiones que no pueden escribir."""
    con.create_function("norm", 1, _sql_norm, deterministic=True)
    if on_network_drive():
        # cambiar de modo exige exclusividad: si otro proceso tiene la base abierta, se reintenta otro día
        con.execute("PRAGMA busy_timeout=150")
        if set_journal:
            try:
                con.execute("PRAGMA journal_mode=DELETE")
            except sqlite3.OperationalError:
                pass
        con.execute("PRAGMA busy_timeout=60000")
        con.execute("PRAGMA synchronous=FULL")
    else:
        con.execute("PRAGMA busy_timeout=60000")
        if set_journal:
            con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA mmap_size=268435456")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA cache_size=-65536")


def file_uri(path: Path, mode: str) -> str:
    """URI de SQLite para abrir una base que ya existe: `mode` es «ro» o «rw»."""
    uri = path.absolute().as_uri()
    if not uri.startswith("file:///"):
        # Ruta de red (//equipo/recurso): SQLite solo admite el equipo dentro de la ruta (file:////equipo/…).
        uri = uri.replace("file://", "file:////", 1)
    return f"{uri}?mode={mode}"


def open_readonly(path: Path) -> sqlite3.Connection:
    """Abre una base existente con mode=ro: SQLite rechaza cualquier escritura."""
    con = sqlite3.connect(file_uri(path, "ro"), uri=True, timeout=60, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        tune(con, set_journal=False)
    except sqlite3.Error:
        con.close()      # si no, una base dañada se queda bloqueada en Windows
        raise
    return con


def catalog(readonly: bool = False) -> sqlite3.Connection:
    con = _connect(paths.CATALOG_DB, CATALOG_SCHEMA, readonly)
    if not readonly:
        migrate_catalog(con)
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version < _MIGRATION_MEDIA and _purge_media_orphans():
            con.execute(f"PRAGMA user_version={_MIGRATION_MEDIA}")
        cur = con.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
        if cur is None:
            con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('schema',?)", (str(SCHEMA_VERSION),))
    con.execute("PRAGMA foreign_keys=OFF")
    return con


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _purge_catalog_orphans(con: sqlite3.Connection) -> None:
    if _table_exists(con, "basket_items") and _table_exists(con, "files"):
        con.execute("DELETE FROM basket_items WHERE file_id NOT IN (SELECT id FROM files)")
    if _table_exists(con, "taglinks"):
        for obj_type, table in (("file", "files"), ("folder", "folders"), ("disk", "disks")):
            if _table_exists(con, table):
                con.execute(f"DELETE FROM taglinks WHERE obj_type=? AND obj_id NOT IN (SELECT id FROM {table})",
                            (obj_type,))
    if _table_exists(con, "transcripts") and _table_exists(con, "files"):
        con.execute("DELETE FROM transcripts WHERE file_id NOT IN (SELECT id FROM files)")


def _rebuild_transcripts_fts(con: sqlite3.Connection) -> None:
    if _table_exists(con, "transcripts") and _table_exists(con, "transcripts_fts"):
        con.execute("INSERT INTO transcripts_fts(transcripts_fts) VALUES('rebuild')")


def _has_trigger(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?", (name,)).fetchone() is not None


def _purge_media_orphans() -> bool:
    """Borra de thumbs.db y vectors.db lo que ya no tiene fichero en el catálogo.
    Con el catálogo vacío no toca nada: puede ser uno recién creado a la espera de restaurar el bueno."""
    try:
        for path, opener, table in ((paths.THUMBS_DB, thumbs, "thumbs"),
                                    (paths.VECTORS_DB, vectors, "emb")):
            if not path.exists():
                continue
            media_con = opener()
            try:
                media_con.execute("ATTACH DATABASE ? AS cat", (str(paths.CATALOG_DB),))
                if media_con.execute("SELECT 1 FROM cat.files LIMIT 1").fetchone() is None:
                    return False
                media_con.execute(f"DELETE FROM main.{table} WHERE file_id NOT IN (SELECT id FROM cat.files)")
                media_con.execute("DETACH DATABASE cat")
            finally:
                media_con.close()
    except sqlite3.Error as ex:
        _log.warning("no se pudieron purgar los huérfanos de miniaturas y huellas: %s", ex)
        return False
    return True


def migrate_catalog(con: sqlite3.Connection) -> None:
    """Pone al día un catálogo creado con un esquema anterior. Es idempotente."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(disks)")}
    if "closed" not in cols:
        con.execute("ALTER TABLE disks ADD COLUMN closed INTEGER DEFAULT 0")
    if "backup_offsite" not in cols:
        con.execute("ALTER TABLE disks ADD COLUMN backup_offsite TEXT DEFAULT ''")
    if "opt_exclude" not in cols:
        con.execute("ALTER TABLE disks ADD COLUMN opt_exclude TEXT DEFAULT "
                    "'[{\"name\": \"proxies\", \"enabled\": true}]'")
    bcols = {r[1] for r in con.execute("PRAGMA table_info(baskets)")}
    if bcols and "origin" not in bcols:
        con.execute("ALTER TABLE baskets ADD COLUMN origin TEXT DEFAULT ''")
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version < _MIGRATION_CATALOG and _table_exists(con, "files"):
        # Con los disparadores puestos, reconstruir antes deja que el borrado de transcripciones
        # huérfanas mantenga el FTS cuadrado; sin ellos hay que reconstruir después.
        if _has_trigger(con, "tr_ad"):
            _rebuild_transcripts_fts(con)
            _purge_catalog_orphans(con)
        else:
            _purge_catalog_orphans(con)
            _rebuild_transcripts_fts(con)
        con.execute(f"PRAGMA user_version={_MIGRATION_CATALOG}")


def thumbs(readonly: bool = False) -> sqlite3.Connection:
    return _connect(paths.THUMBS_DB, THUMBS_SCHEMA, readonly)


def vectors(readonly: bool = False) -> sqlite3.Connection:
    con = _connect(paths.VECTORS_DB, VECTORS_SCHEMA, readonly)
    if not readonly:
        migrate_vectors(con)
    return con


def migrate_vectors(con: sqlite3.Connection) -> bool:
    """Convierte el formato antiguo (WITHOUT ROWID) al nuevo, sin perder ninguna huella.
    Si otro proceso tiene la base abierta, no hace nada y lo vuelve a intentar otro día."""
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='emb'").fetchone()
    if not row or "WITHOUT ROWID" not in (row[0] or "").upper():
        return False
    con.execute("PRAGMA busy_timeout=200")
    try:
        con.execute("BEGIN EXCLUSIVE")
        con.execute("CREATE TABLE emb_nueva(file_id INTEGER NOT NULL, idx INTEGER NOT NULL, vec BLOB, "
                    "UNIQUE(file_id, idx))")
        con.execute("INSERT INTO emb_nueva(file_id, idx, vec) SELECT file_id, idx, vec FROM emb ORDER BY file_id, idx")
        n_old = con.execute("SELECT COUNT(*) FROM emb").fetchone()[0]
        n_new = con.execute("SELECT COUNT(*) FROM emb_nueva").fetchone()[0]
        if n_old != n_new:
            raise sqlite3.DatabaseError(f"la copia no cuadra ({n_old} ≠ {n_new})")
        con.execute("DROP TABLE emb")
        con.execute("ALTER TABLE emb_nueva RENAME TO emb")
        con.execute("COMMIT")
    except sqlite3.Error:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        con.execute("PRAGMA busy_timeout=60000")
        return False
    con.execute("PRAGMA busy_timeout=60000")
    try:
        con.execute("VACUUM")  # devolver al disco el espacio que sobra
    except sqlite3.Error:
        pass
    return True


class Tx:
    """Transacción explícita: with Tx(con): ..."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.con.execute("COMMIT")
        else:
            self.con.execute("ROLLBACK")
        return False


def _chunks(values: list[int], size: int = 500):
    for i in range(0, len(values), size):
        yield values[i:i + size]


def purge(con: sqlite3.Connection, file_ids, folder_ids=()) -> None:
    """Borra del catálogo ficheros y carpetas y todo lo que cuelga de ellos.
    Se ejecuta en la transacción abierta por quien llama; no hace COMMIT."""
    fids = list(file_ids)
    for chunk in _chunks(fids):
        marks = ",".join("?" * len(chunk))
        con.execute(f"DELETE FROM files_fts WHERE rowid IN ({marks})", chunk)
        con.execute(f"DELETE FROM taglinks WHERE obj_type='file' AND obj_id IN ({marks})", chunk)
        con.execute(f"DELETE FROM basket_items WHERE file_id IN ({marks})", chunk)
        con.execute(f"DELETE FROM transcripts WHERE file_id IN ({marks})", chunk)
        con.execute(f"DELETE FROM files WHERE id IN ({marks})", chunk)
    for chunk in _chunks(list(folder_ids)):
        marks = ",".join("?" * len(chunk))
        con.execute(f"DELETE FROM taglinks WHERE obj_type='folder' AND obj_id IN ({marks})", chunk)
        con.execute(f"DELETE FROM folders WHERE id IN ({marks})", chunk)


def purge_media(file_ids) -> None:
    """Borra miniaturas y huellas visuales de esos ficheros. Propaga cualquier error."""
    fids = list(file_ids)
    if not fids:
        return
    thc = thumbs()
    try:
        with Tx(thc):
            for chunk in _chunks(fids):
                marks = ",".join("?" * len(chunk))
                thc.execute(f"DELETE FROM thumbs WHERE file_id IN ({marks})", chunk)
    finally:
        thc.close()
    vc = vectors()
    try:
        with Tx(vc):
            for chunk in _chunks(fids):
                marks = ",".join("?" * len(chunk))
                vc.execute(f"DELETE FROM emb WHERE file_id IN ({marks})", chunk)
    finally:
        vc.close()
