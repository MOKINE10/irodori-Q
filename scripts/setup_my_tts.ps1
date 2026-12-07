param([ValidateSet('cuda', 'cpu')][string]$Device = 'cuda')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot
if ($env:OS -ne 'Windows_NT' -or
    ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64')) {
    throw 'This setup targets Windows x64 only.'
}
Get-Command git -ErrorAction Stop | Out-Null
git --version
if ($LASTEXITCODE -ne 0) { throw 'Git is not available.' }

$env:UV_CACHE_DIR = Join-Path $projectRoot '.cache/uv'
$env:UV_PYTHON_CACHE_DIR = Join-Path $projectRoot '.cache/python'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $projectRoot '.tools/python'
$env:UV_PYTHON_BIN_DIR = Join-Path $projectRoot '.tools/bin'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $projectRoot '.venv'
$env:UV_PYTHON_ARCH = 'x86_64'
$env:UV_LINK_MODE = 'copy'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$uvDir = Join-Path $projectRoot '.tools/uv-windows'
New-Item -ItemType Directory -Force -Path $uvDir | Out-Null
$uv = Join-Path $uvDir 'uv.exe'
$uvVersion = '0.13.7'
$installedVersion = ''
if (Test-Path $uv) { $installedVersion = & $uv --version }
if ($installedVersion -notlike "uv $uvVersion*") {
    $download = Join-Path $projectRoot ('.tools/uv-download.' + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $download | Out-Null
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $url = "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-x86_64-pc-windows-msvc.zip"
        $archive = Join-Path $download 'uv.zip'
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
        $checksum = (Invoke-WebRequest -UseBasicParsing -Uri "$url.sha256").Content
        if ($checksum -notmatch '(?i)\b([a-f0-9]{64})\b') { throw 'Missing SHA256 checksum.' }
        $expectedHash = $Matches[1]
        if ((Get-FileHash -Algorithm SHA256 $archive).Hash -ne $expectedHash) {
            throw 'uv archive checksum mismatch.'
        }
        Expand-Archive -Path $archive -DestinationPath $download
        $binary = Get-ChildItem -Path $download -Filter uv.exe -Recurse | Select-Object -First 1
        if (-not $binary) { throw 'uv.exe was not found in the archive.' }
        Copy-Item -LiteralPath $binary.FullName -Destination $uv -Force
    } finally {
        Remove-Item -LiteralPath $download -Recurse -Force
    }
}

function Invoke-UV {
    & $uv @args
    if ($LASTEXITCODE -ne 0) { throw "uv failed (exit $LASTEXITCODE)." }
}

$venv = Join-Path $projectRoot '.venv'
$python = Join-Path $venv 'Scripts/python.exe'
if (Test-Path $venv) {
    $compatible = $false
    if (Test-Path $python) {
        & $python -I -B -c "import platform, sys; sys.exit(not (sys.platform == 'win32' and platform.machine().lower() in ('amd64', 'x86_64') and sys.version_info[:2] == (3, 10) and sys.prefix != sys.base_prefix))"
        $compatible = $LASTEXITCODE -eq 0
    }
    if (-not $compatible) {
        $backup = "$venv.backup.$(Get-Date -Format yyyyMMdd-HHmmss).$([guid]::NewGuid())"
        Move-Item -LiteralPath $venv -Destination $backup
        Write-Host "Existing environment preserved at $backup"
    }
}
Invoke-UV python install 3.10 --no-progress
$extra = if ($Device -eq 'cuda') { 'cu128' } else { 'cpu' }
Invoke-UV sync --python 3.10 --managed-python --extra $extra --locked --no-progress
& $python -I -B -c "import platform, torch; print('Python architecture:', platform.machine()); print('PyTorch:', torch.__version__); print('CUDA available:', torch.cuda.is_available())"
if ($LASTEXITCODE -ne 0) { throw 'Python/PyTorch import failed.' }
if ($Device -eq 'cuda') {
    & $python -I -B -c 'import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)'
    if ($LASTEXITCODE -ne 0) {
        throw 'CUDA is unavailable. Check your NVIDIA GPU/driver. No CPU fallback was selected.'
    }
} else {
    Write-Host 'CPU mode requires model_precision: fp32 in my_tts.md and --device cpu.'
}
Write-Host 'Ready. reference.wav is optional (no-reference mode if absent). Models download on first batch generation.'
