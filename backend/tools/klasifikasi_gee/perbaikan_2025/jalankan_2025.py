"""
Hitung band sawit_2025 kandidat untuk satu metode (a / b1 / b2 / base) dan simpan sebagai .npy di
v2/kandidat/<metode>/<slug>.npy pada grid raster sumber (hasil/ atau file acuan Rambah Hilir).

  python v2/jalankan_2025.py --metode b2 [--kecamatan "Kabun" ...]
"""
import argparse
import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib2025 as L  # noqa: E402
sp = L.sp
ee = L.ee


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--metode", required=True, choices=["base", "a", "b1", "b2"])
    ap.add_argument("--kecamatan", nargs="+", default=L.KECAMATAN)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    L.init_retry()
    if args.metode == "a":
        clf_tn, clf_sh, _ = L.train_classifiers_year(2025)
    else:
        clf_tn, clf_sh, _ = sp.train_classifiers()
    out_dir = L.KANDIDAT / args.metode
    out_dir.mkdir(parents=True, exist_ok=True)

    for name in args.kecamatan:
        s = L.slug(name)
        out = out_dir / f"{s}.npy"
        if out.exists():
            log(f"{name}: sudah ada, lewati")
            continue
        t0 = time.time()
        try:
            log(f"=== {args.metode} | {name} ===")
            roi, _ = sp.get_roi(name)
            _, grid, _, _ = L.read_source(name)
            f25, n25 = L.features_year(roi, 2025)
            meta = {"kecamatan": name, "metode": args.metode, "grid": grid}
            if args.metode in ("b1", "b2"):
                mode = "semua" if args.metode == "b1" else "stabil"
                pts, info = L.sample_points(name, mode)
                meta["sampel"] = info
                smp = L.fetch_feature_samples(roi, pts)
                mp = L.build_mapping(smp)
                meta["mapping"] = mp
                log(f"  sampel {info}; median fitur 24 vs 25: " +
                    ", ".join(f"{b} {mp[b]['med24']:.3f}/{mp[b]['med25']:.3f}" for b in sp.PREDICTION_BANDS))
                f25 = L.apply_mapping(f25, mp)
            img = L.classify_features(f25, roi, clf_tn, clf_sh, n25)
            cache = L.BASE / "cache" / f"v2_{args.metode}" / f"{s}_{grid['crs'].replace(':', '')}_512"
            arr = sp.download_stack(img, ["sawit_2025"], grid, cache, tile=512, workers=args.workers, log=log)[0]
            np.save(out, arr)
            json.dump(meta, open(out_dir / f"{s}.json", "w"), indent=1)
            v = arr[arr != 255]
            log(f"  OK {name}: % sawit 2025 = {100 * (v == 1).mean():.2f} ({(time.time() - t0) / 60:.1f} menit)")
        except Exception as e:  # noqa
            log(f"  GAGAL {name}: {e}")
            traceback.print_exc()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    main()
