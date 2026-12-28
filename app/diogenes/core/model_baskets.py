"""Cestas de modelo: alta y añadido de clips con escritura limitada.

`open_writer` abre el catálogo sin migrarlo y solo permite insertar en `baskets` y
`basket_items`. Las cestas del usuario (`origin = ''`) quedan fuera del alcance del modelo.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from .. import paths
from . import db
from .util import now_iso

MODEL_ORIGIN = "modelo"
MAX_CLIPS = 1000            # por llamada
MAX_NAME = 120
MAX_NOTE = 4000

MISSING_ORIGIN = "Abre Diogenes una vez para actualizar el catálogo."
BUSY = "El catálogo está ocupado. Vuelve a intentarlo en unos segundos."
NOT_FOUND = "Esa cesta no existe o no la creó un modelo: crea otra."

_ALLOWED_INSERT = ("baskets", "basket_items")

_TRIGGER_BASKETS = """
CREATE TEMP TRIGGER model_baskets_before_insert
BEFORE INSERT ON baskets
WHEN NEW.origin IS NOT 'modelo'
  OR EXISTS (SELECT 1 FROM main.baskets WHERE id = NEW.id)
BEGIN
  SELECT RAISE(ABORT, 'cesta no modificable por el modelo');
END
"""

_TRIGGER_ITEMS = """
CREATE TEMP TRIGGER model_basket_items_before_insert
BEFORE INSERT ON basket_items
WHEN NOT EXISTS (SELECT 1 FROM main.baskets WHERE id = NEW.basket_id AND origin = 'modelo')
BEGIN
  SELECT RAISE(ABORT, 'la cesta no pertenece al modelo');
END
"""


class BasketError(Exception):
    """Error previsto al crear o añadir clips a una cesta de modelo."""


@dataclass(frozen=True)
class BasketResult:
    basket_id: int
    name: str
    added: int
    already: int


def _authorizer(action, arg1, arg2, dbname, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_TRANSACTION,
                  sqlite3.SQLITE_FUNCTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_INSERT and arg1 in _ALLOWED_INSERT:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _is_busy(ex: sqlite3.OperationalError) -> bool:
    text = str(ex).lower()
    return "locked" in text or "busy" in text


def open_writer() -> sqlite3.Connection:
    try:
        con = sqlite3.connect(db.file_uri(paths.CATALOG_DB, "rw"), uri=True, timeout=5,
                              isolation_level=None, check_same_thread=False)
    except sqlite3.Error as ex:
        raise BasketError(MISSING_ORIGIN) from ex
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA busy_timeout=5000")
        cols = {r[1] for r in con.execute("PRAGMA table_info(baskets)")}
        if "origin" not in cols:
            raise BasketError(MISSING_ORIGIN)
        con.execute(_TRIGGER_BASKETS)
        con.execute(_TRIGGER_ITEMS)
        con.set_authorizer(_authorizer)
    except BasketError:
        con.close()
        raise
    except sqlite3.OperationalError as ex:
        con.close()
        if _is_busy(ex):
            raise BasketError(BUSY) from ex
        raise
    except Exception:
        con.close()
        raise
    return con


def _check_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise BasketError("El nombre de la cesta no puede estar vacío.")
    if len(name) > MAX_NAME:
        raise BasketError(f"El nombre de la cesta no puede pasar de {MAX_NAME} caracteres.")
    return name


def _check_note(note: str) -> str:
    note = (note or "").strip()
    if len(note) > MAX_NOTE:
        raise BasketError(f"La nota no puede pasar de {MAX_NOTE} caracteres.")
    return note


def _check_ids(file_ids: list[int]) -> list[int]:
    ids = list(file_ids or [])
    if not ids:
        raise BasketError("La cesta necesita al menos un clip.")
    if len(ids) > MAX_CLIPS:
        raise BasketError(f"No se pueden añadir más de {MAX_CLIPS} clips en una llamada.")
    return list(dict.fromkeys(ids))


def _run_busy(fn):
    try:
        return fn()
    except BasketError:
        raise
    except sqlite3.OperationalError as ex:
        if _is_busy(ex):
            raise BasketError(BUSY) from ex
        raise


def create_basket(con: sqlite3.Connection, name: str, note: str, file_ids: list[int],
                  hidden_ids: frozenset[int] = frozenset()) -> BasketResult:
    name = _check_name(name)
    note = _check_note(note)
    ids = _check_ids(file_ids)

    def action() -> BasketResult:
        with db.Tx(con):
            rows = con.execute("SELECT id, name, origin FROM baskets").fetchall()
            folded = name.casefold()
            # también la que se quedó con sufijo porque el nombre ya era de una cesta del usuario
            same = re.compile(re.escape(folded) + r"( \(\d+\))?")
            model = next((r for r in rows
                          if (r["origin"] or "") == MODEL_ORIGIN
                          and r["id"] not in hidden_ids
                          and same.fullmatch(r["name"].casefold())), None)
            if model is not None:
                raise BasketError(
                    f"Ya existe una cesta de modelo con ese nombre (id {model['id']}): añade los clips a esa cesta.")
            used = {r["name"].casefold() for r in rows}
            final_name = name
            if folded in used:
                n = 2
                while f"{name} ({n})".casefold() in used:
                    n += 1
                final_name = f"{name} ({n})"
            stamp = now_iso()
            bid = con.execute(
                "INSERT INTO baskets(name, created, notes, origin) VALUES(?,?,?,?)",
                (final_name, stamp, note, MODEL_ORIGIN)).lastrowid
            for fid in ids:
                con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(?,?,?)",
                            (bid, fid, stamp))
            return BasketResult(bid, final_name, len(ids), 0)

    return _run_busy(action)


def add_clips(con: sqlite3.Connection, basket_id: int, file_ids: list[int],
              hidden_ids: frozenset[int] = frozenset()) -> BasketResult:
    ids = _check_ids(file_ids)

    def action() -> BasketResult:
        with db.Tx(con):
            row = con.execute("SELECT id, name, origin FROM baskets WHERE id=?", (basket_id,)).fetchone()
            if row is None or (row["origin"] or "") != MODEL_ORIGIN or basket_id in hidden_ids:
                raise BasketError(NOT_FOUND)
            existing = {r[0] for r in con.execute(
                "SELECT file_id FROM basket_items WHERE basket_id=?", (basket_id,))}
            added = already = 0
            stamp = now_iso()
            for fid in ids:
                if fid in existing:
                    already += 1
                else:
                    con.execute("INSERT INTO basket_items(basket_id, file_id, added) VALUES(?,?,?)",
                                (basket_id, fid, stamp))
                    existing.add(fid)
                    added += 1
            return BasketResult(row["id"], row["name"], added, already)

    return _run_busy(action)


def model_baskets(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute(
        "SELECT b.id, b.name, COUNT(f.id), b.created "
        "FROM baskets b "
        "LEFT JOIN basket_items bi ON bi.basket_id=b.id "
        "LEFT JOIN files f ON f.id=bi.file_id "
        "AND f.folder_id IN (SELECT folder_id FROM temp.scope) "
        "WHERE b.origin=? "
        # con todo su material excluido no sale: el nombre ya lo delataría
        "GROUP BY b.id HAVING COUNT(bi.file_id)=0 OR COUNT(f.id)>0 ORDER BY b.created DESC, b.id DESC",
        (MODEL_ORIGIN,)).fetchall()
    return [{"id": r[0], "nombre": r[1], "clips": r[2], "creada": r[3]} for r in rows]
