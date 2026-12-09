# ron-zilka

Collects for-sale house and apartment listings (Tel Aviv first) from Bidspirit, Yad2 and
Madlan into one local SQLite database, and exports them to Excel or CSV.

The long-term goal is to find real estate opportunities by comparing **approved** against
**utilized** building rights. This phase gathers the listings and flags the ones that
mention building rights.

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
  coordinates. Answers are cached in the database.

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
├── cities.py           # supported cities and their per-source ids
├── db/                 # SQLAlchemy schema, repositories, Alembic migrations
├── parsing/            # prices, areas, floors, phones, Gush/Helka, building rights, types
├── sources/            # bidspirit.py, yad2.py, madlan.py, browser.py (Playwright session)
└── enrich/tlv_gis.py   # Tel Aviv GIS Block/Parcel lookup
tests/                  # unit tests and fixtures
```
