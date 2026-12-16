"""
Jalankan webgis Palm Health Monitoring di perangkat mana pun (Windows / macOS / Linux).

    python run_webgis.py

Yang dibutuhkan di perangkat: Python 3.10+ dan Node.js 18+ (npm). Skrip ini:
  1. membuat backend/venv dan memasang paket backend (sekali saja),
  2. menjalankan npm install di frontend (sekali saja),
  3. mengunduh data grafik per grid (ts.bin) dari GitHub Release kalau belum ada,
  4. menjalankan backend (port 8000) dan frontend (port 5173), lalu membuka browser.
Tekan Ctrl+C untuk mematikan keduanya.

Pilihan:
  --tanpa-unduh        lewati langkah 3 (peta tetap jalan, grafik per grid butuh data itu)
  --backend-port N     default 8000
  --frontend-port N    default 5173
  --tanpa-browser      jangan buka browser otomatis
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
VENV = BACKEND / "venv"
VENV_PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def step(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def run(cmd: list, **kw) -> None:
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def ensure_backend() -> None:
    if not VENV_PY.exists():
        step("Membuat backend/venv dan memasang paket backend (sekali saja)")
        run([sys.executable, "-m", "venv", VENV])
        run([VENV_PY, "-m", "pip", "install", "--upgrade", "pip"])
        run([VENV_PY, "-m", "pip", "install", "-r", BACKEND / "requirements.txt"])
    else:
        step("backend/venv sudah ada")


def ensure_frontend(npm: str) -> None:
    if not (FRONTEND / "node_modules").exists():
        step("npm install di frontend (sekali saja)")
        run([npm, "ci" if (FRONTEND / "package-lock.json").exists() else "install"], cwd=FRONTEND)
    else:
        step("frontend/node_modules sudah ada")


def wait_http(url: str, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(1)
    return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tanpa-unduh", action="store_true")
    ap.add_argument("--backend-port", type=int, default=8000)
    ap.add_argument("--frontend-port", type=int, default=5173)
    ap.add_argument("--tanpa-browser", action="store_true")
    a = ap.parse_args()

    if sys.version_info < (3, 10):
        sys.exit("Butuh Python 3.10 atau lebih baru.")
    npm = shutil.which("npm")
    if npm is None:
        sys.exit("npm tidak ditemukan. Pasang Node.js 18+ dari https://nodejs.org lalu jalankan lagi.")

    ensure_backend()
    ensure_frontend(npm)

    if not a.tanpa_unduh:
        step("Memeriksa / mengunduh data grafik per grid (GitHub Release)")
        try:
            run([VENV_PY, BACKEND / "tools" / "data_release.py", "download"])
        except subprocess.CalledProcessError:
            print("    Unduhan data gagal; peta tetap jalan, grafik per grid mungkin belum tersedia.")

    if not (BACKEND / ".env").exists():
        print("\n    Catatan: backend/.env belum ada (salin dari backend/.env.example dan isi GEE_PROJECT_ID).")
        print("    Tanpa itu semua fitur jalan kecuali citra RGB historis (Earth Engine).")

    api = f"http://localhost:{a.backend_port}"
    step(f"Menjalankan backend {api} dan frontend http://localhost:{a.frontend_port}")
    procs = [
        subprocess.Popen(
            [str(VENV_PY), "-m", "uvicorn", "main:app", "--port", str(a.backend_port)], cwd=BACKEND
        ),
        subprocess.Popen(
            [npm, "run", "dev", "--", "--port", str(a.frontend_port), "--strictPort"],
            cwd=FRONTEND,
            env={**os.environ, "VITE_API_URL": api},
        ),
    ]
    try:
        ok = wait_http(f"http://127.0.0.1:{a.backend_port}/", 120)
        url = f"http://localhost:{a.frontend_port}/"
        print(f"\n==> Webgis siap: {url}" if ok else "\n    Backend belum menjawab, cek pesan error di atas.", flush=True)
        if ok and not a.tanpa_browser:
            webbrowser.open(url)
        print("    Tekan Ctrl+C untuk mematikan.\n", flush=True)
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
