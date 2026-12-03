"""F9/F12 (2026-12-D): ONE rule for "Garciano" (permanent address in Padre Garcia, Batangas).

Before this round five places tested ``'padre garcia' in permanent_address_city_municipality``
(fee rules, unit tuition, the Garciano voucher, voucher batches, dashboard counts). They all call
this module now:

* ``is_garciano(applicant)``: the PSGC address picked from the dropdowns (applicant_addresses)
  decides when it exists; otherwise the old text test on the typed city/municipality.
* ``garciano_sql(alias)``: the same rule as an SQL condition for lists and filters.

Every save through the new dropdowns ALSO writes ``permanent_address_city_municipality`` in the
old format ("Padre Garcia"), so both tests agree and no existing student changes group;
``scripts/check_garciano_parity.py`` proves it on a copy of the production database.
"""

from sqlalchemy import text

PADRE_GARCIA = 'padre garcia'
PADRE_GARCIA_CITY_NAMES = ('padre garcia',)
BATANGAS = 'batangas'
# PSGC codes of Padre Garcia, Batangas in the bundled edition (city_code / 9-digit / 10-digit).
PADRE_GARCIA_CODES = ('041020', '041020000', '0401020000')

def _db():
    from website import db
    return db


def address_table_ready():
    """True once applicant_addresses exists (migration 0026)."""
    from website.schema_guard import table_exists
    return table_exists('applicant_addresses')


def text_rule(city_text):
    """The rule used before this round, on the typed city/municipality."""
    return PADRE_GARCIA in (city_text or '').lower()


def psgc_rule(city_code=None, city_name=None, province_name=None):
    """The PSGC rule: Padre Garcia in Batangas (code, or name + province)."""
    if city_code and str(city_code).strip() in PADRE_GARCIA_CODES:
        return True
    name = (city_name or '').strip().lower()
    prov = (province_name or '').strip().lower()
    return name in PADRE_GARCIA_CITY_NAMES and (not prov or BATANGAS in prov)


def _get(obj, key):
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def address_row(applicant_id):
    if not applicant_id or not address_table_ready():
        return None
    r = _db().session.execute(text("SELECT city_code, city_name, province_name FROM applicant_addresses "
                                   "WHERE applicant_id = :a"), {'a': applicant_id}).mappings().first()
    return dict(r) if r else None


def is_garciano(applicant, address=None):
    """Garciano or not, for an Applicant row / dict (needs applicant_id and/or
    permanent_address_city_municipality). `address` may be passed to avoid a query."""
    if address is None:
        address = address_row(_get(applicant, 'applicant_id'))
    if address and (address.get('city_code') or address.get('city_name')):
        return psgc_rule(address.get('city_code'), address.get('city_name'), address.get('province_name'))
    return text_rule(_get(applicant, 'permanent_address_city_municipality'))


def residency(applicant):
    """'resident' (Garciano) | 'non_resident' - the value stored by the finance module."""
    return 'resident' if is_garciano(applicant) else 'non_resident'


def garciano_sql(alias='a', raw=False):
    """SQL condition: TRUE for Garciano rows of `applicants` aliased `alias` (same rule).
    raw=True doubles the % signs for a mysql-connector cursor.execute(sql, params)."""
    old = "LOWER(COALESCE({a}.permanent_address_city_municipality, '')) LIKE '%padre garcia%'".format(a=alias)
    if not address_table_ready():
        sql = '(' + old + ')'
        return sql.replace('%', '%%') if raw else sql
    codes = ', '.join("'%s'" % c for c in PADRE_GARCIA_CODES)
    sql = ("(CASE WHEN EXISTS (SELECT 1 FROM applicant_addresses ad WHERE ad.applicant_id = {a}.applicant_id "
            "AND COALESCE(ad.city_code, ad.city_name) IS NOT NULL) "
            "THEN EXISTS (SELECT 1 FROM applicant_addresses ad WHERE ad.applicant_id = {a}.applicant_id AND "
            "(ad.city_code IN ({codes}) OR (LOWER(TRIM(ad.city_name)) = 'padre garcia' AND "
            "(ad.province_name IS NULL OR LOWER(ad.province_name) LIKE '%batangas%')))) "
            "ELSE {old} END)").format(a=alias, codes=codes, old=old)
    return sql.replace('%', '%%') if raw else sql


def garciano_filter_sql(choice, alias='a', raw=False):
    """'' / 'garciano' / 'non_garciano' -> SQL fragment starting with ' AND ' (or '')."""
    if choice == 'garciano':
        return ' AND ' + garciano_sql(alias, raw)
    if choice == 'non_garciano':
        return ' AND NOT ' + garciano_sql(alias, raw)
    return ''


GARCIANO_CHOICES = (('', 'All'), ('garciano', 'Garciano'), ('non_garciano', 'Non-Garciano'))
