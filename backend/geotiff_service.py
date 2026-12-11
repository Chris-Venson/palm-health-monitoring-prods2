import json
import math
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

GEOTIFF_FILES: dict[str, Path] = {
    "Rambah Hilir": GEOTIFF_DIR / "sawit_combined_rambah_hilir_2018_2025.tif",
    "Bangun Purba": GEOTIFF_DIR / "sawit_combined_bangun_purba_2018_2025.tif",
    "Bonai Darussalam": GEOTIFF_DIR / "sawit_combined_bonai_darussalam_2018_2025.tif",
    "Kabun": GEOTIFF_DIR / "sawit_combined_kabun_2018_2025.tif",
}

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
                geoms[name] = geom
    _GEOJSON_CACHE = geoms
    return geoms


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
        geoms = _load_district_geometries()
        geom_4326 = geoms.get(district_name)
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

    def render_tile(self, z: int, x: int, y: int, mode: str = "annual", year: int = 2025) -> bytes:
        band_idx = self._get_band_index(mode, year)
        if band_idx is None:
            return EMPTY_TILE_PNG

        n = 1 << z
        tile_min_lon = x / n * 360.0 - 180.0
        tile_max_lon = (x + 1) / n * 360.0 - 180.0
        tile_max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
        tile_min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))

        min_lon, min_lat, max_lon, max_lat = self.bounds_4326
        if (
            tile_max_lon < min_lon
            or tile_min_lon > max_lon
            or tile_max_lat < min_lat
            or tile_min_lat > max_lat
        ):
            return EMPTY_TILE_PNG

        # Web Mercator (EPSG:3857) tile bounds in meters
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

        if not np.any(dst != 255):
            return EMPTY_TILE_PNG

        lut = COUNT_LUT if mode == "count" else ANNUAL_LUT
        rgba = lut[dst]
        return encode_rgba_png(256, 256, bytearray(rgba.tobytes()))

    def calculate_statistics(self, year: int | None = None) -> dict[str, Any]:
        annual_idx = self._get_band_index("annual", year) if year is not None else None
        if annual_idx is not None:
            band = self.data[annual_idx]
            sawit_area = float(np.count_nonzero(band == 1)) * self.pixel_area_ha
            non_sawit_area = float(np.count_nonzero(band == 0)) * self.pixel_area_ha
            source = f"geotiff_annual_{year}"
        else:
            count_idx = self._get_band_index("count", None)
            band = self.data[count_idx if count_idx is not None else 0]
            sawit_area = float(np.count_nonzero((band >= 5) & (band != 255))) * self.pixel_area_ha
            non_sawit_area = float(np.count_nonzero(band < 5)) * self.pixel_area_ha
            source = "geotiff_count_2015_2025"

        total_area = self.total_area_ha
        classified_area = sawit_area + non_sawit_area
        unidentified_area = max(0.0, total_area - classified_area)

        sawit_pct = round((sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
        non_sawit_pct = round((non_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
        unidentified_pct = round((unidentified_area / total_area * 100), 2) if total_area > 0 else 0.0

        sawit_delta_ha = None
        sawit_delta_pct = None
        non_sawit_delta_ha = None
        non_sawit_delta_pct = None

        if year is not None and year > 2018 and annual_idx is not None:
            prev_idx = self._get_band_index("annual", year - 1)
            if prev_idx is not None:
                prev_band = self.data[prev_idx]
                prev_sawit_area = float(np.count_nonzero(prev_band == 1)) * self.pixel_area_ha
                prev_non_sawit_area = float(np.count_nonzero(prev_band == 0)) * self.pixel_area_ha
                prev_sawit_pct = round((prev_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
                prev_non_sawit_pct = round((prev_non_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0

                sawit_delta_ha = round(sawit_area - prev_sawit_area, 2)
                sawit_delta_pct = round(sawit_pct - prev_sawit_pct, 2)
                non_sawit_delta_ha = round(non_sawit_area - prev_non_sawit_area, 2)
                non_sawit_delta_pct = round(non_sawit_pct - prev_non_sawit_pct, 2)

        return {
            "district": self.district_name,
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
            "unidentifiedPct": unidentified_pct,
            "hasData": classified_area > 100.0,
        }


_GEOTIFF_CACHE: dict[str, GeoTiffDistrictDataset] = {}


def get_geotiff_dataset(norm_name: str) -> GeoTiffDistrictDataset | None:
    tif_path = GEOTIFF_FILES.get(norm_name)
    if not tif_path or not tif_path.exists():
        return None
    if norm_name not in _GEOTIFF_CACHE:
        _GEOTIFF_CACHE[norm_name] = GeoTiffDistrictDataset(norm_name, tif_path)
    return _GEOTIFF_CACHE[norm_name]
