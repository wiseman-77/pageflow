# Rebuilds dist\PageFlow\PageFlow.exe. Close PageFlow first (the exe is locked while running).
# Run from the project root:  & .\packaging\build.ps1

$root = Split-Path $PSScriptRoot
Set-Location $root
& "$root\.venv\Scripts\python.exe" -m PyInstaller "$root\packaging\PageFlow.spec" --noconfirm --distpath "$root\dist" --workpath "$root\build"
