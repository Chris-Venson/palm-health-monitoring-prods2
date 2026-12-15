"""
Evaluasi kandidat band sawit_2025 per kecamatan.

Metrik (semua di dalam kecamatan, piksel valid di semua tahun 2019-2025):
  S6->25   : % piksel sawit di SEMUA 2019-2024 yang tetap sawit di 2025
  S5->24   : baseline, % piksel sawit di semua 2019-2023 yang tetap sawit di 2024
  S5'->25  : % piksel sawit di semua 2020-2024 yang tetap sawit di 2025 (jendela 5 thn, setara baseline)
  N6->25   : % piksel NON-sawit di semua 2019-2024 yang tetap non-sawit di 2025 (cek over-estimasi)
  N5->24   : baseline non-sawit 2019-2023 -> 2024
  sepakat24: % piksel dengan kelas 2025 = kelas 2024 (baseline: kelas 2024 = kelas 2023)
  %24, %25 : % sawit 2024 dan 2025
  acuan RH : kesepakatan band 2025 dengan file acuan Rambah Hilir (hanya dibaca)
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib2025 as L  # noqa: E402

K5 = "S5'->25"
METODE = ["base", "a", "b1", "b2"]


def pct(num, den):
    return round(100.0 * num / den, 2) if den else None


def evaluate(name, metode_list):
    data, grid, inside, _ = L.read_source(name)
    rows = {}
    for m in metode_list:
        if m == "base":
            if name == "Rambah Hilir":
                # base = band 2025 hasil pipeline Python (validasi, grid acuan)
                import rasterio
                p = L.HASIL / "validasi" / "sawit_combined_rambah_hilir_2018_2025.tif"
                with rasterio.open(p) as d:
                    c25 = d.read(8)
            else:
                c25 = data[7]
        else:
            f = L.KANDIDAT / m / f"{L.slug(name)}.npy"
            if not f.exists():
                continue
            c25 = np.load(f)
        y = {yr: data[i] for i, yr in enumerate(range(2018, 2025))}
        valid = inside & (c25 != 255)
        for yr in range(2019, 2025):
            valid &= y[yr] != 255
        s6 = valid & np.all([y[k] == 1 for k in range(2019, 2025)], axis=0)
        s5 = valid & np.all([y[k] == 1 for k in range(2019, 2024)], axis=0)
        s5b = valid & np.all([y[k] == 1 for k in range(2020, 2025)], axis=0)
        n6 = valid & np.all([y[k] == 0 for k in range(2019, 2025)], axis=0)
        n5 = valid & np.all([y[k] == 0 for k in range(2019, 2024)], axis=0)
        r = {
            "n_valid": int(valid.sum()),
            "S6->25": pct((s6 & (c25 == 1)).sum(), s6.sum()),
            "S5->24": pct((s5 & (y[2024] == 1)).sum(), s5.sum()),
            "S5'->25": pct((s5b & (c25 == 1)).sum(), s5b.sum()),
            "N6->25": pct((n6 & (c25 == 0)).sum(), n6.sum()),
            "N5->24": pct((n5 & (y[2024] == 0)).sum(), n5.sum()),
            "sepakat25_24": pct((valid & (c25 == y[2024])).sum(), valid.sum()),
            "sepakat24_23": pct((valid & (y[2024] == y[2023])).sum(), valid.sum()),
            "%24": pct((valid & (y[2024] == 1)).sum(), valid.sum()),
            "%25": pct((valid & (c25 == 1)).sum(), valid.sum()),
            "n_S6": int(s6.sum()), "n_N6": int(n6.sum()),
        }
        if name == "Rambah Hilir":
            ref25 = data[7]
            mm = valid & (ref25 != 255)
            r["acuan_sepakat"] = pct((mm & (c25 == ref25)).sum(), mm.sum())
            r["acuan_%25"] = pct((mm & (ref25 == 1)).sum(), mm.sum())
            r["acuan_1->0"] = int((mm & (ref25 == 1) & (c25 == 0)).sum())
            r["acuan_0->1"] = int((mm & (ref25 == 0) & (c25 == 1)).sum())
        rows[m] = r
    return rows


def main():
    names = sys.argv[1:] or L.KECAMATAN
    allres = {}
    lines = []
    hdr = (f"{'kecamatan':<26}{'metode':<6}{'%24':>7}{'%25':>7}{'S6->25':>8}{'S5->24':>8}{'S5`->25':>9}"
           f"{'N6->25':>8}{'N5->24':>8}{'agr25/24':>9}{'agr24/23':>9}{'acuanRH':>9}")
    lines.append(hdr)
    for name in names:
        res = evaluate(name, METODE)
        allres[name] = res
        for m, r in res.items():
            lines.append(f"{name:<26}{m:<6}{r['%24']:>7}{r['%25']:>7}{r['S6->25']:>8}{r['S5->24']:>8}"
                         f"{r[K5]:>9}{r['N6->25']:>8}{r['N5->24']:>8}"
                         f"{r['sepakat25_24']:>9}{r['sepakat24_23']:>9}{str(r.get('acuan_sepakat', '')):>9}")
        lines.append("")
    # agregat (tertimbang piksel) per metode untuk kecamatan yang punya semua metode
    for mset in (["base", "a", "b1"], METODE):
        full = [n for n in allres if all(m in allres[n] for m in mset)]
        lines.append(f"AGREGAT tertimbang jumlah piksel, metode {mset}, {len(full)} kecamatan: {', '.join(full)}")
        for m in mset:
            def w(key, nkey):
                num = sum(allres[n][m][key] * allres[n][m][nkey] for n in full if allres[n][m][key] is not None)
                den = sum(allres[n][m][nkey] for n in full if allres[n][m][key] is not None)
                return round(num / den, 2) if den else None
            lines.append(f"  {m:<5} %24={w('%24','n_valid')} %25={w('%25','n_valid')} S6->25={w('S6->25','n_S6')} "
                         f"N6->25={w('N6->25','n_N6')} agr25/24={w('sepakat25_24','n_valid')} "
                         f"(baseline S5->24={w('S5->24','n_S6')}, N5->24={w('N5->24','n_N6')}, agr24/23={w('sepakat24_23','n_valid')})")
    txt = "\n".join(lines)
    print(txt)
    out = L.BASE / "log" / "v2_evaluasi.txt"
    out.write_text(txt, encoding="utf-8")
    json.dump(allres, open(L.BASE / "log" / "v2_evaluasi.json", "w"), indent=1)


if __name__ == "__main__":
    main()
