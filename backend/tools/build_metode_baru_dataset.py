"""
Bangun dataset webgis untuk METODE BARU (drop vs median drop global + cek lintasan setelah drop).

Input  : folder hasil analisis metode baru (dibuat oleh 01_tahap1_... dan 02_tahap2_... di luar repo ini)
         - hasil_piksel_metode_baru_172k.csv.gz  (cell_id, longitude, latitude, ...)
         - kejadian_tahap2_ndvi.csv.gz / kejadian_tahap2_nbr.csv.gz  (satu baris = satu kejadian tahap 1)
Output : backend/data/metode_baru_rambah_hilir_172k.csv.gz

Ringkas metodenya:
  Tahap 1  z = (drop piksel - median drop semua piksel) / (1,4826 x MAD), z <= -3,5 -> kejadian kandidat.
  Tahap 2  selisih = nilai piksel - median nilai global. Titik terendah dicari s.d. 60 hari,
           R = pemulihan 30 hari / kedalaman. R >= 0,5 -> NAIK_LAGI (dibuang),
           selain itu DATAR / MAKIN_TURUN / DATA_KURANG (tetap kandidat rusak).

Kolom output per sel (indeks = ndvi / nbr):
  {i}_mask_kejadian   bitmask tahun (bit 0 = 2019) yang punya kejadian tahap 1 apa pun
  {i}_mask_rusak      bitmask tahun yang punya kejadian lolos tahap 2
  {i}_mask_rusak_d02  sama, tapi hanya kejadian lolos dengan kedalaman >= 0,2
  {i}_kejadian        daftar kejadian "tgl_awal|tgl_bawah|kat|kedalaman|R" dipisah ';'
                      kat: D=DATAR, M=MAKIN_TURUN, K=DATA_KURANG, N=NAIK_LAGI

Pemakaian (butuh pandas, hanya saat membangun data):
  python backend/tools/build_metode_baru_dataset.py "C:/.../METODE_BARU_DROP_VS_MEDIAN_DROP_GLOBAL/data"
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

YEAR0 = 2019
KAT_CODE = {"DATAR": "D", "MAKIN_TURUN": "M", "DATA_KURANG": "K", "NAIK_LAGI": "N"}
LOLOS = {"DATAR", "MAKIN_TURUN", "DATA_KURANG"}
DEPTH_MIN = 0.2
OUT = Path(__file__).resolve().parents[1] / "data" / "metode_baru_rambah_hilir_172k.csv.gz"


def per_index(src: Path, lab: str, cells: pd.Index) -> pd.DataFrame:
    ev = pd.read_csv(src / f"kejadian_tahap2_{lab}.csv.gz",
                     usecols=["cell_id", "tgl_awal", "tgl_bawah", "kat_30h", "depth", "R_30h"])
    ev["bit"] = np.left_shift(1, ev["tgl_awal"].str[:4].astype(int).to_numpy() - YEAR0).astype(np.int64)
    ev["lolos"] = ev["kat_30h"].isin(LOLOS)
    ev["lolos_d02"] = ev["lolos"] & (ev["depth"] >= DEPTH_MIN)

    def bitor(mask_col=None):
        sub = ev if mask_col is None else ev[ev[mask_col]]
        m = sub.groupby("cell_id")["bit"].agg(lambda b: int(np.bitwise_or.reduce(b.to_numpy())))
        return m.reindex(cells, fill_value=0).astype(int)

    r = ev["R_30h"].round(2).astype(str).replace("nan", "")
    ev["txt"] = (ev["tgl_awal"] + "|" + ev["tgl_bawah"].fillna("") + "|" + ev["kat_30h"].map(KAT_CODE)
                 + "|" + ev["depth"].round(3).astype(str) + "|" + r)
    txt = ev.sort_values(["cell_id", "tgl_awal"]).groupby("cell_id")["txt"].agg(";".join)
    out = pd.DataFrame({
        f"{lab}_mask_kejadian": bitor(),
        f"{lab}_mask_rusak": bitor("lolos"),
        f"{lab}_mask_rusak_d02": bitor("lolos_d02"),
        f"{lab}_kejadian": txt.reindex(cells, fill_value=""),
    })
    print(f"[{lab}] kejadian={len(ev):,}  lolos={int(ev['lolos'].sum()):,}  "
          f"piksel rusak={(out[f'{lab}_mask_rusak'] > 0).sum():,}")
    return out


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    src = Path(sys.argv[1])
    pix = pd.read_csv(src / "hasil_piksel_metode_baru_172k.csv.gz", usecols=["cell_id", "longitude", "latitude"])
    cells = pd.Index(pix["cell_id"])
    df = pd.concat([pix.set_index("cell_id"), per_index(src, "ndvi", cells), per_index(src, "nbr", cells)], axis=1)
    df["longitude"] = df["longitude"].round(7)
    df["latitude"] = df["latitude"].round(7)
    df.reset_index().to_csv(OUT, index=False, compression="gzip")
    print(f"tersimpan {OUT} ({OUT.stat().st_size / 1e6:.1f} MB, {len(df):,} sel)")


if __name__ == "__main__":
    main()
