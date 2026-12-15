import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds, transform_geom

try:
    from backend.anomaly_service import EMPTY_TILE_PNG, encode_rgba_png
except ImportError:
    from anomaly_service import EMPTY_TILE_PNG, encode_rgba_png

BASE_DIR = Path(__file__).resolve().parent
GEOTIFF_DIR = BASE_DIR / "data" / "geotiff"
DISTRICTS_GEOJSON = BASE_DIR.parent / "frontend" / "src" / "data" / "rokan_hulu_districts.json"

# File raster klasifikasi per kecamatan, ditemukan otomatis dari nama file:
#   data/geotiff/sawit_combined_<nama_kecamatan>_2018_2025.tif
# Band: sawit_2018 ... sawit_2025 (1 = sawit, 0 = non-sawit, 255 = nodata) dan sawit_year_count.
GEOTIFF_PATTERN = re.compile(r"^sawit_combined_(.+)_2018_2025\.tif$", re.IGNORECASE)
ALL_DISTRICTS = "Semua Kecamatan"
AREA_CRS = "EPSG:32647"  # UTM 47N, untuk menghitung luas poligon kecamatan


def district_key(name: str) -> str:
    """Kunci nama kecamatan yang tahan beda huruf besar/spasi ("Rokan Iv Koto" == "Rokan IV Koto")."""
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def data_version() -> str:
    """Penanda versi data raster (nama, ukuran, waktu ubah) untuk memutus cache tile di browser."""
    import hashlib

    h = hashlib.sha1()
    for key, path in sorted(discover_geotiff_files().items()):
        st = path.stat()
        h.update(f"{key}:{st.st_size}:{int(st.st_mtime)}".encode())
    return h.hexdigest()[:8]


def discover_geotiff_files() -> dict[str, Path]:
    files: dict[str, Path] = {}
    if GEOTIFF_DIR.exists():
        for path in sorted(GEOTIFF_DIR.glob("*.tif")):
            match = GEOTIFF_PATTERN.match(path.name)
            if match:
                files[district_key(match.group(1))] = path
    return files

# Exact 12-color red -> green palette matching GEE sawit_year_count
COUNT_PALETTE_HEX = [
    "67000d", "a50f15", "cb181d", "ef3b2c",
    "fb6a4a", "c7e9c0", "a1d99b", "74c476",
    "41ab5d", "238b45", "006d2c", "00441b",
]


def _hex_to_rgba(hex_str: str, alpha: int = 255) -> tuple[int, int, int, int]:
    return (
        int(hex_str[0:2], 16),
        int(hex_str[2:4], 16),
        int(hex_str[4:6], 16),
        alpha,
    )


def _build_annual_lut() -> np.ndarray:
    lut = np.zeros((256, 4), dtype=np.uint8)
    lut[0] = (203, 24, 29, 255)   # Non-Sawit (#cb181d)
    lut[1] = (35, 139, 69, 255)   # Sawit (#238b45)
    return lut


def _build_count_lut() -> np.ndarray:
    lut = np.zeros((256, 4), dtype=np.uint8)
    for idx, hex_color in enumerate(COUNT_PALETTE_HEX):
        lut[idx] = _hex_to_rgba(hex_color, 255)
    return lut


ANNUAL_LUT = _build_annual_lut()
COUNT_LUT = _build_count_lut()

_GEOJSON_CACHE: dict[str, dict[str, Any]] | None = None


def _load_district_geometries() -> dict[str, dict[str, Any]]:
    """Geometri kecamatan (EPSG:4326) dari GeoJSON frontend, dengan kunci district_key(nama)."""
    global _GEOJSON_CACHE
    if _GEOJSON_CACHE is not None:
        return _GEOJSON_CACHE

    geoms: dict[str, dict[str, Any]] = {}
    if DISTRICTS_GEOJSON.exists():
        with DISTRICTS_GEOJSON.open(encoding="utf-8") as f:
            fc = json.load(f)
        for feat in fc.get("features", []):
            name = feat.get("properties", {}).get("NAME_3")
            geom = feat.get("geometry")
            if name and geom:
                geoms[district_key(name)] = geom
    _GEOJSON_CACHE = geoms
    return geoms


def get_district_geometry(name: str) -> dict[str, Any] | None:
    return _load_district_geometries().get(district_key(name))


def _ring_area(ring: list) -> float:
    area = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        area += x0 * y1 - x1 * y0
    return abs(area) / 2.0


def geometry_area_ha(geom_4326: dict[str, Any]) -> float:
    """Luas poligon (ha) setelah diproyeksikan ke UTM 47N."""
    geom = transform_geom("EPSG:4326", AREA_CRS, geom_4326)
    polygons = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    area_m2 = 0.0
    for rings in polygons:
        outer, *holes = [[tuple(pt[:2]) for pt in ring] for ring in rings]
        area_m2 += _ring_area(outer) - sum(_ring_area(h) for h in holes)
    return area_m2 / 10000.0


def district_area_ha(name: str) -> float:
    if district_key(name) == district_key(ALL_DISTRICTS):
        return sum(geometry_area_ha(g) for g in _load_district_geometries().values())
    geom = get_district_geometry(name)
    return geometry_area_ha(geom) if geom else 0.0


def _tile_bounds_lonlat(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 1 << z
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return min_lon, min_lat, max_lon, max_lat


def _encode_classes(dst: np.ndarray, mode: str) -> bytes:
    if not np.any(dst != 255):
        return EMPTY_TILE_PNG
    lut = COUNT_LUT if mode == "count" else ANNUAL_LUT
    return encode_rgba_png(256, 256, bytearray(lut[dst].tobytes()))


class GeoTiffDistrictDataset:
    def __init__(self, district_name: str, tif_path: Path):
        self.district_name = district_name
        self.tif_path = tif_path

        with rasterio.open(tif_path) as src:
            self.crs = src.crs
            self.transform = src.transform
            self.height = src.height
            self.width = src.width
            self.res = src.res
            self.nodata = 255
            self.band_map = {
                desc: idx for idx, desc in enumerate(src.descriptions) if desc
            }
            data = src.read().astype(np.uint8)
            self.bounds_4326 = transform_bounds(src.crs, "EPSG:4326", *src.bounds)

        # Clip to exact district polygon so bounding-box 0s outside ROI are masked
        geom_4326 = get_district_geometry(district_name)
        if geom_4326 is not None:
            geom_src = transform_geom("EPSG:4326", self.crs, geom_4326)
            self.roi_mask = geometry_mask(
                [geom_src],
                out_shape=(self.height, self.width),
                transform=self.transform,
                invert=True,
            )
            data[:, ~self.roi_mask] = 255
        else:
            self.roi_mask = data[0] != 255

        self.data = data
        self.pixel_area_ha = (abs(self.res[0]) * abs(self.res[1])) / 10000.0
        self.total_area_ha = float(np.count_nonzero(self.roi_mask)) * self.pixel_area_ha

    def _get_band_index(self, mode: str, year: int | None) -> int | None:
        if mode == "count":
            return self.band_map.get("sawit_year_count")
        if year is not None:
            return self.band_map.get(f"sawit_{year}")
        return None

    def render_array(self, z: int, x: int, y: int, mode: str = "annual", year: int = 2025) -> np.ndarray | None:
        """Kelas per piksel tile 256x256 (255 = kosong), atau None kalau tile di luar raster."""
        band_idx = self._get_band_index(mode, year)
        if band_idx is None:
            return None

        tile_min_lon, tile_min_lat, tile_max_lon, tile_max_lat = _tile_bounds_lonlat(z, x, y)
        min_lon, min_lat, max_lon, max_lat = self.bounds_4326
        if (
            tile_max_lon < min_lon
            or tile_min_lon > max_lon
            or tile_max_lat < min_lat
            or tile_min_lat > max_lat
        ):
            return None

        # Web Mercator (EPSG:3857) tile bounds in meters
        n = 1 << z
        world_half = 20037508.342789244
        tile_size_m = (2.0 * world_half) / n
        left = -world_half + x * tile_size_m
        right = left + tile_size_m
        top = world_half - y * tile_size_m
        bottom = top - tile_size_m
        dst_transform = from_bounds(left, bottom, right, top, 256, 256)

        dst = np.full((256, 256), 255, dtype=np.uint8)
        reproject(
            source=self.data[band_idx],
            destination=dst,
            src_transform=self.transform,
            src_crs=self.crs,
            src_nodata=255,
            dst_transform=dst_transform,
            dst_crs="EPSG:3857",
            dst_nodata=255,
            resampling=Resampling.nearest,
        )
        return dst

    def render_tile(self, z: int, x: int, y: int, mode: str = "annual", year: int = 2025) -> bytes:
        dst = self.render_array(z, x, y, mode=mode, year=year)
        return EMPTY_TILE_PNG if dst is None else _encode_classes(dst, mode)

    def class_areas(self, mode: str, year: int | None) -> tuple[float, float] | None:
        """(luas sawit, luas non-sawit) dalam ha untuk tahun tertentu, None kalau band tidak ada."""
        idx = self._get_band_index(mode, year)
        if idx is None:
            return None
        band = self.data[idx]
        if mode == "count":
            sawit = np.count_nonzero((band >= 5) & (band != 255))
            non_sawit = np.count_nonzero(band < 5)
        else:
            sawit = np.count_nonzero(band == 1)
            non_sawit = np.count_nonzero(band == 0)
        return float(sawit) * self.pixel_area_ha, float(non_sawit) * self.pixel_area_ha

    def calculate_statistics(self, year: int | None = None) -> dict[str, Any]:
        return build_statistics(self.district_name, [self], year, self.total_area_ha)


def build_statistics(
    district_name: str,
    datasets: list["GeoTiffDistrictDataset"],
    year: int | None,
    total_area: float,
) -> dict[str, Any]:
    """Statistik luas sawit / non-sawit dari satu atau beberapa raster kecamatan."""

    def areas(mode: str, yr: int | None) -> tuple[float, float] | None:
        parts = [ds.class_areas(mode, yr) for ds in datasets]
        parts = [p for p in parts if p is not None]
        if not parts:
            return None
        return sum(p[0] for p in parts), sum(p[1] for p in parts)

    current = areas("annual", year) if year is not None else None
    if current is not None:
        source = f"geotiff_annual_{year}"
    else:
        current = areas("count", None) or (0.0, 0.0)
        source = "geotiff_count_2015_2025" if datasets else "tidak_ada_data"
    sawit_area, non_sawit_area = current

    classified_area = sawit_area + non_sawit_area
    unidentified_area = max(0.0, total_area - classified_area)

    def pct(value: float) -> float:
        return round((value / total_area * 100), 2) if total_area > 0 else 0.0

    sawit_pct = pct(sawit_area)
    non_sawit_pct = pct(non_sawit_area)

    sawit_delta_ha = sawit_delta_pct = non_sawit_delta_ha = non_sawit_delta_pct = None
    if year is not None and year > 2018 and source.startswith("geotiff_annual"):
        prev = areas("annual", year - 1)
        if prev is not None:
            sawit_delta_ha = round(sawit_area - prev[0], 2)
            sawit_delta_pct = round(sawit_pct - pct(prev[0]), 2)
            non_sawit_delta_ha = round(non_sawit_area - prev[1], 2)
            non_sawit_delta_pct = round(non_sawit_pct - pct(prev[1]), 2)

    return {
        "district": district_name,
        "year": year,
        "source": source,
        "totalAreaHa": round(total_area, 2),
        "sawitHa": round(sawit_area, 2),
        "sawitPct": sawit_pct,
        "sawitDeltaHa": sawit_delta_ha,
        "sawitDeltaPct": sawit_delta_pct,
        "nonSawitHa": round(non_sawit_area, 2),
        "nonSawitPct": non_sawit_pct,
        "nonSawitDeltaHa": non_sawit_delta_ha,
        "nonSawitDeltaPct": non_sawit_delta_pct,
        "unidentifiedHa": round(unidentified_area, 2),
        "unidentifiedPct": pct(unidentified_area),
        "hasData": classified_area > 100.0,
        "availableDistricts": [ds.district_name for ds in datasets],
    }


class MosaicDataset:
    """Gabungan raster semua kecamatan yang tersedia (untuk pilihan "Semua Kecamatan")."""

    def __init__(self, datasets: list[GeoTiffDistrictDataset]):
        self.datasets = datasets

    def render_tile(self, z: int, x: int, y: int, mode: str = "annual", year: int = 2025) -> bytes:
        out = np.full((256, 256), 255, dtype=np.uint8)
        for ds in self.datasets:
            dst = ds.render_array(z, x, y, mode=mode, year=year)
            if dst is not None:
                fill = (out == 255) & (dst != 255)
                out[fill] = dst[fill]
        return _encode_classes(out, mode)

    def calculate_statistics(self, year: int | None = None) -> dict[str, Any]:
        return build_statistics(ALL_DISTRICTS, self.datasets, year, district_area_ha(ALL_DISTRICTS))


# kunci -> (waktu ubah file, dataset); file yang diganti saat server jalan otomatis dimuat ulang
_GEOTIFF_CACHE: dict[str, tuple[float, GeoTiffDistrictDataset]] = {}


def _district_display_name(key: str) -> str:
    """Nama kecamatan seperti di GeoJSON (mis. "Pendalian IV Koto") untuk sebuah district_key."""
    if DISTRICTS_GEOJSON.exists():
        with DISTRICTS_GEOJSON.open(encoding="utf-8") as f:
            for feat in json.load(f).get("features", []):
                name = feat.get("properties", {}).get("NAME_3")
                if name and district_key(name) == key:
                    return name
    return key.replace("_", " ").title()


def available_districts() -> list[str]:
    return [_district_display_name(key) for key in discover_geotiff_files()]


def get_geotiff_dataset(name: str) -> GeoTiffDistrictDataset | MosaicDataset | None:
    """Dataset raster lokal untuk satu kecamatan, atau mosaik untuk "Semua Kecamatan"."""
    key = district_key(name)
    files = discover_geotiff_files()

    if key == district_key(ALL_DISTRICTS):
        datasets = [get_geotiff_dataset(_district_display_name(k)) for k in files]
        datasets = [d for d in datasets if isinstance(d, GeoTiffDistrictDataset)]
        return MosaicDataset(datasets) if datasets else None

    tif_path = files.get(key)
    if tif_path is None:
        return None
    mtime = tif_path.stat().st_mtime
    cached = _GEOTIFF_CACHE.get(key)
    if cached is None or cached[0] != mtime:
        _GEOTIFF_CACHE[key] = (mtime, GeoTiffDistrictDataset(_district_display_name(key), tif_path))
    return _GEOTIFF_CACHE[key][1]
