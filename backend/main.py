import os
from pathlib import Path

import ee
from fastapi import FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from functools import lru_cache
from urllib.parse import quote

try:
    from backend.anomaly_service import EMPTY_TILE_PNG, get_anomaly_dataset
    from backend.geotiff_service import get_geotiff_dataset
    from backend.metode_baru_service import get_metode_baru_dataset
except ImportError:
    from anomaly_service import EMPTY_TILE_PNG, get_anomaly_dataset
    from geotiff_service import get_geotiff_dataset
    from metode_baru_service import get_metode_baru_dataset

# ==========================================
# 1. INITIALIZE GOOGLE EARTH ENGINE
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
# Lokasi aset klasifikasi sawit (raster count & annual per kecamatan)
ASSET_ROOT = os.getenv("GEE_ASSET_ROOT", "projects/proyek-ds-488707/assets").rstrip("/")
# Batas administrasi GADM level 3
GADM_COLLECTION = os.getenv("GEE_GADM_ASSET", f"{ASSET_ROOT}/gadm41_IDN_3")

ee.Initialize(project=PROJECT_ID)

app = FastAPI(title="Palm Health Monitoring API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==========================================
# 2. ASSETS & COORDINATE LOOKUP
# ==========================================


DISTRICT_SAWIT_ASSETS = {
    "Rambah Hilir": f"{ASSET_ROOT}/sawit_classification_count_2015_2025",
    "Bangun Purba": f"{ASSET_ROOT}/sawit_count_bangun_purba_2015_2025",
    "Bonai Darussalam": f"{ASSET_ROOT}/sawit_count_bonai_darussalam_2015_2025",
    "Kabun": f"{ASSET_ROOT}/sawit_count_kabun_2015_2025",
}

DISTRICT_ANNUAL_ASSETS = {
    "Rambah Hilir": f"{ASSET_ROOT}/sawit_annual_rambah_hilir_2018_2025",
    "Bangun Purba": f"{ASSET_ROOT}/sawit_annual_bangun_purba_2018_2025",
    "Bonai Darussalam": f"{ASSET_ROOT}/sawit_annual_bonai_darussalam_2018_2025",
}

default_sawit_count = ee.Image(f"{ASSET_ROOT}/sawit_classification_count_2015_2025")


def get_district_boundary(norm_name: str) -> ee.FeatureCollection:
    rokan_hulu = ee.FeatureCollection(GADM_COLLECTION).filter(
        ee.Filter.eq("NAME_2", "Rokan Hulu")
    )
    if norm_name == "Semua Kecamatan":
        return rokan_hulu
    return rokan_hulu.filter(ee.Filter.eq("NAME_3", norm_name))


def get_sawit_image(norm_name: str) -> ee.Image:
    if norm_name in DISTRICT_SAWIT_ASSETS:
        return ee.Image(DISTRICT_SAWIT_ASSETS[norm_name]).select("sawit_year_count")

    if norm_name == "Semua Kecamatan":
        clipped_images = [
            ee.Image(asset_id)
            .select("sawit_year_count")
            .clip(get_district_boundary(dist_name).geometry())
            for dist_name, asset_id in DISTRICT_SAWIT_ASSETS.items()
        ]
        return ee.ImageCollection(clipped_images).mosaic()

    return default_sawit_count.select("sawit_year_count")


def get_annual_sawit_image(norm_name: str, year: int) -> ee.Image | None:
    band_name = f"sawit_{year}"
    if norm_name in DISTRICT_ANNUAL_ASSETS:
        return ee.Image(DISTRICT_ANNUAL_ASSETS[norm_name]).select(band_name)

    if norm_name == "Semua Kecamatan" and DISTRICT_ANNUAL_ASSETS:
        clipped_images = [
            ee.Image(asset_id)
            .select(band_name)
            .clip(get_district_boundary(dist_name).geometry())
            for dist_name, asset_id in DISTRICT_ANNUAL_ASSETS.items()
        ]
        return ee.ImageCollection(clipped_images).mosaic()

    return None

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


def create_boundary_image(feature_collection, width=5):

    boundary_image = (
        ee.Image()
        .byte()
        .paint(feature_collection, 1, width)
        .selfMask()
    )

    return boundary_image


@lru_cache(maxsize=1)
def get_all_boundaries_tile_url():
    all_districts = (
        ee.FeatureCollection(GADM_COLLECTION)
        .filter(ee.Filter.eq("NAME_2", "Rokan Hulu"))
    )
    # Increase width to 2 or 3 for thicker outlines
    all_boundary_img = create_boundary_image(all_districts, width=3)
    map_id = all_boundary_img.getMapId({"palette": ["FFFFFF"]})
    return map_id["tile_fetcher"].url_format


# ==========================================
# 5. GENERATE MAP TILE URLS PER KECAMATAN
# ==========================================

@lru_cache(maxsize=256)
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
    zoom = 9 if norm_name == "Semua Kecamatan" else 11

    geotiff_ds = get_geotiff_dataset(norm_name)
    if geotiff_ds is not None:
        satellite_url = None
        if citra_year < 2025:
            dist_roi = get_district_boundary(norm_name).geometry()
            satellite_img = create_satellite_image(dist_roi, citra_year)
            satellite_map = satellite_img.getMapId({
                "min": 0,
                "max": 3000,
                "gamma": 1.2
            })
            satellite_url = satellite_map["tile_fetcher"].url_format

        encoded_dist = quote(norm_name)
        return {
            "allBoundaries": None,
            "boundary": None,
            "sawitCount": f"{base_url}api/classification-tiles/{{z}}/{{x}}/{{y}}.png?district={encoded_dist}&mode=count",
            "sawitAnnual": f"{base_url}api/classification-tiles/{{z}}/{{x}}/{{y}}.png?district={encoded_dist}&mode=annual&year={class_year}",
            "satellite": satellite_url,
            "source": "geotiff",
            "center": center,
            "zoom": zoom,
            "district": district_name,
            "citraYear": citra_year,
            "classYear": class_year,
        }

    dist_boundary = get_district_boundary(norm_name)

    dist_roi = dist_boundary.geometry()

    # Sentinel-2 RGB composite only generated for historical years (< 2025)
    satellite_url = None
    if citra_year < 2025:
        satellite_img = create_satellite_image(dist_roi, citra_year)
        satellite_map = satellite_img.getMapId({
            "min": 0,
            "max": 3000,
            "gamma": 1.2
        })
        satellite_url = satellite_map["tile_fetcher"].url_format

    # Thicker active boundary (width=4)
    boundary_map = create_boundary_image(dist_boundary, width=4).getMapId({
        "palette": ["FFFFFF"]
    })

    sawit_img = get_sawit_image(norm_name)
    count_map = sawit_img.clip(dist_roi).getMapId({
        "min": 0,
        "max": 11,
        "palette": [
            "67000d", "a50f15", "cb181d", "ef3b2c",
            "fb6a4a", "c7e9c0", "a1d99b", "74c476",
            "41ab5d", "238b45", "006d2c", "00441b"
        ]
    })

    annual_url = None
    annual_img = get_annual_sawit_image(norm_name, class_year)
    if annual_img is not None:
        annual_map = annual_img.clip(dist_roi).getMapId({
            "min": 0,
            "max": 1,
            "palette": ["cb181d", "238b45"],
        })
        annual_url = annual_map["tile_fetcher"].url_format

    return {
        "allBoundaries": get_all_boundaries_tile_url(),
        "boundary": boundary_map["tile_fetcher"].url_format,
        "sawitCount": count_map["tile_fetcher"].url_format,
        "sawitAnnual": annual_url,
        "satellite": satellite_url,
        "source": "gee",
        "center": center,
        "zoom": zoom,
        "district": district_name,
        "citraYear": citra_year,
        "classYear": class_year,
    }


# ==========================================
# 6. CALCULATE AREA STATISTICS (GEE)
# ==========================================

@lru_cache(maxsize=128)
def calculate_statistics(district_name: str = "Rambah Hilir", year: int | None = None):
    norm_name = normalize_district_name(district_name)

    geotiff_ds = get_geotiff_dataset(norm_name)
    if geotiff_ds is not None:
        return geotiff_ds.calculate_statistics(year)

    dist_boundary = get_district_boundary(norm_name)

    dist_roi = dist_boundary.geometry()
    pixel_area_ha = ee.Image.pixelArea().divide(10000)

    annual_img = get_annual_sawit_image(norm_name, year) if year is not None else None
    prev_annual_img = (
        get_annual_sawit_image(norm_name, year - 1)
        if year is not None and year > 2018 and annual_img is not None
        else None
    )

    if annual_img is not None:
        sawit_mask = annual_img.eq(1)
        non_sawit_mask = annual_img.eq(0)
        source = f"annual_{year}"
    else:
        sawit_img = get_sawit_image(norm_name)
        sawit_mask = sawit_img.gte(5)
        non_sawit_mask = sawit_img.lt(5).And(sawit_img.gte(0))
        source = "count_2015_2025"

    bands = [
        pixel_area_ha.rename("total_area"),
        pixel_area_ha.updateMask(sawit_mask).rename("sawit_area"),
        pixel_area_ha.updateMask(non_sawit_mask).rename("non_sawit_area"),
    ]
    if prev_annual_img is not None:
        bands.extend([
            pixel_area_ha.updateMask(prev_annual_img.eq(1)).rename("prev_sawit_area"),
            pixel_area_ha.updateMask(prev_annual_img.eq(0)).rename("prev_non_sawit_area"),
        ])

    # Combine calculations into single reduceRegion call for speed
    combined = ee.Image.cat(bands)

    stats = combined.reduceRegion(
        reducer=ee.Reducer.sum(),
        geometry=dist_roi,
        scale=30,
        maxPixels=1e9,
    ).getInfo()

    total_area = float(stats.get("total_area") or 0.0)
    sawit_area = float(stats.get("sawit_area") or 0.0)
    non_sawit_area = float(stats.get("non_sawit_area") or 0.0)

    classified_area = sawit_area + non_sawit_area
    unidentified_area = max(0.0, total_area - classified_area)

    sawit_pct = round((sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
    non_sawit_pct = round((non_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
    unidentified_pct = round((unidentified_area / total_area * 100), 2) if total_area > 0 else 0.0

    sawit_delta_ha = None
    sawit_delta_pct = None
    non_sawit_delta_ha = None
    non_sawit_delta_pct = None

    if prev_annual_img is not None:
        prev_sawit_area = float(stats.get("prev_sawit_area") or 0.0)
        prev_non_sawit_area = float(stats.get("prev_non_sawit_area") or 0.0)
        prev_sawit_pct = round((prev_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0
        prev_non_sawit_pct = round((prev_non_sawit_area / total_area * 100), 2) if total_area > 0 else 0.0

        sawit_delta_ha = round(sawit_area - prev_sawit_area, 2)
        sawit_delta_pct = round(sawit_pct - prev_sawit_pct, 2)
        non_sawit_delta_ha = round(non_sawit_area - prev_non_sawit_area, 2)
        non_sawit_delta_pct = round(non_sawit_pct - prev_non_sawit_pct, 2)

    has_data = classified_area > 100.0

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
        "unidentifiedPct": unidentified_pct,
        "hasData": has_data,
    }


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
        headers={"Cache-Control": "public, max-age=3600"},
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
        dataset = get_metode_baru_dataset(district)
        if dataset is None:
            return Response(content=EMPTY_TILE_PNG, media_type="image/png")
        png_bytes = dataset.render_tile(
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
        dataset = get_metode_baru_dataset(district)
        cell = dataset.find_nearest_cell(lat, lon, min_depth=min_depth) if dataset else None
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
        dataset = get_metode_baru_dataset(district)
        if dataset is None:
            return {"available": False, "district": district}
        return {"available": True, "district": district, **dataset.summary(min_depth)}

    dataset = get_anomaly_dataset(district)
    if dataset is None:
        return {"available": False, "district": district}
    return {"available": True, "district": district, **dataset.summary}
