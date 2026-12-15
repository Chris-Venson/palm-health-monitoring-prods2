"""
Bangun data kesehatan sawit (metode baru) satu kecamatan untuk webgis.

Output di backend/data/kesehatan/<slug>/
  grid.npz      cell_id, longitude, latitude + bitmask tahun (bit 0 = 2019) per indeks:
                {ndvi,nbr}_kejadian (ada kejadian tahap 1), {ndvi,nbr}_rusak (lolos tahap 2),
                {ndvi,nbr}_rusak_d02 (lolos tahap 2 dan kedalaman >= 0,2)       -> ikut git
  ts.bin        deret waktu SG/observasi/flag NDVI & NBR per grid, blok zlib       -> TIDAK ikut git (besar)
  ts_meta.npz   offset blok, tanggal, median level global, median drop & skala MAD, populasi aktif

Input
  --sg-dir       folder berisi <prefix>_{ndvi,nbr}_sg_5hari.npz, <prefix>_{ndvi,nbr}_raw_5hari.npz,
                 <prefix>_source_flag.npz, <prefix>_meta.csv (atau rambah_hilir_172k_meta.csv), periode_info_5hari.csv
  --baru-dir     folder berisi median_drop_global_per_langkah.csv, kejadian_tahap2_{ndvi,nbr}.csv.gz,
                 dan file hasil piksel (--hasil-piksel)
Contoh
  Rambah Hilir:
    python backend/tools/build_kesehatan_dataset.py rambah_hilir --prefix rambah_hilir_172k
      --sg-dir ".../METODE_DOSEN_5HARI_GAPFILL10_SG_MEDIAN/data"
      --baru-dir ".../METODE_BARU_DROP_VS_MEDIAN_DROP_GLOBAL/data" --hasil-piksel hasil_piksel_metode_baru_172k.csv.gz
  Kecamatan lain (hasil EKSTRAKSI_KESEHATAN_KECAMATAN):
    python backend/tools/build_kesehatan_dataset.py ujung_batu --prefix ujung_batu
      --sg-dir ".../EKSTRAKSI_KESEHATAN_KECAMATAN/data/ujung_batu" --baru-dir ".../EKSTRAKSI_KESEHATAN_KECAMATAN/data/ujung_batu"
"""
import argparse
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

YEAR0 = 2019
LOLOS = {"DATAR", "MAKIN_TURUN", "DATA_KURANG"}
DEPTH_MIN = 0.2
CHUNK = 256
OUT_ROOT = Path(__file__).resolve().parents[1] / "data" / "kesehatan"


def year_masks(ev: pd.DataFrame, rows: np.ndarray, n: int) -> dict[str, np.ndarray]:
    bit = np.left_shift(1, ev["tgl_awal"].str[:4].astype(int).to_numpy() - YEAR0).astype(np.uint8)
    lolos = ev["kat_30h"].isin(LOLOS).to_numpy()
    d02 = lolos & (ev["depth"].to_numpy() >= DEPTH_MIN)
    out = {}
    for name, sel in (("kejadian", np.ones(len(ev), bool)), ("rusak", lolos), ("rusak_d02", d02)):
        m = np.zeros(n, np.uint8)
        np.bitwise_or.at(m, rows[sel], bit[sel])
        out[name] = m
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--sg-dir", required=True, type=Path)
    ap.add_argument("--baru-dir", required=True, type=Path)
    ap.add_argument("--hasil-piksel", default="hasil_piksel_metode_baru.csv.gz")
    a = ap.parse_args()
    t0 = time.perf_counter()
    out = OUT_ROOT / a.slug
    out.mkdir(parents=True, exist_ok=True)

    pix = pd.read_csv(a.baru_dir / a.hasil_piksel, usecols=["cell_id", "longitude", "latitude"])
    meta_csv = a.sg_dir / f"{a.prefix}_meta.csv"
    meta = pd.read_csv(meta_csv, usecols=["cell_id"])
    if not np.array_equal(meta["cell_id"].to_numpy(), pix["cell_id"].to_numpy()):
        raise SystemExit("Urutan cell_id deret waktu dan hasil piksel berbeda")
    n = len(pix)
    row_of = pd.Series(np.arange(n), index=pix["cell_id"])

    grid = {
        "cell_id": pix["cell_id"].to_numpy().astype("U24"),
        "longitude": pix["longitude"].to_numpy(np.float64),
        "latitude": pix["latitude"].to_numpy(np.float64),
    }
    for ix in ("ndvi", "nbr"):
        ev = pd.read_csv(a.baru_dir / f"kejadian_tahap2_{ix}.csv.gz", usecols=["cell_id", "tgl_awal", "kat_30h", "depth"])
        rows = row_of.loc[ev["cell_id"]].to_numpy()
        for k, m in year_masks(ev, rows, n).items():
            grid[f"{ix}_{k}"] = m
        print(f"[{ix}] {len(ev):,} kejadian, {(grid[f'{ix}_rusak'] > 0).mean() * 100:.1f}% grid rusak (kumulatif)")
    np.savez_compressed(out / "grid.npz", **grid)

    # deret waktu
    sg = {k: np.load(a.sg_dir / f"{a.prefix}_{k}_sg_5hari.npz")["data"] for k in ("ndvi", "nbr")}
    raw = {k: np.load(a.sg_dir / f"{a.prefix}_{k}_raw_5hari.npz")["data"] for k in ("ndvi", "nbr")}
    flags = np.load(a.sg_dir / f"{a.prefix}_source_flag.npz")
    flg = {"ndvi": flags["ndvi_flag"], "nbr": flags["nbr_flag"]}
    pinfo = pd.read_csv(a.sg_dir / "periode_info_5hari.csv")
    glob = pd.read_csv(a.baru_dir / "median_drop_global_per_langkah.csv")
    n_t = sg["ndvi"].shape[1]
    lvl = {k: np.median(sg[k].astype(np.float32) / 10000.0, axis=0) for k in ("ndvi", "nbr")}

    offsets = [0]
    with open(out / "ts.bin", "wb") as fh:
        for r0 in range(0, n, CHUNK):
            r1 = min(r0 + CHUNK, n)
            parts = [np.diff(sg[k][r0:r1].astype(np.int32), axis=1, prepend=0).astype(np.int16).tobytes() for k in ("ndvi", "nbr")]
            parts += [np.ascontiguousarray(raw[k][r0:r1]).tobytes() for k in ("ndvi", "nbr")]
            parts += [np.ascontiguousarray(flg[k][r0:r1]).tobytes() for k in ("ndvi", "nbr")]
            data = zlib.compress(b"".join(parts), 6)
            fh.write(data)
            offsets.append(offsets[-1] + len(data))
    np.savez_compressed(
        out / "ts_meta.npz",
        offsets=np.asarray(offsets, dtype=np.int64), chunk=np.int64(CHUNK), n_cells=np.int64(n), n_t=np.int64(n_t),
        dates=pinfo["tanggal_pusat"].to_numpy().astype("U10"), active=pinfo["pop_active_5hari"].to_numpy(bool),
        lvl_ndvi=lvl["ndvi"].astype(np.float32), lvl_nbr=lvl["nbr"].astype(np.float32),
        med_ndvi=glob["ndvi_median_drop_global"].to_numpy(np.float32), scale_ndvi=glob["ndvi_skala_mad"].to_numpy(np.float32),
        med_nbr=glob["nbr_median_drop_global"].to_numpy(np.float32), scale_nbr=glob["nbr_skala_mad"].to_numpy(np.float32),
        cell_id=grid["cell_id"],
    )
    sz = sum(p.stat().st_size for p in out.iterdir()) / 1e6
    print(f"tersimpan {out} ({n:,} grid, {sz:.0f} MB, {time.perf_counter() - t0:.0f}s)")


if __name__ == "__main__":
    main()
