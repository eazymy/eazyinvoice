# Builds "Eazy Invoice.exe" into the dist folder.
# Needs (once):  python -m pip install pyinstaller pillow fpdf2 pywebview pystray
# Releases are normally built by GitHub Actions (.github/workflows/release.yml); see README.
# PyInstaller logs to stderr; Windows PowerShell 5.1 would treat that as an error, so rely on exit codes.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$tools = $PSScriptRoot
Set-Location $root

python "$tools\make_icon.py" "$tools"
if ($LASTEXITCODE -ne 0) { throw "Icon build failed" }
python "$tools\write_version.py"
if ($LASTEXITCODE -ne 0) { throw "Version file failed" }

python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name "Eazy Invoice" `
  --icon "$tools\eazy-invoice.ico" `
  --version-file "$tools\version.txt" `
  --collect-data fpdf `
  --collect-data webview `
  --hidden-import pystray._win32 `
  --distpath "$root\dist" --workpath "$tools\_work" --specpath "$tools\_work" `
  "$root\eazy_invoice.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "Done: $root\dist\Eazy Invoice.exe"
