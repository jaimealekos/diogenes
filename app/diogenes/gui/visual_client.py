"""Cliente del proceso de búsqueda visual (se arranca solo la primera vez que se usa)."""
from __future__ import annotations

import json

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from .. import paths
from ..core import componentes


class VisualClient(QObject):
    error = Signal(str)

    def __init__(self, state, parent=None, missing=None):
        super().__init__(parent)
        self.state = state
        self.proc: QProcess | None = None
        self.ready = False
        self.queue: list[tuple[int, str]] = []
        self.callbacks: dict[int, object] = {}
        self.n = 0
        self.buf = b""
        self._available: bool | None = None
        self._missing = missing

    def available(self) -> bool:
        if self._available is None:
            self.refresh()
        return self._available

    def refresh(self):
        """Recalcula si la búsqueda visual puede usarse (missing("visual") lanza un subproceso)."""
        fn = self._missing or componentes.missing
        self._available = not fn("visual")

    def warmup(self):
        """Arranca el proceso en segundo plano para que la primera búsqueda visual sea inmediata."""
        try:
            if self.available() and paths.VECTORS_DB.exists() and paths.VECTORS_DB.stat().st_size > 100_000:
                self._ensure()
        except componentes.ComponentError as ex:
            self.error.emit(str(ex))

    def _ensure(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        self.ready = False
        p = QProcess(self)
        p.setProgram(paths.python_exe(console=False))
        p.setArguments(["-u", "-m", "diogenes", "worker", "visual-server"])
        p.setWorkingDirectory(str(paths.ROOT))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        p.setProcessEnvironment(env)
        p.readyReadStandardOutput.connect(self._read)
        p.finished.connect(self._died)
        self.proc = p
        p.start()

    def _died(self, *a):
        self.ready = False
        for rid, cb in list(self.callbacks.items()):
            try:
                cb([])
            except Exception:
                pass
        self.callbacks.clear()
        self.queue.clear()

    def _read(self):
        self.buf += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                ev = json.loads(line.decode("utf-8", "replace"))
            except Exception:
                continue
            if ev.get("ev") == "ready":
                self.ready = True
                for rid, q in self.queue:
                    self._send({"q": q, "id": rid})
                self.queue.clear()
            elif ev.get("ev") == "result":
                cb = self.callbacks.pop(ev.get("id"), None)
                if cb:
                    cb(ev.get("ids", []))
            elif ev.get("ev") == "error":
                self._died()

    def _send(self, obj):
        if self.proc:
            self.proc.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def query(self, text: str, cb):
        if not self.available():
            cb([])
            return
        self._ensure()
        self.n += 1
        self.callbacks[self.n] = cb
        if self.ready:
            self._send({"q": text, "id": self.n})
        else:
            self.queue.append((self.n, text))

    def reload(self):
        if self.proc and self.ready:
            self._send({"reload": True})

    def shutdown(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(2000)
