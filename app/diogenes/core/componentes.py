"""Componentes grandes que Diogenes descarga solo la primera vez.

Sin Qt: lo usa un proceso de trabajo (`worker componentes`). Resuelve las URL en cada descarga,
reanuda lo que quedó a medias y verifica las huellas antes de dar un componente por instalado.
"""
from __future__ import annotations

import fnmatch
import hashlib
import http.client
import json
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

import httpx2
from huggingface_hub import HfApi, hf_hub_download
from huggingface_hub.errors import HfHubHTTPError, LocalEntryNotFoundError

from .. import paths

FEATURES = {"scan": ["ffmpeg"], "whisper": ["ffmpeg", "ia", "whisper"], "visual": ["ia", "clip-image", "clip-text"],
            "phrases": ["ia", "phrases"],
            "all": ["ffmpeg", "ia", "whisper", "clip-image", "clip-text"]}
ORDER = ["ffmpeg", "ia", "whisper", "clip-image", "clip-text", "phrases"]

CONFIG_PATH = Path(__file__).resolve().parent.parent / "componentes.json"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
# LocalEntryNotFoundError hereda de FileNotFoundError, pero huggingface_hub la lanza cuando
# la red cae durante hf_hub_download: es un fallo de red, no de disco.
# hf_xet también lanza RuntimeError cuando falla la transferencia.
_NETWORK_ERRORS = (urllib.error.URLError, httpx2.HTTPError, HfHubHTTPError, LocalEntryNotFoundError,
                   ConnectionError, TimeoutError, socket.gaierror, ssl.SSLError, RuntimeError)
_DOWNLOAD_ERRORS = _NETWORK_ERRORS + (http.client.HTTPException,)

_IA_CODE = ("import importlib.util as u,sys; sys.exit(0 if all(u.find_spec(m) for m in "
            "['torch','faster_whisper','sentence_transformers']) else 1)")


class ComponentError(Exception):
    """Fallo instalando un componente. El mensaje dice qué pasó y qué hacer."""


# ============================================================================ configuración y estado
def load_config(path: Path | None = None) -> dict:
    try:
        return json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8"))
    except OSError as ex:
        raise ComponentError(f"No se pudo leer la configuración de componentes ({ex}). Reinstala Diogenes.") from ex
    except json.JSONDecodeError as ex:
        raise ComponentError(f"La configuración de componentes no es un JSON válido ({ex}). Reinstala Diogenes.") from ex


def _root(root: Path | None) -> Path:
    return Path(paths.ROOT if root is None else root)


def _ia_marker(root: Path) -> Path:
    return root / "runtime" / ".ia-ok"


def _ia_fingerprint(root: Path) -> str:
    """Huella de los requirements ia-*.txt: si cambian, hay que reinstalar las librerías de IA."""
    h = hashlib.sha256()
    for path in sorted((root / "requirements").glob("ia-*.txt")):
        h.update(path.name.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(path.read_bytes())
        except OSError as ex:
            raise ComponentError(f"No se pudo leer {path} ({ex}). Comprueba la instalación de Diogenes.") from ex
    return h.hexdigest()


def _write_ia_marker(root: Path) -> None:
    marker = _ia_marker(root)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(_ia_fingerprint(root), encoding="utf-8")
    except OSError as ex:
        raise ComponentError(f"No se pudo guardar la marca de las librerías de IA en {marker} ({ex}). "
                             "Comprueba el espacio libre y vuelve a intentarlo.") from ex


def is_ready(comp: str, cfg: dict | None = None, root: Path | None = None) -> bool:
    cfg = load_config() if cfg is None else cfg
    root = _root(root)
    if comp == "ffmpeg":
        return (root / "bin" / "ffmpeg.exe").is_file() and (root / "bin" / "ffprobe.exe").is_file()
    if comp == "ia":
        try:
            done = subprocess.run([paths.python_exe(console=True), "-c", _IA_CODE], capture_output=True,
                                  creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        except OSError as ex:
            raise ComponentError(f"No se pudo comprobar las librerías de IA ({ex}). Reinstala Diogenes.") from ex
        if done.returncode != 0:
            return False
        marker = _ia_marker(root)
        try:
            saved = marker.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            _write_ia_marker(root)  # instalación anterior a la marca, con las mismas librerías: se adopta
            return True
        except OSError as ex:
            raise ComponentError(f"No se pudo leer la marca de las librerías de IA ({ex}). Reinstala Diogenes.") from ex
        return saved == _ia_fingerprint(root)
    if comp in cfg.get("models", {}):
        spec = cfg["models"][comp]
        base = root / spec["dir"]
        return all((base / rel).is_file() for rel in spec["required"])
    raise ValueError(f"componente desconocido: {comp}")


def missing(feature: str = "all", cfg: dict | None = None, root: Path | None = None) -> list[str]:
    if feature not in FEATURES:
        raise ValueError(f"feature desconocida: {feature}")
    cfg = load_config() if cfg is None else cfg
    root = _root(root)
    return [comp for comp in ORDER if comp in FEATURES[feature] and not is_ready(comp, cfg, root)]


def has_nvidia() -> bool:
    if shutil.which("nvidia-smi"):
        return True
    return Path(r"C:\Windows\System32\nvidia-smi.exe").is_file()


# ============================================================================ descargas HTTP
def _content_range_total(value: str | None, fallback: int) -> int:
    if value and "/" in value:
        tail = value.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    return fallback


def _is_permanent_http(code: int) -> bool:
    return 400 <= code < 500 and code not in (408, 429)


def _finish_if_complete(part: Path, dest: Path, total: int) -> bool:
    if total and part.exists() and part.stat().st_size == total:
        part.replace(dest)
        return True
    return False


class Http:
    """Cliente mínimo de urllib con reintentos y descarga reanudable."""

    def __init__(self, user_agent: str, timeout: float = 30, retries: int = 3):
        self.user_agent = user_agent
        self.timeout = timeout
        self.retries = retries

    def _open(self, url: str, headers: dict | None = None):
        h = {"User-Agent": self.user_agent}
        if headers:
            h.update(headers)
        return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=self.timeout)

    def _read(self, url: str, decode: bool) -> Any:
        last = None
        for attempt in range(self.retries + 1):
            try:
                with self._open(url) as resp:
                    data = resp.read()
                text = data.decode("utf-8")
                return text if decode else json.loads(text)
            except urllib.error.HTTPError as ex:
                code = getattr(ex, "code", 0) or 0
                if _is_permanent_http(code):
                    raise ComponentError(f"No se pudo leer {url}: HTTP {code}. Comprueba la conexión a internet "
                                         "y vuelve a intentarlo.") from ex
                last = ex
            except _NETWORK_ERRORS + (ValueError,) as ex:
                last = ex
            if attempt < self.retries:
                time.sleep(2 ** (attempt + 1))
        raise ComponentError(f"No se pudo leer {url}: {last}") from last

    def get_json(self, url: str) -> Any:
        return self._read(url, decode=False)

    def get_text(self, url: str) -> str:
        return self._read(url, decode=True)

    def download(self, url: str, dest: Path, progress: Callable[[int, int], None], ctl=None) -> None:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        last = None
        attempt = 0
        known_total = 0
        while True:
            if ctl is not None and ctl.stop:
                raise ComponentError("parado")
            try:
                start = part.stat().st_size if part.exists() else 0
                headers = {"Range": f"bytes={start}-"} if start else {}
                try:
                    resp = self._open(url, headers)
                except urllib.error.HTTPError as ex:
                    code = getattr(ex, "code", 0) or 0
                    if code == 416:
                        total = _content_range_total(getattr(ex, "headers", {}).get("Content-Range"), known_total)
                        if _finish_if_complete(part, dest, total):
                            return
                        part.unlink(missing_ok=True)
                        continue
                    if _is_permanent_http(code):
                        raise ComponentError(f"No se pudo descargar {url}: HTTP {code} ({_reason(ex)}). "
                                             "Comprueba la conexión a internet y vuelve a intentarlo.") from ex
                    raise
                with resp:
                    status = getattr(resp, "status", 200) or 200
                    length = int(resp.headers.get("Content-Length") or 0)
                    if status == 206:
                        total = _content_range_total(resp.headers.get("Content-Range"), start + length)
                        mode, done = "ab", start
                    else:
                        total, mode, done = length, "wb", 0
                    known_total = total
                    with open(part, mode) as fh:
                        while True:
                            if ctl is not None:
                                ctl.wait()
                                if ctl.stop:
                                    raise ComponentError("parado")
                            block = resp.read(256 * 1024)
                            if not block:
                                break
                            fh.write(block)
                            done += len(block)
                            progress(done, total)
                    progress(done, total)
                    # Python devuelve b"" al cortarse la conexión: con total conocido, se reintenta con Range.
                    if total and done < total:
                        raise ConnectionError(f"descarga incompleta: {done} de {total} bytes")
                part.replace(dest)
                return
            except ComponentError:
                raise
            except _DOWNLOAD_ERRORS as ex:
                last = ex
                if attempt < self.retries:
                    attempt += 1
                    time.sleep(2 ** attempt)
                else:
                    raise ComponentError(f"No se pudo descargar {url}: {_reason(ex)}. Comprueba la conexión a "
                                         "internet y vuelve a intentarlo.") from last
            except OSError as ex:
                raise ComponentError(f"No hay espacio en disco o no se puede escribir en {part} ({ex}). "
                                     "Comprueba el espacio libre y vuelve a intentarlo.") from ex


# ============================================================================ resolución de ffmpeg
def _reason(ex: Exception) -> str:
    msg = str(ex).strip()
    return msg if msg else type(ex).__name__


def _host(url: str) -> str:
    return urllib.parse.urlparse(url).netloc or url


def _checksum_for(text: str, name: str) -> str | None:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == name:
            return parts[0]
    return None


def resolve_ffmpeg(cfg: dict, http: Http) -> tuple[str, str | None]:
    attempts: list[str] = []
    for entry in cfg.get("ffmpeg", {}).get("github", []):
        repo, tag, pattern = entry["repo"], entry.get("tag", "latest"), entry["asset"]
        try:
            release = http.get_json(f"https://api.github.com/repos/{repo}/releases/tags/{tag}")
        except Exception as ex:
            attempts.append(f"GitHub {repo}: {_reason(ex)}")
            continue
        rx = re.compile(pattern)
        best = None
        for asset in release.get("assets", []):
            match = rx.match(asset.get("name", ""))
            if match:
                version = (int(match.group(1)), int(match.group(2)))
                if best is None or version > best[0]:
                    best = (version, asset)
        if best is None:
            attempts.append(f"GitHub {repo}: ningún asset compatible")
            continue
        asset = best[1]
        sha = asset.get("digest")
        if sha:
            if sha.startswith("sha256:"):
                sha = sha[len("sha256:"):]
        else:
            checksums = next((a for a in release.get("assets", []) if a.get("name") == "checksums.sha256"), None)
            if checksums:
                try:
                    sha = _checksum_for(http.get_text(checksums["browser_download_url"]), asset["name"])
                except Exception as ex:
                    attempts.append(f"GitHub {repo}: checksums.sha256 ({_reason(ex)})")
            if not sha:
                attempts.append(f"GitHub {repo}: sin sha256 para {asset['name']}")
                continue
        return asset["browser_download_url"], sha

    for entry in cfg.get("ffmpeg", {}).get("direct", []):
        try:
            sha = http.get_text(entry["sha256_url"]).split()[0]
            return entry["url"], sha
        except Exception as ex:
            attempts.append(f"{_host(entry['url'])}: {_reason(ex)}")

    raise ComponentError("No se pudo descargar ffmpeg: ningún origen respondió (" + "; ".join(attempts) +
                         "). Comprueba la conexión a internet y vuelve a abrir Diogenes.")


# ============================================================================ instalación
def _label(cfg: dict, comp: str) -> str:
    if comp == "ffmpeg":
        return cfg["ffmpeg"]["label"]
    if comp == "ia":
        return cfg["ia"]["label"]
    return cfg["models"][comp]["label"]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _remove_or_note(path: Path) -> str:
    try:
        path.unlink()
        return ""
    except OSError as ex:
        return f" No se pudo borrar {path} ({ex}); bórralo a mano."


def _progress(emit) -> Callable[..., None]:
    """Progreso como mucho 4 veces por segundo, con MB/s y ETA."""
    started = time.monotonic()
    last = {"t": 0.0}

    def report(done: int, total: int, current: str = "") -> None:
        now = time.monotonic()
        if now - last["t"] < 0.25 and done != total:
            return
        last["t"] = now
        elapsed = max(now - started, 1e-6)
        rate = done / elapsed
        emit({"ev": "progress", "done": done, "total": total, "mbps": rate / (1024 * 1024),
              "eta": (total - done) / rate if rate > 0 and total > done else None, "current": current})

    return report


def install(comp: str, emit, ctl, cfg: dict | None = None, root: Path | None = None,
            http: Http | None = None, run=subprocess.run) -> None:
    cfg = load_config() if cfg is None else cfg
    root = _root(root)
    if comp not in ORDER:
        raise ComponentError(f"Componente desconocido: {comp}")
    if http is None:
        http = Http(cfg.get("user_agent", "Diogenes/0.3"))
    emit({"ev": "phase", "phase": ORDER.index(comp) + 1, "label": f"descargando {_label(cfg, comp)}", "total": 0})
    if comp == "ffmpeg":
        _install_ffmpeg(cfg, root, emit, ctl, http)
    elif comp == "ia":
        _install_ia(cfg, root, emit, ctl, run)
    else:
        _install_model(comp, cfg, root, emit, ctl)


def _install_ffmpeg(cfg: dict, root: Path, emit, ctl, http: Http) -> None:
    url, sha = resolve_ffmpeg(cfg, http)
    tmp = root / "data" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    zip_path = tmp / (f"ffmpeg-{sha}.zip" if sha else "ffmpeg.zip")
    http.download(url, zip_path, _progress(emit), ctl)
    if sha:
        got = _sha256_file(zip_path)
        if got.lower() != sha.lower():
            note = _remove_or_note(zip_path)
            raise ComponentError(f"El ffmpeg descargado no coincide con su huella sha256 (esperado {sha[:12]}…, "
                                 f"obtenido {got[:12]}…).{note} Comprueba la conexión a internet y vuelve a intentarlo.")
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    wanted = ("ffmpeg.exe", "ffprobe.exe")
    try:
        with zipfile.ZipFile(zip_path) as archive:
            members = {}
            for member in archive.infolist():
                name = Path(member.filename).name
                if name in wanted and name not in members:
                    members[name] = member
            missing = [name for name in wanted if name not in members]
            if missing:
                note = _remove_or_note(zip_path)
                raise ComponentError(f"El paquete de ffmpeg no incluye {', '.join(missing)}.{note} "
                                     "Vuelve a intentarlo con otra conexión.")
            for name in wanted:
                part = bin_dir / (name + ".part")
                with archive.open(members[name]) as src, open(part, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                part.replace(bin_dir / name)
    except ComponentError:
        raise
    except zipfile.BadZipFile as ex:
        raise ComponentError(f"El ffmpeg descargado no es un zip válido ({ex}). Borra {zip_path} y vuelve a "
                             "intentarlo.") from ex
    except OSError as ex:
        raise ComponentError(f"No se pudo extraer ffmpeg ({ex}). Comprueba el espacio libre y vuelve a intentarlo.") from ex
    try:
        zip_path.unlink()
    except OSError as ex:
        raise ComponentError(f"No se pudo borrar el zip temporal {zip_path} ({ex}). Bórralo a mano.") from ex


def _stop_process(proc: subprocess.Popen, reader: threading.Thread | None = None) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    if reader is not None:
        reader.join(timeout=5)
    if proc.stdout is not None:
        proc.stdout.close()


def _install_ia(cfg: dict, root: Path, emit, ctl, run) -> None:
    spec = cfg["ia"]
    requirements = spec["requirements_gpu"] if has_nvidia() else spec["requirements_cpu"]
    cmd = [paths.python_exe(console=True), "-m", "pip", "install", "--no-cache-dir", "--no-warn-script-location",
           "--progress-bar", "raw", "-r", str(root / requirements), "-c", str(root / spec["constraints"])]
    if run is subprocess.run:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", env=env,
                                    creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        except OSError as ex:
            raise ComponentError(f"No se pudo lanzar el instalador de IA ({ex}). Reinstala Diogenes.") from ex
        lines: queue.Queue = queue.Queue()

        def read_lines():
            try:
                for line in proc.stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        reader_thread = threading.Thread(target=read_lines, name="pip-lector", daemon=True)
        reader_thread.start()
        tail: list[str] = []
        stopped = False
        while True:
            if ctl is not None:
                ctl.wait()
                if ctl.stop:
                    stopped = True
                    break
            try:
                raw = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if raw is None:
                break
            line = raw.rstrip()
            if not line:
                continue
            tail.append(line)
            del tail[:-20]
            match = re.match(r"\s*Progress\s+(\d+)\s+of\s+(\d+)", line)
            if match:
                done, total = int(match.group(1)), int(match.group(2))
                emit({"ev": "progress", "done": done, "total": total, "mbps": 0.0, "eta": None, "current": ""})
            else:
                emit({"ev": "log", "msg": line})
        if stopped:
            _stop_process(proc, reader_thread)
            raise ComponentError("parado")
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        code = proc.returncode
    else:
        try:
            result = run(cmd)
        except OSError as ex:
            raise ComponentError(f"No se pudo lanzar el instalador de IA ({ex}). Reinstala Diogenes.") from ex
        code = result.returncode
        tail = []
    if code != 0:
        detail = "\n".join(tail) if tail else f"código {code}"
        raise ComponentError(f"No se pudieron instalar las librerías de IA:\n{detail}\n"
                             "Comprueba la conexión a internet y vuelve a abrir Diogenes.")
    _write_ia_marker(root)


def _lfs_sha(lfs: Any) -> str | None:
    if not lfs:
        return None
    if isinstance(lfs, dict):
        return lfs.get("sha256")
    return getattr(lfs, "sha256", None)


def _partial_bytes(parcial: Path) -> int:
    total = 0
    for path in (parcial / ".cache" / "huggingface" / "download").rglob("*.incomplete"):
        try:
            total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _await_download(fn, ctl):
    """Ejecuta la descarga en un hilo para poder cortarla con «Detener» aunque esté bloqueada."""
    if ctl is None:
        return fn()
    result: dict[str, Any] = {}

    def run():
        try:
            result["path"] = fn()
        except Exception as ex:
            result["error"] = ex

    thread = threading.Thread(target=run, name="descarga-modelo", daemon=True)
    thread.start()
    while thread.is_alive():
        if ctl.stop:
            raise ComponentError("parado")
        thread.join(timeout=0.2)
    if ctl.stop:
        raise ComponentError("parado")
    if "error" in result:
        raise result["error"]
    return result["path"]


def _install_model(comp: str, cfg: dict, root: Path, emit, ctl) -> None:
    spec = cfg["models"][comp]
    final = root / spec["dir"]
    parcial = final.with_name(final.name + ".parcial")
    attempts: list[str] = []
    for endpoint in cfg.get("hf_endpoints", []):
        try:
            if ctl is not None and ctl.stop:
                raise ComponentError("parado")
            info = HfApi(endpoint=endpoint).model_info(spec["repo"], revision=spec["revision"], files_metadata=True)
            files = [s for s in getattr(info, "siblings", [])
                     if not any(fnmatch.fnmatch(s.rfilename, pat) for pat in spec.get("ignore", []))]
            total = sum((getattr(s, "size", 0) or 0) for s in files)
            report = _progress(emit)
            done = 0
            parcial.mkdir(parents=True, exist_ok=True)
            for sibling in files:
                if ctl is not None:
                    ctl.wait()
                    if ctl.stop:
                        raise ComponentError("parado")
                size = getattr(sibling, "size", 0) or 0
                emit({"ev": "log", "msg": f"Descargando {sibling.rfilename} ({size} bytes)"})
                stop_watch = threading.Event()

                def watch(filename=sibling.rfilename, base=done):
                    while not stop_watch.wait(0.5):
                        report(base + _partial_bytes(parcial), total, filename)

                watcher = threading.Thread(target=watch, name="progreso-modelo", daemon=True)
                watcher.start()
                try:
                    path = _await_download(
                        lambda rfilename=sibling.rfilename, sha=info.sha, ep=endpoint:
                        hf_hub_download(spec["repo"], rfilename, revision=sha,
                                        local_dir=str(parcial), endpoint=ep),
                        ctl)
                finally:
                    stop_watch.set()
                    watcher.join(timeout=2)
                want = _lfs_sha(getattr(sibling, "lfs", None))
                if want:
                    got = _sha256_file(Path(path))
                    if got.lower() != want.lower():
                        note = _remove_or_note(Path(path))
                        raise ComponentError(f"El fichero {sibling.rfilename} del modelo {spec['label']} no coincide "
                                             f"con su huella sha256.{note} Bórralo y vuelve a intentarlo.")
                done += size
                report(done, total, sibling.rfilename)
        except ComponentError:
            raise
        except _NETWORK_ERRORS as ex:  # red o HTTP: prueba el siguiente espejo
            attempts.append(f"{_host(endpoint)}: {_reason(ex)}")
            continue
        except OSError as ex:  # disco local: no es un fallo de red
            raise ComponentError(f"No hay espacio en disco o no se puede escribir en {parcial} ({ex}). "
                                 "Comprueba el espacio libre y vuelve a intentarlo.") from ex
        try:
            if final.exists():
                shutil.rmtree(final)
            parcial.replace(final)
            (final / ".origen.json").write_text(json.dumps(
                {"repo": spec["repo"], "revision": info.sha, "endpoint": endpoint},
                ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as ex:
            raise ComponentError(f"No se pudo mover el modelo {spec['label']} a {final} ({ex}). Comprueba el "
                                 "espacio libre y vuelve a intentarlo.") from ex
        return
    raise ComponentError(f"No se pudo descargar el modelo {spec['label']}: ningún origen respondió (" +
                         "; ".join(attempts) + "). Comprueba la conexión a internet y vuelve a abrir Diogenes.")


def install_missing(emit, ctl, cfg: dict | None = None, root: Path | None = None,
                    http: Http | None = None, run=subprocess.run, feature: str = "all") -> None:
    cfg = load_config() if cfg is None else cfg
    root = _root(root)
    if http is None:
        http = Http(cfg.get("user_agent", "Diogenes/0.3"))
    try:
        todo = missing(feature, cfg, root)
        for comp in ORDER:
            if comp not in todo:
                continue
            if ctl.stop:
                emit({"ev": "stopped"})
                return
            install(comp, emit, ctl, cfg, root, http, run)
        emit({"ev": "stopped"} if ctl.stop else {"ev": "done"})
    except ComponentError as ex:
        emit({"ev": "stopped"} if ctl.stop else {"ev": "error", "msg": str(ex)})
