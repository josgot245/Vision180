# Baut das Vision180-Paket:
#  - dist\Vision180\        portable Ordner mit eingebettetem Python
#  - dist\Vision180-Portable.zip
# Voraussetzungen: Internet (Embedded-Python + pip-Pakete), System-Python 3.12
# wird nur zum Installieren der Pakete benutzt, nicht mit ausgeliefert.
$ErrorActionPreference = 'Stop'
$LASTEXITCODE = 0

$Root = Split-Path $PSScriptRoot -Parent
$Dist = Join-Path $Root 'dist\Vision180'
$PyCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
    'python.exe'
)
$Py = $PyCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Py) { $Py = (Get-Command python.exe -ErrorAction Stop).Source }
Write-Host "System-Python fuer Paketinstallation: $Py"

if (Test-Path $Dist) {
    Write-Host "Entferne altes Paket: $Dist"
    Remove-Item $Dist -Recurse -Force
}
New-Item -ItemType Directory -Force -Path (Join-Path $Dist 'python') | Out-Null

foreach ($d in @('api', 'audio', 'config', 'database', 'game', 'tools', 'vision', 'web')) {
    robocopy (Join-Path $Root $d) (Join-Path $Dist $d) /E /XD __pycache__ /XF *.pyc | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "robocopy $d fehlgeschlagen ($LASTEXITCODE)" }
}
foreach ($f in @('run.py', 'README.md', 'requirements.txt', 'selftest.bat', 'launcher.py')) {
    Copy-Item (Join-Path $Root $f) (Join-Path $Dist $f) -Force
}
foreach ($f in @('setup.ps1', 'uninstall.ps1', 'setup.bat')) {
    Copy-Item (Join-Path $PSScriptRoot $f) (Join-Path $Dist $f) -Force
}
$global:LASTEXITCODE = 0

Write-Host "Lade Embedded Python 3.12.10 ..."
$zip = Join-Path $env:TEMP 'vision180-python-embed.zip'
if (-not (Test-Path $zip) -or (Get-Item $zip).Length -lt 1000000) {
    & curl.exe -L --retry 3 -o $zip 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $zip)) {
        Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip' -OutFile $zip
    }
}
Expand-Archive $zip -DestinationPath (Join-Path $Dist 'python') -Force

$pth = Join-Path $Dist 'python\python312._pth'
(Get-Content $pth) -replace '#import site', "Lib\site-packages`nimport site" |
    Set-Content $pth -Encoding Ascii

Write-Host "Installiere Pakete in gebuendeltes Python ..."
& $Py -m pip install --disable-pip-version-check --target (Join-Path $Dist 'python\Lib\site-packages') -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "pip install fehlgeschlagen ($LASTEXITCODE)" }

# Tkinter steckt nicht im Embedded-Python -> fuer launcher.py aus System-Python ergaenzen.
Write-Host "Ergaenze Tkinter fuer den Launcher ..."
$PyDir = Split-Path $Py -Parent
robocopy (Join-Path $PyDir 'Lib\tkinter') (Join-Path $Dist 'python\Lib\site-packages\tkinter') /E /XD __pycache__ | Out-Null
if ($LASTEXITCODE -gt 7) { throw "robocopy tkinter fehlgeschlagen ($LASTEXITCODE)" }
robocopy (Join-Path $PyDir 'tcl') (Join-Path $Dist 'python\tcl') /E | Out-Null
if ($LASTEXITCODE -gt 7) { throw "robocopy tcl fehlgeschlagen ($LASTEXITCODE)" }
foreach ($dll in @('_tkinter.pyd', 'tcl86t.dll', 'tk86t.dll', 'zlib1.dll')) {
    Copy-Item (Join-Path $PyDir "DLLs\$dll") (Join-Path $Dist "python\$dll") -Force
}
$global:LASTEXITCODE = 0

@'
@echo off
cd /d "%~dp0"
"%~dp0python\python.exe" run.py %*
if errorlevel 1 pause
'@ | Set-Content (Join-Path $Dist 'start.bat') -Encoding Ascii

$zipOut = Join-Path $Root 'dist\Vision180-Portable.zip'
if (Test-Path $zipOut) { Remove-Item $zipOut -Force }
Compress-Archive -Path (Join-Path $Dist '*') -DestinationPath $zipOut

$size = (Get-ChildItem $Dist -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ""
Write-Host "Paket gebaut: $Dist ($([math]::Round($size/1MB,1)) MB entpackt)"
Write-Host "ZIP: $zipOut ($([math]::Round((Get-Item $zipOut).Length/1MB,1)) MB)"
