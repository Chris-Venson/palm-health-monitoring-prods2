"""
Rakit GeoTIFF final di hasil_2025_v2/: band 2018-2024 disalin apa adanya dari raster sumber
(hasil/ untuk 15 kecamatan, file acuan untuk Rambah Hilir), band sawit_2025 diganti kandidat
metode terpilih, sawit_year_count dihitung ulang. Format sama (uint8, nodata 255, LZW, tile 256).

  python v2/tulis_hasil.py --metode b2
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib2025 as L  # noqa: E402
sp = L.sp

OUT = L.BASE / "hasil_2025_v2"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--metode", required=True)
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    ringkas = []
    for name in L.KECAMATAN:
        data, grid, inside, _ = L.read_source(name)
        cand = np.load(L.KANDIDAT / args.metode / f"{L.slug(name)}.npy")
        assert cand.shape == data.shape[1:], (name, cand.shape, data.shape)
        old25 = data[7].copy()
        new25 = cand.copy()
        if name == "Rambah Hilir":
            # konvensi file acuan: di luar poligon semua band = 0 -> pertahankan nilai acuan di luar poligon
            new25[~inside] = old25[~inside]
        annual = data[:8].copy()
        annual[7] = new25
        # piksel nodata 2025 lama vs baru (harus sama)
        nd_old, nd_new = int((old25 == 255).sum()), int((new25 == 255).sum())
        nd_diff = int(((old25 == 255) != (new25 == 255)).sum())
        out = sp.add_year_count(annual)
        assert np.array_equal(out[:7], data[:7])
        path = OUT / f"sawit_combined_{L.slug(name)}_2018_2025.tif"
        sp.write_geotiff(path, out, grid)
        m = inside & (data[6] != 255) & (new25 != 255)
        rec = {"kecamatan": name, "file": path.name, "crs": grid["crs"],
               "pct2024": round(100 * float((data[6][m] == 1).mean()), 2),
               "pct2025_lama": round(100 * float((old25[m & (old25 != 255)] == 1).mean()), 2),
               "pct2025_baru": round(100 * float((new25[m] == 1).mean()), 2),
               "nodata2025_lama": nd_old, "nodata2025_baru": nd_new, "nodata_beda": nd_diff,
               "MB": round(path.stat().st_size / 1e6, 2)}
        ringkas.append(rec)
        print(rec, flush=True)
    json.dump({"metode": args.metode, "file": ringkas}, open(L.BASE / "log" / "v2_ringkasan_hasil.json", "w"), indent=1)


if __name__ == "__main__":
    main()
