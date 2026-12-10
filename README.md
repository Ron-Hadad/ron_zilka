# ron-zilka

Collects for-sale house and apartment listings (Tel Aviv first) from Bidspirit, Yad2 and
Madlan into one local SQLite database, and exports them to Excel or CSV.

The long-term goal is to find real estate opportunities by comparing **approved** against
**utilized** building rights. The tool gathers the listings, flags the ones that mention
building rights, and (for Tel Aviv) attaches each parcel's approved rights from the
municipality's official rights sheet, next to what is already built there.

## What is collected

| Field | Column(s) |
| --- | --- |
| Price | `price_ils`, plus a price history table |
| Address | city, street, house number, neighborhood, raw address, lat/lon |
| Phone | `phones` (stored as E.164), contact name, agent or private seller |
| Block / Parcel | `gush`, `helka`, `sub_helka`, and where they came from (`gush_helka_source`) |
| Size | built area (`size_sqm`), plot area when given, rooms |
| Type | `property_type`, plus the source's original label |
| Floor | `floor`, `total_floors` |
| Link | `url`, `source`, `source_listing_id` |
| Building rights | `mentions_building_rights`, the matched terms, and a text snippet |

The property types are apartment, penthouse, mini penthouse, garden apartment, private
house, dual-family, cottage, duplex and other. Detection runs on the listing text:

- **Building rights** are flagged by Hebrew phrases such as זכויות בנייה, זכויות על הגג,
  תוספת בנייה, תמ"א 38 and פינוי בינוי. A negated phrase ("ללא זכויות בנייה") is not
  flagged.
- **Block/Parcel** comes first from the listing itself (fields, or text such as
  `גוש 6904 חלקה 12`). When it is missing, it is looked up by address in Tel Aviv's free
  municipal map service.

## Approved building rights (Tel Aviv)

For every Gush/Helka of a stored listing, `ron-zilka rights fetch` downloads the
municipality's rights sheet ("דף מידע זכויות בנייה", the same PDF the engineering
administration publishes per parcel) and stores it under `data/rights/<gush>-<helka>/`.
A parcel can have several sheet options (for example "new building" and "existing
building"); all of them are kept.

Each sheet is parsed by rules only (no language model) into:

- **Lot details**: address, street code, lot number, lot area, road width, front line, land
  uses.
- **Plans**: every plan in force or in preparation, with its scope (local, citywide,
  national), dates, and section 77/78 notices.
- **Rights items**: one row per line of the "פירוט זכויות" table (floors, areas, setbacks,
  units, …), keeping the original text, the number, the unit, the plan and its notes.
- **Alerts and policies**: flood plain, metro zone, height limits, policy documents.
- The full text of every section, so nothing in the PDF is lost.

From those, a summary per sheet gives the rights model (`percent`, `volumetric`, `mixed`
or `unknown`), maximum floors, units and total above-ground area. Values the sheet does
not state are left empty.

**Volumetric plans are estimated.** Plan 3729א (the Tel Aviv "רובעים" plan) defines area as
the volume between the building lines, not as a percentage. For those sheets the area and
units are computed from the parcel polygon, the street centrelines, the setbacks on the
sheet and the plan's rules (ground floor, typical floors, roof floor, coverage cap,
density factor). Such values are marked `approved_area_is_estimate`, carry a confidence
(`high`, `medium`, `low`) and list their assumptions. Confidence drops when a setback is
missing, the lot is on a corner, the geometry is irregular, or the polygon area differs from
the registered area by more than 5%. Other volumetric plans get the flag
`volumetric_rules_missing` instead of a guess. Always check the official sheet before
relying on a number.

The existing building comes from the municipal GIS: building count, floors, year built,
footprint and an estimated built area (footprint × floors), the latest building permit,
preservation, the White City zone and the TAMA 38 zone.

Flags worth checking: `freeze_77_78` (a plan in preparation has a section 77/78 notice, so
permits may be restricted), `flood_plain`, `metro_zone` and `preservation`.

## Utilized building rights (Tel Aviv)

What is built on a parcel today: total area (main and service), floors, units and units per
dunam (זכויות מנוצלות). `rights fetch` collects it for the same parcels as the rights
sheets. Every figure carries its source, and a source is used only when the ones above it
have nothing:

| Figure | Sources, in order |
| --- | --- |
| Main and service area | your entry only |
| Total area | your entry; the demolition area of a pending new-building request; the GIS estimate (footprint × floors) |
| Floors | your entry; the GIS; a completed permit's residential floors; a pending request's demolished floors |
| Units | your entry; a completed new-building permit |

The permits layer holds permits since late 2020 and requests since 2012. A request for a
new building states what it demolishes ("שטח הריסה", "מספר קומות להריסה") and what it
builds (residential floors, units). That gives three cases:

- **Requested or permitted, not yet built**: the figures describe the building that still
  stands, taken from the demolition data. When the demolition area and the GIS estimate
  differ by more than double, a note says so. The request may cover several parcels or
  only part of the building.
- **Completed** (a completion certificate or occupancy form is recorded): units and
  residential floors come from the permit. The GIS often still shows the old building. When
  its year built is before the permit, or it has at least two floors fewer than the permit,
  its area and floors are left out rather than reported as current.
- **No new-building request**: GIS figures only, which give no units and no main/service
  split.

**Main and service area are never guessed.** Open data has no split, and permits before
1992 do not separate them. The building file (תיק בניין) has the approved plans and
permits, but its archive requires a captcha. So each parcel gets a link to its archive
search page (`building_file_url`) and its 8-digit file number (street code, house number,
entrance), and you enter what you read there:

```bash
ron-zilka utilized set 6213 460 --main-sqm 1050 --service-sqm 210 --units 8 \
    --note "היתר 1965" --document-url "https://..."
ron-zilka utilized set 6213 460 --floors 4     # adds to the earlier entry
ron-zilka utilized clear 6213 460
```

For many parcels, use a CSV file. `utilized template` lists every parcel with its archive
link, the figures collected so far (`auto_*`) and any earlier entry. Fill in `main_sqm`,
`service_sqm`, `total_sqm`, `floors`, `units`, `note` or `document_url`, then import it.
Rows without numbers are skipped. An imported row replaces that parcel's earlier entry.
If any row is invalid, for example main plus service is more than the total or a floor count
isn't a whole number, nothing is imported and every error is listed with its line number.

```bash
ron-zilka utilized template --missing-only    # data/exports/utilized-tel-aviv-<time>.csv
ron-zilka utilized import data/exports/utilized-tel-aviv-<time>.csv
```

`unused_rights_sqm_estimate` in the export is the approved area minus the utilized total.
`unused_units` is the approved units minus the utilized units. A negative value means more
is built than the current sheet allows, for example a TAMA 38 addition. Arnona
(property tax) areas are not used: they are per apartment, net, and not published per
building.

## Requirements

- Python 3.12+
- Chromium for Playwright (needed for Yad2 and Madlan, not for Bidspirit)

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
ron-zilka browser install
sudo .venv/bin/python -m playwright install-deps chromium   # system libraries; once per machine
ron-zilka browser check
```

On WSL, `install-deps` is the step that needs `sudo`. Without it, Chromium fails to start
with exit code 127 (missing `libnss3`, `libnspr4` or `libasound2`). For a headed browser
window on WSL you need WSLg (Windows 11) or an X server (check with
`ron-zilka browser check --headed`).

## Usage

```bash
ron-zilka db upgrade                        # create or migrate the database (data/ron_zilka.sqlite3)

ron-zilka collect                           # all sources, Tel Aviv
ron-zilka collect --source bidspirit        # one source
ron-zilka collect --source madlan --max-pages 3
ron-zilka collect --source yad2 --headed    # show the browser, to solve a bot challenge
ron-zilka collect --resume                  # continue the last unfinished run

ron-zilka enrich                            # look up Gush/Helka for stored listings still missing it

ron-zilka rights fetch                      # rights sheets for all stored parcels (skips fresh ones)
ron-zilka rights fetch --limit 20 --refresh
ron-zilka rights show 6212 543              # one parcel; fetches its sheet when missing or stale
ron-zilka rights reparse                    # re-parse stored PDFs after a parser update

ron-zilka utilized set 6213 460 --main-sqm 1050 --service-sqm 210   # from the building file
ron-zilka utilized template --missing-only  # CSV to fill in; then `utilized import <file>`

ron-zilka export                            # Excel file in data/exports/
ron-zilka export -f csv -o listings.csv
ron-zilka export --source yad2 --source madlan --building-rights-only
```

The `collect` options:

- `--max-pages N` stops after N result pages (catalogs, for Bidspirit). The run is marked
  partial and `--resume` continues from the next page.
- `--details / --no-details`: for Yad2 and Madlan, each new listing's own page is opened
  for its description, phone and Gush/Helka. A listing is opened only once; later runs
  reuse what was stored. `--no-details` reads the result pages only, which is much faster.
- `--reveal-phones` (Yad2): clicks "show phone number" on each opened listing. Off by
  default, because it is slow and more likely to trigger bot protection.
- `--no-enrich` skips the municipal Block/Parcel lookup.

Listings that a completed run no longer sees are marked inactive. They are kept in the
database and left out of exports unless you pass `--include-inactive`.

Rights sheets older than 90 days are fetched again (`--max-age-days` changes that). A
parcel whose sheet could not be downloaded is retried on the next run. Requests go out
two at a time with a 1–3 second pause.

Exports include the rights columns (`rights_model`, `approved_max_floors`,
`approved_max_units`, `approved_area_sqm`, `approved_area_is_estimate`,
`estimate_confidence`, `freeze_77_78`, `pending_plans`, `existing_floors`,
`existing_built_sqm`, `unused_rights_sqm_estimate`, `rights_sheet_url`, …). They describe
the sheet option with the largest approved area. The utilized columns follow
(`utilized_main_sqm`, `utilized_service_sqm`, `utilized_total_sqm`, `utilized_floors`,
`utilized_units`, `utilized_units_per_dunam`, each with its `_source`, `utilized_notes`,
`unused_units`, `new_building_status`, `building_file`, `building_file_url`). The Excel file
adds a `rights_items` sheet with every rights item of every option.

After upgrading to this version, run `ron-zilka db upgrade`, then `ron-zilka rights reparse`
to correct lot areas (a plot table under the lot row was read as the lot), then
`ron-zilka rights fetch --refresh` once, so every parcel gets its permit details and
building file.

The Excel export is right-to-left, with clickable links, frozen headers and filters. Cells
that start with `=`, `+`, `-` or `@` are prefixed with `'`, so listing text can never run
as a formula.

### Configuration

Settings come from environment variables with the `RON_ZILKA_` prefix, or from a `.env`
file:

| Variable | Default | Meaning |
| --- | --- | --- |
| `RON_ZILKA_DATA_DIR` | `data` | Database, browser profile and exports |
| `RON_ZILKA_DATABASE_URL` | SQLite in the data dir | Any SQLAlchemy URL |
| `RON_ZILKA_MIN_DELAY_SECONDS` / `RON_ZILKA_MAX_DELAY_SECONDS` | `3` / `8` | Random pause between browser page loads |
| `RON_ZILKA_HEADLESS` | `true` | `false` always shows the browser |
| `RON_ZILKA_BROWSER_EXECUTABLE_PATH` | unset | Optional path to a local Chromium/Chrome binary |
| `RON_ZILKA_BROWSER_CHANNEL` | unset | Optional Playwright channel (e.g. `chrome`, `msedge`) |
| `RON_ZILKA_AUTO_INSTALL_BROWSER` | `false` | `true` installs Playwright Chromium automatically if missing |
| `RON_ZILKA_CAPTCHA_WAIT_SECONDS` | `180` | How long a headed run waits for you to solve a challenge |
| `RON_ZILKA_RIGHTS_MAX_AGE_DAYS` | `90` | When a stored rights sheet is fetched again |
| `RON_ZILKA_RIGHTS_CONCURRENCY` | `2` | Parallel requests to the rights sheet service |
| `RON_ZILKA_RIGHTS_MIN_DELAY_SECONDS` / `RON_ZILKA_RIGHTS_MAX_DELAY_SECONDS` | `1` / `3` | Random pause before each rights sheet request |
| `RON_ZILKA_RIGHTS_TIMEOUT_SECONDS` | `60` | Timeout for one rights sheet request (PDFs are generated on demand) |

## Sources

- **Bidspirit**: real-estate auctions, read from Bidspirit's official read-only feed for
  bots (`https://ai.bidspirit.com/services/bots/houses`, documented in
  `https://ai.bidspirit.com/llms.txt`). It needs no browser. Documents are cached with
  ETags, so repeated runs are quick. Receivership sales often include Gush/Helka, but many
  auctioneers hide the opening price.
- **Yad2**: no public API, and `robots.txt` disallows `/api/`. The collector loads only the
  public pages (`/realestate/forsale?city=5000&page=N` and `/realestate/item/<token>`) in
  a real browser at a human pace, and reads the JSON the pages embed (`__NEXT_DATA__`).
  Yad2 uses Radware bot protection. When a challenge appears in a headless run, the run
  stops and tells you to use `--headed`. Solve the challenge once in the window; the
  cookies are kept in `data/browser-profile`, so later runs can usually go headless again.
- **Madlan**: `robots.txt` disallows `/api2/`. The collector loads the public search pages
  (`/for-sale/תל-אביב-יפו-ישראל?page=N`, about 34 listings each) and listing pages
  (`/listings/<id>`), and reads the state they embed (`__SSR_HYDRATED_CONTEXT__`). Listing
  pages often include Gush/Helka. If the embedded state disappears, the collector falls
  back to listing links and page titles.
- **Tel Aviv GIS** (Block/Parcel lookup): the municipality's free ArcGIS service
  (`gisn.tel-aviv.gov.il/arcgis/rest/services/IView2/MapServer`). Layer 527 maps a street
  address to Gush/Helka; layer 524 is the fallback, a point-in-parcel query by
  coordinates. Answers are cached in the database. The same service supplies the parcel
  polygon (524), street centrelines (507), buildings (513), building permits (772),
  preservation (682), White City (671) and TAMA 38 zones (801) for the rights flow.
- **Tel Aviv building file archive** (`handasa.tel-aviv.gov.il`): scanned permits and
  plans per building. Its search needs a captcha and its documents a session, so only the
  link is stored; the figures are entered by hand.
- **Tel Aviv rights sheets**: `gisn.tel-aviv.gov.il/medamukdam/fr_asp/fr_meda_main.asp`
  lists the sheet options of a parcel, and `fr_meda_single.asp` returns each sheet as a
  PDF. The plans listed on a sheet carry their national plan numbers, so they can be looked
  up on the Planning Administration's site (מבא"ת).

Facebook Marketplace is planned for a later phase.

## Development

```bash
ruff check .          # lint
ruff format --check . # formatting (`ruff format .` to fix)
mypy                  # static type checking
pytest                # tests; no network access
pytest -m live        # manual smoke tests against the real sites
```

Tests run against saved, sanitized pages in `tests/fixtures/` (real names and phone numbers
replaced). HTTP calls are mocked with `respx`, and browser sources get a fake page loader.
Tests marked `live` are skipped unless you select them with `-m live`.

Database schema changes go through Alembic:

```bash
alembic revision --autogenerate -m "describe the change"
ron-zilka db upgrade
```

## Project layout

```text
src/ron_zilka/
├── cli.py              # `ron-zilka` commands
├── config.py           # settings (RON_ZILKA_* environment variables)
├── models.py           # Listing, PropertyType, Source
├── pipeline.py         # fetch -> parse -> detect -> enrich -> store
├── export.py           # CSV and Excel
├── utilized_io.py      # CSV template and import for utilized rights entries
├── cities.py           # supported cities and their per-source ids
├── db/                 # SQLAlchemy schema, repositories, Alembic migrations
├── parsing/            # prices, areas, floors, phones, Gush/Helka, building rights, types
├── sources/            # bidspirit.py, yad2.py, madlan.py, browser.py (Playwright session)
├── enrich/
│   ├── tlv_gis.py            # Tel Aviv GIS Block/Parcel lookup
│   ├── tlv_parcel_context.py # parcel polygon, streets, existing building, permits, zones
│   └── tlv_permits.py        # new-building requests and permits, building file number
└── rights/
    ├── tlv_sheet.py          # rights sheet options page and PDF download
    ├── pdf_layout.py         # PDF -> cells and lines in logical (right-to-left) order
    ├── sheet_parser.py       # cells -> ParsedSheet (lot, plans, alerts, rights items)
    ├── summary.py            # ParsedSheet -> RightsSummary (floors, units, area, flags)
    ├── utilized.py           # utilized rights: your entry > permits > GIS, with sources
    ├── volumetric.py         # area estimate for volumetric plans
    └── volumetric_rules.py   # per-plan rules (3729א)
tests/                  # unit tests and fixtures (tests/fixtures/tlv_rights: sample sheets)
```
