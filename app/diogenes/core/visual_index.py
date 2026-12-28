"""Índice de huellas visuales por fotograma, compartido por la interfaz y el servidor MCP."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .. import paths
from . import db

AVOID_WEIGHT = 0.5
SCORE_BLOCK = 32768
UNAVAILABLE_MSG = ("La búsqueda por imagen no está preparada: en la ficha del disco, "
                   "activa «búsqueda visual».")
NO_FRAME_MSG = "El fotograma indicado no tiene huella visual."
MISSING_QUERY_MSG = ("Falta la descripción: escribe una en `descripciones` o indica un fotograma "
                     "de referencia en `parecido_a`; `evitar` no basta.")


class VisualUnavailable(Exception):
    """Falta el modelo de texto o no hay huellas visuales guardadas."""


@dataclass(frozen=True)
class FrameHit:
    file_id: int
    idx: int
    score: float


def _load_encoder() -> Callable[[list[str]], np.ndarray]:
    """Carga el codificador de texto CLIP. Las pruebas lo sustituyen por uno falso."""
    if not paths.CLIP_TEXT_MODEL.exists():
        raise VisualUnavailable(UNAVAILABLE_MSG)
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as ex:
        raise VisualUnavailable(UNAVAILABLE_MSG) from ex
    model = SentenceTransformer(str(paths.CLIP_TEXT_MODEL), device="cpu")

    def encode(texts: list[str]) -> np.ndarray:
        return np.asarray(model.encode(texts, convert_to_numpy=True, normalize_embeddings=True),
                          dtype=np.float32)

    return encode


def _vectors_signature() -> tuple:
    """Tamaño y fecha de la base de huellas y de su diario, si tiene algo."""
    sizes = []
    for path in (paths.VECTORS_DB, paths.VECTORS_DB.with_name(paths.VECTORS_DB.name + "-wal")):
        info = path.stat() if path.exists() else None
        sizes.append((info.st_size, info.st_mtime_ns) if info and info.st_size else None)
    return tuple(sizes)


class VisualIndex:
    def __init__(self):
        self._matrix: np.ndarray | None = None
        self._file_ids = np.zeros(0, dtype=np.int64)
        self._idxs = np.zeros(0, dtype=np.int64)
        self._pos: dict[tuple[int, int], int] = {}
        self._encoder: Callable[[list[str]], np.ndarray] | None = None
        self._loaded = False

    def __len__(self) -> int:
        return int(len(self._file_ids))

    def _clear(self) -> None:
        self._matrix = None
        self._file_ids = np.zeros(0, dtype=np.int64)
        self._idxs = np.zeros(0, dtype=np.int64)
        self._pos = {}
        self._loaded = False
        self._signature = None

    def load(self) -> None:
        if not paths.VECTORS_DB.exists():
            self._clear()
            raise VisualUnavailable(UNAVAILABLE_MSG)
        signature = _vectors_signature()     # antes de leer: un cambio a mitad obliga a recargar luego
        vc = db.open_readonly(paths.VECTORS_DB)
        try:
            rows = vc.execute("SELECT file_id, idx, vec FROM emb").fetchall()
        except sqlite3.OperationalError as ex:
            if "no such table" not in str(ex):
                raise
            self._clear()
            raise VisualUnavailable(UNAVAILABLE_MSG) from ex
        finally:
            vc.close()
        rows = [r for r in rows if r[2]]
        if not rows:
            self._clear()
            raise VisualUnavailable(UNAVAILABLE_MSG)
        try:
            matrix = np.frombuffer(b"".join(r[2] for r in rows), dtype=np.float16).reshape(len(rows), -1)
        except ValueError as ex:
            self._clear()
            raise ValueError("Las huellas visuales guardadas tienen tamaños distintos.") from ex
        self._matrix = matrix
        self._file_ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        self._idxs = np.fromiter((r[1] for r in rows), dtype=np.int64, count=len(rows))
        self._pos = {(int(r[0]), int(r[1])): i for i, r in enumerate(rows)}
        self._loaded = True
        self._signature = signature

    def refresh(self) -> None:
        """Vuelve a leer las huellas si la base ha cambiado desde la última carga."""
        if not self._loaded or self._signature != _vectors_signature():
            self.load()

    @property
    def file_ids(self) -> np.ndarray:
        """Fichero de cada fotograma, en el orden de `scores`."""
        return self._file_ids

    def warm(self) -> None:
        """Carga el codificador de texto por adelantado, para que la primera consulta no espere."""
        if self._encoder is None:
            self._encoder = _load_encoder()

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def _encode(self, text: str) -> np.ndarray:
        self.warm()
        raw = np.asarray(self._encoder([text]), dtype=np.float32)
        if raw.ndim == 2:
            raw = raw[0]
        return raw

    def _dot(self, vec: np.ndarray) -> np.ndarray:
        n = len(self)
        out = np.empty(n, dtype=np.float32)
        for start in range(0, n, SCORE_BLOCK):
            end = min(start + SCORE_BLOCK, n)
            block = self._matrix[start:end].astype(np.float32)
            out[start:end] = block @ vec
        return out

    def scores(self, text: str) -> np.ndarray:
        self._ensure_loaded()
        return self._dot(self._encode(text))

    def search(self, likes: list[str], avoid: list[str], similar_to: tuple[int, int] | None,
               allowed: set[int], limit: int, similar_allowed: set[int] | None = None) -> list[FrameHit]:
        """`similar_allowed`: ficheros que valen como referencia; sin indicar, los mismos de `allowed`."""
        if not likes and similar_to is None:
            raise ValueError(MISSING_QUERY_MSG)
        self._ensure_loaded()
        sim_pos = None
        sim_fid = None
        if similar_to is not None:
            sim_fid, sim_idx = int(similar_to[0]), int(similar_to[1])
            if sim_fid not in (allowed if similar_allowed is None else similar_allowed):
                raise ValueError(NO_FRAME_MSG)
            sim_pos = self._pos.get((sim_fid, sim_idx))
            if sim_pos is None:
                raise ValueError(NO_FRAME_MSG)
        if limit <= 0 or not allowed:
            return []

        base = None
        for text in likes:
            sc = self.scores(text)
            base = sc if base is None else np.maximum(base, sc)
        if sim_pos is not None:
            sc = self._dot(self._matrix[sim_pos].astype(np.float32))
            base = sc if base is None else np.maximum(base, sc)
        if avoid:
            worst = None
            for text in avoid:
                sc = self.scores(text)
                worst = sc if worst is None else np.maximum(worst, sc)
            base = base - AVOID_WEIGHT * worst

        mask = np.fromiter((int(f) in allowed for f in self._file_ids), dtype=bool, count=len(self))
        if sim_fid is not None:
            mask &= self._file_ids != sim_fid
        candidates = np.flatnonzero(mask)
        if candidates.size == 0:
            return []
        order = candidates[np.argsort(-base[candidates], kind="stable")]
        hits: list[FrameHit] = []
        seen: set[int] = set()
        for k in order:
            fid = int(self._file_ids[k])
            if fid in seen:
                continue
            seen.add(fid)
            hits.append(FrameHit(file_id=fid, idx=int(self._idxs[k]), score=float(base[k])))
            if len(hits) >= limit:
                break
        return hits
