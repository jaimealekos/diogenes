// Lanzador de Diogenes: prepara runtime\ la primera vez (Python portable y librerías base)
// y después arranca la aplicación con el Python portable.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Diogenes")]
[assembly: System.Reflection.AssemblyProduct("Diogenes - archivo de rodajes")]
[assembly: System.Reflection.AssemblyVersion("0.3.0.0")]

public static class Launcher {
    const int Tls12Tls13 = 15360; // ServicePointManager.SecurityProtocol = Tls12 (3072) | Tls13 (12288)
    const string UserAgent = "Diogenes/0.3";
    const int ProgressMax = 100;
    const int InactivitySeconds = 60;
    const string MutexName = "Diogenes.Arranque";
    static volatile bool cancelled;

    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string dataDir = Path.Combine(root, "data");
        string logPath = Path.Combine(dataDir, "arranque.log");
        cancelled = false;
        try {
            Directory.CreateDirectory(dataDir);
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)Tls12Tls13;

            string requirements = Path.Combine(root, "requirements");
            string arranquePath = Path.Combine(requirements, "arranque.txt");
            string basePath = Path.Combine(requirements, "base.txt");
            string constraintsPath = Path.Combine(requirements, "constraints.txt");
            string missing = MissingRequirement(arranquePath, basePath, constraintsPath);
            if (missing != null) {
                Log(logPath, "ERROR: falta " + missing);
                MessageBox.Show("La carpeta del programa está incompleta:\nFalta " + missing + ".",
                                "Diogenes", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }

            Dictionary<string, string> cfg = ReadConfig(arranquePath);
            string huella = Fingerprint(File.ReadAllText(basePath), File.ReadAllText(constraintsPath));

            if (IsReady(root, huella)) return Launch(root, args);

            bool acquired = false;
            using (Mutex mutex = new Mutex(false, MutexName)) {
                try {
                    try {
                        acquired = mutex.WaitOne();
                    } catch (AbandonedMutexException) {
                        acquired = true;
                    }
                    if (IsReady(root, huella)) return Launch(root, args);
                    return Prepare(root, cfg, huella, logPath, args);
                } finally {
                    if (acquired) mutex.ReleaseMutex();
                }
            }
        } catch (Exception e) {
            Log(logPath, "ERROR: " + e);
            if (cancelled) return 1;
            if (!IsDiskFull(e) && HasLibraries(root, logPath)) {
                MessageBox.Show("No se pudo preparar la actualización de Diogenes sin conexión.\n" +
                                "Se abrirá con las librerías ya instaladas.\n\n" +
                                "Registro: " + logPath, "Diogenes",
                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return Launch(root, args);
            }
            MessageBox.Show("No se pudo preparar Diogenes:\n" + Describe(e) + "\n\n" +
                            HintFor(e) + "\n\nRegistro: " + logPath, "Diogenes",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    // SHA-256 (hex) de los bytes de dos textos concatenados.
    public static string Fingerprint(string a, string b) {
        byte[] first = Encoding.UTF8.GetBytes(a ?? string.Empty);
        byte[] second = Encoding.UTF8.GetBytes(b ?? string.Empty);
        byte[] all = new byte[first.Length + second.Length];
        Buffer.BlockCopy(first, 0, all, 0, first.Length);
        Buffer.BlockCopy(second, 0, all, first.Length, second.Length);
        using (SHA256 sha = SHA256.Create()) {
            return ToHex(sha.ComputeHash(all));
        }
    }

    // Versiones de la serie que aparecen en el listado, de mayor a menor.
    public static string[] Versions(string html, string series) {
        string s = (series ?? string.Empty).Trim();
        Dictionary<int, string> found = new Dictionary<int, string>();
        if (html != null && s.Length > 0) {
            MatchCollection matches = Regex.Matches(html, Regex.Escape(s) + @"\.(\d+)/");
            foreach (Match m in matches) {
                int n;
                if (!int.TryParse(m.Groups[1].Value, out n)) continue;
                if (!found.ContainsKey(n)) found[n] = s + "." + m.Groups[1].Value;
            }
        }
        List<int> keys = new List<int>(found.Keys);
        keys.Sort();
        keys.Reverse();
        string[] result = new string[keys.Count];
        for (int i = 0; i < keys.Count; i++) result[i] = found[keys[i]];
        return result;
    }

    static bool IsReady(string root, string huella) {
        string pyw = Path.Combine(root, "runtime", "pythonw.exe");
        string pythonOk = Path.Combine(root, "runtime", ".python-ok");
        string baseOk = Path.Combine(root, "runtime", ".base-ok");
        return File.Exists(pyw) && File.Exists(pythonOk) && File.Exists(baseOk) &&
               File.ReadAllText(baseOk).Trim() == huella;
    }

    static string MissingRequirement(string arranque, string baseTxt, string constraints) {
        if (!File.Exists(arranque)) return "requirements\\arranque.txt";
        if (!File.Exists(baseTxt)) return "requirements\\base.txt";
        if (!File.Exists(constraints)) return "requirements\\constraints.txt";
        return null;
    }

    static int Prepare(string root, Dictionary<string, string> cfg, string huella, string logPath, string[] args) {
        Exception failure = null;
        bool workerFinished = false;

        Form form = new Form();
        form.Text = "Diogenes";
        form.ClientSize = new Size(380, 140);
        form.StartPosition = FormStartPosition.CenterScreen;
        form.MaximizeBox = false;
        form.MinimizeBox = false;
        form.ControlBox = true;
        form.FormBorderStyle = FormBorderStyle.FixedDialog;
        try { form.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

        Label label = new Label();
        label.SetBounds(16, 16, 348, 44);
        label.Text = "Preparando Diogenes por primera vez…";

        ProgressBar bar = new ProgressBar();
        bar.SetBounds(16, 72, 348, 20);
        bar.Style = ProgressBarStyle.Marquee;

        form.Controls.Add(label);
        form.Controls.Add(bar);
        form.FormClosing += delegate(object s, FormClosingEventArgs e) {
            if (!workerFinished) cancelled = true;
        };

        form.Show();
        Thread worker = new Thread(delegate() {
            try {
                PrepareRuntime(root, cfg, huella, logPath,
                    delegate(string text) { Ui(form, delegate { label.Text = text; }); },
                    delegate(int pct) {
                        Ui(form, delegate {
                            bar.Style = ProgressBarStyle.Continuous;
                            bar.Value = Math.Max(0, Math.Min(ProgressMax, pct));
                        });
                    },
                    delegate { Ui(form, delegate { bar.Style = ProgressBarStyle.Marquee; }); });
            } catch (Exception e) {
                failure = e;
                Log(logPath, "ERROR: " + e);
            } finally {
                Ui(form, delegate {
                    workerFinished = true;
                    form.Close();
                });
            }
        });
        worker.IsBackground = true;
        worker.Start();
        Application.Run(form);
        worker.Join();

        if (failure != null) {
            if (cancelled) return 1;
            if (!IsDiskFull(failure) && HasLibraries(root, logPath)) {
                MessageBox.Show("No se pudo preparar Diogenes (sin conexión).\n" +
                                "Se abrirá con las librerías ya instaladas.\n\n" +
                                Describe(failure) + "\n\nRegistro: " + logPath, "Diogenes",
                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return Launch(root, args);
            }
            MessageBox.Show("No se pudo preparar Diogenes:\n" + Describe(failure) + "\n\n" +
                            HintFor(failure) + "\n\nRegistro: " + logPath, "Diogenes",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        if (cancelled) return 1;
        return Launch(root, args);
    }

    static void PrepareRuntime(string root, Dictionary<string, string> cfg, string huella, string logPath,
                               Action<string> stage, Action<int> progress, Action marquee) {
        string runtime = Path.Combine(root, "runtime");
        string pythonOk = Path.Combine(runtime, ".python-ok");
        Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), "diogenes_setup"));

        Log(logPath, "== Preparación iniciada");

        // Instalación anterior a las marcas: solo se adopta si «python -m pip --version» funciona,
        // sin borrar nada (puede llevar dentro varios GB de librerías de IA).
        if (!File.Exists(pythonOk) && File.Exists(Path.Combine(runtime, "python.exe"))
                && PipWorks(root, logPath)) {
            Log(logPath, "runtime\\ ya tiene Python y pip: se adopta sin reinstalar");
            File.WriteAllText(pythonOk, "ok");
        }

        if (!File.Exists(pythonOk)) {
            CheckCancelled();
            if (Directory.Exists(runtime)) Directory.Delete(runtime, true);
            Directory.CreateDirectory(runtime);
            string zip = DownloadPython(cfg, logPath, stage, progress, marquee);
            ExtractPython(runtime, cfg, zip, stage, marquee);
            InstallPip(root, cfg, logPath, stage, progress, marquee);
        }

        CheckCancelled();
        InstallLibraries(root, logPath, stage, marquee);

        File.WriteAllText(Path.Combine(runtime, ".base-ok"), huella);
        Log(logPath, "== Preparación terminada");
    }

    static string DownloadPython(Dictionary<string, string> cfg, string logPath,
                                 Action<string> stage, Action<int> progress, Action marquee) {
        string zip = Path.Combine(Path.GetTempPath(), "diogenes_setup", "py.zip");
        string version = Get(cfg, "python_version");
        string series = Get(cfg, "python_series");

        marquee();
        stage("Descargando Python " + version + "…");
        string used = version;
        bool ok = TryDownload(Get(cfg, "python_url").Replace("{v}", version), zip, logPath, progress);
        if (!ok) {
            stage("Buscando otras versiones de Python…");
            string listing = DownloadText(Get(cfg, "python_listing"), logPath);
            string[] candidates = Versions(listing, series);
            foreach (string v in candidates) {
                stage("Descargando Python " + v + "…");
                if (TryDownload(Get(cfg, "python_url").Replace("{v}", v), zip, logPath, progress)) {
                    used = v;
                    ok = true;
                    break;
                }
            }
        }
        if (!ok) throw new Exception("No se pudo descargar Python desde internet.");

        string expected;
        if (used == version && cfg.TryGetValue("python_sha256", out expected) && expected.Length > 0) {
            if (!string.Equals(Sha256File(zip), expected, StringComparison.OrdinalIgnoreCase)) {
                throw new Exception("La descarga de Python está dañada (el SHA-256 no coincide). Vuelve a intentarlo.");
            }
        }
        return zip;
    }

    static void ExtractPython(string runtime, Dictionary<string, string> cfg, string zip,
                              Action<string> stage, Action marquee) {
        marquee();
        stage("Extrayendo Python…");
        ZipFile.ExtractToDirectory(zip, runtime);
        string tag = Get(cfg, "python_series").Replace(".", string.Empty);
        string pth = Path.Combine(runtime, "python" + tag + "._pth");
        File.WriteAllText(pth,
            "python" + tag + ".zip\r\n.\r\nLib\\site-packages\r\n..\\app\r\nimport site",
            Encoding.ASCII);
    }

    static void InstallPip(string root, Dictionary<string, string> cfg, string logPath,
                           Action<string> stage, Action<int> progress, Action marquee) {
        string getpip = Path.Combine(Path.GetTempPath(), "diogenes_setup", "get-pip.py");
        stage("Instalando pip…");
        Download(Get(cfg, "get_pip_url"), getpip, logPath, progress);
        marquee();
        string python = Path.Combine(root, "runtime", "python.exe");
        RunPython(root, python, "\"" + getpip + "\" --no-warn-script-location --no-cache-dir", logPath, null);
        File.WriteAllText(Path.Combine(root, "runtime", ".python-ok"), "ok");
    }

    static void InstallLibraries(string root, string logPath, Action<string> stage, Action marquee) {
        marquee();
        stage("Instalando librerías…");
        string python = Path.Combine(root, "runtime", "python.exe");
        RunPython(root, python,
            "-m pip install --no-cache-dir --no-warn-script-location -r requirements\\base.txt -c requirements\\constraints.txt",
            logPath, stage);
    }

    // Paso 7: abre Diogenes con el Python portable, como siempre.
    static int Launch(string root, string[] args) {
        string py = Path.Combine(root, "runtime", "pythonw.exe");
        if (!File.Exists(py)) {
            MessageBox.Show("Falta runtime\\pythonw.exe junto a Diogenes.exe.\n" +
                            "La carpeta del programa está incompleta.", "Diogenes",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        ProcessStartInfo psi = new ProcessStartInfo(py, "-m diogenes " + string.Join(" ", args));
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        try {
            Process.Start(psi);
        } catch (Exception e) {
            MessageBox.Show("No se pudo arrancar Diogenes:\n" + e.Message, "Diogenes",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }

    static Dictionary<string, string> ReadConfig(string path) {
        Dictionary<string, string> cfg = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (string raw in File.ReadAllLines(path)) {
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#")) continue;
            int eq = line.IndexOf('=');
            if (eq <= 0) continue;
            cfg[line.Substring(0, eq).Trim()] = line.Substring(eq + 1).Trim();
        }
        return cfg;
    }

    static string Get(Dictionary<string, string> cfg, string key) {
        string value;
        if (!cfg.TryGetValue(key, out value) || value.Length == 0) {
            throw new Exception("Falta la clave \"" + key + "\" en requirements\\arranque.txt.");
        }
        return value;
    }

    static bool TryDownload(string url, string dest, string logPath, Action<int> progress) {
        try {
            Download(url, dest, logPath, progress);
            return true;
        } catch (OperationCanceledException) {
            throw;
        } catch (Exception e) {
            if (IsDiskFull(e)) throw;
            Log(logPath, "Descarga falló (" + url + "): " + e.Message);
            return false;
        }
    }

    static void Download(string url, string dest, string logPath, Action<int> progress) {
        using (WebClient wc = new WebClient()) {
            wc.Headers["User-Agent"] = UserAgent;
            ManualResetEvent done = new ManualResetEvent(false);
            Exception error = null;
            long[] lastProgress = new long[] { DateTime.UtcNow.Ticks };
            bool cancelledHere = false;
            wc.DownloadProgressChanged += delegate(object s, DownloadProgressChangedEventArgs e) {
                Interlocked.Exchange(ref lastProgress[0], DateTime.UtcNow.Ticks);
                if (progress != null) progress(e.ProgressPercentage);
            };
            wc.DownloadFileCompleted += delegate(object s, System.ComponentModel.AsyncCompletedEventArgs e) {
                error = e.Error;
                if (e.Cancelled && cancelledHere) error = new OperationCanceledException();
                done.Set();
            };
            Log(logPath, "Descargando " + url);
            Exception failure = null;
            try {
                wc.DownloadFileAsync(new Uri(url), dest);
                while (!done.WaitOne(500)) {
                    if (cancelled) {
                        cancelledHere = true;
                        wc.CancelAsync();
                        failure = new OperationCanceledException();
                        break;
                    }
                    long last = Interlocked.Read(ref lastProgress[0]);
                    if (DateTime.UtcNow.Ticks - last > TimeSpan.FromSeconds(InactivitySeconds).Ticks) {
                        wc.CancelAsync();
                        failure = new TimeoutException("La descarga se ha quedado sin avanzar durante " +
                                                       InactivitySeconds + " s.");
                        break;
                    }
                }
                if (failure != null) {
                    done.WaitOne(3000);
                    throw failure;
                }
            } finally {
                done.Dispose();
            }
            if (error != null) throw new Exception(error.Message, error);
            Log(logPath, "Descarga completada: " + url);
        }
    }

    static string DownloadText(string url, string logPath) {
        using (WebClient wc = new WebClient()) {
            wc.Headers["User-Agent"] = UserAgent;
            ManualResetEvent done = new ManualResetEvent(false);
            string text = null;
            Exception error = null;
            long started = DateTime.UtcNow.Ticks;
            wc.DownloadStringCompleted += delegate(object s, DownloadStringCompletedEventArgs e) {
                if (e.Error != null) error = e.Error;
                else text = e.Result;
                done.Set();
            };
            Log(logPath, "Descargando el listado de versiones de Python: " + url);
            try {
                wc.DownloadStringAsync(new Uri(url));
                Exception failure = null;
                while (!done.WaitOne(500)) {
                    if (cancelled) {
                        wc.CancelAsync();
                        failure = new OperationCanceledException();
                        break;
                    }
                    if (DateTime.UtcNow.Ticks - started > TimeSpan.FromSeconds(InactivitySeconds).Ticks) {
                        wc.CancelAsync();
                        failure = new TimeoutException("La descarga del listado no avanzó durante " +
                                                       InactivitySeconds + " s.");
                        break;
                    }
                }
                if (failure != null) {
                    done.WaitOne(3000);
                    throw failure;
                }
            } finally {
                done.Dispose();
            }
            if (error != null) throw new Exception("No se pudo descargar el listado de versiones de Python.", error);
            Log(logPath, "Listado de versiones descargado.");
            return text;
        }
    }

    static void RunPython(string root, string exe, string arguments, string logPath, Action<string> onLine) {
        ProcessStartInfo psi = new ProcessStartInfo(exe, arguments);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.StandardOutputEncoding = Encoding.UTF8;
        psi.StandardErrorEncoding = Encoding.UTF8;
        using (Process p = new Process()) {
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) {
                HandleLine(e.Data, logPath, onLine);
            };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) {
                if (e.Data != null) Log(logPath, e.Data);
            };
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            while (!p.WaitForExit(500)) {
                if (cancelled) {
                    try { p.Kill(); } catch (Exception e) { Log(logPath, "No se pudo parar el proceso: " + e.Message); }
                    throw new OperationCanceledException();
                }
            }
            p.WaitForExit();
            if (p.ExitCode != 0) {
                throw new Exception("Un comando de Python terminó con error (código " + p.ExitCode + ").");
            }
        }
    }

    static void CheckCancelled() {
        if (cancelled) throw new OperationCanceledException();
    }

    static bool PipWorks(string root, string logPath) {
        string python = Path.Combine(root, "runtime", "python.exe");
        if (!File.Exists(python)) return false;
        try {
            ProcessStartInfo psi = new ProcessStartInfo(python, "-m pip --version");
            psi.WorkingDirectory = root;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            using (Process p = new Process()) {
                p.StartInfo = psi;
                p.Start();
                string output = p.StandardOutput.ReadToEnd();
                string err = p.StandardError.ReadToEnd();
                if (!p.WaitForExit(30000)) {
                    try { p.Kill(); } catch (Exception e) { Log(logPath, "No se pudo parar pip: " + e.Message); }
                    Log(logPath, "python -m pip --version no respondió a tiempo");
                    return false;
                }
                if (output.Length > 0) Log(logPath, "pip: " + output.Trim());
                if (err.Length > 0) Log(logPath, "pip (error): " + err.Trim());
                return p.ExitCode == 0;
            }
        } catch (Exception e) {
            Log(logPath, "No se pudo comprobar pip: " + e.Message);
            return false;
        }
    }

    static bool HasLibraries(string root, string logPath) {
        string python = Path.Combine(root, "runtime", "python.exe");
        if (!File.Exists(python) || !File.Exists(Path.Combine(root, "runtime", "pythonw.exe"))) return false;
        try {
            ProcessStartInfo psi = new ProcessStartInfo(python,
                "-c \"import PySide6, PIL, rawpy, numpy, openpyxl, huggingface_hub, mcp\"");
            psi.WorkingDirectory = root;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            using (Process p = new Process()) {
                p.StartInfo = psi;
                p.Start();
                string output = p.StandardOutput.ReadToEnd();
                string err = p.StandardError.ReadToEnd();
                if (!p.WaitForExit(30000)) {
                    try { p.Kill(); } catch (Exception e) { Log(logPath, "No se pudo parar Python: " + e.Message); }
                    return false;
                }
                if (p.ExitCode != 0) Log(logPath, "Librerías base no disponibles: " + err.Trim());
                return p.ExitCode == 0;
            }
        } catch (Exception e) {
            Log(logPath, "No se pudieron comprobar las librerías base: " + e.Message);
            return false;
        }
    }

    static bool IsDiskFull(Exception e) {
        for (Exception cur = e; cur != null; cur = cur.InnerException) {
            if (cur is IOException) {
                int code = cur.HResult & 0xFFFF;
                if (code == 112 || code == 39) return true;
            }
            Win32Exception w = cur as Win32Exception;
            if (w != null && (w.NativeErrorCode == 112 || w.NativeErrorCode == 39)) return true;
            string msg = (cur.Message ?? string.Empty).ToLowerInvariant();
            if (msg.Contains("disk full") || msg.Contains("no space") || msg.Contains("espacio en disco") ||
                msg.Contains("espacio insuficiente")) return true;
        }
        return false;
    }

    static string HintFor(Exception e) {
        if (IsDiskFull(e)) {
            return "No hay espacio suficiente en el disco. Libera espacio y vuelve a abrir Diogenes.";
        }
        return "Comprueba la conexión a internet y vuelve a abrir Diogenes.";
    }

    static void HandleLine(string line, string logPath, Action<string> onLine) {
        if (line == null) return;
        Log(logPath, line);
        if (onLine == null) return;
        string trimmed = line.TrimStart();
        if (trimmed.StartsWith("Collecting") || trimmed.StartsWith("Downloading") || trimmed.StartsWith("Installing")) {
            onLine(line.Trim());
        }
    }

    static string Sha256File(string path) {
        using (SHA256 sha = SHA256.Create())
        using (FileStream stream = File.OpenRead(path)) {
            return ToHex(sha.ComputeHash(stream));
        }
    }

    static string ToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.Length * 2);
        foreach (byte b in bytes) sb.Append(b.ToString("x2"));
        return sb.ToString();
    }

    static string Describe(Exception e) {
        string text = e.Message;
        if (e.InnerException != null && e.InnerException.Message.Length > 0) {
            text += "\n" + e.InnerException.Message;
        }
        return text;
    }

    static void Ui(Form form, Action action) {
        try {
            if (form.IsDisposed) return;
            form.Invoke(action);
        } catch (ObjectDisposedException) {
        } catch (InvalidOperationException) {
        }
    }

    static void Log(string path, string text) {
        try {
            File.AppendAllText(path, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + text + Environment.NewLine);
        } catch {
        }
    }
}
