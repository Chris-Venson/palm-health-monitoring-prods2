"""
Port Python dari christ2-voting-8-tahun.js (Section 1-16, 19-20) untuk ekspor GeoTIFF
klasifikasi sawit tahunan 2018-2025 per kecamatan, diunduh langsung lewat
ee.data.computePixels (bukan Export ke Drive).

Metode (tidak diubah dari skrip acuan):
  - Sentinel-2 SR HARMONIZED + S2_CLOUD_PROBABILITY (join system:index, notNull),
    CLOUDY_PIXEL_PERCENTAGE < 80, probability < 60, SCL bukan 3/8/9/10.
  - 9 fitur: B2,B3,B4,EVI,NDRe2,CIre,NDWI,NDII,SWIR_ratio (skala 0-10000, sama dengan JS).
  - Model 1 Tanaman vs Non-Tanaman & Model 2 Sawit vs Hutan, smileRandomForest(300),
    dilatih SEKALI pada komposit median 2024 ROI Rambah Hilir ('2024-01-01'..'2025-01-01'),
    sampleRegions scale 20 tileScale 4, split 80/20 per kelas randomColumn seed 42.
  - Per tahun: median -> extractFeatures -> clip(roi kecamatan target) -> classify ->
    sawit = constant(0).where(tanaman==1 & sawit_hutan==1, 1).updateMask(tanaman.mask()).
    Tahun tanpa scene -> citra bermasker penuh.
  - sawit_year_count = annualSawit.sum() (dihitung lokal: jumlah tahun bernilai 1,
    mengabaikan nodata; 255 bila semua tahun nodata) -> identik dengan ImageCollection.sum().
"""
import json
import math
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import ee
import numpy as np

GEE_PROJECT = "ardent-particle-480118-k7"

ASSETS = {
    "sawit_muda": "users/ievankaa/sawitMuda",
    "sawit_remaja": "projects/proyek-ds-488707/assets/sawitRemaja",
    "sawit_dewasa": "projects/proyek-ds-488108/assets/sawitDewasa",
    "hutan_lebat": "projects/proyek-ds-488108/assets/hutan",
    "hutan_tidak_lebat": "users/ievankaa/hutanTidakLebat",
    "tanah": "projects/proyek-ds-488707/assets/tanah",
    "urban": "users/mhakimgf/urban",
    "aspal": "users/mhakimgf/aspal",
    "air": "users/mhakimgf/air",
}
GADM = "projects/proyek-ds-488707/assets/gadm41_IDN_3"
TRAINING_KECAMATAN = "Rambah Hilir"

START_YEAR, END_YEAR = 2018, 2025
YEARS = list(range(START_YEAR, END_YEAR + 1))
CLOUD_PROB_THRESHOLD = 60
MAX_SCENE_CLOUD = 80
SCALE = 20
PREDICTION_BANDS = ["B2", "B3", "B4", "EVI", "NDRe2", "CIre", "NDWI", "NDII", "SWIR_ratio"]
FINAL_BANDS = ["B2", "B3", "B4", "B5", "B6", "B8", "B11", "B12", "SCL"]
NODATA = 255


def init():
    ee.Initialize(project=GEE_PROJECT)


def get_roi(name):
    fc = ee.FeatureCollection(GADM).filter(ee.Filter.eq("NAME_2", "Rokan Hulu")).filter(
        ee.Filter.eq("NAME_3", name))
    return fc.geometry(), fc


def mask_cloud(image):
    cloud_prob = ee.Image(image.get("cloud_mask")).select("probability")
    scl = image.select("SCL")
    is_not_cloud = cloud_prob.lt(CLOUD_PROB_THRESHOLD)
    scl_mask = scl.neq(3).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10))
    return (image.updateMask(is_not_cloud).updateMask(scl_mask)
            .select(FINAL_BANDS).copyProperties(image, image.propertyNames()))


def get_s2_collection(roi, start, end):
    s2_raw = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(roi)
              .filterDate(start, end).filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", MAX_SCENE_CLOUD)))
    s2_cp = ee.ImageCollection("COPERNICUS/S2_CLOUD_PROBABILITY").filterBounds(roi).filterDate(start, end)
    joined = ee.Join.saveFirst("cloud_mask").apply(
        primary=s2_raw, secondary=s2_cp,
        condition=ee.Filter.equals(leftField="system:index", rightField="system:index"))
    matched = ee.ImageCollection(joined).filter(ee.Filter.notNull(["cloud_mask"]))
    return matched.map(mask_cloud).filterBounds(roi)


def extract_features(image):
    b2, b3, b4 = image.select("B2"), image.select("B3"), image.select("B4")
    b5, b6, b8 = image.select("B5"), image.select("B6"), image.select("B8")
    b11, b12 = image.select("B11"), image.select("B12")
    ndwi = image.normalizedDifference(["B3", "B8"]).rename("NDWI")
    evi = image.expression("2.5 * ((NIR - RED) / (NIR + 6 * RED - 7.5 * BLUE + 1))",
                           {"NIR": b8, "RED": b4, "BLUE": b2}).rename("EVI")
    ndre2 = image.normalizedDifference(["B8", "B6"]).rename("NDRe2")
    cire = image.expression("(NIR / RE) - 1", {"NIR": b8, "RE": b5}).rename("CIre")
    swir_ratio = image.expression("SWIR1 / SWIR2", {"SWIR1": b11, "SWIR2": b12}).rename("SWIR_ratio")
    ndii = image.normalizedDifference(["B8", "B11"]).rename("NDII")
    return ee.Image.cat([b2, b3, b4, evi, ndre2, cire, ndwi, ndii, swir_ratio])


def get_samples():
    order = ["sawit_muda", "sawit_remaja", "sawit_dewasa", "hutan_lebat", "hutan_tidak_lebat",
             "tanah", "urban", "aspal", "air"]
    samples = None
    for kelas, key in enumerate(order):
        fc = ee.FeatureCollection(ASSETS[key]).map(lambda f, k=kelas: f.set("kelas", k))
        samples = fc if samples is None else samples.merge(fc)
    return samples


def _split(fc, prop):
    train, val = ee.FeatureCollection([]), ee.FeatureCollection([])
    for c in [0, 1]:
        subset = fc.filter(ee.Filter.eq(prop, c)).randomColumn("random", 42)
        train = train.merge(subset.filter(ee.Filter.lt("random", 0.8)))
        val = val.merge(subset.filter(ee.Filter.gte("random", 0.8)))
    return train, val


def train_classifiers():
    """Persis Section 7-13 JS: ROI training = Rambah Hilir, komposit 2024."""
    roi_train, _ = get_roi(TRAINING_KECAMATAN)
    training_col = get_s2_collection(roi_train, "2024-01-01", "2025-01-01")
    training_features = extract_features(training_col.median()).clip(roi_train)
    sample_data = training_features.sampleRegions(
        collection=get_samples(), properties=["kelas"], scale=SCALE, tileScale=4, geometries=False)

    sample_tn = sample_data.map(lambda f: f.set("tanaman", ee.Number(f.get("kelas")).lte(4).toInt()))
    train_tn, val_tn = _split(sample_tn, "tanaman")

    sample_sh = sample_data.filter(ee.Filter.lte("kelas", 4)).map(
        lambda f: f.set("sawit_hutan", ee.Number(f.get("kelas")).lte(2).toInt()))
    train_sh, val_sh = _split(sample_sh, "sawit_hutan")

    clf_tn = ee.Classifier.smileRandomForest(300).train(
        features=train_tn, classProperty="tanaman", inputProperties=PREDICTION_BANDS)
    clf_sh = ee.Classifier.smileRandomForest(300).train(
        features=train_sh, classProperty="sawit_hutan", inputProperties=PREDICTION_BANDS)
    extras = {"training_scene_count": training_col.size(), "val_tn": val_tn, "val_sh": val_sh,
              "train_tn": train_tn, "train_sh": train_sh}
    return clf_tn, clf_sh, extras


def classify_year(year, roi, clf_tn, clf_sh):
    """Persis Section 15 JS (versi FIXED dengan updateMask(tanaman.mask()))."""
    year = ee.Number(year)
    start = ee.Date.fromYMD(year, 1, 1)
    end = start.advance(1, "year")
    collection = get_s2_collection(roi, start, end)
    scene_count = collection.size()
    empty = (ee.Image.constant(0).toByte().rename("sawit").updateMask(ee.Image.constant(0))
             .set("year", year).set("scene_count", scene_count))

    features = extract_features(collection.median()).clip(roi)
    tanaman = features.classify(clf_tn).rename("tanaman")
    sawit_hutan = features.classify(clf_sh).updateMask(tanaman.eq(1)).rename("sawit_hutan")
    sawit = (ee.Image.constant(0).where(tanaman.eq(1).And(sawit_hutan.eq(1)), 1)
             .toByte().rename("sawit").updateMask(tanaman.mask())
             .set("year", year).set("scene_count", scene_count))
    return ee.Image(ee.Algorithms.If(scene_count.gt(0), sawit, empty))


def scene_counts(roi):
    out = {}
    for y in YEARS:
        out[y] = get_s2_collection(roi, f"{y}-01-01", f"{y + 1}-01-01").size()
    return ee.Dictionary({str(k): v for k, v in out.items()}).getInfo()


def build_annual_stack(roi, clf_tn, clf_sh):
    """8 band sawit_YYYY, uint8, nodata (masked / di luar ROI) = 255."""
    bands = []
    for y in YEARS:
        img = classify_year(y, roi, clf_tn, clf_sh)
        # sameFootprint=False: tanpa ini, piksel di luar footprint clip(roi) tetap kosong dan
        # ditulis 0 oleh computePixels (itu yang terjadi di file acuan: di luar kecamatan = 0).
        bands.append(img.unmask(NODATA, False).toUint8().rename(f"sawit_{y}"))
    return ee.Image.cat(bands)


# ---------------------------------------------------------------------------
# Grid & unduhan
# ---------------------------------------------------------------------------

def grid_for_roi(roi, crs):
    """Kotak pembatas ROI di CRS target, di-snap ke kelipatan 20 m."""
    coords = roi.bounds(1, crs).coordinates().get(0).getInfo()
    xs = [c[0] for c in coords]
    ys = [c[1] for c in coords]
    x0 = math.floor(min(xs) / SCALE) * SCALE - SCALE
    x1 = math.ceil(max(xs) / SCALE) * SCALE + SCALE
    y0 = math.floor(min(ys) / SCALE) * SCALE - SCALE
    y1 = math.ceil(max(ys) / SCALE) * SCALE + SCALE
    return {"crs": crs, "x0": x0, "y1": y1, "width": int((x1 - x0) // SCALE), "height": int((y1 - y0) // SCALE)}


def fetch_tile(image, band_names, crs, x0, y1, w, h, retries=6):
    req = {
        "expression": image.select(band_names),
        "fileFormat": "NUMPY_NDARRAY",
        "grid": {
            "dimensions": {"width": w, "height": h},
            "affineTransform": {"scaleX": SCALE, "shearX": 0, "translateX": x0,
                                "shearY": 0, "scaleY": -SCALE, "translateY": y1},
            "crsCode": crs,
        },
    }
    last = None
    for attempt in range(retries):
        try:
            arr = ee.data.computePixels(req)
            return np.stack([np.asarray(arr[b], dtype=np.uint8) for b in band_names])
        except Exception as e:  # noqa
            last = e
            msg = str(e)
            wait = min(300, 15 * (2 ** attempt))
            print(f"    [retry {attempt + 1}/{retries}] tile x0={x0} y1={y1}: {msg[:200]} -> tunggu {wait}s", flush=True)
            time.sleep(wait)
    raise last


def download_stack(image, band_names, grid, cache_dir: Path, tile=512, workers=6, log=print):
    cache_dir.mkdir(parents=True, exist_ok=True)
    W, H = grid["width"], grid["height"]
    out = np.full((len(band_names), H, W), NODATA, dtype=np.uint8)
    jobs = []
    for r0 in range(0, H, tile):
        for c0 in range(0, W, tile):
            h = min(tile, H - r0)
            w = min(tile, W - c0)
            jobs.append((r0, c0, h, w))
    log(f"  grid {W}x{H} px, {len(jobs)} tile {tile}px, {workers} worker")

    def run(job):
        r0, c0, h, w = job
        f = cache_dir / f"t_{r0}_{c0}_{h}_{w}.npy"
        if f.exists():
            return job, np.load(f)
        t = time.time()
        a = fetch_tile(image, band_names, grid["crs"], grid["x0"] + c0 * SCALE, grid["y1"] - r0 * SCALE, w, h)
        np.save(f, a)
        return job, a, time.time() - t

    done = 0
    failed = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run, j): j for j in jobs}
        for fu in as_completed(futs):
            j = futs[fu]
            try:
                res = fu.result()
                (r0, c0, h, w), a = res[0], res[1]
                out[:, r0:r0 + h, c0:c0 + w] = a
                done += 1
                dt = f" {res[2]:.0f}s" if len(res) > 2 else " (cache)"
                log(f"  tile {done}/{len(jobs)} r{r0} c{c0}{dt}")
            except Exception as e:  # noqa
                failed.append(j)
                log(f"  TILE GAGAL {j}: {str(e)[:300]}")
    if failed:
        raise RuntimeError(f"{len(failed)} tile gagal: {failed}")
    return out


def add_year_count(annual):
    """annualSawit.sum(): jumlah tahun sawit dari tahun valid; 255 bila tidak ada tahun valid."""
    valid = annual != NODATA
    cnt = np.where(valid, annual, 0).sum(axis=0).astype(np.uint8)
    cnt[~valid.any(axis=0)] = NODATA
    return np.concatenate([annual, cnt[None]], axis=0)


def write_geotiff(path, data, grid):
    import rasterio
    from rasterio.transform import Affine
    tr = Affine(SCALE, 0, grid["x0"], 0, -SCALE, grid["y1"])
    profile = dict(driver="GTiff", dtype="uint8", nodata=NODATA, width=data.shape[2], height=data.shape[1],
                   count=data.shape[0], crs=grid["crs"], transform=tr, tiled=True, blockxsize=256,
                   blockysize=256, compress="lzw", interleave="pixel")
    tmp = Path(str(path) + ".tmp.tif")
    with rasterio.open(tmp, "w", **profile) as dst:
        dst.write(data)
        descs = [f"sawit_{y}" for y in YEARS] + ["sawit_year_count"]
        for i, d in enumerate(descs, start=1):
            dst.set_band_description(i, d)
    tmp.replace(path)
