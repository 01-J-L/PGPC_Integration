"""F9 (2026-12-D): server side of the Region -> Province -> City/Municipality -> Barangay dropdowns.

Reads the bundled static lists (website/static/psgc/, built by scripts/build_psgc_json.py; see
website/static/psgc/README.md). Nothing is fetched from the internet. The browser loads the same
files; the server re-checks every posted code so a misspelled or forged place is refused.

Storage: the chosen names/codes go to `applicant_addresses`; the old text columns are still
written in their old format by `legacy_columns()` so every report, printable and query that reads
permanent_address_* keeps working.
"""

import json
import os
import re
from functools import lru_cache

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'psgc')
NCR_PROVINCE_CODE = '1300'
_CODE = re.compile(r'^\d{2,10}$')


class AddressError(ValueError):
    pass


@lru_cache(maxsize=1)
def index():
    with open(os.path.join(BASE, 'index.json'), encoding='utf-8') as fh:
        return json.load(fh)


def edition():
    return index().get('edition') or ''


@lru_cache(maxsize=128)
def province_file(code):
    if not code or not _CODE.match(str(code)):
        return None
    path = os.path.join(BASE, 'p', '%s.json' % code)
    if not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)


def _norm(s):
    s = (s or '').lower().replace('ñ', 'n')
    s = re.sub(r'\(capital\)', '', s)
    s = re.sub(r'\bcity of\b|\bcity\b|\bmunicipality of\b|\bbrgy\.?\b|\bbarangay\b|\bpob\.?\b', ' ', s)
    return re.sub(r'[^a-z0-9]+', '', s)


def resolve(region_code, province_code, city_code, barangay_code):
    """Validate a chosen address. Returns a dict of names/codes; raises AddressError."""
    reg = next((r for r in index()['regions'] if r['c'] == (region_code or '').strip()), None)
    if reg is None:
        raise AddressError('Choose the region from the list.')
    prov = next((p for p in reg['p'] if p['c'] == (province_code or '').strip()), None)
    if prov is None:
        raise AddressError('Choose the province from the list.')
    data = province_file(prov['c']) or {'c': []}
    city = next((c for c in data['c'] if c['c'] == (city_code or '').strip()), None)
    if city is None:
        raise AddressError('Choose the city / municipality from the list.')
    brgy = next((b for b in city['b'] if b[0] == (barangay_code or '').strip()), None)
    if brgy is None:
        raise AddressError('Choose the barangay from the list.')
    return {'region_code': reg['c'], 'region_name': reg['n'], 'province_code': prov['c'], 'province_name': prov['n'],
            'city_code': city['c'], 'city_name': city['n'], 'barangay_code': brgy[0], 'barangay_name': brgy[1],
            'ncr': prov['c'] == NCR_PROVINCE_CODE}


def city_text(city_name):
    """City/municipality as the old column stored it: 'Batangas City (Capital)' -> 'Batangas City'."""
    return re.sub(r'\s*\(capital\)\s*', '', city_name or '', flags=re.I).strip()


def legacy_columns(addr, street=None):
    """The permanent_address_* text columns in their old format ('Street, Barangay' / city / province)."""
    street = re.sub(r'\s+', ' ', (street or '').strip())
    brgy = addr['barangay_name']
    return {
        'permanent_address_street_barangay': ('%s, %s' % (street, brgy)) if street else brgy,
        'permanent_address_city_municipality': city_text(addr['city_name']),
        'permanent_address_province': 'Metro Manila' if addr.get('ncr') else addr['province_name'],
    }


def from_form(form, prefix='addr_'):
    """Read the dropdown codes posted by templates/_psgc_address.html. Returns (addr dict or None, street).
    None when the form did not use the dropdowns at all (old free-text address kept)."""
    codes = [(form.get(prefix + k) or '').strip() for k in ('region', 'province', 'city', 'barangay')]
    street = (form.get(prefix + 'street') or '').strip()[:200]
    if not any(codes):
        return None, street
    return resolve(*codes), street


def match_text(city_text_value, province_text_value=None, street_barangay=None):
    """Best effort: find the PSGC codes of an address typed before the dropdowns existed.
    Returns {'region','province','city','barangay','street'} (codes may be None) - used to pre-select
    the dropdowns on edit pages; nothing is saved until the form is saved."""
    out = {'region': None, 'province': None, 'city': None, 'barangay': None, 'street': None}
    want_city, want_prov = _norm(city_text_value), _norm(province_text_value)
    if not want_city:
        return out
    cands = []
    for r in index()['regions']:
        for p in r['p']:
            if want_prov and p['c'] != NCR_PROVINCE_CODE and _norm(p['n']) != want_prov:
                continue
            data = province_file(p['c']) or {'c': []}
            for c in data['c']:
                if _norm(c['n']) == want_city:
                    cands.append((r, p, c))
    if len(cands) != 1:
        return out
    r, p, c = cands[0]
    out.update(region=r['c'], province=p['c'], city=c['c'])
    parts = [x.strip() for x in (street_barangay or '').split(',') if x.strip()]
    for i in range(len(parts) - 1, -1, -1):
        hit = [b for b in c['b'] if _norm(b[1]) and _norm(b[1]) == _norm(parts[i])]
        if len(hit) == 1:
            out['barangay'] = hit[0][0]
            out['street'] = ', '.join(parts[:i]) or None
            break
    return out


def save_address(applicant_id, addr, street, actor_name):
    """Upsert applicant_addresses (no-op before migration 0026)."""
    from sqlalchemy import text
    from website import db
    from website.schema_guard import table_exists
    if not table_exists('applicant_addresses') or not applicant_id or not addr:
        return False
    db.session.execute(text(
        "INSERT INTO applicant_addresses (applicant_id, region_code, region_name, province_code, province_name, city_code, "
        "city_name, barangay_code, barangay_name, street, psgc_edition, updated_by, updated_at) VALUES "
        "(:a, :rc, :rn, :pc, :pn, :cc, :cn, :bc, :bn, :st, :ed, :by, NOW()) ON DUPLICATE KEY UPDATE "
        "region_code = VALUES(region_code), region_name = VALUES(region_name), province_code = VALUES(province_code), "
        "province_name = VALUES(province_name), city_code = VALUES(city_code), city_name = VALUES(city_name), "
        "barangay_code = VALUES(barangay_code), barangay_name = VALUES(barangay_name), street = VALUES(street), "
        "psgc_edition = VALUES(psgc_edition), updated_by = VALUES(updated_by), updated_at = NOW()"),
        {'a': applicant_id, 'rc': addr['region_code'], 'rn': addr['region_name'], 'pc': addr['province_code'],
         'pn': addr['province_name'], 'cc': addr['city_code'], 'cn': addr['city_name'], 'bc': addr['barangay_code'],
         'bn': addr['barangay_name'], 'st': (street or None), 'ed': edition()[:40], 'by': (actor_name or '')[:150]})
    return True


def save_address_raw(cursor, applicant_id, addr, street, actor_name):
    """The same upsert on a mysql-connector cursor (auth.py routes use raw connections)."""
    cursor.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'applicant_addresses'")
    if not cursor.fetchall() or not applicant_id or not addr:
        return False
    cursor.execute(
        "INSERT INTO applicant_addresses (applicant_id, region_code, region_name, province_code, province_name, city_code, "
        "city_name, barangay_code, barangay_name, street, psgc_edition, updated_by, updated_at) VALUES "
        "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()) ON DUPLICATE KEY UPDATE "
        "region_code = VALUES(region_code), region_name = VALUES(region_name), province_code = VALUES(province_code), "
        "province_name = VALUES(province_name), city_code = VALUES(city_code), city_name = VALUES(city_name), "
        "barangay_code = VALUES(barangay_code), barangay_name = VALUES(barangay_name), street = VALUES(street), "
        "psgc_edition = VALUES(psgc_edition), updated_by = VALUES(updated_by), updated_at = NOW()",
        (applicant_id, addr['region_code'], addr['region_name'], addr['province_code'], addr['province_name'],
         addr['city_code'], addr['city_name'], addr['barangay_code'], addr['barangay_name'], street or None,
         edition()[:40], (actor_name or '')[:150]))
    return True


def stored_address(applicant_id):
    """The applicant_addresses row (dict) or None."""
    from sqlalchemy import text
    from website import db
    from website.schema_guard import table_exists
    if not applicant_id or not table_exists('applicant_addresses'):
        return None
    r = db.session.execute(text("SELECT * FROM applicant_addresses WHERE applicant_id = :a"), {'a': applicant_id}).mappings().first()
    return dict(r) if r else None


def preselect(applicant):
    """Dropdown pre-selection for an edit page: the stored PSGC row, else a text match of the old
    typed address. Returns {'region','province','city','barangay','street','matched','old'}."""
    get = (lambda k: applicant.get(k)) if isinstance(applicant, dict) else (lambda k: getattr(applicant, k, None))
    old = {'street_barangay': get('permanent_address_street_barangay') or '',
           'city': get('permanent_address_city_municipality') or '', 'province': get('permanent_address_province') or ''}
    row = stored_address(get('applicant_id'))
    if row:
        return {'region': row['region_code'], 'province': row['province_code'], 'city': row['city_code'],
                'barangay': row['barangay_code'], 'street': row['street'] or '', 'matched': True, 'old': old}
    m = match_text(old['city'], old['province'], old['street_barangay'])
    m['street'] = m['street'] or ''
    m['matched'] = bool(m['barangay'])
    m['old'] = old
    return m


def address_from_post(form, required=True):
    """Shared by the student forms. Returns (columns, addr, street):

    * dropdown codes posted -> they are validated; `columns` are the three permanent_address_*
      text columns in the old format (they replace any typed text) and `addr` is saved to
      applicant_addresses;
    * no codes (an old page or a script posting the text fields) -> the typed city/municipality
      must be a real PSGC place (exact name, in the typed province) or the form is refused;
      columns = None (the typed text is stored as before).
    Raises AddressError with a message for the student."""
    addr, street = from_form(form)
    if addr is not None:
        return legacy_columns(addr, street), addr, street
    city = (form.get('permanent_address_city_municipality') or '').strip()
    prov = (form.get('permanent_address_province') or '').strip()
    if not city:
        if required:
            raise AddressError('Choose your region, province, city / municipality and barangay from the lists.')
        return None, None, street
    m = match_text(city, prov)
    if not m['city']:
        raise AddressError('"%s%s" is not a city / municipality of the Philippine Standard Geographic Code. '
                           'Choose it from the list.' % (city, (', ' + prov) if prov else ''))
    return None, None, street
