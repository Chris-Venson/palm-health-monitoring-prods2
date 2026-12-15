"""Layer kesehatan sawit METODE BARU (drop vs median drop global + cek setelah drop), multi-kecamatan.

Data per kecamatan ada di data/kesehatan/<slug>/grid.npz (dibangun tools/build_kesehatan_dataset.py):
cell_id, longitude, latitude dan bitmask tahun (bit 0 = 2019) per indeks NDVI/NBR:
  <ix>_kejadian   ada kejadian tahap 1 (z <= -3,5 terhadap median drop global)
  <ix>_rusak      ada kejadian yang lolos tahap 2 (datar / makin turun / data kurang)
  <ix>_rusak_d02  sama, tetapi hanya kejadian dengan kedalaman >= 0,2

Semua array disimpan sebagai numpy supaya jutaan grid tetap ringan; tile digambar secara vektor.
Data bersifat spasial, jadi tile menggabungkan semua kecamatan yang tersedia.
"""
import math
import threading
from pathlib import Path
from typing import Any

import numpy as np

try:
    from backend.anomaly_service import (
        CAT_AWAN,
        CAT_BORDERLINE,
        CAT_NORMAL,
        CAT_RUSAK_KEDUANYA,
        CAT_RUSAK_SATU,
        CATEGORY_RGBA,
        EMPTY_TILE_PNG,
        HALF_CELL_DEG,
        encode_rgba_png,
    )
    from backend.geotiff_service import ALL_DISTRICTS, _district_display_name, district_key
except ImportError:
    from anomaly_service import (
        CAT_AWAN,
        CAT_BORDERLINE,
        CAT_NORMAL,
        CAT_RUSAK_KEDUANYA,
        CAT_RUSAK_SATU,
        CATEGORY_RGBA,
        EMPTY_TILE_PNG,
        HALF_CELL_DEG,
        encode_rgba_png,
    )
    from geotiff_service import ALL_DISTRICTS, _district_display_name, district_key

KESEHATAN_DIR = Path(__file__).resolve().parent / "data" / "kesehatan"

YEAR0 = 2019
YEARS = list(range(2019, 2026))
ALL_YEARS_MASK = (1 << len(YEARS)) - 1
HA_PER_CELL = 0.09  # sel 30 m x 30 m

_LUT = np.zeros((256, 4), dtype=np.uint8)
for _cat, _rgba in CATEGORY_RGBA.items():
    _LUT[_cat] = _rgba


def year_mask(year: int | None) -> int:
    if year is None:
        return ALL_YEARS_MASK
    if year < YEAR0 or year >= YEAR0 + len(YEARS):
        return 0
    return 1 << (year - YEAR0)


def classify(ndvi_ev, ndvi_r, nbr_ev, nbr_r, ym: int):
    """Kategori per grid untuk tahun (bitmask ``ym``). Bekerja untuk skalar maupun array numpy.

    rusak di NDVI & NBR -> merah, salah satu -> oranye,
    hanya kejadian tahap 1 yang tersaring (naik lagi / dangkal) -> abu-abu, selain itu normal.
    """
    a = (np.asarray(ndvi_r) & ym) > 0
    b = (np.asarray(nbr_r) & ym) > 0
    ev = ((np.asarray(ndvi_ev) | np.asarray(nbr_ev)) & ym) > 0
    return np.where(a & b, CAT_RUSAK_KEDUANYA, np.where(a | b, CAT_RUSAK_SATU, np.where(ev, CAT_AWAN, CAT_NORMAL)))


class HealthDistrict:
    def __init__(self, slug: str, path: Path):
        self.slug = slug
        self.path = path
        self.name = _district_display_name(slug)
        g = np.load(path / "grid.npz")
        self.lon = g["longitude"]
        self.lat = g["latitude"]
        self.masks = {
            f"{ix}_{k}": g[f"{ix}_{k}"]
            for ix in ("ndvi", "nbr")
            for k in ("kejadian", "rusak", "rusak_d02")
        }
        self.n = len(self.lon)
        self.bounds = (
            float(self.lon.min()) - HALF_CELL_DEG,
            float(self.lon.max()) + HALF_CELL_DEG,
            float(self.lat.min()) - HALF_CELL_DEG,
            float(self.lat.max()) + HALF_CELL_DEG,
        )
        self._cell_id: np.ndarray | None = None

    @property
    def cell_id(self) -> np.ndarray:
        if self._cell_id is None:
            self._cell_id = np.load(self.path / "grid.npz")["cell_id"]
        return self._cell_id

    def masks_for(self, min_depth: float, sel=slice(None)):
        r = "rusak_d02" if min_depth >= 0.2 else "rusak"
        m = self.masks
        return m["ndvi_kejadian"][sel], m[f"ndvi_{r}"][sel], m["nbr_kejadian"][sel], m[f"nbr_{r}"][sel]

    def intersects(self, min_lon: float, max_lon: float, min_lat: float, max_lat: float) -> bool:
        b0, b1, b2, b3 = self.bounds
        return not (max_lon < b0 or min_lon > b1 or max_lat < b2 or min_lat > b3)


def _tile_lonlat(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 1 << z
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return min_lon, max_lon, min_lat, max_lat


def _merc_y(lat: np.ndarray) -> np.ndarray:
    s = np.sin(np.radians(lat))
    return 0.5 - np.log((1.0 + s) / (1.0 - s)) / (4.0 * math.pi)


def render_cells(z: int, x: int, y: int, lon: np.ndarray, lat: np.ndarray, cat: np.ndarray) -> bytes:
    """Gambar grid 30 m ke tile 256x256; kategori tertinggi menang bila berbagi piksel."""
    if lon.size == 0:
        return EMPTY_TILE_PNG
    n = 1 << z
    scale = n * 256.0
    ox = x * 256.0
    oy = y * 256.0
    grid = np.full((256, 256), -1, dtype=np.int16)

    if z >= 14:
        # floor (bukan int): grid di luar tile tidak ikut tergambar di baris/kolom 0
        px0 = np.maximum(0, np.floor(((lon - HALF_CELL_DEG + 180.0) / 360.0) * scale - ox).astype(np.int64))
        px1 = np.minimum(255, np.floor(((lon + HALF_CELL_DEG + 180.0) / 360.0) * scale - ox).astype(np.int64))
        py0 = np.maximum(0, np.floor(_merc_y(lat + HALF_CELL_DEG) * scale - oy).astype(np.int64))
        py1 = np.minimum(255, np.floor(_merc_y(lat - HALF_CELL_DEG) * scale - oy).astype(np.int64))
        keep = (px0 <= px1) & (py0 <= py1)
        order = np.argsort(cat[keep], kind="stable")  # kategori rendah dulu, yang tinggi menimpa
        for a0, a1, b0, b1, c in zip(
            px0[keep][order], px1[keep][order], py0[keep][order], py1[keep][order], cat[keep][order]
        ):
            block = grid[b0:b1 + 1, a0:a1 + 1]
            np.maximum(block, c, out=block)
    else:
        px = np.floor(((lon + 180.0) / 360.0) * scale - ox).astype(np.int64)
        py = np.floor(_merc_y(lat) * scale - oy).astype(np.int64)
        keep = (px >= 0) & (px < 256) & (py >= 0) & (py < 256)
        np.maximum.at(grid, (py[keep], px[keep]), cat[keep].astype(np.int16))

    if not (grid >= 0).any():
        return EMPTY_TILE_PNG
    rgba = np.zeros((256, 256, 4), dtype=np.uint8)
    filled = grid >= 0
    rgba[filled] = _LUT[grid[filled]]
    return encode_rgba_png(256, 256, bytearray(rgba.tobytes()))


class HealthRegistry:
    """Semua kecamatan yang punya data kesehatan (folder data/kesehatan/<slug>/grid.npz)."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._districts: dict[str, HealthDistrict] = {}
        self._summary_cache: dict[tuple[str, float], dict[str, Any]] = {}

    def _slugs(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(p.parent.name for p in self.root.glob("*/grid.npz"))

    def districts(self) -> list[HealthDistrict]:
        with self._lock:
            for slug in self._slugs():
                if slug not in self._districts:
                    self._districts[slug] = HealthDistrict(slug, self.root / slug)
            return list(self._districts.values())

    def available(self) -> list[str]:
        return [d.name for d in self.districts()]

    def get(self, name: str) -> HealthDistrict | None:
        key = district_key(name)
        return next((d for d in self.districts() if d.slug == key), None)

    def has(self, name: str) -> bool:
        if district_key(name) == district_key(ALL_DISTRICTS):
            return bool(self.districts())
        return self.get(name) is not None

    def render_tile(
        self, z: int, x: int, y: int, status_filter: str = "all", year_filter: int | None = None, min_depth: float = 0.0
    ) -> bytes:
        t_min_lon, t_max_lon, t_min_lat, t_max_lat = _tile_lonlat(z, x, y)
        pad = HALF_CELL_DEG
        t_min_lon, t_max_lon, t_min_lat, t_max_lat = t_min_lon - pad, t_max_lon + pad, t_min_lat - pad, t_max_lat + pad
        ym = year_mask(year_filter)
        lons, lats, cats = [], [], []
        for d in self.districts():
            if not d.intersects(t_min_lon, t_max_lon, t_min_lat, t_max_lat):
                continue
            sel = np.flatnonzero(
                (d.lon >= t_min_lon) & (d.lon <= t_max_lon) & (d.lat >= t_min_lat) & (d.lat <= t_max_lat)
            )
            if sel.size == 0:
                continue
            cat = classify(*d.masks_for(min_depth, sel), ym)
            if status_filter == "rusak":
                keep = cat >= CAT_BORDERLINE
                sel, cat = sel[keep], cat[keep]
            lons.append(d.lon[sel])
            lats.append(d.lat[sel])
            cats.append(cat)
        if not lons:
            return EMPTY_TILE_PNG
        return render_cells(z, x, y, np.concatenate(lons), np.concatenate(lats), np.concatenate(cats))

    def summary(self, name: str, min_depth: float = 0.0) -> dict[str, Any] | None:
        key = 0.2 if min_depth >= 0.2 else 0.0
        if district_key(name) == district_key(ALL_DISTRICTS):
            ds = self.districts()
        else:
            d = self.get(name)
            ds = [d] if d else []
        if not ds:
            return None
        cache_key = (district_key(name), key, tuple(d.slug for d in ds))
        if cache_key in self._summary_cache:
            return self._summary_cache[cache_key]

        def count(ym: int) -> dict[str, int]:
            c = np.zeros(5, np.int64)
            for d in ds:
                c += np.bincount(classify(*d.masks_for(key), ym), minlength=5)
            return {
                "rusakKeduanya": int(c[CAT_RUSAK_KEDUANYA]),
                "rusakSalahSatu": int(c[CAT_RUSAK_SATU]),
                "tersaring": int(c[CAT_AWAN]),
                "normal": int(c[CAT_NORMAL]),
            }

        total = sum(d.n for d in ds)
        semua = count(ALL_YEARS_MASK)
        rusak = semua["rusakKeduanya"] + semua["rusakSalahSatu"]
        by_year = {}
        for yr in YEARS:
            cy = count(year_mask(yr))
            by_year[yr] = {**cy, "rusakTotalHa": round((cy["rusakKeduanya"] + cy["rusakSalahSatu"]) * HA_PER_CELL, 2)}
        result = {
            "method": "baru",
            "minDepth": key,
            "districts": [d.name for d in ds],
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
        self._summary_cache[cache_key] = result
        return result

    def find_nearest(
        self, lat: float, lon: float, min_depth: float = 0.0, max_dist_deg: float = 0.0005
    ) -> dict[str, Any] | None:
        best = None  # (dist2, district, row)
        for d in self.districts():
            if not d.intersects(lon - max_dist_deg, lon + max_dist_deg, lat - max_dist_deg, lat + max_dist_deg):
                continue
            near = np.flatnonzero((np.abs(d.lon - lon) <= max_dist_deg) & (np.abs(d.lat - lat) <= max_dist_deg))
            if near.size == 0:
                continue
            d2 = (d.lon[near] - lon) ** 2 + (d.lat[near] - lat) ** 2
            j = int(np.argmin(d2))
            if d2[j] <= max_dist_deg ** 2 and (best is None or d2[j] < best[0]):
                best = (float(d2[j]), d, int(near[j]))
        if best is None:
            return None

        _, d, row = best
        ndvi_ev, ndvi_r, nbr_ev, nbr_r = (int(v) for v in d.masks_for(min_depth, row))
        return {
            "method": "baru",
            "district": d.name,
            "districtSlug": d.slug,
            "row": row,
            "cellId": str(d.cell_id[row]),
            "longitude": float(d.lon[row]),
            "latitude": float(d.lat[row]),
            "category": int(classify(ndvi_ev, ndvi_r, nbr_ev, nbr_r, ALL_YEARS_MASK)),
            "minDepth": 0.2 if min_depth >= 0.2 else 0.0,
            "ndviTahunRusak": [yr for yr in YEARS if ndvi_r & year_mask(yr)],
            "nbrTahunRusak": [yr for yr in YEARS if nbr_r & year_mask(yr)],
        }


_REGISTRY = HealthRegistry(KESEHATAN_DIR)


def get_health_registry() -> HealthRegistry:
    return _REGISTRY
