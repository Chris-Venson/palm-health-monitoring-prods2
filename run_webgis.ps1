# Jalankan webgis (backend FastAPI + frontend Vite) dari folder repo ini.
#   powershell -ExecutionPolicy Bypass -File .\run_webgis.ps1
# Pertama kali: membuat backend\venv dan memasang paket, lalu npm install. Berikutnya langsung jalan.
# Backend di http://localhost:8000, frontend di http://localhost:5173 (terbuka otomatis).
# Tutup jendela "Backend" / "Frontend" untuk mematikan server.

$ErrorActionPreference = "Stop"
$repo = $PSScriptRoot
$backend = Join-Path $repo "backend"
$frontend = Join-Path $repo "frontend"
$venvPy = Join-Path $backend "venv\Scripts\python.exe"

# 1) Python venv backend
if (-not (Test-Path $venvPy)) {
    Write-Host "[1/4] Membuat backend\venv ..." -ForegroundColor Cyan
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { & py -3.11 -m venv (Join-Path $backend "venv") } else { & python -m venv (Join-Path $backend "venv") }
    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -r (Join-Path $backend "requirements.txt")
} else {
    Write-Host "[1/4] backend\venv sudah ada" -ForegroundColor DarkGray
}

# 2) Paket frontend
if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
    Write-Host "[2/4] npm install ..." -ForegroundColor Cyan
    Push-Location $frontend
    npm install
    Pop-Location
} else {
    Write-Host "[2/4] frontend\node_modules sudah ada" -ForegroundColor DarkGray
}

# 3) Cek data & konfigurasi
if (-not (Test-Path (Join-Path $backend ".env"))) {
    Write-Host "      Catatan: backend\.env belum ada. Salin backend\.env.example lalu isi GEE_PROJECT_ID" -ForegroundColor Yellow
    Write-Host "      (tanpa itu hanya citra RGB historis yang tidak muncul)." -ForegroundColor Yellow
}
$tsMissing = Get-ChildItem (Join-Path $backend "data\kesehatan") -Directory -ErrorAction SilentlyContinue |
    Where-Object { -not (Test-Path (Join-Path $_.FullName "ts.bin")) } | ForEach-Object { $_.Name }
if ($tsMissing) {
    Write-Host "      Catatan: grafik per grid belum ada (ts.bin) untuk: $($tsMissing -join ', ')" -ForegroundColor Yellow
}

# 4) Jalankan server di jendela terpisah
Write-Host "[3/4] Menjalankan backend (port 8000) ..." -ForegroundColor Cyan
Start-Process powershell -ArgumentList @(
    "-NoExit", "-Command",
    "`$Host.UI.RawUI.WindowTitle='Backend'; Set-Location '$backend'; & '$venvPy' -m uvicorn main:app --port 8000"
)
Write-Host "[4/4] Menjalankan frontend (port 5173) ..." -ForegroundColor Cyan
Start-Process powershell -ArgumentList @(
    "-NoExit", "-Command",
    "`$Host.UI.RawUI.WindowTitle='Frontend'; Set-Location '$frontend'; npm run dev"
)

# Tunggu backend siap (login Earth Engine butuh beberapa detik), lalu buka browser
for ($i = 0; $i -lt 60; $i++) {
    # 127.0.0.1, bukan localhost: Windows PowerShell mencoba IPv6 dulu dan uvicorn hanya mendengar di IPv4
    try { Invoke-WebRequest "http://127.0.0.1:8000/" -UseBasicParsing -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep 1 }
}
Start-Process "http://localhost:5173/"
Write-Host "Webgis jalan: http://localhost:5173/" -ForegroundColor Green
