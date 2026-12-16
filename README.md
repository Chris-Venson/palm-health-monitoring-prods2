# Palm Health Monitoring — Rokan Hulu

Webgis analisis kesehatan kelapa sawit (FastAPI + React/Leaflet): klasifikasi sawit tahunan 2018–2025
per kecamatan dan layer kesehatan sawit berbasis drop NDVI/NBR 5-harian (metode drop vs median drop global),
dengan grafik deret waktu saat grid diklik.

## Menjalankan

Butuh **Python 3.10+** dan **Node.js 18+**. Dari folder repo:

```
python run_webgis.py
```

Pertama kali, skrip ini memasang paket backend & frontend dan mengunduh data grafik per grid dari
GitHub Release (beberapa GB), lalu membuka http://localhost:5173. Berikutnya langsung jalan.

Detail (citra RGB historis lewat Google Earth Engine, isi folder data, cara menambah data kecamatan):
lihat [`panduan_cara_run`](panduan_cara_run).
