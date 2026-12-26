$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$homeDir = Join-Path $PSScriptRoot '.local\mai'
$archive = Join-Path $homeDir 'stable.zip'
$engine = Join-Path $homeDir 'stable\MaiBot-1.5.0'
$python = Join-Path $homeDir 'env\Scripts\python.exe'
New-Item -ItemType Directory -Force -Path $homeDir | Out-Null
if (-not (Test-Path -LiteralPath "$engine\bot.py")) {
    if (-not (Test-Path -LiteralPath $archive)) {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://codeload.github.com/Mai-with-u/MaiBot/zip/refs/tags/v1.5.0' -OutFile $archive
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne 'D86CD2134C7265ED3953B0FFE8586A1DA03E0B064F21432FAC553BD5CF8293D6') {
        throw 'Unexpected MaiBot archive checksum. Verify the source before installing.'
    }
    python -m zipfile -e $archive "$homeDir\stable"
    if ($LASTEXITCODE) { throw 'Extraction failed' }
}
$uv = Join-Path $homeDir 'tools\bin\uv.exe'
if (-not (Test-Path -LiteralPath $uv)) {
    python -m pip install --disable-pip-version-check --target "$homeDir\tools" uv==0.14.0
    if ($LASTEXITCODE) { throw 'Cannot install uv' }
}
if (-not (Test-Path -LiteralPath $python)) {
    & $uv venv --python 3.12 "$homeDir\env"
    if ($LASTEXITCODE) { throw 'venv failed' }
}
& $uv pip install --python $python -r "$PSScriptRoot\requirements.txt"
if ($LASTEXITCODE) { throw 'Dependencies failed' }
& $uv pip check --python $python
if ($LASTEXITCODE) { throw 'Dependency check failed' }
Push-Location -LiteralPath $engine
try {
    & $python -B -X utf8 -c "from pathlib import Path;from src.host.layout import open_workspace;open_workspace(Path('../../template').resolve())"
    if ($LASTEXITCODE) { throw 'Template initialization failed' }
} finally { Pop-Location }
& "$PSScriptRoot\desktop\build.ps1"
Write-Host 'Ready. Run start.bat.'
