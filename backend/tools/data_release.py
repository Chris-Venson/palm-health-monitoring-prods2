"""
Unduh / unggah data deret waktu kesehatan sawit (ts.bin + ts_meta.npz per kecamatan) lewat GitHub Release.

File ts.bin terlalu besar untuk git, jadi disimpan sebagai aset Release (dipecah <= 1 GiB per aset).
Daftar file + hash SHA-256 ada di backend/data/kesehatan/manifest.json (ikut git).

Unduh (tanpa login, hanya pustaka standar Python):
    python backend/tools/data_release.py download            # semua kecamatan di manifest
    python backend/tools/data_release.py download kabun      # kecamatan tertentu
Unggah (butuh GitHub CLI `gh` yang sudah login dan akses tulis ke repo):
    python backend/tools/data_release.py upload              # semua kecamatan yang punya ts.bin
    python backend/tools/data_release.py upload kabun tandun
Setelah upload, commit backend/data/kesehatan/manifest.json.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

KESEHATAN = Path(__file__).resolve().parents[1] / "data" / "kesehatan"
MANIFEST = KESEHATAN / "manifest.json"
DEFAULT_REPO = "Chris-Venson/palm-health-monitoring-prods2"
DEFAULT_TAG = "data-kesehatan"
PART_SIZE = 1024**3  # 1 GiB (batas aset GitHub Release 2 GiB)
FILES = ("ts.bin", "ts_meta.npz")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load_manifest() -> dict:
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {"repo": DEFAULT_REPO, "tag": DEFAULT_TAG, "kecamatan": {}}


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


# ---------------------------------------------------------------- download
def _fetch(url: str, dest: Path, size: int) -> None:
    for attempt in range(1, 6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "palm-health-data"})
            with urllib.request.urlopen(req, timeout=60) as r, dest.open("wb") as f:
                done, t0 = 0, time.time()
                while True:
                    chunk = r.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    rate = done / max(time.time() - t0, 1e-6)
                    print(f"\r      {dest.name}: {human(done)} / {human(size)} ({human(rate)}/s)   ", end="", flush=True)
            print()
            return
        except Exception as exc:  # noqa: BLE001
            print(f"\n      gagal ({exc}), coba lagi {attempt}/5 ...")
            time.sleep(5 * attempt)
    raise SystemExit(f"Gagal mengunduh {url}")


def file_ok(path: Path, info: dict) -> bool:
    return path.exists() and path.stat().st_size == info["size"] and sha256(path) == info["sha256"]


def download(slugs: list[str]) -> None:
    man = load_manifest()
    base = f"https://github.com/{man['repo']}/releases/download/{man['tag']}"
    todo = slugs or sorted(man["kecamatan"])
    if not todo:
        print("manifest.json kosong: belum ada data deret waktu yang diunggah.")
        return
    for slug in todo:
        entry = man["kecamatan"].get(slug)
        if entry is None:
            print(f"[{slug}] tidak ada di manifest, dilewati")
            continue
        folder = KESEHATAN / slug
        folder.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            info = entry[name]
            target = folder / name
            if file_ok(target, info):
                print(f"[{slug}] {name} sudah ada")
                continue
            print(f"[{slug}] mengunduh {name} ({human(info['size'])}) ...")
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                tmp = Path(tmp)
                assembled = tmp / name
                with assembled.open("wb") as out:
                    for part in info["parts"]:
                        pfile = tmp / part["asset"]
                        _fetch(f"{base}/{part['asset']}", pfile, part["size"])
                        if sha256(pfile) != part["sha256"]:
                            raise SystemExit(f"Hash {part['asset']} tidak cocok, unduhan rusak")
                        with pfile.open("rb") as src:
                            shutil.copyfileobj(src, out)
                        pfile.unlink()
                if sha256(assembled) != info["sha256"]:
                    raise SystemExit(f"Hash {slug}/{name} tidak cocok setelah digabung")
                os.replace(assembled, target)
            print(f"[{slug}] {name} siap")


# ---------------------------------------------------------------- upload
def _gh(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True)


def upload(slugs: list[str]) -> None:
    if shutil.which("gh") is None:
        raise SystemExit("GitHub CLI `gh` tidak ditemukan (https://cli.github.com), login dulu: gh auth login")
    man = load_manifest()
    repo, tag = man["repo"], man["tag"]
    if _gh("release", "view", tag, "-R", repo, check=False).returncode != 0:
        print(f"membuat release {tag} di {repo} ...")
        _gh("release", "create", tag, "-R", repo, "--title", "Data deret waktu kesehatan sawit",
            "--notes", "Aset data (ts.bin + ts_meta.npz per kecamatan) untuk panel grafik webgis. "
                       "Diunduh otomatis oleh backend/tools/data_release.py download.")
    todo = slugs or sorted(p.parent.name for p in KESEHATAN.glob("*/ts.bin"))
    for slug in todo:
        folder = KESEHATAN / slug
        entry = {}
        for name in FILES:
            path = folder / name
            if not path.exists():
                raise SystemExit(f"{path} tidak ada")
            old = man["kecamatan"].get(slug, {}).get(name)
            digest = sha256(path)
            if old and old["sha256"] == digest:
                print(f"[{slug}] {name} tidak berubah, dilewati")
                entry[name] = old
                continue
            size = path.stat().st_size
            parts = []
            with tempfile.TemporaryDirectory() as tmp, path.open("rb") as src:
                idx = 0
                while True:
                    data = src.read(PART_SIZE)
                    if not data and idx > 0:
                        break
                    asset = f"{slug}.{name}.part{idx:02d}"
                    pfile = Path(tmp) / asset
                    pfile.write_bytes(data)
                    print(f"[{slug}] mengunggah {asset} ({human(len(data))}) ...")
                    _gh("release", "upload", tag, str(pfile), "-R", repo, "--clobber")
                    parts.append({"asset": asset, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
                    pfile.unlink()
                    idx += 1
                    if not data or len(data) < PART_SIZE:
                        break
            entry[name] = {"size": size, "sha256": digest, "parts": parts}
        man["kecamatan"][slug] = entry
        MANIFEST.write_text(json.dumps(man, indent=2) + "\n", encoding="utf-8")
        print(f"[{slug}] selesai, manifest diperbarui")
    print("Jangan lupa commit backend/data/kesehatan/manifest.json")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("aksi", choices=["download", "upload"])
    ap.add_argument("kecamatan", nargs="*", help="slug kecamatan (kosong = semua)")
    a = ap.parse_args()
    (download if a.aksi == "download" else upload)(a.kecamatan)


if __name__ == "__main__":
    sys.exit(main())
