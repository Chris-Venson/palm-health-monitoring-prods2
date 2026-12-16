# Pembungkus Windows untuk run_webgis.py (semua logika ada di sana).
#   powershell -ExecutionPolicy Bypass -File .\run_webgis.ps1
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { & py -3 (Join-Path $PSScriptRoot "run_webgis.py") @args }
else { & python (Join-Path $PSScriptRoot "run_webgis.py") @args }
