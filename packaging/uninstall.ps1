# Removes Stream Clipper. Your videos are never deleted; you are asked about settings and logins.
#   -KeepData / -RemoveData  answer the settings question without asking
param([switch]$KeepData, [switch]$RemoveData)
$ErrorActionPreference = "Stop"
$dir = $PSScriptRoot
$exe = Join-Path $dir "StreamClipper.exe"
if (-not (Test-Path $exe)) { throw "This doesn't look like the Stream Clipper folder: $dir" }
Set-Location $env:TEMP

Get-Process StreamClipper -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | ForEach-Object {
    $_.CloseMainWindow() | Out-Null; Start-Sleep 2; if (-not $_.HasExited) { $_.Kill() }
}

# Shortcuts that point at this copy
$shell = New-Object -ComObject WScript.Shell
foreach ($d in [Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs")) {
    $lnk = Join-Path $d "Stream Clipper.lnk"
    if ((Test-Path $lnk) -and $shell.CreateShortcut($lnk).TargetPath -eq $exe) { Remove-Item $lnk -Force }
}
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\StreamClipper"
if ((Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallLocation -eq $dir) { Remove-Item $key -Recurse -Force }

# Settings, accounts and browser logins (not videos)
$data = Join-Path $env:LOCALAPPDATA "StreamClipper"
if ((Test-Path $data) -and -not $KeepData) {
    $remove = $RemoveData
    if (-not $RemoveData) {
        Add-Type -AssemblyName System.Windows.Forms
        $answer = [System.Windows.Forms.MessageBox]::Show(
            "Also delete your Stream Clipper settings, saved accounts and browser logins?`n`nYour videos are kept either way.",
            "Uninstall Stream Clipper", "YesNo", "Question")
        $remove = $answer -eq "Yes"
    }
    if ($remove) { Remove-Item $data -Recurse -Force }
}

Remove-Item $dir -Recurse -Force
Write-Host "Stream Clipper has been removed."
