import csv
import math
import struct
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

DATA_DIR = Path(__file__).resolve().parent / "data"
ANOMALY_FILES = {
    "Rambah Hilir": DATA_DIR / "hasil_median_murni_delanggu_172k.csv",
}

# Category priority (higher overrides lower on the same pixel at low zoom)
CAT_NORMAL = 0
CAT_AWAN = 1
CAT_BORDERLINE = 2
CAT_RUSAK_SATU = 3
CAT_RUSAK_KEDUANYA = 4

CATEGORY_RGBA = {
    CAT_NORMAL: (35, 139, 69, 175),          # Green
    CAT_AWAN: (148, 163, 184, 165),          # Slate gray
    CAT_BORDERLINE: (250, 204, 21, 215),     # Amber/Yellow
    CAT_RUSAK_SATU: (252, 141, 89, 225),     # Orange
    CAT_RUSAK_KEDUANYA: (215, 48, 39, 235),  # Red
}

BUCKET_SIZE = 0.005  # ~550m spatial hash buckets
HALF_CELL_DEG = 0.000135  # ~15m half-width for 30m grid cells


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk = chunk_type + data
    return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)


def encode_rgba_png(width: int, height: int, rgba: bytearray) -> bytes:
    """Encode an RGBA bytearray into a PNG byte string using stdlib zlib."""
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        start = y * stride
        raw.extend(rgba[start : start + stride])

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=1)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


EMPTY_TILE_PNG = encode_rgba_png(1, 1, bytearray([0, 0, 0, 0]))


def render_category_tile(
    buckets: dict[tuple[int, int], list[tuple]],
    bounds: tuple[float, float, float, float],
    z: int,
    x: int,
    y: int,
    category_fn: Callable[[tuple], int],
) -> bytes:
    """Rasterize 30m cells into a 256x256 PNG tile.

    Each bucket entry is a tuple that starts with (lon, lat, ...). ``category_fn`` returns the
    category for a cell, or -1 to skip it. The highest category wins when cells share a pixel.
    """
    min_lon, max_lon, min_lat, max_lat = bounds
    n = 1 << z
    tile_min_lon = x / n * 360.0 - 180.0
    tile_max_lon = (x + 1) / n * 360.0 - 180.0
    tile_max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    tile_min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))

    if (
        tile_max_lon < min_lon - HALF_CELL_DEG
        or tile_min_lon > max_lon + HALF_CELL_DEG
        or tile_max_lat < min_lat - HALF_CELL_DEG
        or tile_min_lat > max_lat + HALF_CELL_DEG
    ):
        return EMPTY_TILE_PNG

    bx0 = math.floor((tile_min_lon - HALF_CELL_DEG) / BUCKET_SIZE)
    bx1 = math.floor((tile_max_lon + HALF_CELL_DEG) / BUCKET_SIZE)
    by0 = math.floor((tile_min_lat - HALF_CELL_DEG) / BUCKET_SIZE)
    by1 = math.floor((tile_max_lat + HALF_CELL_DEG) / BUCKET_SIZE)

    # Track highest-priority category per pixel (-1 = empty)
    grid = [-1] * (256 * 256)
    has_pixels = False
    scale = n * 256.0
    origin_px = x * 256.0
    origin_py = y * 256.0
    draw_rect = z >= 14

    for bx in range(bx0, bx1 + 1):
        for by in range(by0, by1 + 1):
            cells = buckets.get((bx, by))
            if not cells:
                continue

            for cell in cells:
                cat = category_fn(cell)
                if cat < 0:
                    continue
                lon, lat = cell[0], cell[1]

                if draw_rect:
                    px0 = max(0, int(((lon - HALF_CELL_DEG + 180.0) / 360.0) * scale - origin_px))
                    px1 = min(255, int(((lon + HALF_CELL_DEG + 180.0) / 360.0) * scale - origin_px))
                    sin0 = math.sin(math.radians(lat + HALF_CELL_DEG))
                    sin1 = math.sin(math.radians(lat - HALF_CELL_DEG))
                    py0 = max(0, int((0.5 - math.log((1.0 + sin0) / (1.0 - sin0)) / (4.0 * math.pi)) * scale - origin_py))
                    py1 = min(255, int((0.5 - math.log((1.0 + sin1) / (1.0 - sin1)) / (4.0 * math.pi)) * scale - origin_py))
                    for py in range(py0, py1 + 1):
                        row_offset = py * 256
                        for px in range(px0, px1 + 1):
                            idx = row_offset + px
                            if cat > grid[idx]:
                                grid[idx] = cat
                                has_pixels = True
                else:
                    px = int(((lon + 180.0) / 360.0) * scale - origin_px)
                    if px < 0 or px >= 256:
                        continue
                    sin_lat = math.sin(math.radians(lat))
                    py = int((0.5 - math.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)) * scale - origin_py)
                    if py < 0 or py >= 256:
                        continue
                    idx = py * 256 + px
                    if cat > grid[idx]:
                        grid[idx] = cat
                        has_pixels = True

    if not has_pixels:
        return EMPTY_TILE_PNG

    rgba = bytearray(256 * 256 * 4)
    for i, cat in enumerate(grid):
        if cat >= 0:
            r, g, b, a = CATEGORY_RGBA[cat]
            p = i * 4
            rgba[p] = r
            rgba[p + 1] = g
            rgba[p + 2] = b
            rgba[p + 3] = a

    return encode_rgba_png(256, 256, rgba)


def _classify_row(row: dict[str, str]) -> int:
    if row.get("rusak_ndvi_dan_nbr") == "True":
        return CAT_RUSAK_KEDUANYA
    if row.get("rusak_salah_satu") == "True":
        return CAT_RUSAK_SATU
    ndvi_st = row.get("ndvi_status", "")
    nbr_st = row.get("nbr_status", "")
    if ndvi_st == "PERLU_CEK_BORDERLINE" or nbr_st == "PERLU_CEK_BORDERLINE":
        return CAT_BORDERLINE
    if ndvi_st == "GANGGUAN_AWAN_SERENTAK" or nbr_st == "GANGGUAN_AWAN_SERENTAK":
        return CAT_AWAN
    return CAT_NORMAL


def _to_float(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def _to_int(value: str | None) -> int | None:
    f = _to_float(value)
    return int(f) if f is not None else None


def _extract_years(row: dict[str, str]) -> tuple[int, int]:
    ndvi_tgl = row.get("ndvi_tgl_drop", "")
    nbr_tgl = row.get("nbr_tgl_drop", "")
    y_ndvi = int(ndvi_tgl[:4]) if len(ndvi_tgl) >= 4 and ndvi_tgl[:4].isdigit() else 0
    y_nbr = int(nbr_tgl[:4]) if len(nbr_tgl) >= 4 and nbr_tgl[:4].isdigit() else 0
    return y_ndvi, y_nbr


class AnomalyDataset:
    def __init__(self, csv_path: Path):
        self.csv_path = csv_path
        self.buckets: dict[tuple[int, int], list[tuple[float, float, int, int, int, int]]] = defaultdict(list)
        self.rows_meta: list[dict[str, Any]] = []
        self.min_lon = 999.0
        self.max_lon = -999.0
        self.min_lat = 999.0
        self.max_lat = -999.0
        self.summary: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        counts = {
            "total": 0,
            "rusakKeduanya": 0,
            "rusakSalahSatu": 0,
            "borderline": 0,
            "awan": 0,
            "normal": 0,
        }
        by_year: dict[int, dict[str, int]] = defaultdict(
            lambda: {"rusakKeduanya": 0, "rusakSalahSatu": 0, "borderline": 0}
        )

        with self.csv_path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for idx, row in enumerate(reader):
                lon = float(row["longitude"])
                lat = float(row["latitude"])
                cat = _classify_row(row)
                y_ndvi, y_nbr = _extract_years(row)

                self.min_lon = min(self.min_lon, lon)
                self.max_lon = max(self.max_lon, lon)
                self.min_lat = min(self.min_lat, lat)
                self.max_lat = max(self.max_lat, lat)

                bx = math.floor(lon / BUCKET_SIZE)
                by = math.floor(lat / BUCKET_SIZE)
                self.buckets[(bx, by)].append((lon, lat, cat, y_ndvi, y_nbr, idx))

                self.rows_meta.append(
                    {
                        "cellId": row["cell_id"],
                        "longitude": lon,
                        "latitude": lat,
                        "category": cat,
                        "ndviStatus": row["ndvi_status"],
                        "nbrStatus": row["nbr_status"],
                        "ndviTglDrop": row["ndvi_tgl_drop"],
                        "nbrTglDrop": row["nbr_tgl_drop"],
                        "ndviWorstDrop": float(row["ndvi_worst_drop"]),
                        "nbrWorstDrop": float(row["nbr_worst_drop"]),
                        "ndviRasioDiri": float(row["ndvi_rasio_diri"]),
                        "nbrRasioDiri": float(row["nbr_rasio_diri"]),
                        "nObsRawNdvi": int(row["n_obs_raw_ndvi"]),
                        "nObsGapfillNdvi": int(row["n_obs_gapfill_ndvi"]),
                        "rusakNdviDanNbr": row["rusak_ndvi_dan_nbr"] == "True",
                        "rusakSalahSatu": row["rusak_salah_satu"] == "True",
                        "detail": {
                            ix: {
                                "tStar": _to_int(row.get(f"{ix}_t_star")),
                                "tglDrop": row.get(f"{ix}_tgl_drop", ""),
                                "status": row.get(f"{ix}_status", ""),
                                "worstDrop": _to_float(row.get(f"{ix}_worst_drop")),
                                "medDropDiri": _to_float(row.get(f"{ix}_med_drop_self")),
                                "selisihDiri": _to_float(row.get(f"{ix}_selisih_diri")),
                                "rasioDiri": _to_float(row.get(f"{ix}_rasio_diri")),
                                "medDropGlobalT": _to_float(row.get(f"{ix}_med_drop_global_t")),
                                "selisihGlobal": _to_float(row.get(f"{ix}_selisih_global")),
                                "rasioGlobal": _to_float(row.get(f"{ix}_rasio_global")),
                            }
                            for ix in ("ndvi", "nbr")
                        },
                    }
                )

                counts["total"] += 1
                if cat == CAT_RUSAK_KEDUANYA:
                    counts["rusakKeduanya"] += 1
                elif cat == CAT_RUSAK_SATU:
                    counts["rusakSalahSatu"] += 1
                elif cat == CAT_BORDERLINE:
                    counts["borderline"] += 1
                elif cat == CAT_AWAN:
                    counts["awan"] += 1
                else:
                    counts["normal"] += 1

                for yr in {y_ndvi, y_nbr}:
                    if yr > 0:
                        if cat == CAT_RUSAK_KEDUANYA:
                            by_year[yr]["rusakKeduanya"] += 1
                        elif cat == CAT_RUSAK_SATU:
                            by_year[yr]["rusakSalahSatu"] += 1
                        elif cat == CAT_BORDERLINE:
                            by_year[yr]["borderline"] += 1

        # Area per 30m x 30m cell = 0.09 Ha
        self.summary = {
            "totalCells": counts["total"],
            "rusakKeduanyaCells": counts["rusakKeduanya"],
            "rusakSalahSatuCells": counts["rusakSalahSatu"],
            "borderlineCells": counts["borderline"],
            "awanCells": counts["awan"],
            "normalCells": counts["normal"],
            "rusakTotalCells": counts["rusakKeduanya"] + counts["rusakSalahSatu"],
            "rusakTotalHa": round((counts["rusakKeduanya"] + counts["rusakSalahSatu"]) * 0.09, 2),
            "rusakKeduanyaHa": round(counts["rusakKeduanya"] * 0.09, 2),
            "byYear": dict(sorted(by_year.items())),
        }

    def render_tile(self, z: int, x: int, y: int, status_filter: str = "all", year_filter: int | None = None) -> bytes:
        def category(cell: tuple) -> int:
            _, _, cat, y_ndvi, y_nbr, _ = cell
            if status_filter == "rusak" and cat < CAT_BORDERLINE:
                return -1
            if year_filter is not None and y_ndvi != year_filter and y_nbr != year_filter:
                return -1
            return cat

        return render_category_tile(
            self.buckets, (self.min_lon, self.max_lon, self.min_lat, self.max_lat), z, x, y, category
        )

    def find_nearest_cell(self, lat: float, lon: float, max_dist_deg: float = 0.0005) -> dict[str, Any] | None:
        bx = math.floor(lon / BUCKET_SIZE)
        by = math.floor(lat / BUCKET_SIZE)
        best_dist2 = max_dist_deg * max_dist_deg
        best_idx = -1

        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                cells = self.buckets.get((bx + dx, by + dy))
                if not cells:
                    continue
                for c_lon, c_lat, _, _, _, idx in cells:
                    d2 = (c_lon - lon) ** 2 + (c_lat - lat) ** 2
                    if d2 <= best_dist2:
                        best_dist2 = d2
                        best_idx = idx

        return self.rows_meta[best_idx] if best_idx >= 0 else None

    def cell_by_row(self, idx: int) -> dict[str, Any] | None:
        return self.rows_meta[idx] if 0 <= idx < len(self.rows_meta) else None


_DATASET_CACHE: dict[str, AnomalyDataset] = {}


def get_anomaly_dataset(district_name: str) -> AnomalyDataset | None:
    norm = district_name.strip()
    # Data kesehatan bersifat spasial (lat/lon) dan baru ada untuk Rambah Hilir:
    # kecamatan lain memakai dataset yang sama supaya grid Rambah Hilir tetap tampil/bisa diklik.
    if norm not in ANOMALY_FILES:
        norm = "Rambah Hilir"

    path = ANOMALY_FILES.get(norm)
    if not path or not path.exists():
        return None

    if norm not in _DATASET_CACHE:
        _DATASET_CACHE[norm] = AnomalyDataset(path)
    return _DATASET_CACHE[norm]
