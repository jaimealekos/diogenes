"""Estado de las casillas de carpetas del acceso para modelos, sin interfaz.

Las cifras y los estados salen de `model_access.resolve`, el mismo código que usa el servidor:
lo que se ve marcado es lo que sale.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

from ..core.model_access import Access, Resolution, resolve
from ..core.util import norm


class FolderChecks:
    def __init__(self, con: sqlite3.Connection, access: Access):
        self.con = con
        self._access = access
        self._rules = {uuid: dict(rules) for uuid, rules in access.rules.items()}
        self.folders = {r["id"]: r for r in con.execute(
            "SELECT f.id, f.parent_id, f.path, f.name, f.disk_id, d.uuid FROM folders f "
            "JOIN disks d ON d.id=f.disk_id ORDER BY f.path COLLATE NOCASE")}
        self.children: dict[int, list[int]] = {}
        self.roots: dict[int, int] = {}       # disco -> carpeta raíz
        for fid, r in self.folders.items():
            if r["parent_id"] is None:
                self.roots[r["disk_id"]] = fid
            else:
                self.children.setdefault(r["parent_id"], []).append(fid)
        self.direct = {r[0]: r[1] for r in con.execute(
            "SELECT folder_id, COUNT(*) FROM files WHERE kind NOT IN ('sidecar', 'card') GROUP BY folder_id")}
        self._order = self._parents_first()
        self._names = {fid: norm(r["name"]) for fid, r in self.folders.items() if r["parent_id"] is not None}
        # Cada disco conocido lleva su regla: así «discos futuros» solo afecta a los que lleguen después.
        for fid in self.roots.values():
            r = self.folders[fid]
            self._rules.setdefault(r["uuid"], {}).setdefault(r["path"], access.new_disks and self.identified(fid))
        self._recount()

    def _parents_first(self) -> list[int]:
        order = list(self.roots.values())
        for fid in order:      # la lista crece mientras se recorre
            order.extend(self.children.get(fid, ()))
        return order

    # ------------------------------------------------------------------ lectura
    def state(self, folder_id: int) -> str:
        """«all», «some» o «none» para la carpeta con todo lo que contiene."""
        allowed, total = self._folders[folder_id]
        return "all" if allowed == total else "some" if allowed else "none"

    def files(self, folder_id: int) -> tuple[int, int]:
        """Ficheros que salen y ficheros que hay, contando las subcarpetas."""
        return self._files[folder_id]

    def allows(self, folder_id: int) -> bool:
        """Si salen los ficheros sueltos de la carpeta."""
        return folder_id in self.resolution.folder_ids

    def identified(self, folder_id: int) -> bool:
        """Si el disco tiene identificador; sin él no se puede guardar qué sale, así que no sale nada."""
        return bool(self.folders[folder_id]["uuid"])

    def matches(self, text: str) -> list[int]:
        words = norm(text).split()
        return [fid for fid, name in self._names.items() if all(w in name for w in words)] if words else []

    def rules(self) -> dict[str, dict[str, bool]]:
        """Reglas mínimas: la raíz de cada disco, lo que difiere de su antecesor y las perdidas."""
        out: dict[str, dict[str, bool]] = {uuid: dict(rules) for uuid, rules in self._rules.items()}
        effective: dict[int, bool] = {}
        for fid in self._order:
            r = self.folders[fid]
            rules = out[r["uuid"]]
            inherited = effective.get(r["parent_id"])
            effective[fid] = rules.get(r["path"], inherited)
            if inherited is not None and rules.get(r["path"]) == inherited:
                del rules[r["path"]]
        return {uuid: rules for uuid, rules in out.items() if uuid}

    # ------------------------------------------------------------------ cambios
    def set(self, folder_ids: list[int], allowed: bool) -> None:
        """Marca las carpetas con todo lo que contienen."""
        for folder_id in folder_ids:
            stack = [folder_id]
            while stack:
                fid = stack.pop()
                r = self.folders[fid]
                self._rules[r["uuid"]].pop(r["path"], None)
                stack.extend(self.children.get(fid, ()))
            r = self.folders[folder_id]
            self._rules[r["uuid"]][r["path"]] = allowed
        self._recount()

    def set_all(self, allowed: bool) -> None:
        self.set(list(self.roots.values()), allowed)

    def forget_lost(self) -> None:
        for rule in self.resolution.lost:
            self._rules[rule.disk_uuid].pop(rule.path, None)
        self._recount()

    def _recount(self) -> None:
        self.resolution: Resolution = resolve(self.con, replace(self._access, rules=self._rules))
        self._folders = {fid: [int(self.allows(fid)), 1] for fid in self._order}
        self._files = {}
        for fid in self._order:
            n = self.direct.get(fid, 0)
            self._files[fid] = [n if self.allows(fid) else 0, n]
        for fid in reversed(self._order):
            parent = self.folders[fid]["parent_id"]
            if parent is not None:
                for counts in (self._folders, self._files):
                    counts[parent][0] += counts[fid][0]
                    counts[parent][1] += counts[fid][1]
