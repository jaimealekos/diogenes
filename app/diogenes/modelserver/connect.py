"""Textos para conectar un cliente MCP con este programa."""
from __future__ import annotations

import json

from .. import paths

SERVER_NAME = "diogenes"
ARGS = ["-I", "-u", "-m", "diogenes", "mcp"]


def _python() -> str:
    return str(paths.ROOT / "runtime" / "python.exe")


def claude_code_command() -> str:
    """Orden de terminal que registra el servidor en Claude Code para todos los proyectos."""
    return f'claude mcp add --scope user {SERVER_NAME} -- "{_python()}" {" ".join(ARGS)}'


def json_config() -> str:
    """Configuración para los programas que la leen en JSON."""
    server = {"command": _python(), "args": ARGS}
    return json.dumps({"mcpServers": {SERVER_NAME: server}}, ensure_ascii=False, indent=2)
