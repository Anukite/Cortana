# Sets up Cortana's local voice (Heart, made by Kokoro on this PC: no
# internet and no daily limit). Run it once:
#
#   Right-click this file -> "Run with PowerShell", or:
#   powershell -ExecutionPolicy Bypass -File setup_local_voice.ps1
#
# It needs Python 3.10 - 3.13 (Kokoro's engine isn't available for newer
# Python yet), creates its own environment in .voice-venv, and downloads
# the voice model (about 340 MB) into voice_models\ unless it's there.
# Restart Cortana afterwards; "Heart" then appears in the voice list.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# ---- Python for the voice ----
$python = $null
foreach ($version in @("3.13", "3.12", "3.11", "3.10")) {
    & py "-$version" -c "import sys" 2>$null
    if ($LASTEXITCODE -eq 0) { $python = $version; break }
}
if (-not $python) {
    throw "The local voice needs Python 3.13 (or 3.10 - 3.12). Install it from python.org, then run this again."
}
Write-Host "Using Python $python for the voice."

if (-not (Test-Path ".voice-venv\Scripts\python.exe")) {
    & py "-$python" -m venv .voice-venv
    if ($LASTEXITCODE -ne 0) { throw "Couldn't create .voice-venv" }
}
& .voice-venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check "kokoro-onnx>=0.6,<0.7"
if ($LASTEXITCODE -ne 0) { throw "Couldn't install Kokoro." }

# ---- The voice model ----
# From the kokoro-onnx project's releases; checked against known checksums.
$release = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
$files = @{
    "kokoro-v1.0.onnx" = "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a"
    "voices-v1.0.bin"  = "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
}
New-Item -ItemType Directory -Force voice_models | Out-Null

foreach ($name in $files.Keys) {
    $path = Join-Path "voice_models" $name
    $ok = (Test-Path $path) -and ((Get-FileHash $path -Algorithm SHA256).Hash -eq $files[$name])
    if (-not $ok) {
        Write-Host "Downloading $name ..."
        & curl.exe -sSL --fail -o $path "$release/$name"
        if ($LASTEXITCODE -ne 0) { throw "Download of $name failed." }
        if ((Get-FileHash $path -Algorithm SHA256).Hash -ne $files[$name]) {
            Remove-Item $path
            throw "$name didn't download correctly (checksum mismatch). Try again."
        }
    }
    Write-Host "$name is ready."
}

# ---- Quick check ----
& .voice-venv\Scripts\python.exe -c "from kokoro_onnx import Kokoro; k = Kokoro('voice_models/kokoro-v1.0.onnx', 'voice_models/voices-v1.0.bin'); a, r = k.create('Hello.', voice='af_heart'); print('Voice check OK' if len(a) else 'no audio')"
if ($LASTEXITCODE -ne 0) { throw "The voice check failed." }

Write-Host ""
Write-Host "Done. Restart Cortana; pick 'Heart' under 'On this PC' in the voice list."
