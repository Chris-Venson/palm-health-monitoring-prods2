import { useMemo, useState } from "react";
import { X } from "lucide-react";

// Warna kategori sama dengan grafik di laporan metode baru
const KATEGORI = {
  DATAR: { label: "Datar", color: "#e8710a" },
  MAKIN_TURUN: { label: "Makin turun", color: "#c5221f" },
  DATA_KURANG: { label: "Data kurang", color: "#1a73e8" },
  NAIK_LAGI: { label: "Naik lagi", color: "#9aa0a6" },
};
const Z_THRESHOLD = -3.5;

function fmt(value, digits = 3, signed = false) {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  const s = value.toFixed(digits).replace(".", ",").replace("-", "−");
  return signed && value > 0 ? `+${s}` : s;
}

function yearTicks(dates) {
  const ticks = [];
  let last = "";
  dates.forEach((d, i) => {
    const y = d.slice(0, 4);
    if (y !== last) {
      ticks.push({ i, label: y });
      last = y;
    }
  });
  return ticks;
}

const W = 900;
const PAD = { l: 46, r: 12 };

function useXScale(n) {
  return (i) => PAD.l + (i / (n - 1)) * (W - PAD.l - PAD.r);
}

function HoverLayer({ n, height, top, onHover }) {
  return (
    <rect
      x={PAD.l}
      y={top}
      width={W - PAD.l - PAD.r}
      height={height}
      fill="transparent"
      onMouseMove={(e) => {
        const box = e.currentTarget.getBoundingClientRect();
        const frac = (e.clientX - box.left) / box.width;
        onHover(Math.max(0, Math.min(n - 1, Math.round(frac * (n - 1)))));
      }}
      onMouseLeave={() => onHover(null)}
    />
  );
}

function SeriesChart({ dates, series, label, hover, onHover }) {
  const H = 250;
  const top = 12;
  const bottom = 26;
  const n = dates.length;
  const x = useXScale(n);
  const values = [...series.nilai, ...series.medianGlobal, ...series.observasi].filter((v) => v !== null);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const pad = (hi - lo) * 0.06 || 0.05;
  const y0 = lo - pad;
  const y1 = hi + pad;
  const y = (v) => top + (1 - (v - y0) / (y1 - y0)) * (H - top - bottom);
  const path = (arr) =>
    arr
      .map((v, i) => (v === null ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`))
      .filter(Boolean)
      .join(" L ");
  const yTicks = useMemo(() => {
    const step = (y1 - y0) / 4;
    return [0, 1, 2, 3, 4].map((k) => y0 + k * step);
  }, [y0, y1]);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="cell-chart" role="img" aria-label={`Deret waktu ${label}`}>
      {yTicks.map((t) => (
        <g key={t}>
          <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} className="grid" />
          <text x={PAD.l - 6} y={y(t) + 3} textAnchor="end" className="tick">
            {fmt(t, 2)}
          </text>
        </g>
      ))}
      {yearTicks(dates).map((t) => (
        <text key={t.label} x={x(t.i)} y={H - 8} className="tick">
          {t.label}
        </text>
      ))}

      {series.kejadian.map((ev) => (
        <rect
          key={`span-${ev.s}`}
          x={x(ev.s)}
          y={top}
          width={Math.max(2, x(ev.e + 1) - x(ev.s))}
          height={H - top - bottom}
          fill={KATEGORI[ev.kategori]?.color}
          opacity={0.22}
        />
      ))}

      {series.observasi.map((v, i) =>
        v === null ? null : <circle key={`o-${i}`} cx={x(i)} cy={y(v)} r={2} className="obs" />
      )}
      <path d={`M ${path(series.medianGlobal)}`} className="line-median" />
      <path d={`M ${path(series.nilai)}`} className="line-value" />

      {series.kejadian.map((ev) => (
        <circle
          key={`b-${ev.s}`}
          cx={x(ev.bawah)}
          cy={y(series.nilai[ev.bawah])}
          r={4.5}
          fill={KATEGORI[ev.kategori]?.color}
          stroke="white"
          strokeWidth={1.5}
        />
      ))}

      {hover !== null && (
        <line x1={x(hover)} x2={x(hover)} y1={top} y2={H - bottom} className="hover-line" />
      )}
      <HoverLayer n={n} height={H - top - bottom} top={top} onHover={onHover} />
    </svg>
  );
}

function DropChart({ dates, series, hover, onHover }) {
  const H = 130;
  const top = 8;
  const bottom = 20;
  const n = dates.length;
  const x = useXScale(n);
  const zMin = -15;
  const zMax = 5;
  const y = (v) => top + (1 - (Math.max(zMin, Math.min(zMax, v)) - zMin) / (zMax - zMin)) * (H - top - bottom);
  const stepEvent = useMemo(() => {
    const m = new Map();
    series.kejadian.forEach((ev) => {
      for (let k = ev.s; k <= ev.e; k += 1) m.set(k, ev.kategori);
    });
    return m;
  }, [series.kejadian]);
  const barW = Math.max(1, (W - PAD.l - PAD.r) / n - 0.4);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="cell-chart" role="img" aria-label="z-score drop per langkah">
      {[-15, -10, -5, 0, 5].map((t) => (
        <g key={t}>
          <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} className="grid" />
          <text x={PAD.l - 6} y={y(t) + 3} textAnchor="end" className="tick">
            {t}
          </text>
        </g>
      ))}
      {series.z.map((v, k) =>
        v === null ? (
          <rect
            key={`na-${k}`}
            x={x(k + 1) - barW / 2}
            y={top}
            width={barW + 0.4}
            height={H - top - bottom}
            className="no-support"
          />
        ) : null
      )}
      {series.z.map((v, k) => {
        if (v === null) return null;
        const kat = stepEvent.get(k);
        const top0 = Math.min(y(0), y(v));
        return (
          <rect
            key={k}
            x={x(k + 1) - barW / 2}
            y={top0}
            width={barW}
            height={Math.max(0.5, Math.abs(y(v) - y(0)))}
            fill={kat ? KATEGORI[kat].color : "#c3cbc5"}
          />
        );
      })}
      <line x1={PAD.l} x2={W - PAD.r} y1={y(Z_THRESHOLD)} y2={y(Z_THRESHOLD)} className="threshold" />
      <text x={W - PAD.r} y={y(Z_THRESHOLD) - 4} textAnchor="end" className="tick threshold-label">
        ambang z = −3,5
      </text>
      {hover !== null && (
        <line x1={x(hover)} x2={x(hover)} y1={top} y2={H - bottom} className="hover-line" />
      )}
      <HoverLayer n={n} height={H - top - bottom} top={top} onHover={onHover} />
    </svg>
  );
}

function HoverReadout({ dates, series, hover }) {
  if (hover === null) {
    return <div className="cell-readout muted">Arahkan kursor ke grafik untuk melihat nilai per tanggal.</div>;
  }
  const v = series.nilai[hover];
  const m = series.medianGlobal[hover];
  const k = hover - 1; // langkah yang berakhir di tanggal ini
  return (
    <div className="cell-readout">
      <b>{dates[hover]}</b>
      <span>nilai {fmt(v)}</span>
      <span>median global {fmt(m)}</span>
      <span>selisih {fmt(v - m, 3, true)}</span>
      {series.observasi[hover] !== null && <span>observasi {fmt(series.observasi[hover])}</span>}
      {k >= 0 && series.z[k] !== null && (
        <span>
          drop {fmt(series.drop[k], 4, true)} · median drop {fmt(series.medianDrop[k], 4, true)} · z{" "}
          {fmt(series.z[k], 1)}
        </span>
      )}
      {k >= 0 && series.z[k] === null && (
        <span className="muted">drop {fmt(series.drop[k], 4, true)} · tidak dihitung (tanpa observasi)</span>
      )}
    </div>
  );
}

function Stat({ label, value, note }) {
  return (
    <div className="cell-stat">
      <span>{label}</span>
      <b>{value}</b>
      {note && <small>{note}</small>}
    </div>
  );
}

export default function CellDetailPanel({ detail, loading, error, onClose }) {
  const [index, setIndex] = useState("ndvi");
  const [hover, setHover] = useState(null);

  const ts = detail?.timeseries;
  const series = ts?.[index];
  const ring = series?.ringkasan;
  const lama = detail?.metodeLama?.detail?.[index];
  const baru = detail?.metodeBaru;
  const tahunRusak = index === "ndvi" ? baru?.ndviTahunRusak : baru?.nbrTahunRusak;
  const label = index.toUpperCase();

  return (
    <div className="cell-modal-backdrop" onClick={onClose}>
      <div className="cell-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Detail grid">
        <header className="cell-modal-head">
          <div>
            <strong>{detail?.cellId || "Memuat grid..."}</strong>
            {detail?.found && (
              <small>
                {fmt(detail.latitude, 5)}, {fmt(detail.longitude, 5)} · grid 30 m
              </small>
            )}
          </div>
          <div className="cell-tabs">
            {["ndvi", "nbr"].map((k) => (
              <button
                key={k}
                type="button"
                className={index === k ? "active" : ""}
                onClick={() => setIndex(k)}
              >
                {k.toUpperCase()}
              </button>
            ))}
          </div>
          <button type="button" className="cell-close" onClick={onClose} aria-label="Tutup">
            <X size={16} />
          </button>
        </header>

        {loading && <div className="cell-empty">Memuat deret waktu grid...</div>}
        {!loading && error && <div className="cell-empty">{error}</div>}
        {!loading && detail && !detail.timeseriesAvailable && (
          <div className="cell-empty">
            Data deret waktu belum ada di backend (backend/data/timeseries). Jalankan
            tools/build_timeseries_store.py dulu.
          </div>
        )}

        {!loading && series && (
          <>
            <section className="cell-section">
              <h4>
                {label} piksel vs median {label} global
              </h4>
              <div className="cell-legend">
                <span><i className="sw line" /> {label} piksel (SG)</span>
                <span><i className="sw dash" /> median global</span>
                <span><i className="sw dot" /> observasi asli</span>
                {Object.entries(KATEGORI).map(([k, v]) => (
                  <span key={k}>
                    <i className="sw box" style={{ background: v.color }} /> {v.label}
                  </span>
                ))}
              </div>
              <SeriesChart dates={ts.dates} series={series} label={label} hover={hover} onHover={setHover} />
              <h4 className="sub">
                Drop per 5 hari dibanding median drop global (z-score)
                <small> · area abu-abu = langkah tanpa observasi, tidak dihitung</small>
              </h4>
              <DropChart dates={ts.dates} series={series} hover={hover} onHover={setHover} />
              <HoverReadout dates={ts.dates} series={series} hover={hover} />
            </section>

            <section className="cell-stats">
              <Stat
                label="Kejadian drop (tahap 1)"
                value={ring.nKejadian}
                note={`${ring.nLolos} lolos tahap 2 · ${ring.nNaikLagi} naik lagi`}
              />
              <Stat
                label="Drop 5-harian terbesar (didukung observasi)"
                value={fmt(ring.dropTerbesar, 4, true)}
                note={`${ring.tglDropTerbesar ?? "–"} · z ${fmt(ring.zDropTerbesar, 1)} · median drop ${fmt(ring.medianDropGlobalSaatItu, 4, true)}`}
              />
              <Stat label="z terendah" value={fmt(ring.zTerendah, 1)} note={ring.tglZTerendah} />
              <Stat
                label="Kedalaman maks (lolos)"
                value={fmt(ring.kedalamanMaks)}
                note={ring.tglKedalamanMaks ? `kejadian mulai ${ring.tglKedalamanMaks}` : "tidak ada"}
              />
              <Stat
                label="Selisih vs median global"
                value={fmt(ring.selisihTerakhir, 3, true)}
                note={`terakhir (${ring.tglTerakhir}) · rata-rata ${fmt(ring.selisihRataRata, 3, true)}`}
              />
              <Stat
                label="Tahun rusak (metode baru)"
                value={tahunRusak?.length ? tahunRusak.join(", ") : "–"}
                note={`${ring.nObservasi} observasi asli · ${ring.nGapfill} gap-fill`}
              />
            </section>

            <section className="cell-section">
              <h4>Daftar kejadian {label}</h4>
              {series.kejadian.length === 0 ? (
                <p className="cell-muted">Tidak ada drop yang lolos tahap 1 (z ≤ −3,5).</p>
              ) : (
                <div className="cell-table-wrap">
                  <table className="cell-table">
                    <thead>
                      <tr>
                        <th>Mulai → selesai</th>
                        <th>Lama</th>
                        <th>z min</th>
                        <th>Drop terdalam</th>
                        <th>Median drop global</th>
                        <th>Selisih sebelum</th>
                        <th>Titik terendah</th>
                        <th>Kedalaman</th>
                        <th>Selisih +30 hari</th>
                        <th>R</th>
                        <th>Hasil</th>
                      </tr>
                    </thead>
                    <tbody>
                      {series.kejadian.map((ev) => (
                        <tr
                          key={ev.s}
                          onMouseEnter={() => setHover(ev.bawah)}
                          className={ev.lolos ? "" : "muted"}
                        >
                          <td>
                            {ev.tglAwal} → {ev.tglAkhir}
                          </td>
                          <td>{ev.lamaHari} hr</td>
                          <td>{fmt(ev.zMin, 1)}</td>
                          <td>{fmt(ev.dropTerdalam, 4, true)}</td>
                          <td>{fmt(ev.medianDropGlobal, 4, true)}</td>
                          <td>{fmt(ev.selisihSebelum, 3, true)}</td>
                          <td>
                            {fmt(ev.selisihBawah, 3, true)} <small>({ev.tglBawah})</small>
                          </td>
                          <td>{fmt(ev.kedalaman)}</td>
                          <td>{fmt(ev.selisih30Hari, 3, true)}</td>
                          <td>{fmt(ev.R, 2)}</td>
                          <td>
                            <i className="sw box" style={{ background: KATEGORI[ev.kategori]?.color }} />{" "}
                            {KATEGORI[ev.kategori]?.label}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {lama && (
              <section className="cell-section">
                <h4>Metode lama (max drop) · {label}</h4>
                <div className="cell-stats compact">
                  <Stat label="Status" value={lama.status || "–"} />
                  <Stat label="Tanggal max drop (t*)" value={lama.tglDrop || "–"} />
                  <Stat label="Drop terburuk" value={fmt(lama.worstDrop, 4, true)} />
                  <Stat label="Median drop diri" value={fmt(lama.medDropDiri, 4, true)} />
                  <Stat label="Selisih vs diri" value={fmt(lama.selisihDiri, 4, true)} note={`rasio ${fmt(lama.rasioDiri, 2)}×`} />
                  <Stat label="Median drop global di t*" value={fmt(lama.medDropGlobalT, 4, true)} />
                  <Stat label="Selisih vs global" value={fmt(lama.selisihGlobal, 4, true)} note={`rasio ${fmt(lama.rasioGlobal, 2)}×`} />
                </div>
              </section>
            )}
          </>
        )}
      </div>
    </div>
  );
}
