"""Herramientas del servidor MCP, sin depender del SDK.

Cada llamada relee los permisos, comprueba la categoría y reutiliza la resolución
del ámbito mientras no cambien los permisos ni el catálogo. Los errores previstos
se dejan subir; el servidor los convierte en respuestas para el modelo.
"""
from __future__ import annotations

import sqlite3
import threading

from ..core import clip_detail, model_baskets, passages
from ..core.deep_query import (
    Filters,
    SetStore,
    combine,
    coverage,
    fuse,
    group,
    select_ids,
)
from ..core.meaning import MeaningIndex, MeaningUnavailable
from ..core.model_access import (
    DATA_KINDS,
    Access,
    apply_scope,
    load_access,
    open_catalog,
    resolve,
)
from ..core.visual_index import VisualIndex

ACCESS_OFF_MESSAGE = (
    "El acceso de los modelos está apagado. En Diogenes: Preferencias, modelos (MCP)."
)
CATEGORY_MESSAGES = {
    "speech": "Las transcripciones no están permitidas en Preferencias de Diogenes.",
    "images": "Las imágenes no están permitidas en Preferencias de Diogenes.",
    "technical": "Los datos técnicos no están permitidos en Preferencias de Diogenes.",
    "marks": "Las etiquetas, notas, valoraciones y cestas no están permitidas en Preferencias de Diogenes.",
}
BASKETS_OFF_MESSAGE = (
    "Crear cestas no está permitido en Preferencias de Diogenes."
)
MAX_LIMIT = 200
MAX_SHEET = 50
MAX_TRANSCRIPT_CHARS = 30000
MAX_FRAMES = 12
MAX_SPEECH_FILES = 1000
MAX_IMAGE_FILES = 500
MAX_QUERIES = 8
MAX_GROUPS = 200
MAX_SPEECH_PER_FILE = 3
MAX_SPEECH_SPAN = 90.0
IMAGE_WARNING = (
    "Son los ficheros más parecidos a lo pedido, no todos los que hay ni todos correctos."
)
MEANING_WARNING = (
    "Lo hallado por significado es lo más parecido a lo pedido, no todo lo que hay ni todo correcto: "
    "lee cada pasaje."
)
TRUNCATED_WARNING = (
    f"Alguna consulta literal pasa de {MAX_SPEECH_FILES} pasajes y se ha recortado: "
    "acota con filtros para verlos todos."
)
MEANING_FALLBACK_WARNING = (
    "La búsqueda por significado no está preparada; se ha buscado solo de forma literal."
)


class ToolDenied(Exception):
    """Permiso o categoría necesarios desmarcados en Preferencias."""


def _limit(limite: int) -> int:
    if not isinstance(limite, int) or isinstance(limite, bool) or limite < 1:
        raise ValueError(f"El límite debe ser un entero entre 1 y {MAX_LIMIT}.")
    if limite > MAX_LIMIT:
        raise ValueError(f"El límite máximo es {MAX_LIMIT}.")
    return limite


def _offset(desde_resultado: int) -> int:
    if not isinstance(desde_resultado, int) or isinstance(desde_resultado, bool) \
            or desde_resultado < 0:
        raise ValueError("`desde_resultado` debe ser un entero no negativo.")
    return desde_resultado


def _visible(stats: dict, access: Access) -> dict:
    """Recuentos sin los de categorías desmarcadas: con un solo fichero, un recuento ya es un sí o un no."""
    hidden = {"con_transcripcion": "speech", "sin_transcribir": "speech",
              "con_huella": "images", "sin_huella": "images"}
    return {key: value for key, value in stats.items() if key not in hidden or hidden[key] in access.data}


def _base_entry(row) -> dict:
    return {
        "id": row["id"],
        "nombre": row["name"],
        "disco": row["disk_name"],
        "ruta": row["path"],
        "fecha": row["shoot_date"],
    }


def _merge_texts(left: str, right: str) -> str:
    """Une dos textos sin repetir el sufijo de uno que ya abre el otro."""
    left_words = left.split()
    right_words = right.split()
    if not left_words:
        return right
    if not right_words:
        return left
    for size in range(min(len(left_words), len(right_words)), 0, -1):
        if left_words[-size:] == right_words[:size]:
            return " ".join(left_words + right_words[size:])
    return " ".join(left_words + right_words)


class Tools:
    def __init__(self):
        self._lock = threading.RLock()
        self._sets = SetStore()
        self._con: sqlite3.Connection | None = None
        self._resolution = None
        self._resolution_access: Access | None = None
        self._resolution_version: int | None = None
        self._freshness: tuple[set[int], set[int]] = (set(), set())
        self._freshness_key: tuple | None = None
        self._passages_con: sqlite3.Connection | None = None
        self._meaning: MeaningIndex | None = None
        self._visual: VisualIndex | None = None

    def close(self) -> None:
        """Cierra las conexiones de solo lectura que mantiene la sesión."""
        with self._lock:
            for attr in ("_con", "_passages_con"):
                con = getattr(self, attr, None)
                if con is not None:
                    try:
                        con.close()
                    finally:
                        setattr(self, attr, None)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ sesión
    def _enabled_access(self) -> Access:
        access = load_access()
        if not access.enabled:
            raise ToolDenied(ACCESS_OFF_MESSAGE)
        return access

    def _require(self, access: Access, category: str) -> None:
        if category not in access.data:
            raise ToolDenied(CATEGORY_MESSAGES[category])

    def _require_baskets(self, access: Access) -> None:
        if not access.baskets:
            raise ToolDenied(BASKETS_OFF_MESSAGE)

    def _catalog(self, access: Access):
        if self._con is None:
            self._con = open_catalog()
        con = self._con
        version = int(con.execute("PRAGMA data_version").fetchone()[0])
        if (self._resolution is None or self._resolution_access != access
                or self._resolution_version != version):
            resolution = resolve(con, access)
            self._resolution = resolution
            self._resolution_access = access
            self._resolution_version = version
            apply_scope(con, resolution)
        return con, self._resolution

    def _passages_catalog(self) -> sqlite3.Connection:
        if self._passages_con is None:
            self._passages_con = passages.open_passages(readonly=True)
        return self._passages_con

    def _passages_freshness(self, con: sqlite3.Connection) -> tuple[set[int], set[int]]:
        """Ficheros con pasajes al día y con pasajes sin vector; se recalcula si cambia alguna base."""
        try:
            pcon = self._passages_catalog()
        except passages.PassagesMissing:
            return set(), set()
        key = tuple(int(c.execute("PRAGMA data_version").fetchone()[0]) for c in (con, pcon))
        if key != self._freshness_key:
            self._freshness = passages.freshness(con, pcon)
            self._freshness_key = key
        return self._freshness

    def _pending_passages(self, con: sqlite3.Connection) -> bool:
        current, without_vec = self._passages_freshness(con)
        ready = current - without_vec
        return any(row[0] not in ready for row in con.execute(
            "SELECT t.file_id FROM transcripts t JOIN files f ON f.id = t.file_id "
            "WHERE f.folder_id IN (SELECT folder_id FROM temp.scope)"))

    # ------------------------------------------------------------------ consultas auxiliares
    def _file_rows(self, con: sqlite3.Connection, ids: list[int]) -> dict[int, sqlite3.Row]:
        unique = list(dict.fromkeys(int(i) for i in ids))
        if not unique:
            return {}
        marks = ",".join("?" * len(unique))
        rows = con.execute(
            "SELECT f.id, f.name, f.path, f.shoot_date, f.timecode, f.fps, f.camera, "
            "f.kind, f.duration, d.name AS disk_name "
            "FROM files f JOIN disks d ON d.id = f.disk_id "
            f"WHERE f.id IN ({marks})",
            unique,
        ).fetchall()
        return {int(row["id"]): row for row in rows}

    def _base_results(self, con: sqlite3.Connection, ids: list[int]) -> list[dict]:
        rows = self._file_rows(con, ids)
        return [_base_entry(rows[i]) for i in ids if i in rows]

    def _scope_stats(self, con: sqlite3.Connection) -> dict:
        transcript_sql = (
            "(COALESCE(f.tr_state, 0) = 1 OR f.id IN (SELECT file_id FROM transcripts))"
        )
        row = con.execute(
            "SELECT COUNT(*) AS ficheros, "
            f"COALESCE(SUM(CASE WHEN {transcript_sql} THEN 1 ELSE 0 END), 0) AS con_transcripcion, "
            # estado 2: ya se escuchó y no tenía voz; no cuenta como pendiente
            "COALESCE(SUM(CASE WHEN f.kind IN ('video', 'audio') AND COALESCE(f.tr_state, 0) <> 2 "
            f"AND NOT {transcript_sql} THEN 1 ELSE 0 END), 0) AS sin_transcribir, "
            "COALESCE(SUM(CASE WHEN f.kind IN ('video', 'photo') AND COALESCE(f.emb_state, 0) = 0 "
            "THEN 1 ELSE 0 END), 0) AS sin_huella, "
            "COALESCE(SUM(CASE WHEN COALESCE(f.emb_state, 0) <> 0 THEN 1 ELSE 0 END), 0) AS con_huella, "
            "COALESCE(SUM(CASE WHEN COALESCE(f.shoot_src, '') = 'mtime' THEN 1 ELSE 0 END), 0) AS fecha_dudosa "
            "FROM files f "
            "WHERE f.folder_id IN (SELECT folder_id FROM temp.scope) "
            "AND f.kind NOT IN ('sidecar', 'card')"
        ).fetchone()
        return {key: int(row[key]) for key in row.keys()}

    def _warnings(self, con: sqlite3.Connection, access: Access, resolution,
                  stats: dict | None = None) -> list[str]:
        if stats is None:
            stats = self._scope_stats(con)
        avisos: list[str] = []
        if resolution.files_out < resolution.files_total:
            avisos.append("Hay material fuera del acceso del modelo por permisos.")
        if "speech" in access.data and stats["sin_transcribir"]:
            avisos.append(f"{stats['sin_transcribir']} vídeos o audios del ámbito están sin transcribir.")
        if "images" in access.data and stats["sin_huella"]:
            avisos.append(f"{stats['sin_huella']} vídeos o fotos del ámbito no tienen huella visual.")
        if stats["fecha_dudosa"] > 0:
            avisos.append("Parte de las fechas son dudosas (tomadas del fichero).")
        if "speech" in access.data and self._pending_passages(con):
            avisos.append(
                "Hay pasajes pendientes de preparar. En Diogenes: Preferencias, modelos (MCP), preparar."
            )
        return avisos

    def _search_response(self, con: sqlite3.Connection, access: Access, resolution,
                         all_ids: list[int], wanted: list[int], offset: int, limite: int,
                         label: str, id_limit: int | None = None,
                         extra_warnings: list[str] | None = None,
                         results: list[dict] | None = None) -> dict:
        stored = all_ids if id_limit is None else all_ids[:id_limit]
        set_name = self._sets.put(stored, label)
        page_ids = wanted[offset:offset + limite]
        if results is None:
            results = self._base_results(con, page_ids)
        total = len(wanted)
        next_offset = offset + len(page_ids)
        siguiente = next_offset if next_offset < total else None
        stats = self._scope_stats(con)
        avisos = (extra_warnings or []) + self._warnings(con, access, resolution, stats=stats)
        coverage_ids = list(dict.fromkeys(all_ids))
        return {
            "conjunto": set_name,
            "total": total,
            "mostrados": len(results),
            "siguiente": siguiente,
            "resultados": results,
            "cobertura": _visible(coverage(con, coverage_ids), access),
            "avisos": avisos,
        }

    # ------------------------------------------------------------------ panorama
    def panorama(self) -> dict:
        with self._lock:
            access = self._enabled_access()
            con, resolution = self._catalog(access)
            stats = self._scope_stats(con)
            disks = clip_detail.folder(con, None)["discos"]
            out = {
                "discos": disks,
                "ficheros": stats["ficheros"],
                "cobertura": _visible(stats, access),
                "categorias": [kind for kind in DATA_KINDS if kind in access.data],
                "avisos": self._warnings(con, access, resolution, stats=stats),
            }
            if "marks" in access.data:
                out["cestas"] = self._all_baskets(con)
            elif access.baskets:
                out["cestas"] = [
                    {**row, "origen": model_baskets.MODEL_ORIGIN}
                    for row in model_baskets.model_baskets(con)
                ]
            return out

    def _all_baskets(self, con: sqlite3.Connection) -> list[dict]:
        rows = con.execute(
            "SELECT b.id, b.name, b.origin, b.created, "
            "COALESCE(SUM(CASE WHEN f.id IS NOT NULL THEN 1 ELSE 0 END), 0) AS clips "
            "FROM baskets b "
            "LEFT JOIN basket_items bi ON bi.basket_id = b.id "
            "LEFT JOIN files f ON f.id = bi.file_id "
            "AND f.folder_id IN (SELECT folder_id FROM temp.scope) "
            # Una cesta con todo su material excluido no sale: su nombre ya lo delataría
            "GROUP BY b.id HAVING COUNT(bi.file_id) = 0 OR COUNT(f.id) > 0 "
            "ORDER BY b.created DESC, b.id DESC"
        ).fetchall()
        return [
            {"id": row["id"], "nombre": row["name"], "clips": int(row["clips"]),
             "creada": row["created"], "origen": row["origin"] or ""}
            for row in rows
        ]

    # ------------------------------------------------------------------ búsquedas
    def buscar_ficheros(self, filtros: Filters = Filters(), orden: str = "fecha",
                        limite: int = 50, desde_resultado: int = 0) -> dict:
        with self._lock:
            limite = _limit(limite)
            offset = _offset(desde_resultado)
            access = self._enabled_access()
            con, resolution = self._catalog(access)
            all_ids = select_ids(con, access, filtros, self._sets, order=orden)
            return self._search_response(
                con, access, resolution, all_ids, all_ids, offset, limite,
                "búsqueda de ficheros",
            )

    def buscar_dicho(self, consultas: list[str], modo: str = "ambos",
                     filtros: Filters = Filters(), limite: int = 30,
                     desde_resultado: int = 0) -> dict:
        with self._lock:
            limite = _limit(limite)
            offset = _offset(desde_resultado)
            access = self._enabled_access()
            self._require(access, "speech")
            if modo not in ("literal", "significado", "ambos"):
                raise ValueError(
                    f"modo no válido: {modo!r}; posibles: literal, significado, ambos."
                )
            if not consultas:
                raise ValueError("Escribe al menos una consulta.")
            if len(consultas) > MAX_QUERIES:
                raise ValueError(f"Como máximo {MAX_QUERIES} consultas por búsqueda.")
            con, resolution = self._catalog(access)
            allowed_ids = select_ids(con, access, filtros, self._sets, order="fecha")
            allowed = set(allowed_ids)
            if not allowed:
                return self._search_response(
                    con, access, resolution, [], [], offset, limite, "búsqueda de voz",
                    extra_warnings=[], results=[],
                )
            pcon = self._passages_catalog()
            allowed &= self._passages_freshness(con)[0]
            truncated = False
            rankings: list[list] = []
            modes_by: dict[int, set[str]] = {}
            meaning_failed = False
            for query in consultas:
                if modo in ("literal", "ambos"):
                    hits = passages.search_literal(pcon, query, allowed, limit=MAX_SPEECH_FILES + 1)
                    truncated |= len(hits) > MAX_SPEECH_FILES
                    hits = hits[:MAX_SPEECH_FILES]
                    rankings.append(hits)
                    for hit in hits:
                        modes_by.setdefault(hit.passage_id, set()).add("literal")
                if modo in ("significado", "ambos"):
                    hits = None
                    if not meaning_failed:
                        try:
                            if self._meaning is None:
                                self._meaning = MeaningIndex(pcon)
                            hits = self._meaning.search(
                                query, allowed, limit=MAX_SPEECH_FILES
                            )
                        except MeaningUnavailable:
                            if modo == "significado":
                                raise
                            meaning_failed = True
                    if hits is not None:
                        rankings.append(hits)
                        for hit in hits:
                            modes_by.setdefault(hit.passage_id, set()).add("significado")

            fused = fuse(rankings, key=lambda hit: hit.passage_id) if rankings else []
            items: list[dict] = []
            by_file: dict[int, list[dict]] = {}
            for hit in fused:
                merged = None
                for candidate in by_file.get(hit.file_id, ()):
                    if hit.start < candidate["fin"] and candidate["inicio"] < hit.end:
                        span = max(candidate["fin"], hit.end) - min(candidate["inicio"], hit.start)
                        if span <= MAX_SPEECH_SPAN:
                            merged = candidate
                            break
                modes = set(modes_by.get(hit.passage_id, ()))
                if merged is None:
                    item = {
                        "file_id": hit.file_id,
                        "inicio": hit.start,
                        "fin": hit.end,
                        "texto": hit.text,
                        "modes": modes,
                    }
                    items.append(item)
                    by_file.setdefault(hit.file_id, []).append(item)
                else:
                    incoming = hit.text or ""
                    if incoming and incoming not in merged["texto"]:
                        if merged["texto"] in incoming:
                            merged["texto"] = incoming
                        elif hit.start < merged["inicio"]:
                            merged["texto"] = _merge_texts(incoming, merged["texto"])
                        else:
                            merged["texto"] = _merge_texts(merged["texto"], incoming)
                    merged["inicio"] = min(merged["inicio"], hit.start)
                    merged["fin"] = max(merged["fin"], hit.end)
                    merged["modes"] |= modes

            kept: list[dict] = []
            counts: dict[int, int] = {}
            extras: dict[int, int] = {}
            for item in items:
                fid = item["file_id"]
                seen = counts.get(fid, 0)
                if seen < MAX_SPEECH_PER_FILE:
                    kept.append(item)
                    counts[fid] = seen + 1
                else:
                    extras[fid] = extras.get(fid, 0) + 1
            for item in kept:
                item["mas_en_este_fichero"] = extras.get(item["file_id"], 0)

            file_ids = list(dict.fromkeys(item["file_id"] for item in kept))
            page_items = kept[offset:offset + limite]
            rows = self._file_rows(con, [item["file_id"] for item in page_items])
            results: list[dict] = []
            technical = "technical" in access.data
            for item in page_items:
                row = rows.get(item["file_id"])
                if row is None:
                    continue
                entry = _base_entry(row)
                entry.update({
                    "inicio": item["inicio"],
                    "fin": item["fin"],
                    "texto": item["texto"],
                    "encontrado_por": sorted(item["modes"]),
                    "mas_en_este_fichero": item["mas_en_este_fichero"],
                })
                if technical:
                    entry["codigo_tiempo"] = clip_detail.timecode_at(
                        row["timecode"], row["fps"], item["inicio"]
                    )
                results.append(entry)

            extra_warnings = [MEANING_FALLBACK_WARNING] if meaning_failed else []
            if any("significado" in modes for modes in modes_by.values()):
                extra_warnings.append(MEANING_WARNING)
            if truncated:
                extra_warnings.append(TRUNCATED_WARNING)
            if len(file_ids) > MAX_SPEECH_FILES:
                extra_warnings.append(
                    f"La búsqueda reúne más de {MAX_SPEECH_FILES} ficheros y el conjunto guarda solo "
                    f"los {MAX_SPEECH_FILES} primeros: acota los filtros."
                )
            set_name = self._sets.put(file_ids[:MAX_SPEECH_FILES], "búsqueda de voz")
            stats = self._scope_stats(con)
            avisos = extra_warnings + self._warnings(con, access, resolution, stats=stats)
            total = len(kept)
            next_offset = offset + len(page_items)
            return {
                "conjunto": set_name,
                "total": total,
                "mostrados": len(results),
                "siguiente": next_offset if next_offset < total else None,
                "resultados": results,
                "cobertura": _visible(coverage(con, file_ids), access),
                "avisos": avisos,
            }

    def buscar_imagen(self, descripciones: list[str] = [], evitar: list[str] = [],
                      parecido_a: str | None = None, filtros: Filters = Filters(),
                      limite: int = 30, desde_resultado: int = 0) -> dict:
        with self._lock:
            limite = _limit(limite)
            offset = _offset(desde_resultado)
            access = self._enabled_access()
            self._require(access, "images")
            similar_to = self._parse_frame_ref(parecido_a)
            con, resolution = self._catalog(access)
            allowed_ids = select_ids(con, access, filtros, self._sets, order="fecha")
            allowed = set(allowed_ids)
            if self._visual is None:
                self._visual = VisualIndex()
            self._visual.refresh()
            # La referencia puede quedar fuera de los filtros, nunca fuera de lo permitido
            references = None if similar_to is None else set(
                select_ids(con, access, Filters(), self._sets, order="fecha"))
            hits = self._visual.search(
                list(descripciones), list(evitar), similar_to, allowed, MAX_IMAGE_FILES,
                similar_allowed=references,
            )
            all_ids = [hit.file_id for hit in hits]
            page_hits = hits[offset:offset + limite]
            rows = self._file_rows(con, [hit.file_id for hit in page_hits])
            times_by_file: dict[int, list[float] | None] = {}
            results: list[dict] = []
            for hit in page_hits:
                row = rows.get(hit.file_id)
                if row is None:
                    continue
                second = None
                if row["kind"] == "video":
                    if hit.file_id not in times_by_file:
                        times_by_file[hit.file_id] = clip_detail.stored_frame_times(row)
                    times = times_by_file[hit.file_id]
                    if times is not None and 0 <= hit.idx < len(times):
                        second = round(times[hit.idx], 3)
                entry = _base_entry(row)
                entry["miniatura"] = f"{hit.file_id}:{hit.idx}"
                entry["segundo"] = second
                results.append(entry)

            set_name = self._sets.put(all_ids[:MAX_IMAGE_FILES], "búsqueda de imagen")
            stats = self._scope_stats(con)
            avisos = [IMAGE_WARNING] + self._warnings(con, access, resolution, stats=stats)
            total = len(hits)
            next_offset = offset + len(page_hits)
            return {
                "conjunto": set_name,
                "total": total,
                "mostrados": len(results),
                "siguiente": next_offset if next_offset < total else None,
                "resultados": results,
                "cobertura": _visible(coverage(con, all_ids), access),
                "avisos": avisos,
            }

    def _parse_frame_ref(self, raw: str | None) -> tuple[int, int] | None:
        if raw is None:
            return None
        if not isinstance(raw, str) or ":" not in raw:
            raise ValueError("El fotograma indicado debe tener la forma «id:idx».")
        left, right = raw.split(":", 1)
        if not left.isdigit() or not right.isdigit():
            raise ValueError("El fotograma indicado debe tener la forma «id:idx».")
        return int(left), int(right)

    # ------------------------------------------------------------------ conjuntos y grupos
    def combinar(self, conjuntos: list[str], modo: str = "y", nivel: str = "fichero",
                 limite: int = 50, desde_resultado: int = 0) -> dict:
        with self._lock:
            limite = _limit(limite)
            offset = _offset(desde_resultado)
            access = self._enabled_access()
            con, resolution = self._catalog(access)
            ids = combine(con, self._sets, list(conjuntos), modo, nivel)
            return self._search_response(
                con, access, resolution, ids, ids, offset, limite, "combinación de conjuntos",
            )

    def agrupar(self, por: str, filtros: Filters = Filters()) -> dict:
        with self._lock:
            access = self._enabled_access()
            con, resolution = self._catalog(access)
            ids = select_ids(con, access, filtros, self._sets, order="fecha")
            groups = group(con, access, ids, por)
            stats = self._scope_stats(con)
            avisos = self._warnings(con, access, resolution, stats=stats)
            total = len(groups)
            if total > MAX_GROUPS:
                avisos.insert(0, f"Hay más de {MAX_GROUPS} grupos; acota los filtros.")
            return {
                "por": por,
                "total": total,
                "grupos": groups[:MAX_GROUPS],
                "avisos": avisos,
            }

    # ------------------------------------------------------------------ explorar
    def explorar(self, carpeta_id: int | None = None,
                 alrededor_de: int | None = None) -> dict:
        with self._lock:
            access = self._enabled_access()
            if carpeta_id is not None and alrededor_de is not None:
                raise ValueError("Pide una carpeta o un fichero, no los dos.")
            con, resolution = self._catalog(access)
            stats = self._scope_stats(con)
            avisos = self._warnings(con, access, resolution, stats=stats)
            if alrededor_de is not None:
                vecinos = clip_detail.neighbours(con, alrededor_de)
                if "technical" in access.data:
                    stamp = self._camera_warning(con, alrededor_de, vecinos)
                    if stamp:
                        avisos.append(stamp)
                return {"id": alrededor_de, "vecinos": vecinos, "avisos": avisos}
            result = clip_detail.folder(con, carpeta_id)
            if carpeta_id is None:
                result["avisos"] = avisos
            else:
                result["avisos"] = list(result.get("avisos", [])) + avisos
            return result

    def _camera_warning(self, con: sqlite3.Connection, file_id: int, vecinos: list[dict]) -> str | None:
        ids = [file_id] + [item["id"] for item in vecinos]
        marks = ",".join("?" * len(ids))
        rows = con.execute(
            f"SELECT DISTINCT camera FROM files WHERE id IN ({marks}) "
            "AND camera IS NOT NULL AND camera <> ''",
            ids,
        ).fetchall()
        if len(rows) > 1:
            return "Las fechas de las cámaras pueden no estar sincronizadas; comprueba el desfase."
        return None

    # ------------------------------------------------------------------ fichas y transcripción
    def ver_ficha(self, ids: list[int]) -> dict:
        with self._lock:
            ids = [int(item) for item in ids]
            if len(ids) > MAX_SHEET:
                raise ValueError(f"Como máximo {MAX_SHEET} fichas por llamada.")
            access = self._enabled_access()
            con, resolution = self._catalog(access)
            rows = clip_detail.sheet(con, access, ids) if ids else []
            stats = self._scope_stats(con)
            return {
                "fichas": rows,
                "avisos": self._warnings(con, access, resolution, stats=stats),
            }

    def leer_transcripcion(self, id: int, desde: float = 0,
                           hasta: float | None = None) -> dict:
        with self._lock:
            access = self._enabled_access()
            self._require(access, "speech")
            con, _ = self._catalog(access)
            return clip_detail.transcript(
                con, int(id), float(desde), None if hasta is None else float(hasta),
                MAX_TRANSCRIPT_CHARS, access=access,
            )

    # ------------------------------------------------------------------ fotogramas
    def ver_fotogramas(self, ids: list[int], segundos: list[float] | None = None):
        with self._lock:
            access = self._enabled_access()
            self._require(access, "images")
            ids = [int(item) for item in ids]
            con, resolution = self._catalog(access)
            frames = []
            if segundos is not None:
                if len(ids) != 1:
                    raise ValueError("Los segundos se piden para un solo fichero.")
                if len(segundos) > MAX_FRAMES:
                    raise ValueError(
                        f"El máximo son {MAX_FRAMES} imágenes por llamada."
                    )
                frames = clip_detail.frames(con, ids[0], list(segundos))
            else:
                if len(ids) > MAX_FRAMES:
                    raise ValueError(
                        f"El máximo son {MAX_FRAMES} imágenes por llamada."
                    )
                for file_id in ids:
                    frames.extend(clip_detail.frames(con, file_id, None))
                if len(frames) > MAX_FRAMES:
                    raise ValueError(
                        f"El máximo son {MAX_FRAMES} imágenes por llamada."
                    )
            rows = self._file_rows(con, [frame.file_id for frame in frames])
            imagenes = []
            for frame in frames:
                row = rows.get(frame.file_id)
                imagenes.append({
                    "id": frame.file_id,
                    "nombre": row["name"] if row is not None else "",
                    "segundo": frame.second,
                    "idx": frame.idx,
                    "aproximada": frame.approximate,
                    "tipo": frame.mime,
                })
            stats = self._scope_stats(con)
            info = {
                "imagenes": imagenes,
                "total": len(frames),
                "avisos": self._warnings(con, access, resolution, stats=stats),
            }
            return info, frames

    # ------------------------------------------------------------------ cestas
    def _hidden_model_basket_ids(self, con: sqlite3.Connection) -> frozenset[int]:
        """Cestas de modelo con material, pero todo fuera del ámbito: se tratan como inexistentes."""
        rows = con.execute(
            "SELECT b.id FROM baskets b "
            "WHERE b.origin = ? "
            "AND EXISTS (SELECT 1 FROM basket_items bi WHERE bi.basket_id = b.id) "
            "AND NOT EXISTS (SELECT 1 FROM basket_items bi JOIN files f ON f.id = bi.file_id "
            "WHERE bi.basket_id = b.id AND f.folder_id IN (SELECT folder_id FROM temp.scope))",
            (model_baskets.MODEL_ORIGIN,),
        ).fetchall()
        return frozenset(int(row[0]) for row in rows)

    def _basket_ids(self, con: sqlite3.Connection, access: Access, conjunto: str | None,
                    ids: list[int]) -> tuple[list[int], int]:
        if (conjunto is None) == (not ids):
            raise ValueError("Pide un conjunto o una lista de ids, uno de los dos.")
        if conjunto is not None:
            requested = self._sets.get(conjunto)
        else:
            requested = [int(item) for item in ids]
        unique = list(dict.fromkeys(requested))
        local_sets = SetStore()
        name = local_sets.put(unique, "candidatos")
        filtered = select_ids(
            con, access, Filters(en_conjunto=name), local_sets, order="fecha"
        )
        allowed_set = set(filtered)
        ordered = [item for item in unique if item in allowed_set]
        missing = len(unique) - len(ordered)
        return ordered, missing

    def crear_cesta(self, nombre: str, nota: str = "", conjunto: str | None = None,
                    ids: list[int] = []) -> dict:
        with self._lock:
            access = self._enabled_access()
            self._require_baskets(access)
            con, _ = self._catalog(access)
            allowed, missing = self._basket_ids(con, access, conjunto, list(ids))
            hidden_ids = self._hidden_model_basket_ids(con)
            writer = model_baskets.open_writer()
            try:
                result = model_baskets.create_basket(
                    writer, nombre, nota, allowed, hidden_ids=hidden_ids)
            finally:
                writer.close()
            return {
                "cesta_id": result.basket_id,
                "nombre": result.name,
                "anadidos": result.added,
                "ya_estaban": result.already,
                "no_encontrados": missing,
            }

    def anadir_a_cesta(self, cesta_id: int, conjunto: str | None = None,
                       ids: list[int] = []) -> dict:
        with self._lock:
            access = self._enabled_access()
            self._require_baskets(access)
            con, _ = self._catalog(access)
            allowed, missing = self._basket_ids(con, access, conjunto, list(ids))
            hidden_ids = self._hidden_model_basket_ids(con)
            writer = model_baskets.open_writer()
            try:
                result = model_baskets.add_clips(
                    writer, int(cesta_id), allowed, hidden_ids=hidden_ids)
            finally:
                writer.close()
            return {
                "cesta_id": result.basket_id,
                "nombre": result.name,
                "anadidos": result.added,
                "ya_estaban": result.already,
                "no_encontrados": missing,
            }
