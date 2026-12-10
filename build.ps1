# Bolo Windows App Builder
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1
#
# Single source of truth for build config is Bolo.spec — edit hidden imports
# and excludes there, NOT here.

$ErrorActionPreference = "Stop"
$AppName = "Bolo"

# Read version from src/config.py — single source of truth for VERSION
$VersionLine = (Select-String -Path "src/config.py" -Pattern '^VERSION\s*=' | Select-Object -First 1).Line
$Version = ($VersionLine -split '"')[1]
if (-not $Version) { throw "Could not parse VERSION from src/config.py" }

Write-Host "=== Bolo v$Version - Build Script ===" -ForegroundColor Cyan

# Recommend venv usage
if (-not $env:VIRTUAL_ENV) {
    Write-Host "WARNING: No virtualenv detected." -ForegroundColor Yellow
    Write-Host "         Run inside a venv to avoid polluting global Python." -ForegroundColor Yellow
}

# Clean previous builds
if (Test-Path "dist")  { Remove-Item -Recurse -Force "dist" }
if (Test-Path "build") { Remove-Item -Recurse -Force "build" }

# Ensure dependencies (skip pyinstaller — it's already a build dep)
Write-Host "[1/4] Verifying dependencies..." -ForegroundColor Yellow
pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { throw "Dependency install failed" }

# Windows version resource (shown in Task Manager / file Properties)
New-Item -ItemType Directory -Force "build" | Out-Null
$v = ($Version -split '\.') + @('0','0','0')
$vt = "($($v[0]), $($v[1]), $($v[2]), 0)"
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=$vt, prodvers=$vt, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Bolo Contributors'),
      StringStruct('FileDescription', 'Bolo - voice typing for Windows'),
      StringStruct('FileVersion', '$Version'),
      StringStruct('InternalName', 'Bolo'),
      StringStruct('LegalCopyright', 'MIT License - Bolo Contributors'),
      StringStruct('OriginalFilename', 'Bolo.exe'),
      StringStruct('ProductName', 'Bolo'),
      StringStruct('ProductVersion', '$Version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Encoding utf8 "build\version_info.txt"

# Build via spec file (NOT inline flags — keeps config in one place).
# `python -m PyInstaller` instead of `pyinstaller` so it works without the
# Scripts dir being on PATH. Output: dist\Bolo\ (app folder) + dist\bolo-cli.exe
Write-Host "[2/4] Building app from Bolo.spec..." -ForegroundColor Yellow
python -m PyInstaller --noconfirm Bolo.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
Copy-Item "dist\bolo-cli.exe" "dist\$AppName\bolo-cli.exe" -Force

# Portable zip of the app folder
Write-Host "[3/4] Packing portable zip..." -ForegroundColor Yellow
$zip = "dist\$AppName-$Version-portable.zip"
Compress-Archive -Path "dist\$AppName" -DestinationPath $zip -CompressionLevel Optimal -Force

# Installer (Inno Setup 6)
Write-Host "[4/4] Building installer..." -ForegroundColor Yellow
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc /Q "/DAppVersion=$Version" "installer\Bolo.iss"
    if ($LASTEXITCODE -ne 0) { throw "Installer build failed" }
} else {
    Write-Host "  Inno Setup not found - skipping installer (winget install JRSoftware.InnoSetup)" -ForegroundColor Yellow
}

$size = [math]::Round(((Get-ChildItem "dist\$AppName" -Recurse | Measure-Object Length -Sum).Sum) / 1MB, 1)
Write-Host ""
Write-Host "Build complete." -ForegroundColor Green
Write-Host "  App folder : dist\$AppName\$AppName.exe ($size MB)" -ForegroundColor Green
Write-Host "  Portable   : $zip ($([math]::Round((Get-Item $zip).Length / 1MB, 1)) MB)" -ForegroundColor Green
$setup = "dist\BoloSetup-$Version.exe"
if (Test-Path $setup) {
    Write-Host "  Installer  : $setup ($([math]::Round((Get-Item $setup).Length / 1MB, 1)) MB)" -ForegroundColor Green
}
