import { useEffect, useRef, useState } from "react";
import {
  MapContainer,
  TileLayer,
  GeoJSON,
  Popup,
  useMap,
  useMapEvents,
} from "react-leaflet";
import L from "leaflet";
import {
  Plus,
  Minus,
  LocateFixed,
  Maximize,
  Minimize,
  ChevronDown,
  ChevronUp,
  Calendar,
  Layers,
  Loader2,
} from "lucide-react";
import "leaflet/dist/leaflet.css";
import districtsGeoJson from "../data/rokan_hulu_districts.json";

const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";

// Zoom level settings
const MAX_ZOOM = 20;
const MAX_NATIVE_ZOOM = 18;
const YEARS = [2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025];

// Centroids for all 16 kecamatan in Rokan Hulu
const DISTRICT_CENTERS = {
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
};

function getDistrictCenter(name) {
  if (!name) return [0.9735, 100.3607];
  const found = Object.entries(DISTRICT_CENTERS).find(
    ([k]) => k.toLowerCase() === name.trim().toLowerCase()
  );
  return found ? found[1] : [0.9735, 100.3607];
}

function MapControls({ isFullscreen, onToggleFullscreen }) {
  const map = useMap();

  const locate = () => {
    if (!navigator.geolocation) {
      alert("Browser tidak mendukung fitur lokasi.");
      return;
    }

    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        map.flyTo([coords.latitude, coords.longitude], 14);
      },
      () => alert("Lokasi tidak dapat diakses.")
    );
  };

  return (
    <div className="map-controls">
      <button type="button" aria-label="Perbesar" onClick={() => map.zoomIn()}>
        <Plus size={16} />
      </button>

      <button type="button" aria-label="Perkecil" onClick={() => map.zoomOut()}>
        <Minus size={16} />
      </button>

      <button type="button" aria-label="Lokasi" onClick={locate}>
        <LocateFixed size={16} />
      </button>

      <button
        type="button"
        aria-label={isFullscreen ? "Keluar layar penuh" : "Layar penuh"}
        title={isFullscreen ? "Keluar layar penuh" : "Layar penuh"}
        onClick={onToggleFullscreen}
      >
        {isFullscreen ? <Minimize size={16} /> : <Maximize size={16} />}
      </button>
    </div>
  );
}

function MapResize({ isFullscreen }) {
  const map = useMap();

  useEffect(() => {
    const resize = () => map.invalidateSize();

    const observer = new ResizeObserver(resize);
    const container = map.getContainer();

    observer.observe(container);
    requestAnimationFrame(resize);

    return () => observer.disconnect();
  }, [map, isFullscreen]);

  return null;
}

function MapFlyTo({ district }) {
  const map = useMap();
  const currentDistrictRef = useRef(district);

  useEffect(() => {
    // Only flyTo when the district has actually changed, never on year change
    if (district && currentDistrictRef.current !== district) {
      currentDistrictRef.current = district;
      const targetCenter = getDistrictCenter(district);
      const targetZoom = district.toLowerCase().includes("semua") ? 9 : 11;
      map.flyTo(targetCenter, targetZoom, { duration: 1.2 });
    }
  }, [district, map]);

  return null;
}

const KATEGORI_LABEL = {
  DATAR: "Datar",
  MAKIN_TURUN: "Makin turun",
  DATA_KURANG: "Data kurang",
  NAIK_LAGI: "Naik lagi",
};

function formatAngka(value, digits = 2) {
  if (value === null || value === undefined) return "–";
  return value.toFixed(digits).replace(".", ",");
}

function KejadianList({ label, tahun, kejadian, minDepth = 0 }) {
  return (
    <div className="anomaly-events">
      <div>
        <span>{label}:</span>{" "}
        <b>{tahun.length ? `rusak ${tahun.join(", ")}` : "tidak ada kejadian lolos"}</b>
      </div>
      {kejadian.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>Mulai</th>
              <th>Hasil cek</th>
              <th>Kedalaman</th>
              <th>R</th>
            </tr>
          </thead>
          <tbody>
            {kejadian.map((ev) => (
              <tr
                key={`${label}-${ev.tglAwal}`}
                className={ev.lolos && ev.kedalaman >= minDepth ? "lolos" : "tersaring"}
              >
                <td>{ev.tglAwal}</td>
                <td>{KATEGORI_LABEL[ev.kategori] || ev.kategori}</td>
                <td>{formatAngka(ev.kedalaman)}</td>
                <td>{formatAngka(ev.R)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function AnomalyClickInspector({ enabled, district, method, minDepth, onSelectCell }) {
  useMapEvents({
    click: async (e) => {
      if (!enabled) return;
      const { lat, lng } = e.latlng;
      try {
        const res = await fetch(
          `${API_URL}/api/anomaly-cell?lat=${lat}&lon=${lng}&district=${encodeURIComponent(
            district
          )}&method=${method}&min_depth=${minDepth}`
        );
        if (!res.ok) return;
        const data = await res.json();
        onSelectCell(data.found ? data : null);
      } catch {
        onSelectCell(null);
      }
    },
  });

  return null;
}

export default function MapPanel({
  district = "Rambah Hilir",
  onSelectDistrict,
  classYear: controlledClassYear,
  onClassYearChange,
  compact = false,
}) {
  const [layers, setLayers] = useState(null);
  const [error, setError] = useState("");
  const [activeLayer, setActiveLayer] = useState("Deteksi Sawit");
  const [opacity, setOpacity] = useState(0.85);
  const [citraYear, setCitraYear] = useState(2025);
  const [internalClassYear, setInternalClassYear] = useState(2025);
  const classYear = controlledClassYear ?? internalClassYear;
  const setClassYear = (nextYear) => {
    if (onClassYearChange) {
      onClassYearChange(nextYear);
    } else {
      setInternalClassYear(nextYear);
    }
  };
  const [isYearLoading, setIsYearLoading] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [legendMinimized, setLegendMinimized] = useState(false);
  const [anomalyFilter, setAnomalyFilter] = useState("all");
  const [anomalyYearScope, setAnomalyYearScope] = useState("all");
  const [anomalyMethod, setAnomalyMethod] = useState("baru");
  const [anomalyMinDepth, setAnomalyMinDepth] = useState(0);
  const [selectedCell, setSelectedCell] = useState(null);

  const mapArtRef = useRef(null);
  const yearControlRef = useRef(null);
  const legendRef = useRef(null);

  // Prevent map drag/zoom when interacting with floating overlay controls
  useEffect(() => {
    if (yearControlRef.current) {
      L.DomEvent.disableClickPropagation(yearControlRef.current);
      L.DomEvent.disableScrollPropagation(yearControlRef.current);
    }
    if (legendRef.current) {
      L.DomEvent.disableClickPropagation(legendRef.current);
      L.DomEvent.disableScrollPropagation(legendRef.current);
    }
  }, [layers, legendMinimized]);

  // Handle browser native fullscreen change
  const toggleFullscreen = () => {
    if (!mapArtRef.current) return;

    if (!document.fullscreenElement) {
      mapArtRef.current.requestFullscreen().catch(() => {
        setIsFullscreen((prev) => !prev);
      });
    } else {
      document.exitFullscreen().catch(() => {});
    }
  };

  useEffect(() => {
    const handleFullscreenChange = () => {
      setIsFullscreen(!!document.fullscreenElement);
    };

    document.addEventListener("fullscreenchange", handleFullscreenChange);
    return () =>
      document.removeEventListener("fullscreenchange", handleFullscreenChange);
  }, []);

  // Fetch map layers for selected district, citraYear, and classYear
  useEffect(() => {
    const controller = new AbortController();
    setIsYearLoading(true);

    fetch(
      `${API_URL}/api/map-layers?district=${encodeURIComponent(district)}&citra_year=${citraYear}&class_year=${classYear}`,
      {
        signal: controller.signal,
      }
    )
      .then((response) => {
        if (!response.ok) {
          throw new Error("Gagal mengambil layer dari backend.");
        }
        return response.json();
      })
      .then((data) => {
        setLayers(data);
        setIsYearLoading(false);
      })
      .catch((err) => {
        if (err.name !== "AbortError") {
          setError(err.message);
          setIsYearLoading(false);
        }
      });

    return () => controller.abort();
  }, [district, citraYear, classYear]);

  return (
    <section className={`map-panel ${compact ? "map-compact" : ""}`}>
      <div
        ref={mapArtRef}
        className={`map-art ${isFullscreen ? "is-fullscreen" : ""}`}
      >
        {layers && (
          <MapContainer
            center={getDistrictCenter(district)}
            zoom={district.toLowerCase().includes("semua") ? 9 : 11}
            maxZoom={MAX_ZOOM}
            scrollWheelZoom={true}
            zoomControl={false}
            className="gee-map"
          >
            <MapResize isFullscreen={isFullscreen} />
            <MapFlyTo district={district} />

            {/* Base Layer: Google Hybrid (HD Satellite View, aktif untuk seluruh dunia dan tahun 2025) */}
            <TileLayer
              url="https://{s}.google.com/vt/lyrs=y&x={x}&y={y}&z={z}"
              subdomains={["mt0", "mt1", "mt2", "mt3"]}
              maxZoom={MAX_ZOOM}
              attribution="&copy; Google"
            />

            {/* Citra Sentinel-2 RGB hanya untuk tahun-tahun historis (< 2025) */}
            {citraYear < 2025 && layers.satellite && (
              <TileLayer
                key={`satellite-${layers.district || district}-${citraYear}`}
                url={layers.satellite}
                maxZoom={MAX_ZOOM}
                maxNativeZoom={MAX_NATIVE_ZOOM}
                attribution="Google Earth Engine / Copernicus Sentinel-2"
              />
            )}

            {/* Batas semua 16 kecamatan (selalu terlihat di seluruh peta) */}
            {layers.allBoundaries && (
              <TileLayer
                url={layers.allBoundaries}
                opacity={0.85}
                maxZoom={MAX_ZOOM}
                maxNativeZoom={MAX_NATIVE_ZOOM}
                attribution="Google Earth Engine"
              />
            )}

            {/* Layer deteksi sawit (tahunan 2018-2025 jika tersedia, fallback ke count 2015-2025) */}
            {activeLayer === "Deteksi Sawit" && layers.classificationAvailable && (
              <TileLayer
                key={`sawit-annual-${layers.district || district}-${classYear}-${Boolean(layers.sawitAnnual)}`}
                url={layers.sawitAnnual || layers.sawitCount}
                opacity={opacity}
                maxZoom={MAX_ZOOM}
                maxNativeZoom={layers.source === "geotiff" ? MAX_ZOOM : MAX_NATIVE_ZOOM}
                attribution={layers.source === "geotiff" ? "GeoTIFF Lokal (20m)" : "Google Earth Engine"}
              />
            )}

            {/* Layer frekuensi sawit 2015-2025 */}
            {activeLayer === "Frekuensi 2015–2025" && layers.classificationAvailable && (
              <TileLayer
                key={`sawit-count-${layers.district || district}`}
                url={layers.sawitCount}
                opacity={opacity}
                maxZoom={MAX_ZOOM}
                maxNativeZoom={layers.source === "geotiff" ? MAX_ZOOM : MAX_NATIVE_ZOOM}
                attribution={layers.source === "geotiff" ? "GeoTIFF Lokal (20m)" : "Google Earth Engine"}
              />
            )}

            {/* Layer anomali kesehatan sawit (172k sel 30m dari CSV) */}
            {activeLayer === "Kesehatan Sawit" && (
              <TileLayer
                key={`anomaly-${district}-${anomalyMethod}-${anomalyMinDepth}-${anomalyFilter}-${anomalyYearScope}-${classYear}`}
                url={`${API_URL}/api/anomaly-tiles/{z}/{x}/{y}.png?district=${encodeURIComponent(
                  district
                )}&status=${anomalyFilter}&method=${anomalyMethod}${
                  anomalyMethod === "baru" ? `&min_depth=${anomalyMinDepth}` : ""
                }${anomalyYearScope === "selected" ? `&year=${classYear}` : ""}`}
                opacity={opacity}
                maxZoom={MAX_ZOOM}
                maxNativeZoom={MAX_ZOOM}
                attribution={
                  anomalyMethod === "baru"
                    ? "Metode baru: drop vs median drop global (30m)"
                    : "Deteksi Anomali NDVI & NBR (30m)"
                }
              />
            )}

            <AnomalyClickInspector
              enabled={activeLayer === "Kesehatan Sawit"}
              district={district}
              method={anomalyMethod}
              minDepth={anomalyMinDepth}
              onSelectCell={setSelectedCell}
            />

            {activeLayer === "Kesehatan Sawit" && selectedCell && (
              <Popup
                position={[selectedCell.latitude, selectedCell.longitude]}
                autoPanPaddingTopLeft={[16, 72]}
                autoPanPaddingBottomRight={[240, 16]}
                eventHandlers={{ remove: () => setSelectedCell(null) }}
              >
                {selectedCell.method === "baru" ? (
                  <div className="anomaly-popup anomaly-popup-wide">
                    <strong>{selectedCell.cellId}</strong>
                    <small className="anomaly-popup-note">
                      Metode baru · kejadian tahap 1 dan hasil cek 30 hari
                      {selectedCell.minDepth > 0 ? " · rusak hanya jika kedalaman ≥ 0,2" : ""}
                    </small>
                    <KejadianList
                      label="NDVI"
                      tahun={selectedCell.ndviTahunRusak}
                      kejadian={selectedCell.ndviKejadian}
                      minDepth={selectedCell.minDepth}
                    />
                    <KejadianList
                      label="NBR"
                      tahun={selectedCell.nbrTahunRusak}
                      kejadian={selectedCell.nbrKejadian}
                      minDepth={selectedCell.minDepth}
                    />
                  </div>
                ) : (
                <div className="anomaly-popup">
                  <strong>{selectedCell.cellId}</strong>
                  <div>
                    <span>NDVI:</span> <b>{selectedCell.ndviStatus}</b> ({selectedCell.ndviTglDrop})
                  </div>
                  <div>
                    <span>NBR:</span> <b>{selectedCell.nbrStatus}</b> ({selectedCell.nbrTglDrop})
                  </div>
                  <div>
                    <span>Worst Drop:</span> NDVI {selectedCell.ndviWorstDrop} · NBR{" "}
                    {selectedCell.nbrWorstDrop}
                  </div>
                  <div>
                    <span>Rasio Diri:</span> NDVI {selectedCell.ndviRasioDiri}x · NBR{" "}
                    {selectedCell.nbrRasioDiri}x
                  </div>
                  <div>
                    <span>Observasi:</span> {selectedCell.nObsRawNdvi} raw /{" "}
                    {selectedCell.nObsGapfillNdvi} gapfill
                  </div>
                </div>
                )}
              </Popup>
            )}

            {/* Batas interaktif 16 kecamatan (Bisa diklik & hover tooltip) */}
            <GeoJSON
              key={`geojson-${district}-${activeLayer === "Kesehatan Sawit"}`}
              data={districtsGeoJson}
              interactive={activeLayer !== "Kesehatan Sawit"}
              style={(feature) => {
                const isSelected = feature?.properties?.NAME_3 === district;
                return {
                  color: "#FFFFFF",
                  weight: isSelected ? 4 : 2,
                  opacity: 0.95,
                  fillColor: "#47834b",
                  fillOpacity: isSelected ? 0.08 : 0.001,
                };
              }}
              onEachFeature={(feature, layer) => {
                const name = feature?.properties?.NAME_3;
                if (!name) return;

                layer.bindTooltip(`Kecamatan ${name}`, {
                  sticky: true,
                  direction: "top",
                  className: "map-tooltip",
                });

                layer.on({
                  click: () => {
                    if (onSelectDistrict) {
                      onSelectDistrict(name);
                    }
                  },
                  mouseover: (e) => {
                    const target = e.target;
                    target.setStyle({
                      weight: 3,
                      fillOpacity: 0.25,
                    });
                    target.bringToFront();
                  },
                  mouseout: (e) => {
                    const isSelected = name === district;
                    e.target.setStyle({
                      weight: isSelected ? 4 : 2,
                      fillOpacity: isSelected ? 0.08 : 0.001,
                    });
                  },
                });
              }}
            />

            <MapControls
              isFullscreen={isFullscreen}
              onToggleFullscreen={toggleFullscreen}
            />
          </MapContainer>
        )}

        {!layers && (
          <div className="map-status">
            {error ? (
              <>
                <strong>Peta gagal dimuat</strong>
                <span>{error}</span>
                <small>Pastikan backend berjalan di port 8000.</small>
              </>
            ) : (
              <>
                <div className="map-loader" />
                <strong>
                  Memuat peta ({district} - {citraYear})...
                </strong>
              </>
            )}
          </div>
        )}

        {/* Pilihan layer tetap mengikuti desain UI */}
        <div className="map-layer-tabs">
          <b>Layer:</b>

          {["Deteksi Sawit", "Frekuensi 2015–2025", "Kesehatan Sawit"].map((item) => (
            <button
              key={item}
              type="button"
              className={activeLayer === item ? "selected" : ""}
              onClick={() => {
                setActiveLayer(item);
                if (item !== "Kesehatan Sawit") setSelectedCell(null);
              }}
            >
              {item}
            </button>
          ))}
        </div>

        {/* Legenda (Minimizeable) */}
        <div
          ref={legendRef}
          className={`map-legend ${legendMinimized ? "minimized" : ""}`}
        >
          <div
            className="map-legend-header"
            onClick={() => setLegendMinimized((prev) => !prev)}
            title={legendMinimized ? "Buka legenda" : "Kecilkan legenda"}
          >
            <strong>Legenda</strong>
            <button
              type="button"
              className="legend-toggle-btn"
              aria-label={legendMinimized ? "Buka legenda" : "Kecilkan legenda"}
            >
              {legendMinimized ? (
                <ChevronDown size={14} />
              ) : (
                <ChevronUp size={14} />
              )}
            </button>
          </div>

          {!legendMinimized && (
            <div className="map-legend-body">
              {activeLayer === "Kesehatan Sawit" ? (
                <>
                  <div className="legend-filter-group">
                    <small>Metode:</small>
                    <div className="legend-pill-row">
                      <button
                        type="button"
                        className={`legend-pill ${anomalyMethod === "lama" ? "active" : ""}`}
                        onClick={() => {
                          setAnomalyMethod("lama");
                          setSelectedCell(null);
                        }}
                        title="Max drop per piksel (t*)"
                      >
                        Lama
                      </button>
                      <button
                        type="button"
                        className={`legend-pill ${anomalyMethod === "baru" ? "active" : ""}`}
                        onClick={() => {
                          setAnomalyMethod("baru");
                          setSelectedCell(null);
                        }}
                        title="Drop vs median drop global + cek 30 hari setelah drop"
                      >
                        Baru
                      </button>
                    </div>
                  </div>

                  <hr />

                  <span>
                    <i className="legend-dot anomaly-both" />
                    Rusak (NDVI & NBR)
                  </span>
                  <span>
                    <i className="legend-dot anomaly-one" />
                    Rusak (Salah Satu)
                  </span>
                  {anomalyMethod === "baru" ? (
                    <span>
                      <i className="legend-dot anomaly-cloud" />
                      {anomalyMinDepth > 0 ? "Drop tersaring (naik lagi / dangkal)" : "Drop tersaring (naik lagi)"}
                    </span>
                  ) : (
                    <>
                      <span>
                        <i className="legend-dot anomaly-borderline" />
                        Perlu Cek / Borderline
                      </span>
                      <span>
                        <i className="legend-dot anomaly-cloud" />
                        Gangguan Awan
                      </span>
                    </>
                  )}
                  {anomalyFilter === "all" && (
                    <span>
                      <i className="legend-dot healthy" />
                      Normal
                    </span>
                  )}

                  <hr />

                  <div className="legend-filter-group">
                    <small>Tampilkan Sel:</small>
                    <div className="legend-pill-row">
                      <button
                        type="button"
                        className={`legend-pill ${anomalyFilter === "all" ? "active" : ""}`}
                        onClick={() => setAnomalyFilter("all")}
                      >
                        Semua (172k)
                      </button>
                      <button
                        type="button"
                        className={`legend-pill ${anomalyFilter === "rusak" ? "active" : ""}`}
                        onClick={() => setAnomalyFilter("rusak")}
                      >
                        Anomali Saja
                      </button>
                    </div>
                  </div>

                  {anomalyMethod === "baru" && (
                    <div className="legend-filter-group">
                      <small>Kedalaman Rusak:</small>
                      <div className="legend-pill-row">
                        <button
                          type="button"
                          className={`legend-pill ${anomalyMinDepth === 0 ? "active" : ""}`}
                          onClick={() => setAnomalyMinDepth(0)}
                        >
                          Semua
                        </button>
                        <button
                          type="button"
                          className={`legend-pill ${anomalyMinDepth > 0 ? "active" : ""}`}
                          onClick={() => setAnomalyMinDepth(0.2)}
                        >
                          ≥ 0,2
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="legend-filter-group">
                    <small>{anomalyMethod === "baru" ? "Tahun Kejadian:" : "Tahun Drop:"}</small>
                    <div className="legend-pill-row">
                      <button
                        type="button"
                        className={`legend-pill ${anomalyYearScope === "all" ? "active" : ""}`}
                        onClick={() => setAnomalyYearScope("all")}
                      >
                        Semua
                      </button>
                      <button
                        type="button"
                        className={`legend-pill ${anomalyYearScope === "selected" ? "active" : ""}`}
                        onClick={() => setAnomalyYearScope("selected")}
                      >
                        {classYear}
                      </button>
                    </div>
                  </div>

                  <hr />

                  <label className="map-opacity">
                    Transparansi
                    <input
                      type="range"
                      min="0"
                      max="100"
                      value={Math.round(opacity * 100)}
                      onChange={(e) =>
                        setOpacity(Number(e.target.value) / 100)
                      }
                    />
                  </label>
                </>
              ) : activeLayer === "Deteksi Sawit" || activeLayer === "Frekuensi 2015–2025" ? (
                <>
                  <span>
                    <i className="legend-dot healthy" />
                    Sawit
                  </span>

                  <span>
                    <i className="legend-dot sick" />
                    Non-Sawit
                  </span>

                  <span>
                    <i className="legend-dot unknown" />
                    Tidak teridentifikasi
                  </span>

                  {layers && !layers.classificationAvailable && (
                    <span className="legend-warning">
                      Data klasifikasi {district} belum tersedia
                    </span>
                  )}

                  <hr />

                  <label className="map-opacity">
                    Transparansi
                    <input
                      type="range"
                      min="0"
                      max="100"
                      value={Math.round(opacity * 100)}
                      onChange={(e) =>
                        setOpacity(Number(e.target.value) / 100)
                      }
                    />
                  </label>
                </>
              ) : (
                <span>Layer belum tersedia</span>
              )}

              <hr />
              <span className="legend-muted">
                — Batas 16 Kecamatan (Klik peta)
              </span>
              <span className="legend-muted">
                □ Batas{" "}
                {district === "Semua Kecamatan"
                  ? "Kabupaten Rokan Hulu"
                  : `Kecamatan ${district}`}
              </span>
            </div>
          )}
        </div>

        {/* Independent Year Controls: Citra Satelit & Klasifikasi Sawit */}
        <div className="map-year-control" ref={yearControlRef}>
          {[
            {
              id: "citra",
              label: "Tahun Citra:",
              value: citraYear,
              onChange: setCitraYear,
              icon: <Calendar size={12} />,
              showLoader: true,
            },
            {
              id: "class",
              label: "Tahun Klasifikasi:",
              value: classYear,
              onChange: setClassYear,
              icon: <Layers size={12} />,
              showLoader: false,
            },
          ].map((ctrl, idx) => (
            <div key={ctrl.id} className={`year-group ${idx > 0 ? "with-divider" : ""}`}>
              <div className="year-control-header">
                <div className="year-title">
                  {ctrl.icon}
                  <span>{ctrl.label}</span>
                  <strong>{ctrl.value === 2025 ? `${ctrl.value} (Now)` : ctrl.value}</strong>
                </div>
                {ctrl.showLoader && isYearLoading && (
                  <span className="year-loading-pill">
                    <Loader2 size={10} className="map-loader" /> Memuat...
                  </span>
                )}
              </div>
              <div className="year-buttons">
                {YEARS.map((y) => (
                  <button
                    key={y}
                    type="button"
                    className={`year-btn ${y === ctrl.value ? "active" : ""}`}
                    onClick={() => ctrl.onChange(y)}
                  >
                    {y === 2025 ? "Now" : y}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>

        <div className="map-place-label">{district}</div>

        <div className="map-credit">
          {citraYear === 2025
            ? "Google Hybrid (HD)"
            : `Google Earth Engine · Sentinel-2 (${citraYear})`}
        </div>
      </div>
    </section>
  );
}
