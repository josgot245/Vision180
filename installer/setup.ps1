# Vision180 Setup: kopiert das Paket nach %LOCALAPPDATA%\Programs\Vision180,
# erstellt Verknuepfungen (Desktop + Startmenue) und registriert die
# Deinstallation in Windows (Einstellungen > Apps). Kein Admin noetig.
$ErrorActionPreference = 'Stop'

$src = $PSScriptRoot
$dest = Join-Path $env:LOCALAPPDATA 'Programs\Vision180'

if ([IO.Path]::GetFullPath($src) -ne [IO.Path]::GetFullPath($dest)) {
    Write-Host "Installiere Vision180 nach $dest ..."
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    robocopy $src $dest /E /XD __pycache__ /XF *.pyc *.log | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "Kopieren fehlgeschlagen (robocopy $LASTEXITCODE)" }
}
$global:LASTEXITCODE = 0

$shell = New-Object -ComObject WScript.Shell
$folders = @(
    [Environment]::GetFolderPath('Desktop'),
    (Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs')
)
foreach ($folder in $folders) {
    $lnk = $shell.CreateShortcut((Join-Path $folder 'Vision180.lnk'))
    $lnk.TargetPath = Join-Path $dest 'python\pythonw.exe'
    $lnk.Arguments = 'launcher.py'
    $lnk.WorkingDirectory = $dest
    $lnk.IconLocation = (Join-Path $dest 'python\python.exe') + ',0'
    $lnk.Description = 'Vision180 - Lokale Dart-Wertung'
    $lnk.Save()
}

$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Vision180'
New-Item -Path $key -Force | Out-Null
New-ItemProperty -Path $key -Name DisplayName -Value 'Vision180' -Force | Out-Null
New-ItemProperty -Path $key -Name DisplayVersion -Value '1.0.0' -Force | Out-Null
New-ItemProperty -Path $key -Name Publisher -Value 'Vision180' -Force | Out-Null
New-ItemProperty -Path $key -Name InstallLocation -Value $dest -Force | Out-Null
New-ItemProperty -Path $key -Name DisplayIcon -Value (Join-Path $dest 'python\python.exe') -Force | Out-Null
New-ItemProperty -Path $key -Name UninstallString -Value "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$dest\uninstall.ps1`" -Force" -Force | Out-Null

Write-Host ""
Write-Host "Vision180 installiert: $dest"
Write-Host "Start: Desktop-Verknuepfung 'Vision180' (Launcher mit Spielen-Button)"
