# Installs Stream Clipper for the current Windows user (no administrator rights needed).
#   -InstallDir   where the program goes (default: %LOCALAPPDATA%\Programs\StreamClipper)
#   -NoShortcuts  skip the Desktop / Start menu shortcuts and the Installed apps entry
#   -NoLaunch     don't start the app at the end
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\StreamClipper"),
    [switch]$NoShortcuts,
    [switch]$NoLaunch
)
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$src = Join-Path $here "program"
if (-not (Test-Path (Join-Path $src "StreamClipper.exe"))) {
    throw "The 'program' folder is missing. Unzip the whole archive first, then run Install.cmd again."
}
Write-Host ""
Write-Host "  Installing Stream Clipper..." -ForegroundColor Green
Write-Host "  Program folder: $InstallDir"

# 1. Close the app if it is running from the install folder
$exe = Join-Path $InstallDir "StreamClipper.exe"
$running = Get-Process StreamClipper -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
if ($running) {
    Write-Host "  Stream Clipper is open: closing it so it can be updated..."
    $running | ForEach-Object { $_.CloseMainWindow() | Out-Null }
    Start-Sleep 3
    Get-Process StreamClipper -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
}

# 2. Copy the program (your settings, accounts and videos live elsewhere and are kept)
if (Test-Path (Join-Path $InstallDir "_internal")) { Remove-Item (Join-Path $InstallDir "_internal") -Recurse -Force }
New-Item -ItemType Directory -Force $InstallDir | Out-Null
Copy-Item (Join-Path $src "*") $InstallDir -Recurse -Force
Copy-Item (Join-Path $here "uninstall.ps1") $InstallDir -Force

# 3. The window needs Microsoft Edge WebView2 (built into Windows 11 and most Windows 10)
$wv = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
$hasWebView = @(
    "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$wv",
    "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$wv",
    "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$wv"
) | Where-Object { (Get-ItemProperty $_ -ErrorAction SilentlyContinue).pv -and (Get-ItemProperty $_).pv -ne "0.0.0.0" }
if (-not $hasWebView) {
    Write-Host ""
    Write-Host "  This PC is missing Microsoft Edge WebView2, which the app window needs." -ForegroundColor Yellow
    Write-Host "  Opening Microsoft's download page: install the 'Evergreen Bootstrapper', then open Stream Clipper."
    Start-Process "https://developer.microsoft.com/microsoft-edge/webview2/"
}

if (-not $NoShortcuts) {
    # 4. Shortcuts
    $shell = New-Object -ComObject WScript.Shell
    $places = @([Environment]::GetFolderPath("Desktop"), (Join-Path ([Environment]::GetFolderPath("Programs")) ""))
    foreach ($dir in $places) {
        $lnk = $shell.CreateShortcut((Join-Path $dir "Stream Clipper.lnk"))
        $lnk.TargetPath = $exe
        $lnk.WorkingDirectory = $InstallDir
        $lnk.IconLocation = "$exe,0"
        $lnk.Description = "Clip streams and publish vertical videos"
        $lnk.Save()
    }

    # 5. Settings > Apps > Installed apps entry, so it can be uninstalled normally
    $vf = Join-Path $InstallDir "version.txt"
    $version = if (Test-Path $vf) { (Get-Content $vf -Raw).Trim() } else { $null }
    $key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\StreamClipper"
    New-Item $key -Force | Out-Null
    $values = @{
        DisplayName     = "Stream Clipper"
        DisplayIcon     = "$exe,0"
        Publisher       = "Stream Clipper"
        InstallLocation = $InstallDir
        UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\uninstall.ps1`""
    }
    if ($version) { $values.DisplayVersion = $version }
    foreach ($k in $values.Keys) { Set-ItemProperty $key $k $values[$k] }
    Set-ItemProperty $key NoModify 1 -Type DWord
    Set-ItemProperty $key NoRepair 1 -Type DWord
    $size = [int]((Get-ChildItem $InstallDir -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
    Set-ItemProperty $key EstimatedSize $size -Type DWord
}

Write-Host ""
Write-Host "  Done. Stream Clipper is installed." -ForegroundColor Green
if (-not $NoShortcuts) { Write-Host "  Open it from the Desktop or the Start menu." }
Write-Host "  Your videos go to: $([Environment]::GetFolderPath('MyVideos'))\Stream Clipper (change it in Settings)."
if (-not $NoLaunch) { Start-Process $exe -WorkingDirectory $InstallDir }
