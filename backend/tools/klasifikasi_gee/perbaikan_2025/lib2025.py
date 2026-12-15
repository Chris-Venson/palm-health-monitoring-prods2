"""
Pustaka untuk perbaikan band sawit_2025.

Metode kandidat:
  a  : RF dilatih ulang pada komposit 2025 Rambah Hilir, titik latih & parameter sama
       (smileRandomForest(300), split 80/20 seed 42), lalu diterapkan ke komposit 2025.
  b1 : model 2024 (asli) + pencocokan kuantil 9 fitur komposit 2025 -> 2024, dihitung per
       kecamatan dari titik acak di seluruh piksel valid kecamatan.
  b2 : sama dengan b1, tetapi titik acak hanya dari piksel STABIL 2019-2024 (kelas sama
       di keenam tahun, sawit maupun non-sawit) menurut raster tahunan yang ada.
Semua metode memakai pra-pemrosesan, komposit median, fitur, dan aturan masker yang identik
dengan sawit_pipeline.py (port christ2-voting-8-tahun.js).
"""
import json
import sys
from pathlib import Path

import ee
import numpy as np

BASE = Path("C:/Users/Lenovo/Desktop/PRODS/EKSPOR_KLASIFIKASI_KECAMATAN")
sys.path.insert(0, str(BASE))
import sawit_pipeline as sp  # noqa: E402

REF_RH = Path("C:/Users/Lenovo/Desktop/PRODS/palm-health-monitoring-prods2/backend/data/geotiff/"
              "sawit_combined_rambah_hilir_2018_2025.tif")
HASIL = BASE / "hasil"
KANDIDAT = BASE / "v2" / "kandidat"

KECAMATAN = ["Bangun Purba", "Bonai Darussalam", "Kabun", "Kepenuhan", "Kepenuhan Hulu",
             "Kunto Darussalam", "Pagaran Tapah Darussalam", "Pendalian Iv Koto", "Rambah",
             "Rambah Samo", "Rokan Iv Koto", "Tambusai", "Tambusai Utara", "Tandun", "Ujung Batu",
             "Rambah Hilir"]
QUANTILES = [0.5, 1, 2] + list(range(5, 96, 5)) + [98, 99, 99.5]


def init_retry(tries=10):
    """ee.Initialize dengan backoff (proyek bisa dalam Restricted Mode / dipakai proses lain)."""
    import time
    for k in range(tries):
        try:
            sp.init()
            return
        except Exception as e:  # noqa
            if k == tries - 1:
                raise
            wait = min(300, 20 * 2 ** k)
            print(f"    [init retry {k + 1}/{tries}] {str(e)[:120]} -> tunggu {wait}s", flush=True)
            time.sleep(wait)


def slug(name):
    return name.strip().lower().replace(" ", "_")


def source_path(name):
    """Raster 2018-2025 'sumber' (band 2018-2024 dipertahankan dari sini)."""
    if name == "Rambah Hilir":
        return REF_RH
    return HASIL / f"sawit_combined_{slug(name)}_2018_2025.tif"


def read_source(name):
    """-> (data[9,H,W] uint8, grid dict, inside-mask bool[H,W], profile)."""
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom
    p = source_path(name)
    with rasterio.open(p) as d:
        data = d.read()
        grid = {"crs": d.crs.to_string(), "x0": d.transform.c, "y1": d.transform.f,
                "width": d.width, "height": d.height}
        tr, crs, prof = d.transform, d.crs, d.profile
        desc = d.descriptions
    assert list(desc) == [f"sawit_{y}" for y in sp.YEARS] + ["sawit_year_count"], desc
    if name == "Rambah Hilir":
        # di file acuan, piksel di luar poligon bernilai 0 (bukan 255) -> pakai poligon GADM
        geom = json.load(open(BASE / "rambah_hilir_geom.json"))
        inside = geometry_mask([transform_geom("EPSG:4326", crs, geom)], out_shape=data.shape[1:],
                               transform=tr, invert=True)
    else:
        inside = data[7] != sp.NODATA
    return data, grid, inside, prof


# ---------------------------------------------------------------------------
# Klasifier
# ---------------------------------------------------------------------------

def train_classifiers_year(year):
    """Persis sp.train_classifiers(), hanya tahun komposit latih yang diganti."""
    roi_train, _ = sp.get_roi(sp.TRAINING_KECAMATAN)
    col = sp.get_s2_collection(roi_train, f"{year}-01-01", f"{year + 1}-01-01")
    feats = sp.extract_features(col.median()).clip(roi_train)
    sample_data = feats.sampleRegions(collection=sp.get_samples(), properties=["kelas"],
                                      scale=sp.SCALE, tileScale=4, geometries=False)
    sample_tn = sample_data.map(lambda f: f.set("tanaman", ee.Number(f.get("kelas")).lte(4).toInt()))
    train_tn, val_tn = sp._split(sample_tn, "tanaman")
    sample_sh = sample_data.filter(ee.Filter.lte("kelas", 4)).map(
        lambda f: f.set("sawit_hutan", ee.Number(f.get("kelas")).lte(2).toInt()))
    train_sh, val_sh = sp._split(sample_sh, "sawit_hutan")
    clf_tn = ee.Classifier.smileRandomForest(300).train(
        features=train_tn, classProperty="tanaman", inputProperties=sp.PREDICTION_BANDS)
    clf_sh = ee.Classifier.smileRandomForest(300).train(
        features=train_sh, classProperty="sawit_hutan", inputProperties=sp.PREDICTION_BANDS)
    return clf_tn, clf_sh, {"val_tn": val_tn, "val_sh": val_sh}


def features_year(roi, year):
    col = sp.get_s2_collection(roi, f"{year}-01-01", f"{year + 1}-01-01")
    return sp.extract_features(col.median()), col.size()


def classify_features(features, roi, clf_tn, clf_sh, scene_count):
    """Section 15 JS: sama dengan sp.classify_year, tetapi menerima citra fitur."""
    features = features.clip(roi)
    tanaman = features.classify(clf_tn).rename("tanaman")
    sawit_hutan = features.classify(clf_sh).updateMask(tanaman.eq(1)).rename("sawit_hutan")
    sawit = (ee.Image.constant(0).where(tanaman.eq(1).And(sawit_hutan.eq(1)), 1)
             .toByte().rename("sawit").updateMask(tanaman.mask()))
    empty = ee.Image.constant(0).toByte().rename("sawit").updateMask(ee.Image.constant(0))
    img = ee.Image(ee.Algorithms.If(ee.Number(scene_count).gt(0), sawit, empty))
    return img.unmask(sp.NODATA, False).toUint8().rename("sawit_2025")


# ---------------------------------------------------------------------------
# Pencocokan kuantil
# ---------------------------------------------------------------------------

def sample_points(name, mode, n=8000, seed=42):
    """Titik acak (lon, lat) di pusat piksel: mode 'semua' = semua piksel valid 2019-2025,
    'stabil' = kelas sama di semua tahun 2019-2024."""
    from rasterio.transform import Affine
    from rasterio.warp import transform as wtransform
    data, grid, inside, _ = read_source(name)
    yrs = data[1:7]  # 2019..2024
    valid = inside & (yrs != sp.NODATA).all(axis=0) & (data[7] != sp.NODATA)
    if mode == "stabil":
        valid &= (yrs == yrs[0]).all(axis=0)
    rr, cc = np.nonzero(valid)
    rng = np.random.default_rng(seed)
    idx = rng.choice(rr.size, size=min(n, rr.size), replace=False)
    rr, cc = rr[idx], cc[idx]
    tr = Affine(sp.SCALE, 0, grid["x0"], 0, -sp.SCALE, grid["y1"])
    xs, ys = tr * (cc + 0.5, rr + 0.5)
    lon, lat = wtransform(grid["crs"], "EPSG:4326", list(xs), list(ys))
    frac_sawit = float((data[6][rr, cc] == 1).mean())
    return list(zip(lon, lat)), {"n_kandidat": int(valid.sum()), "n": int(idx.size),
                                 "frac_sawit2024_sampel": round(frac_sawit, 4)}


def getinfo_retry(obj, tries=8):
    """getInfo dengan backoff eksponensial untuk error kuota/konkurensi (429) GEE."""
    import time
    for k in range(tries):
        try:
            return obj.getInfo()
        except Exception as e:  # noqa
            msg = str(e)
            if k == tries - 1 or not any(t in msg for t in ("Too Many", "429", "concurren", "quota", "timed out", "503", "500")):
                raise
            wait = min(300, 20 * 2 ** k)
            print(f"    [getInfo retry {k + 1}/{tries}] {msg[:120]} -> tunggu {wait}s", flush=True)
            time.sleep(wait)


def fetch_feature_samples(roi, pts):
    f24, _ = features_year(roi, 2024)
    f25, _ = features_year(roi, 2025)
    img = f24.rename([b + "_24" for b in sp.PREDICTION_BANDS]).addBands(
        f25.rename([b + "_25" for b in sp.PREDICTION_BANDS]))
    out = {}
    for i in range(0, len(pts), 2000):
        chunk = pts[i:i + 2000]
        fc = ee.FeatureCollection([ee.Feature(ee.Geometry.Point([float(x), float(y)])) for x, y in chunk])
        s = img.sampleRegions(collection=fc, scale=sp.SCALE, tileScale=4, geometries=False)
        cols = [b + "_24" for b in sp.PREDICTION_BANDS] + [b + "_25" for b in sp.PREDICTION_BANDS]
        d = getinfo_retry(ee.Dictionary({c: s.aggregate_array(c) for c in cols}))
        for c in cols:
            out.setdefault(c, []).extend(d[c])
    return {k: np.asarray(v, dtype=float) for k, v in out.items()}


def build_mapping(samples):
    """Per fitur: x = kuantil 2025, y = kuantil 2024 (fungsi linear sepotong-sepotong, monoton),
    di luar rentang diperpanjang dengan kemiringan 1 (geser konstan)."""
    mp = {}
    for b in sp.PREDICTION_BANDS:
        a24, a25 = samples[b + "_24"], samples[b + "_25"]
        ok = np.isfinite(a24) & np.isfinite(a25)
        x = np.percentile(a25[ok], QUANTILES)
        y = np.percentile(a24[ok], QUANTILES)
        xs, ys = [], []
        for xi, yi in zip(x, y):
            if xs and xi <= xs[-1] + 1e-9:
                continue
            xs.append(float(xi)); ys.append(float(max(yi, ys[-1] if ys else yi)))
        big = 1e6
        xs = [xs[0] - big] + xs + [xs[-1] + big]
        ys = [ys[0] - big] + ys + [ys[-1] + big]
        mp[b] = {"x": xs, "y": ys, "n": int(ok.sum()),
                 "med24": float(np.median(a24[ok])), "med25": float(np.median(a25[ok]))}
    return mp


def apply_mapping(f25, mp):
    bands = [f25.select(b).interpolate(mp[b]["x"], mp[b]["y"], "extrapolate").rename(b)
             for b in sp.PREDICTION_BANDS]
    return ee.Image.cat(bands)
