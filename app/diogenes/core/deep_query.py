"""Filtros, recuentos, conjuntos y cruces sobre el catálogo permitido."""
from __future__ import annotations

import json
import sqlite3
from collections import OrderedDict
from datetime import date
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from .model_access import Access
from .query import KIND_WORDS, RES_CLASSES, parse_date_bounds
from .util import norm, res_label

GROUPS = ("año", "mes", "dia", "hora", "camara", "disco", "carpeta", "tipo", "resolucion")

MAX_SETS = 200
RRF_K = 60

_ORDER_VALUES = ("fecha", "-fecha", "duracion", "-duracion", "nombre", "tamaño", "-tamaño")
_ORDER_SQL = {
    "fecha": ("f.shoot_date", "ASC"),
    "-fecha": ("f.shoot_date", "DESC"),
    "duracion": ("f.duration", "ASC"),
    "-duracion": ("f.duration", "DESC"),
    "nombre": ("f.name COLLATE NOCASE", "ASC"),
    "tamaño": ("f.size", "ASC"),
    "-tamaño": ("f.size", "DESC"),
}
_COMBINE_MODES = ("y", "o", "menos")
_COMBINE_LEVELS = ("fichero", "carpeta", "dia")
_TYPE_VALUES = ("video", "foto", "raw", "audio", "doc", "otro")
_TYPE_KINDS = ("video", "photo", "raw", "audio", "doc", "other")

_TECHNICAL_FIELDS = ("camaras", "resoluciones", "fps_min", "fps_max", "codecs")
_MARKS_FIELDS = ("etiquetas", "valoracion_min", "cesta", "notas")
_CATEGORY_TEXT = {
    "technical": "Los datos técnicos no están permitidos",
    "speech": "Las transcripciones no están permitidas",
    "marks": "Las etiquetas, notas, valoraciones y cestas no están permitidas",
}


class NotAllowed(Exception):
    """Filtro o grupo de una categoría desmarcada en Preferencias."""


class UnknownSet(Exception):
    """Conjunto inexistente en la sesión actual."""


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    todas: list[str] = Field(default_factory=list)
    alguna: list[str] = Field(default_factory=list)
    ninguna: list[str] = Field(default_factory=list)
    discos: list[str] = Field(default_factory=list)
    colecciones: list[str] = Field(default_factory=list)
    carpeta_id: int | None = None
    desde: str | None = None
    hasta: str | None = None
    meses: list[int] = Field(default_factory=list)
    dias_semana: list[int] = Field(default_factory=list)
    hora_desde: int | None = None
    hora_hasta: int | None = None
    solo_fecha_fiable: bool = False
    tipos: list[str] = Field(default_factory=list)
    extensiones: list[str] = Field(default_factory=list)
    duracion_min: float | None = None
    duracion_max: float | None = None
    camaras: list[str] = Field(default_factory=list)
    resoluciones: list[str] = Field(default_factory=list)
    fps_min: float | None = None
    fps_max: float | None = None
    codecs: list[str] = Field(default_factory=list)
    con_transcripcion: bool | None = None
    etiquetas: list[str] = Field(default_factory=list)
    valoracion_min: int | None = None
    cesta: str | None = None
    notas: str | None = None
    en_conjunto: str | None = None
    fuera_de_conjunto: str | None = None


class SetStore:
    def __init__(self) -> None:
        self._sets: OrderedDict[str, tuple[list[int], str]] = OrderedDict()
        self._counter = 0

    def put(self, ids: list[int], label: str) -> str:
        self._counter += 1
        name = f"c{self._counter}"
        self._sets[name] = (list(ids), label)
        while len(self._sets) > MAX_SETS:
            self._sets.popitem(last=False)
        return name

    def get(self, name: str) -> list[int]:
        if name not in self._sets:
            raise UnknownSet(
                f"No existe el conjunto {name}; los conjuntos se pierden al cerrar la sesión. "
                "Repite la búsqueda."
            )
        return list(self._sets[name][0])


# --------------------------------------------------------------------------- validaciones
def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fts_phrase(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _validate_date(value: str | None, field: str) -> tuple[str, str] | None:
    if value is None:
        return None
    bounds = parse_date_bounds(value)
    if bounds is None:
        raise ValueError(
            f"{field} no válido: {value!r}; usa un año (2019), un mes (2019-03) o un día (2019-03-14)."
        )
    try:
        date.fromisoformat(bounds[0])
        date.fromisoformat(bounds[1])
    except ValueError as ex:
        raise ValueError(
            f"{field} no válido: {value!r}; usa un año (2019), un mes (2019-03) o un día (2019-03-14)."
        ) from ex
    return bounds


def _validate_hours(filters: Filters) -> None:
    for name in ("hora_desde", "hora_hasta"):
        value = getattr(filters, name)
        if value is not None and not 0 <= value <= 23:
            raise ValueError(f"{name} no válido: {value}; usa una hora entre 0 y 23.")


def _validate_meses(filters: Filters) -> None:
    for value in filters.meses:
        if not isinstance(value, int) or not 1 <= value <= 12:
            raise ValueError(f"mes no válido: {value!r}; usa un número del 1 al 12.")


def _validate_dias(filters: Filters) -> None:
    for value in filters.dias_semana:
        if not isinstance(value, int) or not 1 <= value <= 7:
            raise ValueError(f"día de la semana no válido: {value!r}; usa del 1 (lunes) al 7 (domingo).")


def _validate_tipos(filters: Filters) -> list[str]:
    kinds: list[str] = []
    for value in filters.tipos:
        key = norm(value).strip()
        kind = KIND_WORDS.get(key)
        if kind not in _TYPE_KINDS:
            raise ValueError(
                f"tipo no válido: {value!r}; posibles: {', '.join(_TYPE_VALUES)}."
            )
        if kind not in kinds:
            kinds.append(kind)
    return kinds


def _validate_resoluciones(filters: Filters) -> list[str]:
    keys: list[str] = []
    for value in filters.resoluciones:
        key = norm(value).strip()
        if key not in RES_CLASSES:
            raise ValueError(
                f"resolución no válida: {value!r}; posibles: {', '.join(sorted(RES_CLASSES))}."
            )
        keys.append(key)
    return keys


def _validate_order(order: str) -> tuple[str, str]:
    if order not in _ORDER_SQL:
        raise ValueError(f"orden no válido: {order!r}; posibles: {', '.join(_ORDER_VALUES)}.")
    return _ORDER_SQL[order]


def _active_fields(filters: Filters) -> dict[str, list[str]]:
    active: dict[str, list[str]] = {}
    technical = [name for name in _TECHNICAL_FIELDS
                 if getattr(filters, name) not in (None, [])]
    if technical:
        active["technical"] = technical
    if filters.con_transcripcion is not None:
        active["speech"] = ["con_transcripcion"]
    marks: list[str] = []
    for name in _MARKS_FIELDS:
        value = getattr(filters, name)
        # cesta y notas vacías ("") ya filtran: también exigen el permiso
        if name in ("cesta", "notas"):
            if value is not None:
                marks.append(name)
        elif value not in (None, []):
            marks.append(name)
    if marks:
        active["marks"] = marks
    return active


def _check_access(access: Access, category: str, fields: list[str]) -> None:
    if category in access.data:
        return
    text = _CATEGORY_TEXT.get(category, f"La categoría {category} no está permitida")
    raise NotAllowed(f"{text} en Preferencias de Diogenes; quita: {', '.join(fields)}.")


def _check_filters_access(access: Access, filters: Filters) -> None:
    for category, fields in _active_fields(filters).items():
        _check_access(access, category, fields)


# --------------------------------------------------------------------------- SQL auxiliar
def _ensure_ids_table(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TEMP TABLE IF NOT EXISTS deep_query_ids("
        "tag TEXT NOT NULL, file_id INTEGER NOT NULL, PRIMARY KEY(tag, file_id)) WITHOUT ROWID"
    )


def _load_ids(con: sqlite3.Connection, tag: str, ids: list[int]) -> None:
    _ensure_ids_table(con)
    con.execute("DELETE FROM temp.deep_query_ids WHERE tag=?", (tag,))
    # una sola orden: con la conexión en autoconfirmación, 100.000 inserciones sueltas tardan segundos
    con.execute("INSERT OR IGNORE INTO temp.deep_query_ids(tag, file_id) SELECT ?, value FROM json_each(?)",
                (tag, json.dumps([int(file_id) for file_id in ids])))


def _scope() -> str:
    return "f.folder_id IN (SELECT folder_id FROM temp.scope)"


def _word_condition(term: str) -> tuple[str, list] | None:
    nw = norm(term).strip()
    if not nw:
        return None
    if len(nw) >= 3:
        return "f.id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?)", [_fts_phrase(nw)]
    return "COALESCE(f.norm, '') LIKE ? ESCAPE '\\'", [_like(nw)]


def _transcript_sql() -> str:
    return "(COALESCE(f.tr_state, 0) = 1 OR f.id IN (SELECT file_id FROM transcripts))"


def _build_where(filters: Filters, kinds: list[str], resolutions: list[str]) -> tuple[list[str], list]:
    where: list[str] = [_scope()]
    args: list = []

    for term in filters.todas:
        cond = _word_condition(term)
        if cond:
            where.append(cond[0])
            args.extend(cond[1])

    if filters.alguna:
        ors: list[str] = []
        for term in filters.alguna:
            cond = _word_condition(term)
            if cond:
                ors.append(cond[0])
                args.extend(cond[1])
        if ors:
            where.append("(" + " OR ".join(ors) + ")")

    for term in filters.ninguna:
        nw = norm(term).strip()
        if nw:
            where.append("COALESCE(f.norm, '') NOT LIKE ? ESCAPE '\\'")
            args.append(_like(nw))

    if filters.discos:
        ors = []
        for value in filters.discos:
            ors.append("(plain(d.name) LIKE ? ESCAPE '\\' "
                       "OR plain(d.label) LIKE ? ESCAPE '\\')")
            pattern = _like(norm(value))
            args.extend([pattern, pattern])
        where.append("(" + " OR ".join(ors) + ")")

    if filters.colecciones:
        ors = []
        for value in filters.colecciones:
            ors.append("plain(c.name) LIKE ? ESCAPE '\\'")
            args.append(_like(norm(value)))
        where.append("(" + " OR ".join(ors) + ")")

    if filters.carpeta_id is not None:
        where.append(
            "f.folder_id IN (WITH RECURSIVE sub(id) AS ("
            "SELECT id FROM folders WHERE id = ? "
            "UNION ALL SELECT fo.id FROM folders fo JOIN sub ON fo.parent_id = sub.id"
            ") SELECT id FROM sub)"
        )
        args.append(filters.carpeta_id)

    bounds = _validate_date(filters.desde, "desde")
    if bounds:
        where.append("f.shoot_date >= ?")
        args.append(bounds[0])
    bounds = _validate_date(filters.hasta, "hasta")
    if bounds:
        where.append("f.shoot_date < ?")
        args.append(bounds[1])

    if filters.meses:
        marks = ",".join("?" * len(filters.meses))
        where.append(f"CAST(strftime('%m', f.shoot_date) AS INTEGER) IN ({marks})")
        args.extend(filters.meses)

    if filters.dias_semana:
        marks = ",".join("?" * len(filters.dias_semana))
        where.append(
            f"((CAST(strftime('%w', f.shoot_date) AS INTEGER) + 6) % 7 + 1) IN ({marks})"
        )
        args.extend(filters.dias_semana)

    if filters.hora_desde is not None or filters.hora_hasta is not None:
        hour = "CAST(strftime('%H', f.shoot_date) AS INTEGER)"
        start, end = filters.hora_desde, filters.hora_hasta
        if start is not None and end is not None:
            if start <= end:
                where.append(f"{hour} BETWEEN ? AND ?")
                args.extend([start, end])
            else:
                where.append(f"({hour} >= ? OR {hour} <= ?)")
                args.extend([start, end])
        elif start is not None:
            where.append(f"{hour} >= ?")
            args.append(start)
        else:
            where.append(f"{hour} <= ?")
            args.append(end)

    if filters.solo_fecha_fiable:
        where.append("COALESCE(f.shoot_src, '') <> 'mtime'")

    if kinds:
        marks = ",".join("?" * len(kinds))
        where.append(f"f.kind IN ({marks})")
        args.extend(kinds)
    else:
        where.append("f.kind NOT IN ('sidecar', 'card')")

    if filters.extensiones:
        exts = [value.strip().lstrip(".").lower() for value in filters.extensiones if value.strip()]
        if exts:
            marks = ",".join("?" * len(exts))
            where.append(f"LOWER(COALESCE(f.ext, '')) IN ({marks})")
            args.extend(exts)

    if filters.duracion_min is not None:
        where.append("f.duration >= ?")
        args.append(filters.duracion_min)
    if filters.duracion_max is not None:
        where.append("f.duration <= ?")
        args.append(filters.duracion_max)

    if filters.camaras:
        ors = []
        for value in filters.camaras:
            ors.append("LOWER(COALESCE(f.camera, '')) LIKE ? ESCAPE '\\'")
            args.append(_like(value.lower()))
        where.append("(" + " OR ".join(ors) + ")")

    if resolutions:
        ors = [f"({RES_CLASSES[key][0]})" for key in resolutions]
        where.append("(" + " OR ".join(ors) + ")")

    if filters.fps_min is not None:
        where.append("f.fps >= ?")
        args.append(filters.fps_min)
    if filters.fps_max is not None:
        where.append("f.fps <= ?")
        args.append(filters.fps_max)

    if filters.codecs:
        ors = []
        for value in filters.codecs:
            pattern = _like(value.lower())
            ors.append("(LOWER(COALESCE(f.vcodec, '')) LIKE ? ESCAPE '\\' OR "
                       "LOWER(COALESCE(f.acodec, '')) LIKE ? ESCAPE '\\')")
            args.extend([pattern, pattern])
        where.append("(" + " OR ".join(ors) + ")")

    if filters.con_transcripcion is not None:
        cond = _transcript_sql()
        where.append(cond if filters.con_transcripcion else f"NOT {cond}")

    if filters.etiquetas:
        ors = []
        for value in filters.etiquetas:
            ors.append(
                "EXISTS (SELECT 1 FROM taglinks tl JOIN tags t ON t.id = tl.tag_id "
                "WHERE plain(t.name) LIKE ? ESCAPE '\\' AND "
                "((tl.obj_type = 'file' AND tl.obj_id = f.id) OR "
                "(tl.obj_type = 'folder' AND tl.obj_id = f.folder_id)))"
            )
            args.append(_like(norm(value)))
        where.append("(" + " OR ".join(ors) + ")")

    if filters.valoracion_min is not None:
        where.append("f.rating >= ?")
        args.append(filters.valoracion_min)

    if filters.cesta is not None:
        where.append(
            "f.id IN (SELECT bi.file_id FROM basket_items bi JOIN baskets b ON b.id = bi.basket_id "
            "WHERE plain(b.name) LIKE ? ESCAPE '\\')"
        )
        args.append(_like(norm(filters.cesta)))

    if filters.notas is not None:
        where.append("plain(f.notes) LIKE ? ESCAPE '\\'")
        args.append(_like(norm(filters.notas)))

    return where, args


def select_ids(con: sqlite3.Connection, access: Access, filters: Filters,
               sets: SetStore, order: str = "fecha") -> list[int]:
    _check_filters_access(access, filters)
    order_col, direction = _validate_order(order)
    if order_col == "f.size":
        _check_access(access, "technical", [f"orden={order}"])
    kinds = _validate_tipos(filters)
    resolutions = _validate_resoluciones(filters)
    _validate_hours(filters)
    _validate_meses(filters)
    _validate_dias(filters)

    in_ids: list[int] | None = None
    out_ids: list[int] | None = None
    if filters.en_conjunto is not None:
        in_ids = sets.get(filters.en_conjunto)
    if filters.fuera_de_conjunto is not None:
        out_ids = sets.get(filters.fuera_de_conjunto)

    con.create_function("plain", 1, norm, deterministic=True)     # LOWER de SQLite no entiende de tildes
    where, args = _build_where(filters, kinds, resolutions)
    if in_ids is not None:
        _load_ids(con, "select_in", in_ids)
        where.append("f.id IN (SELECT file_id FROM temp.deep_query_ids WHERE tag = 'select_in')")
    if out_ids is not None:
        _load_ids(con, "select_out", out_ids)
        where.append("f.id NOT IN (SELECT file_id FROM temp.deep_query_ids WHERE tag = 'select_out')")

    sql = (
        "SELECT f.id FROM files f "
        "JOIN disks d ON d.id = f.disk_id "
        "LEFT JOIN collections c ON c.id = d.collection_id "
        "WHERE " + " AND ".join(where)
        + f" ORDER BY {order_col} {direction}, f.path"
    )
    return [row[0] for row in con.execute(sql, args).fetchall()]


# --------------------------------------------------------------------------- agrupación
def _check_group_access(access: Access, by: str) -> None:
    if by in ("camara", "resolucion"):
        _check_access(access, "technical", [f"grupo {by}"])


def group(con: sqlite3.Connection, access: Access, ids: list[int], by: str) -> list[dict]:
    if by not in GROUPS:
        raise ValueError(f"grupo no válido: {by!r}; posibles: {', '.join(GROUPS)}.")
    _check_group_access(access, by)
    if not ids:
        return []
    _load_ids(con, "group", ids)
    base_where = (
        "f.id IN (SELECT file_id FROM temp.deep_query_ids WHERE tag = 'group') "
        f"AND {_scope()}"
    )
    seconds = "COALESCE(SUM(f.duration), 0) AS segundos"

    if by == "resolucion":
        rows = con.execute(
            f"SELECT f.width, f.height, f.duration FROM files f WHERE {base_where}"
        ).fetchall()
        counts: dict[str, list] = {}
        for row in rows:
            value = res_label(row["width"], row["height"]).lower()
            entry = counts.setdefault(value, [0, 0.0])
            entry[0] += 1
            entry[1] += row["duration"] or 0
        return [
            {"valor": value, "ficheros": data[0], "segundos": data[1]}
            for value, data in sorted(counts.items(), key=lambda item: (-item[1][0], item[0]))
        ]

    if by == "carpeta":
        rows = con.execute(
            "SELECT f.folder_id AS carpeta_id, COALESCE(fo.path, '') AS valor, "
            f"COUNT(*) AS ficheros, {seconds} "
            "FROM files f LEFT JOIN folders fo ON fo.id = f.folder_id "
            f"WHERE {base_where} GROUP BY f.folder_id ORDER BY ficheros DESC, valor ASC"
        ).fetchall()
        return [
            {"valor": row["valor"], "carpeta_id": row["carpeta_id"],
             "ficheros": row["ficheros"], "segundos": row["segundos"]}
            for row in rows
        ]

    if by == "año":
        expr = "CAST(strftime('%Y', f.shoot_date) AS INTEGER)"
        extra = "AND f.shoot_date IS NOT NULL"
        order = "ORDER BY valor ASC"
    elif by == "mes":
        expr = "substr(f.shoot_date, 1, 7)"
        extra = "AND f.shoot_date IS NOT NULL AND length(f.shoot_date) >= 7"
        order = "ORDER BY valor ASC"
    elif by == "dia":
        expr = "substr(f.shoot_date, 1, 10)"
        extra = "AND f.shoot_date IS NOT NULL AND length(f.shoot_date) >= 10"
        order = "ORDER BY valor ASC"
    elif by == "hora":
        expr = "CAST(strftime('%H', f.shoot_date) AS INTEGER)"
        extra = "AND f.shoot_date IS NOT NULL"
        order = "ORDER BY valor ASC"
    elif by == "camara":
        expr = "f.camera"
        extra = "AND f.camera IS NOT NULL AND f.camera <> ''"
        order = "ORDER BY ficheros DESC, valor ASC"
    elif by == "disco":
        expr = "d.name"
        extra = "AND d.name IS NOT NULL"
        order = "ORDER BY ficheros DESC, valor ASC"
    else:  # tipo
        expr = "f.kind"
        extra = ""
        order = "ORDER BY ficheros DESC, valor ASC"

    rows = con.execute(
        f"SELECT {expr} AS valor, COUNT(*) AS ficheros, {seconds} "
        f"FROM files f JOIN disks d ON d.id = f.disk_id "
        f"WHERE {base_where} {extra} GROUP BY {expr} {order}"
    ).fetchall()
    return [
        {"valor": row["valor"], "ficheros": row["ficheros"], "segundos": row["segundos"]}
        for row in rows
    ]


# --------------------------------------------------------------------------- cobertura
def coverage(con: sqlite3.Connection, ids: list[int]) -> dict:
    if not ids:
        return {"ficheros": 0, "con_transcripcion": 0, "sin_transcribir": 0, "con_huella": 0, "fecha_dudosa": 0}
    _load_ids(con, "coverage", ids)
    row = con.execute(
        "SELECT COUNT(*) AS ficheros, "
        f"COALESCE(SUM(CASE WHEN {_transcript_sql()} THEN 1 ELSE 0 END), 0) AS con_transcripcion, "
        # estado 2: ya se escuchó y no tenía voz; no cuenta como pendiente
        "COALESCE(SUM(CASE WHEN f.kind IN ('video', 'audio') AND COALESCE(f.tr_state, 0) <> 2 "
        f"AND NOT {_transcript_sql()} THEN 1 ELSE 0 END), 0) AS sin_transcribir, "
        "COALESCE(SUM(CASE WHEN COALESCE(f.emb_state, 0) <> 0 THEN 1 ELSE 0 END), 0) AS con_huella, "
        "COALESCE(SUM(CASE WHEN COALESCE(f.shoot_src, '') = 'mtime' THEN 1 ELSE 0 END), 0) AS fecha_dudosa "
        "FROM files f WHERE f.id IN (SELECT file_id FROM temp.deep_query_ids WHERE tag = 'coverage') "
        f"AND {_scope()}"
    ).fetchone()
    return {
        "ficheros": row["ficheros"],
        "con_transcripcion": row["con_transcripcion"],
        "sin_transcribir": row["sin_transcribir"],
        "con_huella": row["con_huella"],
        "fecha_dudosa": row["fecha_dudosa"],
    }


# --------------------------------------------------------------------------- cruces de conjuntos
def combine(con: sqlite3.Connection, sets: SetStore, names: list[str], mode: str,
            level: str) -> list[int]:
    if mode not in _COMBINE_MODES:
        raise ValueError(f"modo no válido: {mode!r}; posibles: {', '.join(_COMBINE_MODES)}.")
    if level not in _COMBINE_LEVELS:
        raise ValueError(f"nivel no válido: {level!r}; posibles: {', '.join(_COMBINE_LEVELS)}.")
    if not names:
        return []
    loaded = [sets.get(name) for name in names]

    _ensure_ids_table(con)
    con.execute("DELETE FROM temp.deep_query_ids WHERE tag LIKE 'combine:%'")
    for index, ids in enumerate(loaded):
        _load_ids(con, f"combine:{index}", ids)

    total = len(names)
    all_tag = "SELECT file_id FROM temp.deep_query_ids WHERE tag LIKE 'combine:%'"
    first_tag = "SELECT file_id FROM temp.deep_query_ids WHERE tag = 'combine:0'"
    rest_tags = ("SELECT file_id FROM temp.deep_query_ids "
                 "WHERE tag LIKE 'combine:%' AND tag <> 'combine:0'")

    if level == "fichero":
        if mode == "y":
            cond = ("f.id IN (SELECT file_id FROM temp.deep_query_ids "
                    "WHERE tag LIKE 'combine:%' GROUP BY file_id "
                    "HAVING COUNT(DISTINCT tag) = ?)")
            args = [total]
        elif mode == "o":
            cond = f"f.id IN ({all_tag})"
            args = []
        else:
            cond = f"f.id IN ({first_tag}) AND f.id NOT IN ({rest_tags})"
            args = []
        sql = (f"SELECT f.id FROM files f WHERE {_scope()} AND {cond} "
               "ORDER BY f.shoot_date, f.path")
        return [row[0] for row in con.execute(sql, args).fetchall()]

    if level == "carpeta":
        if mode == "o":
            cond = f"f.id IN ({all_tag})"
            args = []
        elif mode == "y":
            cond = (
                "f.id IN (" + all_tag + ") AND f.folder_id IN ("
                "SELECT f2.folder_id FROM temp.deep_query_ids dc2 "
                "JOIN files f2 ON f2.id = dc2.file_id "
                "WHERE dc2.tag LIKE 'combine:%' AND f2.folder_id IN (SELECT folder_id FROM temp.scope) "
                "GROUP BY f2.folder_id HAVING COUNT(DISTINCT dc2.tag) = ?)"
            )
            args = [total]
        else:
            cond = (
                f"f.id IN ({first_tag}) AND f.folder_id NOT IN ("
                "SELECT f2.folder_id FROM temp.deep_query_ids dc2 "
                "JOIN files f2 ON f2.id = dc2.file_id "
                "WHERE dc2.tag LIKE 'combine:%' AND dc2.tag <> 'combine:0' "
                "AND f2.folder_id IN (SELECT folder_id FROM temp.scope))"
            )
            args = []
        sql = (f"SELECT f.id FROM files f WHERE {_scope()} AND {cond} "
               "ORDER BY f.shoot_date, f.path")
        return [row[0] for row in con.execute(sql, args).fetchall()]

    # level == "dia"
    dated = "f.shoot_date IS NOT NULL AND f.shoot_date <> ''"
    if mode == "o":
        cond = f"f.id IN ({all_tag})"
        args = []
    elif mode == "y":
        cond = (
            "f.id IN (" + all_tag + ") AND substr(f.shoot_date, 1, 10) IN ("
            "SELECT substr(f2.shoot_date, 1, 10) FROM temp.deep_query_ids dc2 "
            "JOIN files f2 ON f2.id = dc2.file_id "
            "WHERE dc2.tag LIKE 'combine:%' AND f2.folder_id IN (SELECT folder_id FROM temp.scope) "
            "AND f2.shoot_date IS NOT NULL AND f2.shoot_date <> '' "
            "GROUP BY substr(f2.shoot_date, 1, 10) HAVING COUNT(DISTINCT dc2.tag) = ?)"
        )
        args = [total]
    else:
        cond = (
            f"f.id IN ({first_tag}) AND substr(f.shoot_date, 1, 10) NOT IN ("
            "SELECT substr(f2.shoot_date, 1, 10) FROM temp.deep_query_ids dc2 "
            "JOIN files f2 ON f2.id = dc2.file_id "
            "WHERE dc2.tag LIKE 'combine:%' AND dc2.tag <> 'combine:0' "
            "AND f2.folder_id IN (SELECT folder_id FROM temp.scope) "
            "AND f2.shoot_date IS NOT NULL AND f2.shoot_date <> '')"
        )
        args = []
    sql = (f"SELECT f.id FROM files f WHERE {_scope()} AND {dated} AND {cond} "
           "ORDER BY f.shoot_date, f.path")
    return [row[0] for row in con.execute(sql, args).fetchall()]


# --------------------------------------------------------------------------- fusión de rankings
def fuse(rankings: list[list], key: Callable) -> list:
    scores: dict = {}
    items: dict = {}
    order: list = []
    for ranking in rankings:
        seen = set()
        for rank, item in enumerate(ranking, start=1):
            ident = key(item)
            if ident in seen:
                continue
            seen.add(ident)
            if ident not in scores:
                scores[ident] = 0.0
                items[ident] = item
                order.append(ident)
            scores[ident] += 1.0 / (RRF_K + rank)
    order.sort(key=lambda ident: -scores[ident])
    return [items[ident] for ident in order]
