"""Layer kesehatan sawit untuk METODE BARU (drop vs median drop global + cek setelah drop).

Data dibangun oleh tools/build_metode_baru_dataset.py. Setiap sel menyimpan bitmask tahun
(bit 0 = 2019) untuk tiga hal, per indeks NDVI dan NBR:
  - mask_kejadian   : ada kejadian tahap 1 (z <= -3,5 terhadap median drop global)
  - mask_rusak      : ada kejadian yang lolos tahap 2 (datar / makin turun / data kurang)
  - mask_rusak_d02  : sama, tetapi hanya kejadian dengan kedalaman >= 0,2

Kategori warna memakai konstanta yang sama dengan layer metode lama.
"""
import csv
import gzip
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

try:
    from backend.anomaly_service import (
        BUCKET_SIZE,
        CAT_AWAN,
        CAT_BORDERLINE,
        CAT_NORMAL,
        CAT_RUSAK_KEDUANYA,
        CAT_RUSAK_SATU,
        render_category_tile,
    )
except ImportError:
    from anomaly_service import (
        BUCKET_SIZE,
        CAT_AWAN,
        CAT_BORDERLINE,
        CAT_NORMAL,
        CAT_RUSAK_KEDUANYA,
        CAT_RUSAK_SATU,
        render_category_tile,
    )

DATA_DIR = Path(__file__).resolve().parent / "data"
METODE_BARU_FILES = {
    "Rambah Hilir": DATA_DIR / "metode_baru_rambah_hilir_172k.csv.gz",
}

YEAR0 = 2019
YEARS = list(range(2019, 2026))
ALL_YEARS_MASK = (1 << len(YEARS)) - 1
HA_PER_CELL = 0.09  # sel 30 m x 30 m

KAT_LABEL = {"D": "DATAR", "M": "MAKIN_TURUN", "K": "DATA_KURANG", "N": "NAIK_LAGI"}

# Posisi field pada tuple sel di bucket
_LON, _LAT, _NDVI_EV, _NDVI_R, _NDVI_R02, _NBR_EV, _NBR_R, _NBR_R02, _IDX = range(9)


def year_mask(year: int | None) -> int:
    if year is None:
        return ALL_YEARS_MASK
    if year < YEAR0 or year >= YEAR0 + len(YEARS):
        return 0
    return 1 << (year - YEAR0)


def classify(ndvi_ev: int, ndvi_r: int, nbr_ev: int, nbr_r: int, ym: int) -> int:
    """Kategori sel untuk tahun (bitmask ``ym``).

    rusak di NDVI & NBR -> merah, salah satu -> oranye,
    hanya kejadian tahap 1 yang tersaring (naik lagi / dangkal) -> abu-abu, selain itu normal.
    """
    a = bool(ndvi_r & ym)
    b = bool(nbr_r & ym)
    if a and b:
        return CAT_RUSAK_KEDUANYA
    if a or b:
        return CAT_RUSAK_SATU
    if (ndvi_ev | nbr_ev) & ym:
        return CAT_AWAN
    return CAT_NORMAL


def _parse_events(text: str) -> list[dict[str, Any]]:
    events = []
    if not text:
        return events
    for item in text.split(";"):
        tgl_awal, tgl_bawah, kat, depth, r = item.split("|")
        events.append(
            {
                "tglAwal": tgl_awal,
                "tglBawah": tgl_bawah or None,
                "kategori": KAT_LABEL.get(kat, kat),
                "lolos": kat != "N",
                "kedalaman": float(depth),
                "R": float(r) if r and kat != "K" else None,
            }
        )
    return events


class MetodeBaruDataset:
    def __init__(self, csv_path: Path):
        self.csv_path = csv_path
        self.buckets: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        self.cells: list[tuple] = []
        self.cell_ids: list[str] = []
        self.event_text: list[tuple[str, str]] = []
        self.min_lon = 999.0
        self.max_lon = -999.0
        self.min_lat = 999.0
        self.max_lat = -999.0
        self._summary_cache: dict[float, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        with gzip.open(self.csv_path, "rt", newline="", encoding="utf-8") as f:
            for idx, row in enumerate(csv.DictReader(f)):
                lon = float(row["longitude"])
                lat = float(row["latitude"])
                cell = (
                    lon,
                    lat,
                    int(row["ndvi_mask_kejadian"]),
                    int(row["ndvi_mask_rusak"]),
                    int(row["ndvi_mask_rusak_d02"]),
                    int(row["nbr_mask_kejadian"]),
                    int(row["nbr_mask_rusak"]),
                    int(row["nbr_mask_rusak_d02"]),
                    idx,
                )
                self.min_lon = min(self.min_lon, lon)
                self.max_lon = max(self.max_lon, lon)
                self.min_lat = min(self.min_lat, lat)
                self.max_lat = max(self.max_lat, lat)
                self.buckets[(math.floor(lon / BUCKET_SIZE), math.floor(lat / BUCKET_SIZE))].append(cell)
                self.cells.append(cell)
                self.cell_ids.append(row["cell_id"])
                self.event_text.append((row["ndvi_kejadian"], row["nbr_kejadian"]))

    @staticmethod
    def _masks(cell: tuple, min_depth: float) -> tuple[int, int, int, int]:
        strict = min_depth >= 0.2
        ndvi_r = cell[_NDVI_R02] if strict else cell[_NDVI_R]
        nbr_r = cell[_NBR_R02] if strict else cell[_NBR_R]
        return cell[_NDVI_EV], ndvi_r, cell[_NBR_EV], nbr_r

    def render_tile(
        self,
        z: int,
        x: int,
        y: int,
        status_filter: str = "all",
        year_filter: int | None = None,
        min_depth: float = 0.0,
    ) -> bytes:
        ym = year_mask(year_filter)

        def category(cell: tuple) -> int:
            cat = classify(*self._masks(cell, min_depth), ym)
            if status_filter == "rusak" and cat < CAT_BORDERLINE:
                return -1
            return cat

        return render_category_tile(
            self.buckets, (self.min_lon, self.max_lon, self.min_lat, self.max_lat), z, x, y, category
        )

    def summary(self, min_depth: float = 0.0) -> dict[str, Any]:
        key = 0.2 if min_depth >= 0.2 else 0.0
        if key in self._summary_cache:
            return self._summary_cache[key]

        def count(ym: int) -> dict[str, int]:
            c = {"rusakKeduanya": 0, "rusakSalahSatu": 0, "tersaring": 0, "normal": 0}
            for cell in self.cells:
                cat = classify(*self._masks(cell, key), ym)
                if cat == CAT_RUSAK_KEDUANYA:
                    c["rusakKeduanya"] += 1
                elif cat == CAT_RUSAK_SATU:
                    c["rusakSalahSatu"] += 1
                elif cat == CAT_AWAN:
                    c["tersaring"] += 1
                else:
                    c["normal"] += 1
            return c

        total = len(self.cells)
        semua = count(ALL_YEARS_MASK)
        rusak = semua["rusakKeduanya"] + semua["rusakSalahSatu"]
        by_year = {}
        for yr in YEARS:
            cy = count(year_mask(yr))
            by_year[yr] = {**cy, "rusakTotalHa": round((cy["rusakKeduanya"] + cy["rusakSalahSatu"]) * HA_PER_CELL, 2)}

        self._summary_cache[key] = {
            "method": "baru",
            "minDepth": key,
            "totalCells": total,
            "rusakKeduanyaCells": semua["rusakKeduanya"],
            "rusakSalahSatuCells": semua["rusakSalahSatu"],
            "tersaringCells": semua["tersaring"],
            "normalCells": semua["normal"],
            "rusakTotalCells": rusak,
            "rusakTotalHa": round(rusak * HA_PER_CELL, 2),
            "rusakKeduanyaHa": round(semua["rusakKeduanya"] * HA_PER_CELL, 2),
            "byYear": by_year,
        }
        return self._summary_cache[key]

    def find_nearest_cell(
        self, lat: float, lon: float, min_depth: float = 0.0, max_dist_deg: float = 0.0005
    ) -> dict[str, Any] | None:
        bx = math.floor(lon / BUCKET_SIZE)
        by = math.floor(lat / BUCKET_SIZE)
        best_dist2 = max_dist_deg * max_dist_deg
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for cell in self.buckets.get((bx + dx, by + dy), ()):
                    d2 = (cell[_LON] - lon) ** 2 + (cell[_LAT] - lat) ** 2
                    if d2 <= best_dist2:
                        best_dist2 = d2
                        best = cell
        if best is None:
            return None

        idx = best[_IDX]
        ndvi_ev, ndvi_r, nbr_ev, nbr_r = self._masks(best, min_depth)
        ndvi_txt, nbr_txt = self.event_text[idx]
        return {
            "method": "baru",
            "row": idx,
            "cellId": self.cell_ids[idx],
            "longitude": best[_LON],
            "latitude": best[_LAT],
            "category": classify(ndvi_ev, ndvi_r, nbr_ev, nbr_r, ALL_YEARS_MASK),
            "minDepth": 0.2 if min_depth >= 0.2 else 0.0,
            "ndviTahunRusak": [yr for yr in YEARS if ndvi_r & year_mask(yr)],
            "nbrTahunRusak": [yr for yr in YEARS if nbr_r & year_mask(yr)],
            "ndviKejadian": _parse_events(ndvi_txt),
            "nbrKejadian": _parse_events(nbr_txt),
        }


_CACHE: dict[str, MetodeBaruDataset] = {}


def get_metode_baru_dataset(district_name: str) -> MetodeBaruDataset | None:
    norm = district_name.strip()
    # Data kesehatan bersifat spasial (lat/lon) dan baru ada untuk Rambah Hilir:
    # kecamatan lain memakai dataset yang sama supaya grid Rambah Hilir tetap tampil/bisa diklik.
    if norm not in METODE_BARU_FILES:
        norm = "Rambah Hilir"
    path = METODE_BARU_FILES.get(norm)
    if not path or not path.exists():
        return None
    if norm not in _CACHE:
        _CACHE[norm] = MetodeBaruDataset(path)
    return _CACHE[norm]
