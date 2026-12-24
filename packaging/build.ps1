# Builds the installer zip:  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Output: dist\StreamClipper-<version>-windows.zip
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
$version = (& $py -c "import re;print(re.search(r'APP_VERSION = \""(.+?)\""', open('app/core.py',encoding='utf-8').read()).group(1))").Trim()

# 1. The program itself (Python, the app and its libraries)
& $py -m PyInstaller --noconfirm --clean --windowed --name StreamClipper `
    --icon "$root\app\icon.ico" --paths "$root" `
    --add-data "$root\app\static;app\static" --add-data "$root\app\icon.ico;app" `
    --collect-all webview --collect-all curl_cffi --hidden-import clr `
    --distpath build\dist --workpath build\work --specpath build `
    packaging\launcher.py | Out-File build\pyinstaller.log -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed, see build\pyinstaller.log" }

# 2. The tools it runs: ffmpeg (video) and yt-dlp (downloads), from this PC
$bin = "build\dist\StreamClipper\bin"
New-Item -ItemType Directory -Force $bin | Out-Null
foreach ($tool in "ffmpeg", "yt-dlp") {
    $item = Get-Item (Get-Command $tool).Source
    $real = if ($item.LinkType) { @($item.Target)[0] } else { $item.FullName }
    Copy-Item $real "$bin\$tool.exe" -Force
}

# 3. Installer, uninstaller and read-me next to the program
$stage = "build\zip\StreamClipper"
if (Test-Path "build\zip") { Remove-Item "build\zip" -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item "build\dist\StreamClipper" "$stage\program" -Recurse
Set-Content "$stage\program\version.txt" $version -Encoding ascii
Copy-Item "packaging\Install.cmd", "packaging\install.ps1", "packaging\uninstall.ps1", "packaging\README.txt" $stage

# 4. Zip
New-Item -ItemType Directory -Force dist | Out-Null
$zip = "dist\StreamClipper-$version-windows.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path "build\zip\StreamClipper" -DestinationPath $zip -CompressionLevel Optimal
"Built $zip  ({0:N0} MB)" -f ((Get-Item $zip).Length / 1MB)
