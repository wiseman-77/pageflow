# Builds the PageFlow web installer.
# Run from the project root after packaging\build.ps1:  & .\packaging\build_installer.ps1
#
# 1. Zips dist\PageFlow into release\PageFlow-<version>-win64.zip
# 2. Compiles packaging\installer.iss with that zip's SHA-256 and size
# Upload the zip to a GitHub release tagged v<version>; the setup exe downloads it from there.

param([string]$AppDir = "")

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
if (-not $AppDir) { $AppDir = "$root\dist\PageFlow" }
$version = (Select-String -Path "$root\src\pageflow\__init__.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
$release = "$root\release"
New-Item -ItemType Directory -Force $release | Out-Null
$zip = "$release\PageFlow-$version-win64.zip"
if (Test-Path $zip) { Remove-Item $zip }

& "$root\.venv\Scripts\python.exe" -c @"
import os, sys, zipfile
src, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for d, _, files in os.walk(src):
        for f in files:
            p = os.path.join(d, f)
            z.write(p, os.path.relpath(p, src))
"@ $AppDir $zip

$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $zip).Length
$iscc = "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe"
& $iscc "/DAppVersion=$version" "/DAppZipHash=$hash" "/DAppZipSize=$size" "$root\packaging\installer.iss"
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
Write-Host "Zip:   $zip ($size bytes, sha256 $hash)"
Write-Host "Setup: $release\PageFlow-Setup.exe"
