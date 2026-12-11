<#
  Build an MSIX package of Bolo for the Microsoft Store.

    powershell -ExecutionPolicy Bypass -File packaging\msix\build_msix.ps1 `
        -IdentityName "<from Partner Center>" -Publisher "CN=<from Partner Center>" `
        -PublisherDisplayName "<from Partner Center>"

  Needs: a finished build (build.ps1 -> dist\Bolo\ and dist\bolo-cli.exe) and the
  Windows 10/11 SDK (makeappx.exe). Output: dist\Bolo-<version>.msix (unsigned).

  The Store signs the package when you submit it, so no code-signing certificate
  is needed. To install it on this PC before submitting, sign it with a
  self-made test certificate (see packaging\README.md).
#>
param(
    [string]$IdentityName = "SSDevStudio.Bolo",
    [string]$Publisher = "CN=SSDevStudio",
    [string]$PublisherDisplayName = "Bolo Contributors",
    [string]$Version = ""
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$dist = Join-Path $root "dist"
if (-not $Version) {
    $Version = (& python -c "import sys; sys.path.insert(0, r'$root'); from src import config; print(config.VERSION)").Trim()
}
$parts = $Version.Split(".")
while ($parts.Count -lt 3) { $parts += "0" }
$msixVersion = "{0}.{1}.{2}.0" -f $parts[0], $parts[1], $parts[2]   # the Store requires the 4th part = 0

if (-not (Test-Path (Join-Path $dist "Bolo\Bolo.exe"))) { throw "dist\Bolo\Bolo.exe not found - run build.ps1 first" }
if (-not (Test-Path (Join-Path $dist "bolo-cli.exe"))) { throw "dist\bolo-cli.exe not found - run build.ps1 first" }

$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $makeappx) { throw "makeappx.exe not found - install the Windows SDK" }

$stage = Join-Path $dist "msix-stage"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null
Write-Host "Staging $Version ($msixVersion)..."
Copy-Item (Join-Path $dist "Bolo") (Join-Path $stage "Bolo") -Recurse
Copy-Item (Join-Path $dist "bolo-cli.exe") $stage

# Tile and Store logos from the app icon
New-Item -ItemType Directory -Force (Join-Path $stage "Assets") | Out-Null
& python (Join-Path $PSScriptRoot "make_assets.py") (Join-Path $root "src\icon.ico") (Join-Path $stage "Assets")
if ($LASTEXITCODE -ne 0) { throw "make_assets.py failed" }

$manifest = Get-Content (Join-Path $PSScriptRoot "AppxManifest.xml.in") -Raw -Encoding UTF8
$manifest = $manifest.Replace("@IDENTITY_NAME@", $IdentityName).Replace("@PUBLISHER@", $Publisher)
$manifest = $manifest.Replace("@PUBLISHER_DISPLAY@", $PublisherDisplayName).Replace("@VERSION@", $msixVersion)
[IO.File]::WriteAllText((Join-Path $stage "AppxManifest.xml"), $manifest, (New-Object Text.UTF8Encoding $false))

$out = Join-Path $dist "Bolo-$Version.msix"
if (Test-Path $out) { Remove-Item $out -Force }
& $makeappx.FullName pack /d $stage /p $out /o
if ($LASTEXITCODE -ne 0) { throw "makeappx failed ($LASTEXITCODE)" }
Remove-Item $stage -Recurse -Force
Write-Host "Built $out"
