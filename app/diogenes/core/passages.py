"""Pasajes de las transcripciones: troceado, índice y búsqueda literal."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from .. import paths
from . import componentes, db

MAX_CHARS = 450
MAX_GAP = 10.0
BUILD_BATCH = 200      # transcripciones por transacción

MISSING_MESSAGE = ("Las transcripciones aún no están preparadas. En Diogenes: "
                   "Preferencias, modelos (MCP), preparar.")

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS sources(
  file_id INTEGER PRIMARY KEY,
  created TEXT,
  length INTEGER
);

CREATE TABLE IF NOT EXISTS passages(
  id INTEGER PRIMARY KEY,
  file_id INTEGER NOT NULL,
  start REAL,
  end REAL,
  text TEXT,
  vec BLOB NULL
);
CREATE INDEX IF NOT EXISTS passages_file ON passages(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
  text, content='passages', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS pa_ai AFTER INSERT ON passages BEGIN
  INSERT INTO passages_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS pa_ad AFTER DELETE ON passages BEGIN
  INSERT INTO passages_fts(passages_fts, rowid, text) VALUES('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS pa_au AFTER UPDATE ON passages BEGIN
  INSERT INTO passages_fts(passages_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO passages_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

_WORD = re.compile(r"\w", re.UNICODE)


class PassagesMissing(Exception):
    """No existe passages.db y se intenta abrir en solo lectura."""


@dataclass(frozen=True)
class PassageHit:
    passage_id: int
    file_id: int
    start: float
    end: float
    text: str
    score: float


@dataclass(frozen=True)
class IndexStatus:
    transcripts: int
    pending: int
    model_ready: bool


def split(segments: list[dict]) -> list[tuple[float, float, str]]:
    """Une segmentos seguidos en pasajes de hasta MAX_CHARS, sin cruzar silencios de MAX_GAP."""
    out: list[tuple[float, float, str]] = []
    cur: list[dict] = []
    prev_end: float | None = None

    def flush() -> None:
        nonlocal cur
        if cur:
            out.append((cur[0]["start"], cur[-1]["end"], " ".join(s["text"] for s in cur)))
            cur = []

    for raw in segments:
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        start, end = float(raw["start"]), float(raw["end"])
        if cur and prev_end is not None and start - prev_end > MAX_GAP:
            flush()
        cur_len = len(" ".join(s["text"] for s in cur)) if cur else 0
        if cur and cur_len + 1 + len(text) > MAX_CHARS:
            last = cur[-1]
            flush()
            if len(last["text"]) < MAX_CHARS and len(last["text"]) + 1 + len(text) <= MAX_CHARS:
                cur = [last]
        cur.append({"start": start, "end": end, "text": text})
        prev_end = end
        if len(text) >= MAX_CHARS:
            flush()
    flush()
    return out


def open_passages(readonly: bool = False) -> sqlite3.Connection:
    """Abre passages.db. En solo lectura exige que exista y usa mode=ro."""
    path = paths.PASSAGES_DB
    if readonly:
        if not path.exists():
            raise PassagesMissing(MISSING_MESSAGE)
        return db.open_readonly(path)
    paths.ensure_dirs()
    con = sqlite3.connect(str(path), timeout=60, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    db.tune(con)
    con.executescript(SCHEMA)
    return con


def _rebuild(con: sqlite3.Connection, file_id: int, segments_raw: str | None, created: str | None,
             length: int) -> None:
    """Sustituye los pasajes de una transcripción. Quien llama abre la transacción."""
    try:
        segments = json.loads(segments_raw) if segments_raw else []
    except ValueError as ex:
        raise ValueError(f"La transcripción del fichero {file_id} está dañada: vuelve a transcribirlo.") from ex
    pieces = split(segments)
    con.execute("DELETE FROM passages WHERE file_id=?", (file_id,))
    con.executemany(
        "INSERT INTO passages(file_id, start, end, text, vec) VALUES(?,?,?,?,NULL)",
        [(file_id, start, end, text) for start, end, text in pieces],
    )
    con.execute("INSERT OR REPLACE INTO sources(file_id, created, length) VALUES(?,?,?)",
                (file_id, created, length))


def build(catalog: sqlite3.Connection, con: sqlite3.Connection, emit, ctl) -> int:
    """Rehace los pasajes de las transcripciones nuevas o cambiadas y borra las que sobran."""
    rows = catalog.execute(
        "SELECT file_id, segments, text, created FROM transcripts ORDER BY file_id"
    ).fetchall()
    transcript_ids = {row[0] for row in rows}
    old_sources = {
        row[0]: (row[1], row[2])
        for row in con.execute("SELECT file_id, created, length FROM sources").fetchall()
    }
    pending: list[tuple[int, str | None, str | None, int]] = []
    for row in rows:
        file_id, segments_raw, text, created = row[0], row[1], row[2], row[3]
        length = len(text or "")
        prev = old_sources.get(file_id)
        if prev is None or prev[0] != created or prev[1] != length:
            pending.append((file_id, segments_raw, created, length))

    for file_id in [fid for fid in old_sources if fid not in transcript_ids]:
        with db.Tx(con):
            con.execute("DELETE FROM passages WHERE file_id=?", (file_id,))
            con.execute("DELETE FROM sources WHERE file_id=?", (file_id,))

    emit({"ev": "phase", "phase": 1, "label": "troceando transcripciones en pasajes",
          "total": len(pending)})
    done = 0
    # Por lotes: confirmar en disco clip a clip multiplica el tiempo. Un corte pierde como mucho un lote, entero.
    for first in range(0, len(pending), BUILD_BATCH):
        with db.Tx(con):
            for file_id, segments_raw, created, length in pending[first:first + BUILD_BATCH]:
                ctl.wait()
                if ctl.stop:
                    break
                _rebuild(con, file_id, segments_raw, created, length)
                done += 1
                emit({"ev": "progress", "done": done, "total": len(pending), "current": str(file_id)})
        if ctl.stop:
            break
    return done


def freshness(catalog: sqlite3.Connection, con: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """Ficheros cuyos pasajes corresponden a su transcripción de ahora, y los que tienen pasajes sin vector.

    SQLite reutiliza los ids: sin esta comprobación, un fichero nuevo heredaría las frases de uno borrado.
    """
    sources = {row[0]: (row[1], row[2])
               for row in con.execute("SELECT file_id, created, length FROM sources")}
    current = {row[0] for row in catalog.execute("SELECT file_id, created, length(text) FROM transcripts")
               if sources.get(row[0]) == (row[1], row[2])}
    without_vec = {row[0] for row in con.execute("SELECT DISTINCT file_id FROM passages WHERE vec IS NULL")}
    return current, without_vec


def status(catalog: sqlite3.Connection) -> IndexStatus:
    """Cuenta transcripciones y pendientes sin leer los textos de los pasajes."""
    total = catalog.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]
    model_ready = componentes.is_ready("phrases")
    path = paths.PASSAGES_DB
    if not path.exists():
        return IndexStatus(total, total, model_ready)
    con = open_passages(readonly=True)
    try:
        current, without_vec = freshness(catalog, con)
    finally:
        con.close()
    return IndexStatus(total, total - len(current - without_vec), model_ready)


def _tokenize_query(text: str) -> list[tuple[str, object, bool]]:
    """Separa términos, frases entre comillas y marcas ~N; las comillas sueltas se ignoran."""
    tokens: list[tuple[str, object, bool]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == '"':
            end = text.find('"', i + 1)
            if end == -1:
                i += 1
                continue
            content = text[i + 1:end].strip()
            if content:
                tokens.append(("term", content, True))
            i = end + 1
            continue
        end = i
        while end < n and not text[end].isspace() and text[end] != '"':
            end += 1
        raw = text[i:end]
        i = end
        if raw.startswith("~") and raw[1:].isdecimal():
            tokens.append(("near", int(raw[1:]), False))
        else:
            tokens.append(("term", raw, False))
    return tokens


def _escaped_term(raw: str, quoted: bool) -> str:
    if quoted:
        if not _WORD.search(raw):
            return ""
        return '"' + raw.replace('"', '""') + '"'
    prefix = raw.endswith("*")
    base = raw.rstrip("*") if prefix else raw
    if not base or not _WORD.search(base):
        return ""
    term = '"' + base.replace('"', '""') + '"'
    return term + ("*" if prefix else "")


def _build_fts_query(text: str) -> str:
    tokens = _tokenize_query(text.replace("\x00", " "))
    parts: list[str] = []
    chained = False     # el término actual ya entró como segundo de una proximidad
    i = 0
    while i < len(tokens):
        kind, value, quoted = tokens[i]
        if kind == "term":
            if i + 2 < len(tokens) and tokens[i + 1][0] == "near" and tokens[i + 2][0] == "term":
                left = _escaped_term(str(value), bool(quoted))
                right = _escaped_term(str(tokens[i + 2][1]), bool(tokens[i + 2][2]))
                near = int(tokens[i + 1][1])  # type: ignore[arg-type]
                if left and right:
                    parts.append(f"NEAR({left} {right}, {near})")
                elif left:
                    parts.append(left)
                elif right:
                    parts.append(right)
                chained = True
                i += 2      # «a ~3 b ~3 c»: b abre también la proximidad siguiente
                continue
            term = _escaped_term(str(value), bool(quoted))
            if term and not chained:
                parts.append(term)
            chained = False
        i += 1
    return " ".join(parts)


def search_literal(con: sqlite3.Connection, text: str, allowed: set[int],
                   limit: int = 200) -> list[PassageHit]:
    """Busca literalmente en passages_fts y filtra por file_id antes del límite."""
    query = _build_fts_query(text)
    if not query:
        raise ValueError("Escribe al menos una palabra.")
    con.execute("CREATE TEMP TABLE IF NOT EXISTS allowed_files(file_id INTEGER PRIMARY KEY)")
    con.execute("DELETE FROM allowed_files")
    con.executemany("INSERT OR IGNORE INTO allowed_files(file_id) VALUES(?)",
                    [(int(file_id),) for file_id in allowed])
    rows = con.execute(
        "SELECT p.id, p.file_id, p.start, p.end, p.text, bm25(passages_fts) AS score "
        "FROM passages_fts JOIN passages p ON p.id = passages_fts.rowid "
        "JOIN allowed_files a ON a.file_id = p.file_id "
        "WHERE passages_fts MATCH ? ORDER BY score LIMIT ?",
        (query, limit),
    ).fetchall()
    return [PassageHit(int(r[0]), int(r[1]), float(r[2]), float(r[3]), r[4], float(r[5]))
            for r in rows]
