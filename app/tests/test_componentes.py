"""Componentes grandes (core/componentes.py): todo con temporales, HTTP falso y run falso. Sin red."""
import hashlib
import io
import json
import shutil
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx2

from diogenes.core import componentes
from diogenes.core.scanner import Control

CFG = componentes.load_config()


class Recorder:
    def __init__(self):
        self.events = []

    def __call__(self, event):
        self.events.append(event)


class FakeResponse:
    def __init__(self, data, headers, status):
        self._buf = io.BytesIO(data)
        self.headers = headers
        self.status = status

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeHttp:
    """Respuestas prefijadas para resolve_ffmpeg."""

    def __init__(self, json_result=None, text_result=None):
        self.json_result = json_result
        self.text_result = text_result
        self.json_urls = []
        self.text_urls = []

    def get_json(self, url):
        self.json_urls.append(url)
        if isinstance(self.json_result, Exception):
            raise self.json_result
        return self.json_result

    def get_text(self, url):
        self.text_urls.append(url)
        if isinstance(self.text_result, Exception):
            raise self.text_result
        return self.text_result


def release(*assets):
    return {"assets": list(assets)}


def asset(name, url="http://descarga/x.zip", digest=None):
    data = {"name": name, "browser_download_url": url}
    if digest is not None:
        data["digest"] = digest
    return data


class TestComponentes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    # 1 ------------------------------------------------------------------ missing("scan")
    def test_01_missing_scan_mira_los_dos_exe(self):
        self.assertEqual(componentes.missing("scan", CFG, self.root), ["ffmpeg"])
        (self.root / "bin").mkdir()
        (self.root / "bin" / "ffmpeg.exe").write_bytes(b"x")
        self.assertEqual(componentes.missing("scan", CFG, self.root), ["ffmpeg"])
        (self.root / "bin" / "ffprobe.exe").write_bytes(b"x")
        self.assertEqual(componentes.missing("scan", CFG, self.root), [])

    # 2 ------------------------------------------------------------------ missing("visual")
    def test_02_missing_visual_respeta_el_orden(self):
        with mock.patch.object(componentes, "is_ready", return_value=False) as ready:
            self.assertEqual(componentes.missing("visual", CFG, self.root),
                             ["ia", "clip-image", "clip-text"])
            self.assertEqual(ready.call_count, 3)

    # 3 ------------------------------------------------------------------ feature desconocida
    def test_03_missing_feature_desconocida(self):
        with self.assertRaises(ValueError):
            componentes.missing("x", CFG, self.root)

    # 4 ------------------------------------------------------------------ ffmpeg: versión más alta
    def test_04_resolve_ffmpeg_elige_la_version_mas_alta(self):
        http = FakeHttp(json_result=release(
            asset("ffmpeg-n8.1-latest-win64-lgpl-5.1.zip", "http://u/8.zip", "sha256:" + "a" * 64),
            asset("ffmpeg-n9.1-latest-win64-lgpl-6.0.zip", "http://u/9.zip", "sha256:" + "b" * 64)))
        url, sha = componentes.resolve_ffmpeg(CFG, http)
        self.assertEqual(url, "http://u/9.zip")
        self.assertEqual(sha, "b" * 64)

    # 5 ------------------------------------------------------------------ ffmpeg: checksums
    def test_05_resolve_ffmpeg_usa_checksums_si_no_hay_digest(self):
        name = "ffmpeg-n9.1-latest-win64-lgpl-6.0.zip"
        http = FakeHttp(
            json_result=release(asset(name, "http://u/9.zip"),
                                asset("checksums.sha256", "http://u/checksums.sha256")),
            text_result="c" * 64 + "  " + name + "\n")
        url, sha = componentes.resolve_ffmpeg(CFG, http)
        self.assertEqual(url, "http://u/9.zip")
        self.assertEqual(sha, "c" * 64)

    # 6 ------------------------------------------------------------------ ffmpeg: directo
    def test_06_resolve_ffmpeg_usa_direct_si_github_falla(self):
        http = FakeHttp(json_result=RuntimeError("tiempo agotado"),
                        text_result="d" * 64 + "  ffmpeg-release-essentials.zip\n")
        url, sha = componentes.resolve_ffmpeg(CFG, http)
        self.assertEqual(url, "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip")
        self.assertEqual(sha, "d" * 64)

    # 7 ------------------------------------------------------------------ ffmpeg: todo falla
    def test_07_resolve_ffmpeg_todos_los_origenes_fallan(self):
        http = FakeHttp(json_result=RuntimeError("sin red"), text_result=RuntimeError("HTTP 503"))
        with self.assertRaisesRegex(componentes.ComponentError, "FFmpeg-Builds") as ctx:
            componentes.resolve_ffmpeg(CFG, http)
        self.assertIn("gyan.dev", str(ctx.exception))

    # 8 ------------------------------------------------------------------ instalar ffmpeg
    def test_08_install_ffmpeg_verifica_y_extrae_solo_los_exe(self):
        source = self.root / "source.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("ffmpeg-n9.1/bin/ffmpeg.exe", b"FF")
            archive.writestr("ffmpeg-n9.1/bin/ffprobe.exe", b"FP")
            archive.writestr("ffmpeg-n9.1/leeme.txt", b"no")

        class ZipHttp:
            def download(self, url, dest, progress, ctl=None):
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
                progress(Path(dest).stat().st_size, Path(dest).stat().st_size)

        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        with mock.patch.object(componentes, "resolve_ffmpeg", return_value=("http://u/f.zip", sha)):
            componentes.install("ffmpeg", Recorder(), Control(), CFG, self.root, http=ZipHttp())

        bin_dir = self.root / "bin"
        self.assertEqual(sorted(p.name for p in bin_dir.iterdir()), ["ffmpeg.exe", "ffprobe.exe"])
        self.assertEqual((bin_dir / "ffmpeg.exe").read_bytes(), b"FF")
        self.assertFalse((self.root / "data" / "tmp" / "ffmpeg.zip").exists())

        for path in bin_dir.iterdir():
            path.unlink()
        with mock.patch.object(componentes, "resolve_ffmpeg", return_value=("http://u/f.zip", "0" * 64)):
            with self.assertRaises(componentes.ComponentError):
                componentes.install("ffmpeg", Recorder(), Control(), CFG, self.root, http=ZipHttp())
        self.assertEqual(list(bin_dir.iterdir()), [])

    # 9 ------------------------------------------------------------------ instalar ia
    def _run_ia(self, nvidia, code):
        calls = []

        def fake_run(cmd):
            calls.append(cmd)
            return SimpleNamespace(returncode=code)

        with mock.patch.object(componentes, "has_nvidia", return_value=nvidia):
            componentes.install("ia", Recorder(), Control(), CFG, self.root, http=mock.Mock(), run=fake_run)
        return calls[0]

    def test_09_install_ia_elige_requirements_y_falla_si_el_codigo_no_es_cero(self):
        cmd = self._run_ia(nvidia=False, code=0)
        self.assertTrue(any(c.endswith("ia-cpu.txt") for c in cmd))
        self.assertFalse(any("ia-gpu.txt" in c for c in cmd))

        cmd = self._run_ia(nvidia=True, code=0)
        self.assertTrue(any(c.endswith("ia-gpu.txt") for c in cmd))
        self.assertFalse(any("ia-cpu.txt" in c for c in cmd))

        with self.assertRaisesRegex(componentes.ComponentError, "librerías de IA"):
            self._run_ia(nvidia=False, code=1)

    # 10 ----------------------------------------------------------------- parada inmediata
    def test_10_install_missing_parado_desde_el_principio(self):
        ctl = Control()
        ctl.stop = True
        emit = Recorder()
        with mock.patch.object(componentes, "missing", return_value=list(componentes.ORDER)), \
                mock.patch.object(componentes, "install") as install:
            componentes.install_missing(emit, ctl, CFG, self.root, http=mock.Mock())
        install.assert_not_called()
        self.assertEqual(emit.events, [{"ev": "stopped"}])

    # 11 ----------------------------------------------------------------- descarga reanudable
    def test_11_http_download_reanuda_con_range(self):
        dest = self.root / "ffmpeg.zip"
        part = self.root / "ffmpeg.zip.part"
        part.write_bytes(b"abcd")
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["range"] = req.get_header("Range")
            return FakeResponse(b"efghij", {"Content-Range": "bytes 4-9/10", "Content-Length": "6"}, 206)

        seen = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            componentes.Http("Diogenes/0.1", retries=0).download(
                "http://x/ffmpeg.zip", dest, lambda done, total: seen.append((done, total)))

        self.assertEqual(captured["range"], "bytes=4-")
        self.assertEqual(dest.read_bytes(), b"abcdefghij")
        self.assertFalse(part.exists())
        self.assertEqual(seen[-1], (10, 10))

    # 13 ----------------------------------------------------------------- se corta a mitad
    def test_13_http_download_reintenta_si_se_corta(self):
        dest = self.root / "ffmpeg.zip"
        responses = [FakeResponse(b"abcd", {"Content-Length": "10"}, 200),
                     FakeResponse(b"efghij", {"Content-Range": "bytes 4-9/10", "Content-Length": "6"}, 206)]
        ranges = []

        def fake_urlopen(req, timeout=None):
            ranges.append(req.get_header("Range"))
            return responses.pop(0)

        seen = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
                mock.patch.object(componentes.time, "sleep"):
            componentes.Http("Diogenes/0.1", retries=1).download(
                "http://x/ffmpeg.zip", dest, lambda done, total: seen.append((done, total)))

        self.assertEqual(ranges, [None, "bytes=4-"])
        self.assertEqual(dest.read_bytes(), b"abcdefghij")
        self.assertFalse((self.root / "ffmpeg.zip.part").exists())
        self.assertEqual(seen[-1], (10, 10))

    # 14 ----------------------------------------------------------------- 416 con .part
    def test_14_http_download_usa_el_416_para_completar_o_reiniciar(self):
        dest = self.root / "completo.bin"
        part = self.root / "completo.bin.part"
        part.write_bytes(b"0123456789")
        calls = []

        def fake_416(req, timeout=None):
            calls.append(req.get_header("Range"))
            raise urllib.error.HTTPError("http://x/completo.bin", 416, "Range Not Satisfiable",
                                         {"Content-Range": "bytes */10"}, None)

        with mock.patch("urllib.request.urlopen", side_effect=fake_416):
            componentes.Http("Diogenes/0.1", retries=0).download(
                "http://x/completo.bin", dest, lambda done, total: None)

        self.assertEqual(calls, ["bytes=10-"])
        self.assertEqual(dest.read_bytes(), b"0123456789")
        self.assertFalse(part.exists())

        dest = self.root / "reinicio.bin"
        part = self.root / "reinicio.bin.part"
        part.write_bytes(b"01234")
        calls = []

        def fake_reinicio(req, timeout=None):
            calls.append(req.get_header("Range"))
            if len(calls) == 1:
                raise urllib.error.HTTPError("http://x/reinicio.bin", 416, "Range Not Satisfiable",
                                             {"Content-Range": "bytes */10"}, None)
            return FakeResponse(b"0123456789", {"Content-Length": "10"}, 200)

        with mock.patch("urllib.request.urlopen", side_effect=fake_reinicio):
            componentes.Http("Diogenes/0.1", retries=0).download(
                "http://x/reinicio.bin", dest, lambda done, total: None)

        self.assertEqual(calls, ["bytes=5-", None])
        self.assertEqual(dest.read_bytes(), b"0123456789")
        self.assertFalse(part.exists())

        calls = []

        def fake_404(req, timeout=None):
            calls.append(req.get_header("Range"))
            raise urllib.error.HTTPError("http://x/permanente.bin", 404, "Not Found", {}, None)

        with mock.patch("urllib.request.urlopen", side_effect=fake_404), \
                mock.patch.object(componentes.time, "sleep"):
            with self.assertRaises(componentes.ComponentError):
                componentes.Http("Diogenes/0.1", retries=3).download(
                    "http://x/permanente.bin", self.root / "permanente.bin", lambda done, total: None)
        self.assertEqual(calls, [None])

    # 15 ----------------------------------------------------------------- zip inválido
    def test_15_install_ffmpeg_zip_invalido_da_error_claro(self):
        source = self.root / "malo.bin"
        source.write_bytes(b"esto no es un zip")

        class ZipHttp:
            def download(self, url, dest, progress, ctl=None):
                shutil.copyfile(source, dest)

        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        with mock.patch.object(componentes, "resolve_ffmpeg", return_value=("http://u/malo.bin", sha)):
            with self.assertRaisesRegex(componentes.ComponentError, "zip"):
                componentes.install("ffmpeg", Recorder(), Control(), CFG, self.root, http=ZipHttp())

    # 12 ----------------------------------------------------------------- instalar modelos
    def _model_siblings(self, weights_sha):
        files = {"modules.json": b"mods", "config.json": b"cfg", "model.safetensors": b"weights",
                 "tokenizer.json": b"tok", "README.md": b"readme", "onnx/model.onnx": b"onnx"}
        siblings = [SimpleNamespace(rfilename=name, size=len(data), lfs=None) for name, data in files.items()]
        siblings[2].lfs = SimpleNamespace(sha256=weights_sha)
        return siblings, files

    def _install_model(self, weights_sha):
        siblings, files = self._model_siblings(weights_sha)
        hf_calls = []
        download_calls = []

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                hf_calls.append((repo_id, revision, files_metadata))
                return SimpleNamespace(sha="deadbeef", siblings=siblings)

        fake_download = self._fake_download(files, download_calls)

        emit = Recorder()
        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", fake_download):
            componentes.install("clip-text", emit, Control(), CFG, self.root, http=mock.Mock())
        return files, hf_calls, download_calls, emit

    def _fake_download(self, files, calls=None):
        def fake_download(repo_id, filename, *, subfolder=None, repo_type=None, revision=None,
                          library_name=None, library_version=None, cache_dir=None, local_dir=None,
                          user_agent=None, force_download=False, etag_timeout=10, token=None,
                          local_files_only=False, headers=None, endpoint=None, tqdm_class=None,
                          dry_run=False):
            if calls is not None:
                calls.append((repo_id, filename, revision, local_dir, endpoint))
            path = Path(local_dir) / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[filename])
            return str(path)
        return fake_download

    def test_12_install_model_deja_los_ficheros_y_verifica_el_lfs(self):
        files, hf_calls, download_calls, emit = self._install_model(hashlib.sha256(b"weights").hexdigest())
        final = self.root / "models" / "clip-text"
        for name in ("modules.json", "config.json", "model.safetensors", "tokenizer.json"):
            self.assertEqual((final / name).read_bytes(), files[name])
        self.assertFalse((self.root / "models" / "clip-text.parcial").exists())
        self.assertFalse((final / "README.md").exists())
        self.assertFalse((final / "onnx" / "model.onnx").exists())
        self.assertEqual(json.loads((final / ".origen.json").read_text(encoding="utf-8")),
                         {"repo": CFG["models"]["clip-text"]["repo"], "revision": "deadbeef",
                          "endpoint": "https://huggingface.co"})
        self.assertEqual(hf_calls, [(CFG["models"]["clip-text"]["repo"], "main", True)])
        self.assertTrue(any(call[1] == "model.safetensors" and call[2] == "deadbeef" and
                            call[4] == "https://huggingface.co" for call in download_calls))
        logs = [event["msg"] for event in emit.events if event["ev"] == "log"]
        self.assertIn("Descargando model.safetensors (7 bytes)", logs)

        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp)
            with self.assertRaises(componentes.ComponentError):
                self._install_model("0" * 64)
            self.assertFalse((self.root / "models" / "clip-text").exists())

    # 16 ----------------------------------------------------------------- espejo tras fallo httpx2
    def test_16_install_model_pasa_al_espejo_si_httpx2_falla(self):
        siblings, files = self._model_siblings(hashlib.sha256(b"weights").hexdigest())
        endpoints = []

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                endpoints.append(self.endpoint)
                if self.endpoint == "https://huggingface.co":
                    raise httpx2.ConnectError("sin conexión")
                return SimpleNamespace(sha="deadbeef", siblings=siblings)

        downloads = []
        fake_download = self._fake_download(files, downloads)
        emit = Recorder()
        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", fake_download):
            componentes.install("clip-text", emit, Control(), CFG, self.root, http=mock.Mock())

        self.assertEqual(endpoints, ["https://huggingface.co", "https://hf-mirror.com"])
        final = self.root / "models" / "clip-text"
        self.assertTrue((final / "model.safetensors").is_file())
        self.assertEqual(json.loads((final / ".origen.json").read_text(encoding="utf-8"))["endpoint"],
                         "https://hf-mirror.com")
        self.assertEqual(downloads[0][4], "https://hf-mirror.com")

    # 17 ----------------------------------------------------------------- fallo de disco no es red
    def test_17_fallo_de_disco_no_se_confunde_con_la_red(self):
        siblings, _files = self._model_siblings(hashlib.sha256(b"weights").hexdigest())
        endpoints = []

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                endpoints.append(self.endpoint)
                return SimpleNamespace(sha="deadbeef", siblings=siblings)

        def disk_error(*args, **kwargs):
            raise OSError(28, "No space left on device")

        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", disk_error):
            with self.assertRaisesRegex(componentes.ComponentError, "espacio en disco"):
                componentes.install("clip-text", Recorder(), Control(), CFG, self.root, http=mock.Mock())
        self.assertEqual(endpoints, ["https://huggingface.co"])

    # 18 ------------------------------------------------- corte de red durante la descarga del modelo
    def test_18_corte_de_red_en_la_descarga_pasa_al_espejo(self):
        from huggingface_hub.errors import LocalEntryNotFoundError
        siblings, files = self._model_siblings(hashlib.sha256(b"weights").hexdigest())

        class FakeHfApi:
            def __init__(self, endpoint=None):
                self.endpoint = endpoint

            def model_info(self, repo_id, *, revision=None, files_metadata=False):
                return SimpleNamespace(sha="deadbeef", siblings=siblings)

        real_download = self._fake_download(files)

        def flaky_download(*args, endpoint=None, **kwargs):
            if endpoint == "https://huggingface.co":
                raise LocalEntryNotFoundError("la conexión se cortó")
            return real_download(*args, endpoint=endpoint, **kwargs)

        with mock.patch.object(componentes, "HfApi", FakeHfApi), \
                mock.patch.object(componentes, "hf_hub_download", flaky_download):
            componentes.install("clip-text", Recorder(), Control(), CFG, self.root, http=mock.Mock())
        origen = json.loads((self.root / "models" / "clip-text" / ".origen.json").read_text(encoding="utf-8"))
        self.assertEqual(origen["endpoint"], "https://hf-mirror.com")


if __name__ == "__main__":
    unittest.main()
