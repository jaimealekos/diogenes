# Compila Diogenes.exe (el lanzador). Uso, desde la carpeta app: powershell -ExecutionPolicy Bypass -File tools\compilar.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc -nologo -target:winexe -out:Diogenes.exe -win32icon:skins\libro\logo\diogenes.ico `
    -r:System.Windows.Forms.dll -r:System.Drawing.dll `
    -r:System.IO.Compression.dll -r:System.IO.Compression.FileSystem.dll `
    launcher\Launcher.cs
if ($LASTEXITCODE -ne 0) { exit 1 }
