# Creates Desktop and Start menu shortcuts for the built PageFlow.exe.
# Run from anywhere:  & .\packaging\install_shortcuts.ps1

$exe = Join-Path $PSScriptRoot "..\dist\PageFlow\PageFlow.exe" | Resolve-Path
$workDir = Split-Path $exe
$shell = New-Object -ComObject WScript.Shell

$targets = @(
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "PageFlow.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "PageFlow.lnk")
)

foreach ($path in $targets) {
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = "$exe"
    $lnk.WorkingDirectory = "$workDir"
    $lnk.IconLocation = "$exe,0"
    $lnk.Description = "PageFlow voice dictation"
    $lnk.Save()
    Write-Output "Created $path"
}

# If "Start with Windows" is on, point it at this exe (needed after moving the folder).
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Get-ItemProperty $runKey -Name PageFlow -ErrorAction SilentlyContinue) {
    Set-ItemProperty $runKey -Name PageFlow -Value "`"$exe`" --background"
    Write-Output "Updated startup entry to $exe"
} else {
    Write-Output "Startup entry: not enabled"
}
