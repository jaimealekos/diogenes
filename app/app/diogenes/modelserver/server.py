"""Servidor MCP de Diogenes: registro de herramientas y ciclo de vida."""
from __future__ import annotations

import os

# Antes de importar torch o cualquier módulo de modelos: todo es local.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import sys
import traceback

from mcp.server.mcpserver import MCPServer, Image
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import ValidationError

from .. import __version__
from ..core.clip_detail import ClipNotFound, DiskNotConnected
from ..core.deep_query import NotAllowed, UnknownSet
from ..core.meaning import MeaningUnavailable
from ..core.model_access import CatalogUnavailable
from ..core.model_baskets import BasketError
from ..core.passages import PassagesMissing
from ..core.visual_index import VisualUnavailable
from . import texts
from .tools import Filters, ToolDenied, Tools

UNEXPECTED_MESSAGE = (
    "Ha ocurrido un error inesperado en el servidor de Diogenes. "
    "Vuelve a intentarlo; si sigue fallando, revisa el registro."
)

_EXPECTED = (
    ToolDenied,
    CatalogUnavailable,
    NotAllowed,
    UnknownSet,
    ClipNotFound,
    DiskNotConnected,
    BasketError,
    PassagesMissing,
    MeaningUnavailable,
    VisualUnavailable,
    ValidationError,
    ValueError,
)


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ToolError:
        raise
    except _EXPECTED as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        raise ToolError(UNEXPECTED_MESSAGE) from exc


def build_server() -> MCPServer:
    """Crea el servidor con las doce herramientas registradas."""
    tools = Tools()
    server = MCPServer(
        name="diogenes",
        version=__version__,
        instructions=texts.INSTRUCTIONS,
        log_level="WARNING",
    )

    def add(function, name: str, read_only: bool = True) -> None:
        if read_only:
            annotations = ToolAnnotations(read_only_hint=True)
        else:
            annotations = ToolAnnotations(read_only_hint=False, destructive_hint=False)
        server.add_tool(
            function,
            name=name,
            description=texts.DESCRIPTIONS[name],
            annotations=annotations,
            structured_output=False,
        )

    def panorama() -> dict:
        return _call(tools.panorama)

    def buscar_ficheros(filtros: Filters | None = None, orden: str = "fecha",
                        limite: int = 50, desde_resultado: int = 0) -> dict:
        return _call(
            tools.buscar_ficheros,
            filtros if filtros is not None else Filters(),
            orden,
            limite,
            desde_resultado,
        )

    def buscar_dicho(consultas: list[str], modo: str = "ambos",
                     filtros: Filters | None = None, limite: int = 30,
                     desde_resultado: int = 0) -> dict:
        return _call(
            tools.buscar_dicho,
            consultas,
            modo,
            filtros if filtros is not None else Filters(),
            limite,
            desde_resultado,
        )

    def buscar_imagen(descripciones: list[str] = [], evitar: list[str] = [],
                      parecido_a: str | None = None, filtros: Filters | None = None,
                      limite: int = 30, desde_resultado: int = 0) -> dict:
        return _call(
            tools.buscar_imagen,
            descripciones,
            evitar,
            parecido_a,
            filtros if filtros is not None else Filters(),
            limite,
            desde_resultado,
        )

    def combinar(conjuntos: list[str], modo: str = "y", nivel: str = "fichero",
                 limite: int = 50, desde_resultado: int = 0) -> dict:
        return _call(tools.combinar, conjuntos, modo, nivel, limite, desde_resultado)

    def agrupar(por: str, filtros: Filters | None = None) -> dict:
        return _call(
            tools.agrupar, por, filtros if filtros is not None else Filters()
        )

    def explorar(carpeta_id: int | None = None,
                 alrededor_de: int | None = None) -> dict:
        return _call(tools.explorar, carpeta_id, alrededor_de)

    def ver_ficha(ids: list[int]) -> dict:
        return _call(tools.ver_ficha, ids)

    def leer_transcripcion(id: int, desde: float = 0,
                           hasta: float | None = None) -> dict:
        return _call(tools.leer_transcripcion, id, desde, hasta)

    def ver_fotogramas(ids: list[int], segundos: list[float] | None = None) -> list:
        info, frames = _call(tools.ver_fotogramas, ids, segundos)
        content: list = []
        for meta, frame in zip(info["imagenes"], frames):
            content.append(f"{meta['id']} · {meta['nombre']} · {meta['segundo']}")
            content.append(Image(data=frame.data, format=frame.mime.split("/")[-1]))
        for aviso in info.get("avisos", []):
            content.append(f"Aviso: {aviso}")
        return content

    def crear_cesta(nombre: str, nota: str = "", conjunto: str | None = None,
                    ids: list[int] = []) -> dict:
        return _call(tools.crear_cesta, nombre, nota, conjunto, ids)

    def anadir_a_cesta(cesta_id: int, conjunto: str | None = None,
                       ids: list[int] = []) -> dict:
        return _call(tools.anadir_a_cesta, cesta_id, conjunto, ids)

    add(panorama, "panorama")
    add(buscar_ficheros, "buscar_ficheros")
    add(buscar_dicho, "buscar_dicho")
    add(buscar_imagen, "buscar_imagen")
    add(combinar, "combinar")
    add(agrupar, "agrupar")
    add(explorar, "explorar")
    add(ver_ficha, "ver_ficha")
    add(leer_transcripcion, "leer_transcripcion")
    add(ver_fotogramas, "ver_fotogramas")
    add(crear_cesta, "crear_cesta", read_only=False)
    add(anadir_a_cesta, "anadir_a_cesta", read_only=False)
    return server


def run() -> int:
    """Arranca el servidor por stdio con prioridad baja de proceso."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(
            ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000
        )
    except Exception:
        pass
    server = build_server()
    server.run("stdio")
    return 0
