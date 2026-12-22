# Starts the laptop meter now and at every Windows sign-in. No admin rights needed.
# Remove it again with: .\scripts\install-laptop-meter.ps1 -Remove
param([switch]$Remove)

$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'laptop_meter.py'
$output = Join-Path (Split-Path $PSScriptRoot -Parent) 'data\laptop-meter.json'
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Odysseus laptop meter.lnk'

Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($script) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

if ($Remove) {
    Remove-Item $shortcutPath, $output -ErrorAction SilentlyContinue
    Write-Host 'Laptop meter removed.'
    exit 0
}

$python = (& python -c 'import sys; print(sys.executable)').Trim()
$pythonw = Join-Path (Split-Path $python -Parent) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "pythonw.exe not found next to $python" }

& $python $script --once
if ($LASTEXITCODE -ne 0) { throw 'The laptop meter could not measure this PC.' }

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "`"$script`""
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Save()
Start-Process $pythonw -ArgumentList "`"$script`"" -WorkingDirectory $PSScriptRoot

Write-Host "Laptop meter is running. It writes to $output"
