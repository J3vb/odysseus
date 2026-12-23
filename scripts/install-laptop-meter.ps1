# Starts Odysseus Companion now and at every Windows sign-in. It measures this PC
# for the meter in Odysseus and shows an icon next to the clock. No admin rights needed.
# After stopping it from the icon, start it again from the Start menu.
# Remove it again with: .\scripts\install-laptop-meter.ps1 -Remove
param([switch]$Remove)

$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'laptop_meter.py'
$output = Join-Path (Split-Path $PSScriptRoot -Parent) 'data\laptop-meter.json'
$startup = [Environment]::GetFolderPath('Startup')
$shortcutPaths = @($startup, [Environment]::GetFolderPath('Programs')) |
    ForEach-Object { Join-Path $_ 'Odysseus Companion.lnk' }
$oldShortcutPath = Join-Path $startup 'Odysseus laptop meter.lnk'

Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($script) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Remove-Item $oldShortcutPath -ErrorAction SilentlyContinue

if ($Remove) {
    Remove-Item ($shortcutPaths + $output) -ErrorAction SilentlyContinue
    Remove-Item 'HKCU:\Software\Classes\AppUserModelId\Odysseus.Companion' -Recurse -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $env:LOCALAPPDATA 'Odysseus\notification-icon.png') -ErrorAction SilentlyContinue
    Write-Host 'Odysseus Companion removed.'
    exit 0
}

$python = (& python -c 'import sys; print(sys.executable)').Trim()
$pythonw = Join-Path (Split-Path $python -Parent) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "pythonw.exe not found next to $python" }

& $python $script --once
if ($LASTEXITCODE -ne 0) { throw 'Odysseus Companion could not measure this PC.' }

foreach ($path in $shortcutPaths) {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = "`"$script`""
    $shortcut.WorkingDirectory = $PSScriptRoot
    $shortcut.Save()
}
Start-Process $pythonw -ArgumentList "`"$script`"" -WorkingDirectory $PSScriptRoot

Write-Host "Odysseus Companion is running. Look for its icon next to the clock."
