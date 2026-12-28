"""Qué puede ver un modelo del catálogo: ajustes, resolución de carpetas y apertura de solo lectura."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .. import paths
from . import db
from .settings import Settings

DATA_KINDS = ("speech", "images", "technical", "marks")

_BUSY_TIMEOUT_MS = 5000
_KEEP_RAW = object()


@dataclass(frozen=True)
class Access:
    enabled: bool = False
    baskets: bool = False           # crear cestas y añadirles clips; sin `enabled` no vale
    data: frozenset[str] = frozenset(DATA_KINDS)
    rules: dict[str, dict[str, bool]] = field(default_factory=dict)  # uuid del disco -> {ruta de carpeta: sale}
    new_disks: bool = True          # discos sin ninguna regla
    # Sección `mcp` ilegible que la pestaña conserva mientras el usuario no cambie nada.
    _keep_raw: object = field(default=_KEEP_RAW, compare=False, repr=False)


@dataclass(frozen=True)
class LostRule:
    disk_uuid: str
    disk_name: str
    path: str
    allowed: bool


@dataclass(frozen=True)
class Resolution:
    folder_ids: frozenset[int]      # carpetas cuyos ficheros directos salen
    lost: tuple[LostRule, ...]
    files_out: int
    files_total: int
    disks_out: int
    disks_total: int


class CatalogUnavailable(Exception):
    pass


def _fallback() -> Access:
    return Access(enabled=False)


def _parse_valid_access(raw) -> Access | None:
    if not isinstance(raw, dict):
        return None
    required = ("enabled", "baskets", "data", "rules", "new_disks")
    if any(key not in raw for key in required):
        return None
    enabled, baskets, data, rules, new_disks = (raw[key] for key in required)
    if not all(isinstance(value, bool) for value in (enabled, baskets, new_disks)):
        return None
    if not isinstance(data, list):
        return None
    for kind in data:
        if not isinstance(kind, str) or kind not in DATA_KINDS:
            return None
    if not isinstance(rules, dict):
        return None
    clean_rules: dict[str, dict[str, bool]] = {}
    for disk_uuid, folder_rules in rules.items():
        if not isinstance(disk_uuid, str) or not isinstance(folder_rules, dict):
            return None
        clean: dict[str, bool] = {}
        for folder_path, allowed in folder_rules.items():
            if not isinstance(folder_path, str) or not isinstance(allowed, bool):
                return None
            clean[folder_path] = allowed
        clean_rules[disk_uuid] = clean
    return Access(enabled=enabled, baskets=baskets, data=frozenset(data),
                  rules=clean_rules, new_disks=new_disks)


def _parse_access(raw) -> Access:
    parsed = _parse_valid_access(raw)
    return parsed if parsed is not None else _fallback()


def access_section_readable(raw) -> bool:
    """La sección `mcp` vacía es normal; si hay algo, tiene que leerse entera."""
    return raw == {} or _parse_valid_access(raw) is not None


def load_access() -> Access:
    settings = Settings()
    return _parse_access(settings.data.get("mcp"))


def access_to_dict(access: Access) -> dict:
    if access._keep_raw is not _KEEP_RAW:
        # La pestaña no ha tocado nada de una sección ilegible: se guarda tal cual estaba.
        return access._keep_raw  # type: ignore[return-value]
    return {
        "enabled": bool(access.enabled),
        "baskets": bool(access.baskets),
        "data": [kind for kind in DATA_KINDS if kind in access.data],
        "rules": {disk_uuid: dict(folder_rules) for disk_uuid, folder_rules in access.rules.items()},
        "new_disks": bool(access.new_disks),
    }


def carry_rules(settings: Settings, old_uuid: str, new_uuid: str) -> None:
    """Copia las reglas de un disco a su identificador nuevo. Se llama antes de cambiarlo en el catálogo:
    así no hay ningún momento en que el disco esté sin sus exclusiones."""
    saved = settings["mcp"]
    rules = saved.get("rules") if isinstance(saved, dict) else None
    if isinstance(rules, dict) and old_uuid in rules:
        settings["mcp"] = {**saved, "rules": {**rules, new_uuid: rules[old_uuid]}}


def _path_parts(path: str) -> list[str]:
    return [part for part in path.replace("/", "\\").split("\\") if part]


def _nearest_ancestor(missing_path: str, rows) -> int | None:
    target = _path_parts(missing_path)
    best: int | None = None
    best_len = -1
    for row in rows:
        candidate = _path_parts(row["path"] or "")
        if len(candidate) < len(target) and target[:len(candidate)] == candidate and len(candidate) > best_len:
            best = row["id"]
            best_len = len(candidate)
    return best


def _force_out(root_id: int, children: dict[int, list[int]], allowed: dict[int, bool]) -> None:
    stack = [root_id]
    while stack:
        folder_id = stack.pop()
        allowed[folder_id] = False
        stack.extend(children.get(folder_id, ()))


def resolve(con: sqlite3.Connection, access: Access) -> Resolution:
    disks = con.execute("SELECT id, uuid, name, COALESCE(gen, 0) AS gen FROM disks ORDER BY id").fetchall()
    folders = con.execute("SELECT id, disk_id, parent_id, path, COALESCE(gen, 0) AS gen FROM folders").fetchall()
    by_disk: dict[int, list] = {}
    folder_disk: dict[int, int] = {}
    for row in folders:
        by_disk.setdefault(row["disk_id"], []).append(row)
        folder_disk[row["id"]] = row["disk_id"]

    children: dict[int, list[int]] = {}
    for row in folders:
        parent = row["parent_id"]
        if parent is not None:
            children.setdefault(parent, []).append(row["id"])

    allowed: dict[int, bool] = {}
    lost: list[LostRule] = []
    for disk in disks:
        disk_id = disk["id"]
        disk_uuid = disk["uuid"]
        rules = access.rules.get(disk_uuid, {}) if isinstance(disk_uuid, str) else {}
        rows = by_disk.get(disk_id, [])
        rows_by_id = {row["id"]: row for row in rows}
        # Con un recorrido a medias, las carpetas ya vistas llevan una generación mayor que la del disco.
        # Las demás no están confirmadas: pueden ser el nombre antiguo de una carpeta que sigue ahí.
        seen = [row for row in rows if row["gen"] > disk["gen"]]
        confirmed = seen or rows
        confirmed_paths = {row["path"] for row in confirmed}
        folder_paths = {row["path"] for row in rows}

        roots = [row["id"] for row in rows
                 if row["parent_id"] is None or row["parent_id"] not in rows_by_id]
        stack: list[int] = []
        for folder_id in roots:
            folder_path = rows_by_id[folder_id]["path"]
            value = rules[folder_path] if folder_path in rules else access.new_disks
            # sin identificador no se puede guardar qué se excluye: el disco no sale
            allowed[folder_id] = bool(value) and bool(disk_uuid)
            stack.append(folder_id)
        while stack:
            folder_id = stack.pop()
            for child_id in children.get(folder_id, ()):
                child_path = rows_by_id[child_id]["path"]
                value = rules[child_path] if child_path in rules else allowed[folder_id]
                allowed[child_id] = bool(value)
                stack.append(child_id)

        for folder_path, value in rules.items():
            if folder_path not in folder_paths:
                lost.append(LostRule(disk_uuid=disk_uuid, disk_name=disk["name"],
                                     path=folder_path, allowed=bool(value)))
            if value is False and folder_path not in confirmed_paths:
                ancestor = _nearest_ancestor(folder_path, confirmed)
                if ancestor is not None:
                    _force_out(ancestor, children, allowed)

    folder_ids = frozenset(folder_id for folder_id, value in allowed.items() if value)
    counts = con.execute(
        "SELECT folder_id, COUNT(*) AS n FROM files "
        "WHERE kind NOT IN ('sidecar', 'card') GROUP BY folder_id").fetchall()
    files_total = sum(row["n"] for row in counts)
    files_out = sum(row["n"] for row in counts if row["folder_id"] in folder_ids)
    disks_total = len(disks)
    disks_out = len({folder_disk[folder_id] for folder_id in folder_ids if folder_id in folder_disk})
    return Resolution(folder_ids=folder_ids, lost=tuple(lost), files_out=files_out,
                      files_total=files_total, disks_out=disks_out, disks_total=disks_total)


def open_catalog() -> sqlite3.Connection:
    path = paths.CATALOG_DB
    con: sqlite3.Connection | None = None
    try:
        if not path.is_file():
            raise FileNotFoundError("el fichero no existe")
        # Sin «immutable»: esta conexión sigue abierta y tiene que ver lo que Diogenes vaya cambiando.
        con = db.open_readonly(path)
        con.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        # Solo Diogenes pone al día el esquema; aquí basta con notar que falta (la última columna añadida).
        if "origin" not in {row[1] for row in con.execute("PRAGMA table_info(baskets)")}:
            raise ValueError("es de una versión anterior")
        con.execute("CREATE TEMP TABLE scope(folder_id INTEGER PRIMARY KEY)")
        return con
    except Exception as ex:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
        raise CatalogUnavailable(
            f"No se pudo abrir el catálogo ({ex}). Abre Diogenes una vez y vuelve a intentarlo."
        ) from ex


def apply_scope(con: sqlite3.Connection, resolution: Resolution) -> None:
    con.execute("DELETE FROM temp.scope")
    if resolution.folder_ids:
        con.executemany("INSERT INTO temp.scope(folder_id) VALUES (?)",
                        [(folder_id,) for folder_id in resolution.folder_ids])
