"""Gestor de trabajos en segundo plano (escaneos, Whisper, búsqueda visual) en procesos aparte."""
from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from .. import paths
from ..core import componentes
from ..core.util import fmt_int, fmt_missing, fmt_size

KIND_LABEL = {"scan": "escaneo", "analyze": "miniaturas", "whisper": "transcripción", "visual": "búsqueda visual",
              "componentes": "componentes", "mirror-check": "comprobar copia",
              "mirror-copy": "completar copia", "mirror-verify": "verificar copia",
              "mirror-empty-trash": "vaciar retirados"}
MIRROR_KINDS = ("mirror-check", "mirror-copy", "mirror-verify", "mirror-empty-trash")
# Qué componentes necesita cada tipo de trabajo para poder arrancar.
KIND_FEATURE = {"scan": "scan", "analyze": "scan", "whisper": "whisper", "visual": "visual"}
WAIT_COMPONENTS = "esperando a que se descarguen los componentes"
FAILED_COMPONENTS = "faltan componentes: la descarga no terminó; reinténtala"
MIRROR_WAIT = "conecta el disco y su copia"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def _mirror_message(kind: str, ev: dict) -> str:
    """Resumen en castellano del último evento de una operación de copia."""
    if kind == "mirror-check":
        if ev.get("state") == "ok":
            return "todo al día"
        return fmt_missing(ev.get('missing_files', 0), ev.get('missing_bytes', 0))
    if kind == "mirror-copy":
        text = (f"{fmt_int(ev.get('copied', 0))} copiados ({fmt_size(ev.get('copied_bytes', 0))}) · "
                f"{fmt_int(ev.get('retired', 0))} retirados")
        if ev.get("failed"):
            text += f" · {fmt_int(ev['failed'])} fallidos"
        return text
    if kind == "mirror-verify":
        return f"{fmt_int(ev.get('checked', 0))} comprobados · {fmt_int(ev.get('repaired', 0))} reparados"
    if kind == "mirror-empty-trash":
        return f"{fmt_size(ev.get('freed', 0))} liberados"
    return ""


@dataclass
class Job:
    id: int
    kind: str
    disk_id: int
    disk_name: str
    root: str | None = None
    files: list[int] = field(default_factory=list)
    state: str = "en cola"      # en cola | activo | pausado | hecho | error | parado
    phase: int = 0
    label: str = ""
    done: int = 0
    total: int = 0
    files_seen: int = 0
    mbps: float = 0.0
    eta: float | None = None
    current: str = ""
    cur_done: float = 0
    cur_total: float = 0
    message: str = ""
    started: float = 0.0
    log: list[str] = field(default_factory=list)
    proc: QProcess | None = None
    structure_only: bool = False
    backup_id: int = 0
    result: dict = field(default_factory=dict)

    @property
    def title(self) -> str:
        if self.kind == "componentes":
            return "descargando componentes"
        return f"{KIND_LABEL.get(self.kind, self.kind)} · {self.disk_name}"

    @property
    def frac(self) -> float:
        if self.kind == "scan" and self.phase == 1:
            return 0.0
        return self.done / self.total if self.total else 0.0

    @property
    def gpu(self) -> bool:
        return self.kind in ("whisper", "visual")

    @property
    def cur_frac(self) -> float | None:
        """Avance dentro del fichero en curso; None si el trabajo no lo informa."""
        return min(1.0, self.cur_done / self.cur_total) if self.cur_total > 0 else None


class JobManager(QObject):
    changed = Signal(object)
    finished = Signal(object)
    components_ready = Signal()
    components_error = Signal(str)

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs: list[Job] = []
        self._next = 1
        self._closing = False
        self._components_done: set[int] = set()
        self._components_failed = False
        self._missing_cache: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    def missing(self, feature: str) -> list[str]:
        """Componentes que faltan para una funcionalidad. «scan» solo mira ficheros; el resto sale
        de una única comprobación de «all» (lanza un subproceso), guardada hasta que cambie algo."""
        if feature == "scan":
            return componentes.missing("scan")
        if "all" not in self._missing_cache:
            self._missing_cache["all"] = componentes.missing("all")
        return [c for c in self._missing_cache["all"] if c in componentes.FEATURES[feature]]

    def _invalidate_missing(self):
        self._missing_cache.clear()

    def _mark_components_failed(self):
        self._components_failed = True
        self._invalidate_missing()
        self._schedule()  # los que esperaban pasan a mostrar el aviso de fallo

    def add(self, kind: str, disk_id: int, disk_name: str, root: str | None = None, files=None,
            structure_only: bool = False, backup_id: int = 0) -> Job | None:
        for j in self.jobs:
            if (j.kind == kind and j.disk_id == disk_id and j.backup_id == backup_id
                    and j.state in ("en cola", "activo", "pausado") and not files and not j.files):
                return j
        j = Job(self._next, kind, disk_id, disk_name, root, list(files or []), structure_only=structure_only,
                backup_id=backup_id)
        self._next += 1
        self.jobs.append(j)
        self.changed.emit(j)
        if kind == "componentes":
            self._components_failed = False
        try:
            needs = self._needs_components(kind)
        except componentes.ComponentError as ex:
            self.components_error.emit(str(ex))
            needs = False
        if needs and not self._components_pending():
            self.add("componentes", 0, "programa")
        self._schedule()
        return j

    def active(self) -> list[Job]:
        return [j for j in self.jobs if j.state in ("activo", "pausado")]

    def pending(self) -> list[Job]:
        return [j for j in self.jobs if j.state in ("en cola", "activo", "pausado")]

    def busy_disk(self, disk_id: int) -> bool:
        disk_kinds = ("scan", "analyze") + tuple(k for k in MIRROR_KINDS if k != "mirror-empty-trash")
        return any(j.disk_id == disk_id and j.state in ("activo", "pausado") and j.kind in disk_kinds
                   for j in self.jobs)

    def _mirror_can_start(self, j: Job) -> bool:
        """El trabajo de copia necesita B conectado y, salvo vaciar retirados, también A."""
        if self.state.backup_root(j.backup_id) is None:
            return False
        return j.kind == "mirror-empty-trash" or self.state.letter(j.disk_id) is not None

    def _prepare_mirror(self, j: Job):
        """Fija la raíz de A (vaciar retirados no la usa) y quita el aviso de conexión."""
        if j.kind != "mirror-empty-trash":
            j.root = self.state.letter(j.disk_id)
        j.message = ""

    def _disk_free_for(self, j: Job, scans: list[Job]) -> bool:
        """Ningún trabajo en marcha ocupa el mismo disco que j; vaciar retirados no ocupa A."""
        if j.kind == "mirror-empty-trash":
            return True
        return not any(s.disk_id == j.disk_id and s.kind != "mirror-empty-trash" for s in scans)

    def _mirror_notice(self):
        """Avisa en cola mientras falte A o B; el aviso se quita al poder arrancar."""
        for j in self.jobs:
            if j.kind in MIRROR_KINDS and j.state == "en cola":
                if not self._mirror_can_start(j):
                    j.message = MIRROR_WAIT
                elif j.message == MIRROR_WAIT:
                    j.message = ""

    def _components_pending(self) -> bool:
        return any(j.kind == "componentes" and j.state in ("en cola", "activo", "pausado") for j in self.jobs)

    def _needs_components(self, kind: str) -> bool:
        feature = KIND_FEATURE.get(kind)
        return bool(feature and self.missing(feature))

    def _schedule(self):
        # La descarga de componentes no usa disco ni cuenta para max_parallel: arranca ya.
        for j in self.jobs:
            if j.kind == "componentes" and j.state == "en cola":
                self._start(j)
                return
        blocked = set()
        warning = None
        if self._components_pending():
            warning = WAIT_COMPONENTS
        elif self._components_failed:
            warning = FAILED_COMPONENTS
        if warning:
            error = None
            for j in self.jobs:
                if j.state != "en cola":
                    continue
                try:
                    needs = self._needs_components(j.kind)
                except componentes.ComponentError as ex:
                    error = str(ex)
                    needs = False
                if needs:
                    j.message = warning
                    blocked.add(id(j))
            if error:  # un solo aviso por pasada, no uno por trabajo en cola
                self.components_error.emit(error)
        for j in self.jobs:
            if j.state == "en cola" and j.message in (WAIT_COMPONENTS, FAILED_COMPONENTS) and id(j) not in blocked:
                j.message = ""
        self._mirror_notice()
        running = [j for j in self.jobs if j.state in ("activo", "pausado") and j.kind != "componentes"]
        max_par = int(self.state.settings["max_parallel"] or 1)
        if len(running) >= max_par:
            return
        if max_par == 1:
            # modo prudente: un trabajo pesado cada vez (nunca GPU y lectura de USB a la vez)
            for j in self.jobs:
                if j.state != "en cola" or id(j) in blocked:
                    continue
                if j.kind == "visual":
                    self._start(j)
                    return
                if j.kind in MIRROR_KINDS:
                    if not self._mirror_can_start(j):
                        continue
                    self._prepare_mirror(j)
                    self._start(j)
                    return
                l = self.state.letter(j.disk_id)
                if l:
                    j.root = l
                    self._start(j)
                    return
            return
        scans = [j for j in running if not j.gpu]
        gpus = [j for j in running if j.gpu]
        for j in self.jobs:
            if j.state != "en cola" or id(j) in blocked:
                continue
            if j.gpu:
                if gpus:
                    continue
                # Whisper necesita el disco; la búsqueda visual trabaja con las miniaturas guardadas
                if j.kind == "whisper":
                    l = self.state.letter(j.disk_id)
                    if not l:
                        continue
                    j.root = l
                if j.kind == "whisper" and any(s.disk_id == j.disk_id and s.kind != "mirror-empty-trash"
                                                for s in scans):
                    continue
                self._start(j)
                gpus.append(j)
            else:
                if j.kind in MIRROR_KINDS and not self._mirror_can_start(j):
                    continue
                if len(scans) >= 2 or not self._disk_free_for(j, scans):
                    continue
                if j.kind in MIRROR_KINDS:
                    self._prepare_mirror(j)
                else:
                    l = self.state.letter(j.disk_id)
                    if not l:
                        continue
                    j.root = l
                self._start(j)
                scans.append(j)

    def _start(self, j: Job):
        p = QProcess(self)
        p.setProgram(paths.python_exe(console=False))
        if j.kind == "componentes":
            args = ["-u", "-m", "diogenes", "worker", "componentes"]
        else:
            threads = int(self.state.settings["scan_threads"] or 3)
            args = ["-u", "-m", "diogenes", "worker", j.kind, "--disk", str(j.disk_id), "--threads", str(threads)]
            if j.root:
                args += ["--root", j.root]
            if j.kind in MIRROR_KINDS:
                args += ["--backup", str(j.backup_id)]
            if j.files:
                args += ["--files", ",".join(map(str, j.files))]
            if j.structure_only:
                args += ["--structure-only"]
        p.setArguments(args)
        p.setWorkingDirectory(str(paths.ROOT))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        p.setProcessEnvironment(env)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        p.setStandardInputFile(QProcess.nullDevice())
        buf = {"data": b""}

        def on_out():
            if self._closing:
                return
            try:
                buf["data"] += bytes(p.readAllStandardOutput())
            except RuntimeError:  # la ventana se está cerrando
                return
            while b"\n" in buf["data"]:
                line, buf["data"] = buf["data"].split(b"\n", 1)
                self._on_line(j, line.decode("utf-8", "replace"))

        def on_err():
            if self._closing:
                return
            try:
                t = bytes(p.readAllStandardError()).decode("utf-8", "replace").strip()
            except RuntimeError:
                return
            if t:
                j.log.append(t[-2000:])

        def on_done(code, status):
            if self._closing:
                return
            if j.state not in ("hecho", "parado", "error"):
                j.state = "hecho" if code == 0 else "error"
                if code != 0 and not j.message:
                    j.message = (j.log[-1] if j.log else f"código {code}")[-300:]
            if j.kind == "componentes":
                if j.state == "hecho":
                    self._components_finished(j)
                elif j.state in ("error", "parado"):
                    self._mark_components_failed()
            j.proc = None
            self.changed.emit(j)
            self.finished.emit(j)
            self._schedule()

        p.readyReadStandardOutput.connect(on_out)
        p.readyReadStandardError.connect(on_err)
        p.finished.connect(on_done)
        j.proc = p
        j.state = "activo"
        j.started = time.time()
        p.start()
        self.changed.emit(j)

    def _components_finished(self, j: Job):
        """Al acabar la descarga de componentes: refresca la cola y avisa a la ventana."""
        if j.kind != "componentes" or j.id in self._components_done:
            return
        self._components_done.add(j.id)
        self._components_failed = False
        self._invalidate_missing()
        self._schedule()
        self.components_ready.emit()

    def _on_line(self, j: Job, line: str):
        try:
            ev = json.loads(line)
        except Exception:
            j.log.append(line)
            return
        e = ev.get("ev")
        if e == "phase":
            j.phase = ev.get("phase", 0)
            j.label = ev.get("label", "")
            j.total = ev.get("total", 0) or 0
            j.done = 0
            j.cur_done = 0
            j.cur_total = 0
        elif e == "progress":
            if "files" in ev:
                j.files_seen = ev["files"]
            j.done = ev.get("done", j.done)
            j.total = ev.get("total", j.total)
            j.mbps = ev.get("mbps", 0) or 0
            j.eta = ev.get("eta")
            j.current = ev.get("current", "")
            j.cur_done = ev.get("cur_done", 0) or 0
            j.cur_total = ev.get("cur_total", 0) or 0
        elif e == "phase_done":
            j.message = (f"{ev.get('files', 0)} ficheros · {ev.get('new', 0)} nuevos · "
                         f"{ev.get('changed', 0)} cambiados · {ev.get('removed', 0)} borrados")
            self.state.catalog_changed.emit()
        elif e == "done":
            j.state = "hecho"
            j.done = j.total
            self._components_finished(j)
        elif e == "stopped":
            j.state = "parado"
            if j.kind == "componentes":
                self._mark_components_failed()
        elif e == "paused":
            j.state = "pausado"
        elif e == "resumed":
            j.state = "activo"
        elif e == "error":
            j.state = "error"
            j.message = ev.get("msg", "")
            if ev.get("trace"):
                j.log.append(ev["trace"])
            if j.kind == "componentes":
                self._mark_components_failed()
        elif e == "log":
            j.log.append(ev.get("msg", ""))
            j.log = j.log[-300:]
        elif e == "waiting":
            j.message = "disco desconectado · esperando a que vuelva…"
        elif e == "reconnected":
            j.message = f"disco reconectado ({ev.get('root', '')}) · seguimos"
        elif e == "batch":
            self.state.files_changed.emit(ev.get("ids", []))
        elif e == "mirror":
            j.result = ev
            j.message = _mirror_message(j.kind, ev)
            self.state.catalog_changed.emit()
        self.changed.emit(j)

    # ------------------------------------------------------------------
    def _send(self, j: Job, cmd: str):
        if j.proc and j.proc.state() == QProcess.ProcessState.Running:
            from ..workers.run import control_path
            try:
                with open(control_path(j.proc.processId()), "a", encoding="utf-8") as f:
                    f.write(cmd + "\n")
            except OSError:
                pass

    def pause(self, j: Job):
        self._send(j, "pause")

    def resume(self, j: Job):
        self._send(j, "resume")

    def stop(self, j: Job):
        if j.state == "en cola":
            j.state = "parado"
            if j.kind == "componentes":
                self._mark_components_failed()
                self.changed.emit(j)
                self._schedule()
                return
            self.changed.emit(j)
            return
        self._send(j, "stop")

    def stop_all(self):
        self._closing = True
        for j in self.jobs:  # desconectar antes de cerrar: nada debe llegar a una ventana ya destruida
            if j.proc:
                for sig in (j.proc.readyReadStandardOutput, j.proc.readyReadStandardError, j.proc.finished):
                    try:
                        sig.disconnect()
                    except (RuntimeError, TypeError):
                        pass
        for j in self.jobs:
            if j.state in ("activo", "pausado"):
                self._send(j, "stop")
        for j in self.jobs:
            if j.proc:
                if not j.proc.waitForFinished(4000):
                    if j.kind == "componentes":
                        _kill_tree(j.proc.processId())
                    else:
                        j.proc.kill()

    def clear_finished(self):
        self.jobs = [j for j in self.jobs if j.state in ("en cola", "activo", "pausado")]
        self.changed.emit(None)

    def retry_components(self) -> Job | None:
        """Reintenta la descarga de componentes y libera los trabajos que esperaban."""
        j = self.add("componentes", 0, "programa")
        self._schedule()  # ya con el trabajo en marcha, los que esperan vuelven al aviso de espera
        return j

    def retry_waiting(self):
        self._schedule()


def _kill_tree(pid: int):
    """Mata el proceso y sus hijos (por ejemplo, pip) sin abrir ventana."""
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], creationflags=NO_WINDOW,
                   capture_output=True)
