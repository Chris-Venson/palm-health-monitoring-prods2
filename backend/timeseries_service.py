"""Deret waktu & statistik per grid (30 m) untuk panel grafik di webgis.

Data dibangun oleh tools/build_timeseries_store.py (tidak ikut ke git karena besar).
Perhitungan tahap 1 dan tahap 2 di sini sama dengan skrip analisis metode baru:
  tahap 1  drop D = X(t+1) - X(t); z = (D - median drop global) / skala MAD; z <= -3,5 -> kandidat,
           hanya langkah yang didukung observasi (flag > 0) dan populasi aktif; langkah berurutan digabung.
  tahap 2  selisih G = X - median level global; selisih sebelum = rata-rata 6 tanggal sampai awal kejadian;
           titik terendah dicari s.d. 12 langkah (60 hari) setelah kejadian; kedalaman = G_pre - G_bawah;
           R = (G 30 hari setelah titik terendah - G_bawah) / max(kedalaman, 0,02).
"""
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

DATA_DIR = Path(__file__).resolve().parent / "data" / "timeseries"
STORE_FILES = {
    "Rambah Hilir": (DATA_DIR / "rambah_hilir_ts.bin", DATA_DIR / "rambah_hilir_ts_meta.npz"),
}

Z_MAIN = -3.5
PRE_N = 6
SEARCH = 12
H_MAIN = 6
R_NAIK = 0.5
MIN_DEPTH = 0.02
RAW_NODATA = -32768
INDICES = ("ndvi", "nbr")


def _r(x: float | None, nd: int = 4) -> float | None:
    if x is None or not np.isfinite(x):
        return None
    return round(float(x), nd)


def _segments(mask: np.ndarray) -> list[tuple[int, int]]:
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    br = np.flatnonzero(np.diff(idx) > 1)
    starts = np.r_[idx[0], idx[br + 1]]
    ends = np.r_[idx[br], idx[-1]]
    return list(zip(starts.tolist(), ends.tolist()))


class TimeSeriesStore:
    def __init__(self, bin_path: Path, meta_path: Path):
        self.bin_path = bin_path
        m = np.load(meta_path)
        self.offsets = m["offsets"]
        self.chunk = int(m["chunk"])
        self.n_cells = int(m["n_cells"])
        self.n_t = int(m["n_t"])
        self.dates = [str(d) for d in m["dates"]]
        self.active = m["active"].astype(bool)
        self.lvl = {k: m[f"lvl_{k}"].astype(np.float64) for k in INDICES}
        self.med = {k: m[f"med_{k}"].astype(np.float64) for k in INDICES}
        self.scale = {k: m[f"scale_{k}"].astype(np.float64) for k in INDICES}
        self.cell_id = m["cell_id"]
        self._read_chunk = lru_cache(maxsize=32)(self._read_chunk_uncached)

    def _read_chunk_uncached(self, c: int) -> dict[str, np.ndarray]:
        with self.bin_path.open("rb") as fh:
            fh.seek(int(self.offsets[c]))
            buf = zlib.decompress(fh.read(int(self.offsets[c + 1] - self.offsets[c])))
        n = min(self.chunk, self.n_cells - c * self.chunk)
        size16 = n * self.n_t * 2
        size8 = n * self.n_t
        out: dict[str, np.ndarray] = {}
        pos = 0
        for k in INDICES:
            delta = np.frombuffer(buf, np.int16, n * self.n_t, pos).reshape(n, self.n_t)
            out[f"sg_{k}"] = np.cumsum(delta.astype(np.int32), axis=1)
            pos += size16
        for k in INDICES:
            out[f"raw_{k}"] = np.frombuffer(buf, np.int16, n * self.n_t, pos).reshape(n, self.n_t)
            pos += size16
        for k in INDICES:
            out[f"flag_{k}"] = np.frombuffer(buf, np.uint8, n * self.n_t, pos).reshape(n, self.n_t)
            pos += size8
        return out

    def row(self, idx: int) -> dict[str, np.ndarray]:
        c, r = divmod(idx, self.chunk)
        chunk = self._read_chunk(c)
        return {k: v[r] for k, v in chunk.items()}

    def analyse(self, idx: int) -> dict[str, Any]:
        data = self.row(idx)
        result: dict[str, Any] = {"cellId": str(self.cell_id[idx]), "dates": self.dates}
        for k in INDICES:
            result[k] = self._analyse_index(
                data[f"sg_{k}"] / 10000.0, data[f"raw_{k}"], data[f"flag_{k}"], k
            )
        return result

    def _analyse_index(self, X: np.ndarray, raw16: np.ndarray, flg: np.ndarray, k: str) -> dict[str, Any]:
        n_t = self.n_t
        lvl = self.lvl[k]
        G = X - lvl
        raw = np.where((raw16 != RAW_NODATA) & (flg == 1), raw16 / 10000.0, np.nan)

        # ---- tahap 1: drop vs median drop global
        D = np.diff(X)
        has = flg > 0
        sup = (has[:-1] | has[1:]) & (self.active[:-1] & self.active[1:])
        z = np.where(sup, (D - self.med[k]) / self.scale[k], np.nan)
        cand = np.nan_to_num(z, nan=0.0) <= Z_MAIN
        segs = _segments(cand)

        # ---- tahap 2 per kejadian
        events = []
        for s, e in segs:
            pre = np.clip(s - np.arange(PRE_N), 0, n_t - 1)
            g_pre = float(np.nanmean(G[pre]))
            lim = min(e + 1 + SEARCH, n_t - 1)
            win = np.arange(s + 1, lim + 1)
            b = int(win[np.argmin(G[win])])
            atend = (b >= e + 1 + SEARCH) and (b < n_t - 1)
            g_bot = float(G[b])
            depth = g_pre - g_bot
            hb = b + H_MAIN
            valid = hb < n_t
            g_h = float(G[min(hb, n_t - 1)])
            R = (g_h - g_bot) / max(depth, MIN_DEPTH)
            if atend:
                kat = "MAKIN_TURUN"
            elif not valid:
                kat = "DATA_KURANG"
            elif R >= R_NAIK:
                kat = "NAIK_LAGI"
            else:
                kat = "DATAR"
            zseg = z[s:e + 1]
            j = s + int(np.nanargmin(zseg))
            events.append({
                "s": s,
                "e": e,
                "tglAwal": self.dates[s],
                "tglAkhir": self.dates[e + 1],
                "lamaHari": int((e - s + 1) * 5),
                "zMin": _r(z[j], 2),
                "dropTerdalam": _r(D[j]),
                "tglDropTerdalam": self.dates[j + 1],
                "medianDropGlobal": _r(self.med[k][j]),
                "dropTotal": _r(X[e + 1] - X[s]),
                "selisihSebelum": _r(g_pre),
                "bawah": b,
                "tglBawah": self.dates[b],
                "selisihBawah": _r(g_bot),
                "kedalaman": _r(depth),
                "selisih30Hari": _r(g_h) if valid else None,
                "R": _r(R, 3) if valid and not atend else None,
                "kategori": kat,
                "lolos": kat != "NAIK_LAGI",
            })

        # ---- ringkasan
        Dsup = np.where(sup, D, np.nan)
        j_drop = int(np.nanargmin(Dsup)) if np.isfinite(Dsup).any() else None
        j_z = int(np.nanargmin(z)) if np.isfinite(z).any() else None
        lolos = [ev for ev in events if ev["lolos"]]
        terdalam = max(lolos, key=lambda ev: ev["kedalaman"] or 0) if lolos else None
        last = n_t - 1
        summary = {
            "nKejadian": len(events),
            "nLolos": len(lolos),
            "nNaikLagi": len(events) - len(lolos),
            "dropTerbesar": _r(D[j_drop]) if j_drop is not None else None,
            "tglDropTerbesar": f"{self.dates[j_drop]} → {self.dates[j_drop + 1]}" if j_drop is not None else None,
            "zDropTerbesar": _r(z[j_drop], 2) if j_drop is not None else None,
            "medianDropGlobalSaatItu": _r(self.med[k][j_drop]) if j_drop is not None else None,
            "zTerendah": _r(z[j_z], 2) if j_z is not None else None,
            "tglZTerendah": f"{self.dates[j_z]} → {self.dates[j_z + 1]}" if j_z is not None else None,
            "kedalamanMaks": terdalam["kedalaman"] if terdalam else None,
            "tglKedalamanMaks": terdalam["tglAwal"] if terdalam else None,
            "selisihRataRata": _r(np.mean(G)),
            "selisihTerakhir": _r(G[last]),
            "nilaiTerakhir": _r(X[last]),
            "tglTerakhir": self.dates[last],
            "nObservasi": int((flg == 1).sum()),
            "nGapfill": int((flg == 2).sum()),
        }

        def arr(a: np.ndarray, nd: int = 4) -> list[float | None]:
            return [None if not np.isfinite(v) else round(float(v), nd) for v in a]

        return {
            "nilai": arr(X),
            "medianGlobal": arr(lvl),
            "observasi": arr(raw),
            "z": arr(z, 2),
            "drop": arr(D),
            "medianDrop": arr(self.med[k]),
            "kejadian": events,
            "ringkasan": summary,
        }


_STORES: dict[str, TimeSeriesStore] = {}


def get_timeseries_store(district_name: str) -> TimeSeriesStore | None:
    norm = district_name.strip()
    # Data kesehatan bersifat spasial (lat/lon) dan baru ada untuk Rambah Hilir:
    # kecamatan lain memakai dataset yang sama supaya grid Rambah Hilir tetap tampil/bisa diklik.
    if norm not in STORE_FILES:
        norm = "Rambah Hilir"
    paths = STORE_FILES.get(norm)
    if not paths or not all(p.exists() for p in paths):
        return None
    if norm not in _STORES:
        _STORES[norm] = TimeSeriesStore(*paths)
    return _STORES[norm]
