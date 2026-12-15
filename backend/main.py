import logging
import os
import time
from pathlib import Path
from urllib.parse import quote

import ee
from fastapi import FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware

try:
    from backend.anomaly_service import EMPTY_TILE_PNG, get_anomaly_dataset
    from backend.geotiff_service import (
        available_districts,
        data_version,
        build_statistics,
        district_area_ha,
        get_district_geometry,
        get_geotiff_dataset,
    )
    from backend.metode_baru_service import get_health_registry
    from backend.timeseries_service import get_timeseries_store
except ImportError:
    from anomaly_service import EMPTY_TILE_PNG, get_anomaly_dataset
    from geotiff_service import (
        available_districts,
        data_version,
        build_statistics,
        district_area_ha,
        get_district_geometry,
        get_geotiff_dataset,
    )
    from metode_baru_service import get_health_registry
    from timeseries_service import get_timeseries_store

logger = logging.getLogger("palm-health")

# Pembagian kerja:
# - Hasil klasifikasi sawit (tile + statistik) dirender LOKAL dari GeoTIFF di data/geotiff/.
# - Google Earth Engine hanya dipakai untuk citra RGB Sentinel-2 historis (tahun < 2025).
# - Batas kecamatan dari GeoJSON lokal (frontend/src/data/rokan_hulu_districts.json).

# ==========================================
# 1. KONFIGURASI & GOOGLE EARTH ENGINE (RGB HISTORIS)
# ==========================================

def load_dotenv(path: Path) -> None:
    """Baca KEY=VALUE dari file .env ke os.environ (tanpa menimpa variabel yang sudah ada)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv(Path(__file__).resolve().parent / ".env")

# Project Google Cloud untuk login/kuota Earth Engine
PROJECT_ID = os.getenv("GEE_PROJECT_ID", "proyek-ds-488707")
# URL tile GEE (getMapId) kedaluwarsa; simpan paling lama segini (detik)
SATELLITE_URL_TTL = int(os.getenv("GEE_TILE_URL_TTL", "3600"))

try:
    ee.Initialize(project=PROJECT_ID)
    GEE_READY = True
except Exception as exc:  # backend tetap jalan tanpa GEE; hanya citra historis yang hilang
    GEE_READY = False
    logger.warning("Earth Engine tidak bisa diinisialisasi (%s). Citra RGB historis dimatikan.", exc)

app = FastAPI(title="Palm Health Monitoring API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==========================================
# 2. KOORDINAT KECAMATAN
# ==========================================

ALL_DISTRICTS = "Semua Kecamatan"

# Centroids for all 16 kecamatan in Rokan Hulu
DISTRICT_CENTERS = {
    "Bangun Purba": [0.9141, 100.191],
    "Bonai Darussalam": [1.1626, 100.8362],
    "Kabun": [0.465, 100.746],
    "Kepenuhan": [1.1327, 100.623],
    "Kepenuhan Hulu": [0.9896, 100.515],
    "Kunto Darussalam": [0.9194, 100.6873],
    "Pagaran Tapah Darussalam": [0.7698, 100.604],
    "Pendalian IV Koto": [0.5026, 100.4863],
    "Pendalian Iv Koto": [0.5026, 100.4863],
    "Rambah": [0.8262, 100.2607],
    "Rambah Hilir": [0.9735, 100.3607],
    "Rambah Samo": [0.8184, 100.434],
    "Rokan IV Koto": [0.5835, 100.3461],
    "Rokan Iv Koto": [0.5835, 100.3461],
    "Tambusai": [1.0991, 100.2624],
    "Tambusai Utara": [1.2855, 100.3142],
    "Tandun": [0.5873, 100.6077],
    "Ujung Batu": [0.6925, 100.5262],
    "Semua Kecamatan": [0.85, 100.45],
}

def normalize_district_name(name: str) -> str:
    norm = name.strip()
    if norm.lower() == "pendalian iv koto":
        return "Pendalian Iv Koto"
    if norm.lower() == "rokan iv koto":
        return "Rokan Iv Koto"
    return norm


# ==========================================
# 3. SENTINEL-2 CLOUD MASK
# ==========================================

def mask_sentinel2(image):

    scl = image.select("SCL")

    mask = (
        scl.neq(3)
        .And(scl.neq(8))
        .And(scl.neq(9))
        .And(scl.neq(10))
    )

    return (
        image.updateMask(mask)
        .copyProperties(image, ["system:time_start"])
    )


# ==========================================
# 4. CREATE SATELLITE & BOUNDARY IMAGES
# ==========================================

def create_satellite_image(target_roi, year: int = 2025):
    if year >= 2025:
        start_date = "2024-08-01"
        end_date = "2025-10-01"
    else:
        start_date = f"{year}-01-01"
        end_date = f"{year}-12-31"

    collection = (
        ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
        .filterBounds(target_roi)
        .filterDate(start_date, end_date)
        .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 80))
        .map(mask_sentinel2)
    )

    image = (
        collection
        .median()
        .clip(target_roi)
    )

    return image.select(["B4", "B3", "B2"])


# ==========================================
# 4. CITRA RGB HISTORIS (GEE) DENGAN CACHE BERBATAS WAKTU
# ==========================================

_SATELLITE_CACHE: dict[tuple[str, int], tuple[float, str | None]] = {}


def district_roi(norm_name: str):
    """Geometri kecamatan (atau seluruh kabupaten) dari GeoJSON lokal sebagai ee.Geometry."""
    if norm_name == ALL_DISTRICTS:
        try:
            from backend.geotiff_service import _load_district_geometries
        except ImportError:
            from geotiff_service import _load_district_geometries
        geoms = [ee.Geometry(g) for g in _load_district_geometries().values()]
        return ee.FeatureCollection([ee.Feature(g) for g in geoms]).geometry()
    geom = get_district_geometry(norm_name)
    return ee.Geometry(geom) if geom else None


def get_satellite_url(norm_name: str, year: int) -> str | None:
    """URL tile komposit Sentinel-2 RGB untuk tahun < 2025, disimpan maks. SATELLITE_URL_TTL detik."""
    if year >= 2025 or not GEE_READY:
        return None

    key = (norm_name, year)
    cached = _SATELLITE_CACHE.get(key)
    if cached and time.time() - cached[0] < SATELLITE_URL_TTL:
        return cached[1]

    url = None
    roi = district_roi(norm_name)
    if roi is not None:
        try:
            satellite_map = create_satellite_image(roi, year).getMapId(
                {"min": 0, "max": 3000, "gamma": 1.2}
            )
            url = satellite_map["tile_fetcher"].url_format
        except Exception as exc:
            logger.warning("Gagal membuat citra RGB %s %s: %s", norm_name, year, exc)
            return None
    _SATELLITE_CACHE[key] = (time.time(), url)
    return url


# ==========================================
# 5. LAYER PETA PER KECAMATAN
# ==========================================

def get_map_layers(
    district_name: str = "Rambah Hilir",
    citra_year: int = 2025,
    class_year: int = 2025,
    base_url: str = "http://localhost:8000/",
):
    norm_name = normalize_district_name(district_name)
    center = (
        DISTRICT_CENTERS.get(district_name)
        or DISTRICT_CENTERS.get(norm_name)
        or [0.9735, 100.3607]
    )
    zoom = 9 if norm_name == ALL_DISTRICTS else 11

    has_classification = get_geotiff_dataset(norm_name) is not None
    encoded_dist = quote(norm_name)
    tile_base = (
        f"{base_url}api/classification-tiles/{{z}}/{{x}}/{{y}}.png?district={encoded_dist}&v={data_version()}"
    )

    return {
        "allBoundaries": None,
        "boundary": None,
        "sawitCount": f"{tile_base}&mode=count" if has_classification else None,
        "sawitAnnual": f"{tile_base}&mode=annual&year={class_year}" if has_classification else None,
        "classificationAvailable": has_classification,
        # Data kesehatan (deret waktu NDVI/NBR per grid) baru diekstrak untuk Rambah Hilir
        "healthAvailable": get_health_registry().has(norm_name),
        "healthDistricts": get_health_registry().available(),
        "availableDistricts": available_districts(),
        "satellite": get_satellite_url(norm_name, citra_year),
        "source": "geotiff",
        "center": center,
        "zoom": zoom,
        "district": district_name,
        "citraYear": citra_year,
        "classYear": class_year,
    }


# ==========================================
# 6. STATISTIK LUAS (LOKAL)
# ==========================================

def calculate_statistics(district_name: str = "Rambah Hilir", year: int | None = None):
    norm_name = normalize_district_name(district_name)
    dataset = get_geotiff_dataset(norm_name)
    if dataset is not None:
        stats = dataset.calculate_statistics(year)
    else:
        # Belum ada raster klasifikasi: tampilkan luas wilayah saja
        stats = build_statistics(norm_name, [], year, district_area_ha(norm_name))
    return {**stats, "district": district_name}


# ==========================================
# 7. API ENDPOINTS
# ==========================================

@app.get("/")
def home():

    return {
        "message": "Palm Health Monitoring API",
        "status": "running"
    }


@app.get("/api/map-layers")
def map_layers(
    request: Request,
    district: str = Query("Rambah Hilir"),
    citra_year: int | None = Query(None, ge=2018, le=2026),
    class_year: int | None = Query(None, ge=2018, le=2026),
    year: int = Query(2025, ge=2018, le=2026),
):
    resolved_citra_year = citra_year if citra_year is not None else year
    resolved_class_year = class_year if class_year is not None else year
    return get_map_layers(
        district,
        resolved_citra_year,
        resolved_class_year,
        base_url=str(request.base_url),
    )


@app.get("/api/classification-tiles/{z}/{x}/{y}.png")
def classification_tiles(
    z: int,
    x: int,
    y: int,
    district: str = Query("Rambah Hilir"),
    mode: str = Query("annual"),
    year: int = Query(2025, ge=2018, le=2026),
):
    dataset = get_geotiff_dataset(normalize_district_name(district))
    if dataset is None:
        return Response(content=EMPTY_TILE_PNG, media_type="image/png")

    png_bytes = dataset.render_tile(z, x, y, mode=mode, year=year)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store" if png_bytes == EMPTY_TILE_PNG else "public, max-age=3600"},
    )


@app.get("/api/statistics")
def statistics(
    district: str = Query("Rambah Hilir"),
    year: int | None = Query(None, ge=2018, le=2026),
):

    return calculate_statistics(district, year)


@app.get("/api/anomaly-tiles/{z}/{x}/{y}.png")
def anomaly_tiles(
    z: int,
    x: int,
    y: int,
    district: str = Query("Rambah Hilir"),
    status: str = Query("all"),
    year: int | None = Query(None, ge=2018, le=2026),
    method: str = Query("lama", pattern="^(lama|baru)$"),
    min_depth: float = Query(0.0, ge=0.0, le=1.0),
):
    if method == "baru":
        # data kesehatan bersifat spasial: tile menggabungkan semua kecamatan yang tersedia
        png_bytes = get_health_registry().render_tile(
            z, x, y, status_filter=status, year_filter=year, min_depth=min_depth
        )
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    dataset = get_anomaly_dataset(district)
    if dataset is None:
        return Response(content=EMPTY_TILE_PNG, media_type="image/png")

    png_bytes = dataset.render_tile(z, x, y, status_filter=status, year_filter=year)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/api/anomaly-cell")
def anomaly_cell(
    lat: float = Query(...),
    lon: float = Query(...),
    district: str = Query("Rambah Hilir"),
    method: str = Query("lama", pattern="^(lama|baru)$"),
    min_depth: float = Query(0.0, ge=0.0, le=1.0),
):
    if method == "baru":
        cell = get_health_registry().find_nearest(lat, lon, min_depth=min_depth)
        return {"found": True, **cell} if cell else {"found": False}

    dataset = get_anomaly_dataset(district)
    if dataset is None:
        return {"found": False}

    cell = dataset.find_nearest_cell(lat, lon)
    if cell is None:
        return {"found": False}
    return {"found": True, **cell}


@app.get("/api/anomaly-summary")
def anomaly_summary(
    district: str = Query("Rambah Hilir"),
    method: str = Query("lama", pattern="^(lama|baru)$"),
    min_depth: float = Query(0.0, ge=0.0, le=1.0),
):
    if method == "baru":
        summary = get_health_registry().summary(normalize_district_name(district), min_depth)
        if summary is None:
            return {"available": False, "district": district}
        return {"available": True, "district": district, **summary}

    dataset = get_anomaly_dataset(district)
    if dataset is None:
        return {"available": False, "district": district}
    return {"available": True, "district": district, **dataset.summary}


@app.get("/api/cell-detail")
def cell_detail(
    lat: float = Query(...),
    lon: float = Query(...),
    district: str = Query("Rambah Hilir"),
    min_depth: float = Query(0.0, ge=0.0, le=1.0),
):
    """Detail satu grid 30 m: deret waktu NDVI/NBR, kejadian drop (metode baru) dan angka metode lama."""
    # grid terdekat dari kecamatan mana pun yang punya data kesehatan
    cell = get_health_registry().find_nearest(lat, lon, min_depth=min_depth)
    if cell is None:
        return {"found": False}

    row = cell["row"]
    store = get_timeseries_store(cell["districtSlug"])
    timeseries = store.analyse(row) if store else None

    # metode lama baru tersedia untuk Rambah Hilir
    lama_ds = get_anomaly_dataset("Rambah Hilir") if cell["districtSlug"] == "rambah_hilir" else None
    lama = lama_ds.cell_by_row(row) if lama_ds else None
    if lama is not None and lama["cellId"] != cell["cellId"]:
        lama = None  # urutan baris berbeda: jangan tampilkan angka yang salah sel

    return {
        "found": True,
        "cellId": cell["cellId"],
        "district": cell["district"],
        "latitude": cell["latitude"],
        "longitude": cell["longitude"],
        "metodeBaru": cell,
        "metodeLama": lama,
        "timeseries": timeseries,
        "timeseriesAvailable": timeseries is not None,
    }
