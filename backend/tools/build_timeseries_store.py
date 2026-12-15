"""
Bangun penyimpanan deret waktu per grid untuk panel grafik di webgis.

Input
  sg_dir    : folder data METODE_DOSEN_5HARI_GAPFILL10_SG_MEDIAN/data
              - rambah_hilir_172k_{ndvi,nbr}_sg_5hari.npz   (int16 x10000, 172.294 x 511)
              - rambah_hilir_172k_{ndvi,nbr}_raw_5hari.npz  (int16 x10000, nodata -32768)
              - rambah_hilir_172k_source_flag.npz           (0 = kosong, 1 = observasi, 2 = gap-fill)
              - periode_info_5hari.csv, rambah_hilir_172k_meta.csv
  baru_dir  : folder data METODE_BARU_DROP_VS_MEDIAN_DROP_GLOBAL/data
              - median_drop_global_per_langkah.csv (median drop & skala MAD per langkah)

Output (backend/data/timeseries/, TIDAK ikut ke git karena besar)
  rambah_hilir_ts.bin       blok zlib per 256 baris: SG NDVI/NBR (delta int16), raw NDVI/NBR (int16), flag NDVI/NBR (uint8)
  rambah_hilir_ts_meta.npz  offset blok, tanggal, median level global, median drop & skala, populasi aktif, cell_id

Pemakaian:
  python backend/tools/build_timeseries_store.py "<...>/METODE_DOSEN_5HARI_GAPFILL10_SG_MEDIAN/data" "<...>/METODE_BARU_DROP_VS_MEDIAN_DROP_GLOBAL/data"
"""
import sys
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

CHUNK = 256
OUT_DIR = Path(__file__).resolve().parents[1] / "data" / "timeseries"


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sg_dir, baru_dir = Path(sys.argv[1]), Path(sys.argv[2])
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    sg = {k: np.load(sg_dir / f"rambah_hilir_172k_{k}_sg_5hari.npz")["data"] for k in ("ndvi", "nbr")}
    raw = {k: np.load(sg_dir / f"rambah_hilir_172k_{k}_raw_5hari.npz")["data"] for k in ("ndvi", "nbr")}
    flags = np.load(sg_dir / "rambah_hilir_172k_source_flag.npz")
    flg = {"ndvi": flags["ndvi_flag"], "nbr": flags["nbr_flag"]}
    pinfo = pd.read_csv(sg_dir / "periode_info_5hari.csv")
    meta = pd.read_csv(sg_dir / "rambah_hilir_172k_meta.csv", usecols=["cell_id"])
    glob = pd.read_csv(baru_dir / "median_drop_global_per_langkah.csv")
    n_cells, n_t = sg["ndvi"].shape
    print(f"dibaca {n_cells:,} grid x {n_t} tanggal ({time.perf_counter() - t0:.0f}s)")

    # median level global per tanggal (sama dengan np.nanmedian(X, axis=0) di skrip tahap 2)
    lvl = {k: np.median(sg[k].astype(np.float32) / 10000.0, axis=0) for k in ("ndvi", "nbr")}

    offsets = [0]
    with open(OUT_DIR / "rambah_hilir_ts.bin", "wb") as fh:
        for r0 in range(0, n_cells, CHUNK):
            r1 = min(r0 + CHUNK, n_cells)
            parts = []
            for k in ("ndvi", "nbr"):
                block = sg[k][r0:r1].astype(np.int32)
                delta = np.diff(block, axis=1, prepend=0).astype(np.int16)  # SG halus -> delta kecil -> kompresi bagus
                parts.append(delta.tobytes())
            for k in ("ndvi", "nbr"):
                parts.append(np.ascontiguousarray(raw[k][r0:r1]).tobytes())
            for k in ("ndvi", "nbr"):
                parts.append(np.ascontiguousarray(flg[k][r0:r1]).tobytes())
            data = zlib.compress(b"".join(parts), 6)
            fh.write(data)
            offsets.append(offsets[-1] + len(data))

    np.savez_compressed(
        OUT_DIR / "rambah_hilir_ts_meta.npz",
        offsets=np.asarray(offsets, dtype=np.int64),
        chunk=np.int64(CHUNK),
        n_cells=np.int64(n_cells),
        n_t=np.int64(n_t),
        dates=pinfo["tanggal_pusat"].to_numpy().astype("U10"),
        active=pinfo["pop_active_5hari"].to_numpy(bool),
        lvl_ndvi=lvl["ndvi"].astype(np.float32),
        lvl_nbr=lvl["nbr"].astype(np.float32),
        med_ndvi=glob["ndvi_median_drop_global"].to_numpy(np.float32),
        scale_ndvi=glob["ndvi_skala_mad"].to_numpy(np.float32),
        med_nbr=glob["nbr_median_drop_global"].to_numpy(np.float32),
        scale_nbr=glob["nbr_skala_mad"].to_numpy(np.float32),
        cell_id=meta["cell_id"].to_numpy().astype("U16"),
    )
    size = (OUT_DIR / "rambah_hilir_ts.bin").stat().st_size / 1e6
    print(f"tersimpan {OUT_DIR} ({size:.0f} MB, {len(offsets) - 1} blok, {time.perf_counter() - t0:.0f}s)")


if __name__ == "__main__":
    main()
