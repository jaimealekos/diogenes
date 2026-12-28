"""Reglas de omisión del escaneo: nombres de carpeta o fichero que no se catalogan."""
from __future__ import annotations

import json

DEFAULT_RULES = [{"name": "proxies", "enabled": True}]
DEFAULT_JSON = '[{"name": "proxies", "enabled": true}]'


def parse_rules(raw) -> list[dict]:
    """Normaliza el JSON guardado en el disco a una lista de {name, enabled}.

    Acepta también listas de cadenas (todas activas) y devuelve [] si el dato no se puede leer.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            enabled = bool(item.get("enabled", True))
        else:
            name = str(item).strip()
            enabled = True
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        out.append({"name": name, "enabled": enabled})
    return out


def enabled_names(raw) -> set[str]:
    """Nombres activos en minúsculas, listos para comparar con los del sistema de ficheros."""
    return {r["name"].casefold() for r in parse_rules(raw) if r["enabled"]}


def dump_rules(rules: list[dict]) -> str:
    return json.dumps(parse_rules(rules), ensure_ascii=False, separators=(",", ":"))
