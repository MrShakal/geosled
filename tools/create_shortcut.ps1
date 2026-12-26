# Creates the desktop and Start Menu shortcuts for GeoSled.
$ErrorActionPreference = 'Stop'
$appDir = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $appDir '..\..\osint\.venv\Scripts\pythonw.exe'
$startPy = Join-Path $appDir 'start.py'
$icon = Join-Path $appDir 'static\img\favicon.ico'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "pythonw.exe not found: $pythonw" }
if (-not (Test-Path -LiteralPath $startPy)) { throw "start.py not found: $startPy" }
if (-not (Test-Path -LiteralPath $icon)) { throw "icon not found: $icon" }

$shell = New-Object -ComObject WScript.Shell
$targets = @(
  (Join-Path ([Environment]::GetFolderPath('Desktop')) 'ГеоСлед.lnk'),
  (Join-Path ([Environment]::GetFolderPath('Programs')) 'ГеоСлед.lnk')
)
foreach ($target in $targets) {
  $shortcut = $shell.CreateShortcut($target)
  $shortcut.TargetPath = (Resolve-Path -LiteralPath $pythonw).Path
  $shortcut.Arguments = '"' + (Resolve-Path -LiteralPath $startPy).Path + '"'
  $shortcut.WorkingDirectory = (Resolve-Path -LiteralPath $appDir).Path
  $shortcut.IconLocation = (Resolve-Path -LiteralPath $icon).Path + ',0'
  $shortcut.Description = 'ГеоСлед — узнать место и дату по фото'
  $shortcut.WindowStyle = 7
  $shortcut.Save()
  Write-Output "Shortcut: $target"
}
