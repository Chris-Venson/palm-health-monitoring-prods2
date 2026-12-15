"""
Driver ekspor GeoTIFF sawit_combined_<kecamatan>_2018_2025.tif.

Contoh:
  python jalankan.py --kecamatan "Rambah Hilir" --grid-from <acuan.tif> --out-dir hasil/validasi
  python jalankan.py --kecamatan "Bangun Purba" "Kabun" --crs EPSG:32647
"""
import argparse
import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np

import sawit_pipeline as sp

BASE = Path(__file__).resolve().parent


def slug(name):
    return name.strip().lower().replace(" ", "_")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kecamatan", nargs="+", required=True, help="nama NAME_3 di GADM")
    ap.add_argument("--crs", default="EPSG:32647")
    ap.add_argument("--grid-from", default=None, help="pakai grid (crs/transform/ukuran) dari GeoTIFF ini")
    ap.add_argument("--out-dir", default=str(BASE / "hasil"))
    ap.add_argument("--tile", type=int, default=512)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = BASE / "log" / "ringkasan.jsonl"

    def log(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    sp.init()
    clf_tn, clf_sh, _ = sp.train_classifiers()
    bands = [f"sawit_{y}" for y in sp.YEARS]

    for name in args.kecamatan:
        t0 = time.time()
        out_path = out_dir / f"sawit_combined_{slug(name)}_2018_2025.tif"
        rec = {"kecamatan": name, "file": str(out_path)}
        try:
            log(f"=== {name} ===")
            roi, fc = sp.get_roi(name)
            n = fc.size().getInfo()
            if n == 0:
                raise RuntimeError("kecamatan tidak ditemukan di GADM")
            sc = sp.scene_counts(roi)
            rec["scene_counts"] = sc
            log(f"  scene per tahun: {sc}")

            if args.grid_from:
                import rasterio
                with rasterio.open(args.grid_from) as d:
                    grid = {"crs": d.crs.to_string(), "x0": d.transform.c, "y1": d.transform.f,
                            "width": d.width, "height": d.height}
            else:
                grid = sp.grid_for_roi(roi, args.crs)
            rec["grid"] = grid
            log(f"  grid: {grid}")

            img = sp.build_annual_stack(roi, clf_tn, clf_sh)
            cache = BASE / "cache" / f"{slug(name)}_{grid['crs'].replace(':', '')}_{args.tile}"
            annual = sp.download_stack(img, bands, grid, cache, tile=args.tile, workers=args.workers, log=log)
            data = sp.add_year_count(annual)
            sp.write_geotiff(out_path, data, grid)

            stats = {}
            for i, b in enumerate(bands):
                v = data[i][data[i] != 255]
                stats[b] = round(100.0 * float((v == 1).mean()), 2) if v.size else None
            rec["pct_sawit"] = stats
            rec["valid_px_2025"] = int((data[7] != 255).sum())
            rec["status"] = "OK"
            rec["menit"] = round((time.time() - t0) / 60, 1)
            log(f"  OK -> {out_path} ({out_path.stat().st_size/1e6:.2f} MB), % sawit: {stats}")
        except Exception as e:  # noqa
            rec["status"] = "GAGAL"
            rec["error"] = f"{type(e).__name__}: {e}"
            log(f"  GAGAL {name}: {e}")
            traceback.print_exc()
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
