# Vision180 Deinstallation: entfernt Verknuepfungen, Registrierungseintrag
# und den Installationsordner. Die Datenbank (darts_local.db) bleibt NICHT
# erhalten - fuer ein Backup vorher kopieren.
param([switch]$Force)

$ErrorActionPreference = 'Stop'
$dest = $PSScriptRoot

if (-not $Force) {
    $answer = Read-Host "Vision180 wirklich deinstallieren (inkl. Datenbank)? (j/N)"
    if ($answer -notin @('j', 'J', 'y', 'Y')) { exit 0 }
}

# Laufende Vision180-Prozesse aus diesem Ordner beenden.
Get-Process -Name python, pythonw -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -like "$dest\*" } |
    Stop-Process -Force -ErrorAction SilentlyContinue

$folders = @(
    [Environment]::GetFolderPath('Desktop'),
    (Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs')
)
foreach ($folder in $folders) {
    $lnk = Join-Path $folder 'Vision180.lnk'
    if (Test-Path $lnk) { Remove-Item $lnk -Force }
}
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Vision180' -Recurse -Force -ErrorAction SilentlyContinue

# Ordner loeschen, sobald dieses Skript beendet ist (Datei ist noch offen).
Start-Process cmd.exe -ArgumentList "/c timeout /t 2 /nobreak >nul & rmdir /s /q `"$dest`"" -WindowStyle Hidden
Write-Host "Vision180 wird deinstalliert ..."
