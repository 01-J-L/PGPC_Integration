"""Build the bundled PSGC address lists (website/static/psgc/) used by the address dropdowns (F9).

The app never downloads anything at runtime: the dropdowns read these static JSON files.

Two sources are supported:

1. The OFFICIAL PSA publication (recommended when updating):
       python scripts/build_psgc_json.py --psa PSGC-<quarter>-Publication-Datafile.xlsx --edition "PSGC 2Q 2025"
   The PSA workbook has a sheet "PSGC" with the columns
   "10-digit PSGC", "Name", "Correspondence Code", "Geographic Level" (Reg / Prov / City / Mun /
   SubMun / Bgy). Download it from https://psa.gov.ph/classification/psgc (Publications).

2. The four JSON files of the open dataset github.com/isaacdarcilla/philippine-addresses
   (Apache-2.0; derived from PSA PSGC, 2021 edition) - what is bundled today:
       python scripts/build_psgc_json.py --json-dir <folder with region.json province.json city.json barangay.json>

Output (overwritten):
    website/static/psgc/index.json          {"edition", "regions": [{"c", "n", "p": [{"c", "n"}]}]}
    website/static/psgc/p/<province>.json   {"c": [{"c", "n", "b": [[code, name], ...]}]}

NCR has no provinces: it gets ONE pseudo-province "Metro Manila" (code 1300) that lists every NCR
city / municipality. Manila's districts (Tondo, Binondo, ...) are merged into "City of Manila".
"""

import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'website', 'static', 'psgc')
NCR_REGION = '13'
NCR_PROVINCE = ('1300', 'Metro Manila')
MANILA = ('133900', 'City of Manila')

_SMALL = {'of', 'de', 'del', 'ng', 'and', 'y'}
_ROMAN = {'ii', 'iii', 'iv', 'vi', 'vii', 'viii', 'ix', 'xi', 'xii', 'xiii', 'ncr', 'barmm', 'car', 'mimaropa',
          'calabarzon', 'soccsksargen', 'armm'}


def tidy(name):
    """'City Of Tanauan' -> 'City of Tanauan', 'Tondo I / Ii' -> 'Tondo I / II', 'Ncr' -> 'NCR'."""
    name = re.sub(r'\s+', ' ', (name or '').strip())
    words = name.split(' ')
    out = []
    for i, w in enumerate(words):
        core = re.sub(r'[^A-Za-z]', '', w).lower()
        if core in _ROMAN:
            out.append(re.sub(r'[A-Za-z]+', lambda m: m.group(0).upper(), w))
        elif i > 0 and core in _SMALL and w.isalpha():
            out.append(w.lower())
        else:
            out.append(w)
    return ' '.join(out)


def from_json_dir(folder):
    def load(n):
        with open(os.path.join(folder, n), encoding='utf-8') as fh:
            return json.load(fh)
    regions = {r['region_code']: tidy(r['region_name']) for r in load('region.json')}
    provinces = {}
    for p in load('province.json'):
        provinces.setdefault(p['province_code'], (p['region_code'], tidy(p['province_name'])))
    cities = {c['city_code']: (c['province_code'], tidy(c['city_name'])) for c in load('city.json')}
    brgys = {}
    for b in load('barangay.json'):
        brgys.setdefault(b['city_code'], []).append((b['brgy_code'], tidy(b['brgy_name'])))
    return regions, provinces, cities, brgys


def from_psa_xlsx(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb['PSGC'] if 'PSGC' in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(h or '').strip().lower() for h in next(rows)]

    def col(*names):
        for n in names:
            for i, h in enumerate(header):
                if h.startswith(n):
                    return i
        raise SystemExit('Column %r not found in %s' % (names, header))
    c_code, c_name, c_level = col('10-digit', 'psgc'), col('name'), col('geographic level', 'level')
    regions, provinces, cities, brgys = {}, {}, {}, {}
    for r in rows:
        code, name, level = str(r[c_code] or '').strip(), tidy(str(r[c_name] or '')), str(r[c_level] or '').strip()
        if not code or not level:
            continue
        code = code.zfill(10)
        reg, prov, city = code[:2], code[:5], code[:7]
        if level == 'Reg':
            regions[reg] = name
        elif level == 'Prov':
            provinces[prov] = (reg, name)
        elif level in ('City', 'Mun'):
            cities[city] = (prov, name)
        elif level == 'SubMun':
            cities[city] = (prov, name)
        elif level == 'Bgy':
            brgys.setdefault(city, []).append((code, name))
    # Independent cities whose "province" code has no Prov row (e.g. HUCs): give them one
    for cc, (pc, n) in list(cities.items()):
        if pc not in provinces:
            provinces[pc] = (pc[:2], n)
    return regions, provinces, cities, brgys


def build(regions, provinces, cities, brgys, edition):
    by_prov = {}
    for cc, (pc, name) in cities.items():
        reg = provinces.get(pc, (cc[:2], ''))[0]
        target, key, label = pc, cc, name
        if reg == NCR_REGION:
            target = NCR_PROVINCE[0]
            if pc.startswith('1339') or cc.startswith('1339'):
                key, label = MANILA          # Manila's districts -> one city
        city = by_prov.setdefault(target, {}).setdefault(key, {'c': key, 'n': label, 'b': {}})
        for bc, bn in brgys.get(cc, []):
            city['b'][bc] = bn
    out_regions = []
    for rc in sorted(regions):
        provs = []
        if rc == NCR_REGION:
            provs.append({'c': NCR_PROVINCE[0], 'n': NCR_PROVINCE[1]})
        else:
            for pc, (reg, pn) in sorted(provinces.items(), key=lambda kv: kv[1][1]):
                if reg == rc and pc in by_prov:
                    provs.append({'c': pc, 'n': pn})
        out_regions.append({'c': rc, 'n': regions[rc], 'p': provs})
    os.makedirs(os.path.join(OUT, 'p'), exist_ok=True)
    for f in os.listdir(os.path.join(OUT, 'p')):
        os.remove(os.path.join(OUT, 'p', f))
    with open(os.path.join(OUT, 'index.json'), 'w', encoding='utf-8') as fh:
        json.dump({'edition': edition, 'regions': out_regions}, fh, ensure_ascii=False, separators=(',', ':'))
    n_c = n_b = 0
    for pc, cmap in by_prov.items():
        clist = []
        for c in sorted(cmap.values(), key=lambda c: c['n']):
            b = sorted(c['b'].items(), key=lambda kv: kv[1])
            n_b += len(b)
            clist.append({'c': c['c'], 'n': c['n'], 'b': [[k, v] for k, v in b]})
        n_c += len(clist)
        with open(os.path.join(OUT, 'p', '%s.json' % pc), 'w', encoding='utf-8') as fh:
            json.dump({'c': clist}, fh, ensure_ascii=False, separators=(',', ':'))
    print('PSGC %s: %d regions, %d provinces, %d cities/municipalities, %d barangays -> %s'
          % (edition, len(out_regions), len(by_prov), n_c, n_b, OUT))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--psa', help='official PSA PSGC publication (.xlsx)')
    ap.add_argument('--json-dir', help='folder with region/province/city/barangay.json')
    ap.add_argument('--edition', required=True, help='edition label shown in the README and stored with each address')
    a = ap.parse_args(argv)
    if bool(a.psa) == bool(a.json_dir):
        ap.error('give exactly one of --psa or --json-dir')
    data = from_psa_xlsx(a.psa) if a.psa else from_json_dir(a.json_dir)
    build(*data, edition=a.edition)


if __name__ == '__main__':
    sys.exit(main())
