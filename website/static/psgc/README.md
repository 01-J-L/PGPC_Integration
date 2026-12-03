# Bundled PSGC address lists (F9, round 2026-12-D)

The Region → Province → City/Municipality → Barangay dropdowns of the student forms and the staff
*Edit Student* screen read these files. Nothing is downloaded at runtime.

| File | Content |
|---|---|
| `index.json` | `{"edition", "regions": [{"c": code, "n": name, "p": [{"c", "n"} provinces]}]}` |
| `p/<province code>.json` | `{"c": [{"c": city code, "n": name, "b": [[barangay code, name], ...]}]}` |

**Edition bundled:** `PSGC 2021-04 (open data)` — the Philippine Standard Geographic Code (PSA) as
published in the open dataset [isaacdarcilla/philippine-addresses](https://github.com/isaacdarcilla/philippine-addresses)
(Apache-2.0, last updated April 2021): 17 regions, 84 provinces (NCR as one "Metro Manila"),
1,634 cities/municipalities, 42,029 barangays. Codes are the 9-digit PSGC of that edition
(Padre Garcia, Batangas = city `041020`).

Special cases:
- **NCR** has no provinces: one pseudo-province *Metro Manila* (code `1300`) lists every NCR city
  and municipality; the stored province text is "Metro Manila".
- **City of Manila**: its districts (Tondo, Binondo, ...) are merged into one city.
- Independent cities that the PSA lists outside a province (Isabela City, Cotabato City) appear as
  their own "province".

## Updating to a newer official edition

1. Download the latest PSGC publication (Excel) from https://psa.gov.ph/classification/psgc.
2. Run
   ```
   python scripts/build_psgc_json.py --psa PSGC-<quarter>-Publication-Datafile.xlsx --edition "PSGC 2Q 2025"
   ```
   It overwrites this folder. Commit the result.
3. Existing saved addresses keep their stored names and codes; the edit pages pre-select by code and,
   when a code no longer exists, show the stored address so staff/students can pick the new one.

Postal codes are not part of the PSGC; the postal code stays a text field.
