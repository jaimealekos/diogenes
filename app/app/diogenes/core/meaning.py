"""Búsqueda por significado de los pasajes con el modelo multilingüe e5."""
from __future__ import annotations

import sqlite3
from typing import Callable

import numpy as np

from .. import paths
from . import componentes, db
from .ai import _device
from .passages import PassageHit

DIMENSIONS = 768
BATCH = 128
SCORE_BLOCK = 32768
MIN_CHARS = 40
MAX_SEQ_LENGTH = 256
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "
UNAVAILABLE_MSG = ("La búsqueda por significado no está preparada. En Diogenes: "
                   "Preferencias, modelos (MCP), preparar. Mientras, usa el modo literal.")


class MeaningUnavailable(Exception):
    """Falta el modelo de significado o no hay vectores guardados."""


def _load_encoder(device: str) -> Callable[[list[str]], np.ndarray]:
    """Carga el codificador multilingüe e5. Las pruebas lo sustituyen por uno falso."""
    if not paths.PHRASE_MODEL.exists() or not componentes.is_ready("phrases"):
        raise MeaningUnavailable(UNAVAILABLE_MSG)
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as ex:
        raise MeaningUnavailable(UNAVAILABLE_MSG) from ex
    model = SentenceTransformer(str(paths.PHRASE_MODEL), device=device)
    model.max_seq_length = MAX_SEQ_LENGTH
    if device != "cpu":
        model.half()

    def encode(texts: list[str]) -> np.ndarray:
        return np.asarray(
            model.encode(texts, convert_to_numpy=True, normalize_embeddings=True,
                         show_progress_bar=False),
            dtype=np.float32)

    return encode


def embed_pending(con: sqlite3.Connection, emit, ctl, use_gpu: bool) -> int:
    """Calcula el vector de los pasajes pendientes por lotes, en float16."""
    rows = con.execute("SELECT id, text FROM passages WHERE vec IS NULL ORDER BY id").fetchall()
    total = len(rows)
    emit({"ev": "phase", "phase": 1, "label": "calculando vectores semánticos de los pasajes",
          "total": total})
    if not total:
        return 0
    encoder = _load_encoder(_device(use_gpu))
    done = 0
    for start in range(0, total, BATCH):
        ctl.wait()
        if ctl.stop:
            break
        chunk = rows[start:start + BATCH]
        vectors = np.asarray(encoder([PASSAGE_PREFIX + (text or "") for _, text in chunk]),
                             dtype=np.float32)
        if vectors.ndim == 1:
            vectors = vectors.reshape(1, -1)
        with db.Tx(con):
            con.executemany(
                "UPDATE passages SET vec=? WHERE id=?",
                [(np.asarray(vector, dtype=np.float16).tobytes(), row[0])
                 for row, vector in zip(chunk, vectors)])
        done += len(chunk)
        emit({"ev": "progress", "done": done, "total": total, "current": str(chunk[-1][0])})
    return done


class MeaningIndex:
    """Índice en memoria de vectores de pasajes; se recarga si la base cambia."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con
        self._matrix: np.ndarray | None = None
        self._ids = np.zeros(0, dtype=np.int64)
        self._file_ids = np.zeros(0, dtype=np.int64)
        self._starts = np.zeros(0, dtype=np.float64)
        self._ends = np.zeros(0, dtype=np.float64)
        self._texts: list[str] = []
        self._encoder: Callable[[list[str]], np.ndarray] | None = None
        self._data_version: int | None = None

    def _clear_vectors(self) -> None:
        self._matrix = None
        self._ids = np.zeros(0, dtype=np.int64)
        self._file_ids = np.zeros(0, dtype=np.int64)
        self._starts = np.zeros(0, dtype=np.float64)
        self._ends = np.zeros(0, dtype=np.float64)
        self._texts = []

    def _load_vectors(self) -> None:
        rows = self.con.execute(
            "SELECT id, file_id, start, end, text, vec FROM passages WHERE vec IS NOT NULL"
        ).fetchall()
        rows = [r for r in rows if r[5]]
        if not rows:
            self._clear_vectors()
            raise MeaningUnavailable(UNAVAILABLE_MSG)
        try:
            matrix = np.frombuffer(b"".join(bytes(r[5]) for r in rows), dtype=np.float16).reshape(
                len(rows), -1)
        except ValueError as ex:
            self._clear_vectors()
            raise ValueError("Los vectores semánticos guardados tienen tamaños distintos.") from ex
        self._matrix = matrix
        self._ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        self._file_ids = np.fromiter((r[1] for r in rows), dtype=np.int64, count=len(rows))
        self._starts = np.fromiter((r[2] for r in rows), dtype=np.float64, count=len(rows))
        self._ends = np.fromiter((r[3] for r in rows), dtype=np.float64, count=len(rows))
        self._texts = ["" if r[4] is None else str(r[4]) for r in rows]

    def _refresh(self) -> None:
        version = int(self.con.execute("PRAGMA data_version").fetchone()[0])
        if self._matrix is None or version != self._data_version:
            self._load_vectors()
            self._data_version = version

    def _encode_query(self, text: str) -> np.ndarray:
        if self._encoder is None:
            self._encoder = _load_encoder("cpu")
        raw = np.asarray(self._encoder([QUERY_PREFIX + text]), dtype=np.float32)
        if raw.ndim == 2:
            raw = raw[0]
        return raw

    def _scores(self, vec: np.ndarray) -> np.ndarray:
        n = len(self._ids)
        out = np.empty(n, dtype=np.float32)
        for start in range(0, n, SCORE_BLOCK):
            end = min(start + SCORE_BLOCK, n)
            block = self._matrix[start:end].astype(np.float32)
            out[start:end] = block @ vec
        return out

    def search(self, text: str, allowed: set[int], limit: int = 200) -> list[PassageHit]:
        self._refresh()
        if limit <= 0 or not allowed:
            return []
        scores = self._scores(self._encode_query(text))
        mask = np.fromiter(
            (int(fid) in allowed and len(t) >= MIN_CHARS
             for fid, t in zip(self._file_ids, self._texts)),
            dtype=bool, count=len(self._ids))
        candidates = np.flatnonzero(mask)
        if candidates.size == 0:
            return []
        order = candidates[np.argsort(-scores[candidates], kind="stable")]
        return [
            PassageHit(int(self._ids[k]), int(self._file_ids[k]),
                       float(self._starts[k]), float(self._ends[k]),
                       self._texts[k], float(scores[k]))
            for k in order[:limit]
        ]
