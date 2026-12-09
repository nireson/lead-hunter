# Sources

Every real dataset this repo reads, ships or was tested on. Each one is public, needs no API
key, and allows the use described. Agencies are credited as the source of their data. None of
them has reviewed or endorsed this project.

Committed copies are in `snapshots/2026-12-08/` (a dated snapshot that
`lead-hunter run --from-snapshot` replays) and `tests/fixtures/real/` (small excerpts for
tests). `scripts/fetch_snapshot.py` downloads all of them again. Before anything is written,
the script removes contact fields and scrubs emails, phone numbers and named contacts from the
text, using the same code the live sources use (`src/leadhunter/scrub.py`).

| Source | Publisher | License | Retrieved |
|---|---|---|---|
| SAM.gov Contract Opportunities extract | General Services Administration | US Government work, public domain | 2026-12-08 |
| Grants.gov search2 / fetchOpportunity API | HHS (Grants.gov) and the awarding agencies | US Government work, public domain | 2026-12-08 |
| NYC City Record Online (`dg92-zbpx`) | NYC Department of Citywide Administrative Services | Public Domain (dataset metadata) | 2026-12-08 |
| LA RAMP Open Bid Opportunities (`hf3r-utnq`) | City of Los Angeles | CC0 1.0 | 2026-12-08 |
| Town of Griffith, IN bids and RFPs RSS | Town of Griffith, Indiana | Public notice; no license stated | 2026-12-08 |

## SAM.gov Contract Opportunities, public CSV extract

- **URL:** https://s3.amazonaws.com/falextracts/Contract%20Opportunities/datagov/ContractOpportunitiesFullCSV.csv,
  linked from https://sam.gov/data-services/Contract%20Opportunities?privacy=Public and
  https://catalog.data.gov/dataset/contract-opportunities-from-sam-gov
- **Creator:** General Services Administration (GSA), Federal Acquisition Service. The notices
  themselves are written by federal contracting offices.
- **License:** Notices written by federal employees are US Government works, which are public
  domain under 17 USC 105. The SAM.gov terms of use (https://sam.gov/content/about/terms-of-use)
  say most material on the site is free of copyright, and they ask for a citation of the GSA
  site. They allow downloading the public extracts and prohibit scraping, so lead-hunter
  downloads the extract file and never touches the SAM.gov website.
- **Retrieved:** 2026-12-08. The file had last been modified at 04:30 UTC that day. It was
  226 MB with 72,288 rows.
- **Used for:** the `samgov` source type; `examples/site-contractor.yaml` and
  `examples/video-studio.yaml`. In the repo:
  - `snapshots/2026-12-08/http/samgov/contract-opportunities-cut.csv` holds the 43 rows those
    two configs match (NAICS, state and notice type, posted within their lookback windows).
    The contact columns are left out, and descriptions are scrubbed and cut to 6,000
    characters.
  - `tests/fixtures/real/samgov-extract-sample.csv` holds 16 rows: amendments, a
    republished notice and award notices.
  - The full extract is not in git. It goes to `.lead-hunter/cache/` when needed.

## Grants.gov API

- **URL:** https://api.grants.gov/v1/api/search2 and https://api.grants.gov/v1/api/fetchOpportunity
  (guide: https://www.grants.gov/api/api-guide)
- **Creator:** HHS / Grants.gov. The listings are published by the awarding agencies (NEA,
  NEH, DOS and others).
- **License:** US Government works, public domain. The API guide says no authentication is
  needed for these two endpoints.
- **Retrieved:** 2026-12-08.
- **Used for:** the `grantsgov` source type and `examples/video-studio.yaml`. In the repo:
  - Arts and humanities search results and opportunity details are in
    `snapshots/2026-12-08/http/api.grants.gov/`.
  - `tests/fixtures/real/grantsgov-arts-sample.json` holds 14 search hits. They include
    forecasts posted 2019-2025 that never opened and `01/01/2099` placeholder close dates.
  - Contact fields such as `agencyContactEmail` are removed.

## NYC City Record Online

- **URL:** https://data.cityofnewyork.us/resource/dg92-zbpx.json (dataset page:
  https://data.cityofnewyork.us/City-Government/City-Record-Online/dg92-zbpx; notices:
  https://a856-cityrecord.nyc.gov/)
- **Creator:** NYC Department of Citywide Administrative Services (DCAS).
- **License:** "Public Domain", as stated in the dataset's metadata.
- **Retrieved:** 2026-12-08. The two repeated-PIN pairs in the test fixture were retrieved the
  same day.
- **Used for:** the `nyc_city_record` source type and `examples/video-studio.yaml`. In the repo:
  - `snapshots/2026-12-08/http/data.cityofnewyork.us/` holds the solicitations posted in the
    60 days before the snapshot.
  - `tests/fixtures/real/nyc-cityrecord-sample.json` holds 12 rows: "Bid Extension:" and
    "Correction:" notices, and PINs that were reused for different projects.
  - The source never requests `contact_name`, `contact_phone`, `email` or
    `address_to_request`, and it scrubs staff contacts from description text.

## LA RAMP Open Bid Opportunities

- **URL:** https://data.lacity.org/resource/hf3r-utnq.json (dataset page:
  https://data.lacity.org/d/hf3r-utnq; postings: https://www.rampla.org)
- **Creator:** City of Los Angeles (Regional Alliance Marketplace for Procurement). It also
  lists bids from LA County, LADWP, LAUSD and the ports of Los Angeles and Long Beach.
- **License:** Creative Commons CC0 1.0 Universal (Public Domain Dedication), per the dataset
  metadata.
- **Retrieved:** 2026-12-08.
- **Used for:** the `la_ramp` source type and both trade examples. In the repo:
  - `snapshots/2026-12-08/http/data.lacity.org/` holds all 199 open bids listed on the snapshot day.
  - `tests/fixtures/real/la-ramp-sample.json` holds 5 rows.
  - The listings have no contacts.

## Town of Griffith, Indiana: bids and RFPs RSS

- **URL:** https://www.griffith.in.gov/rss/rfps (robots.txt allows it, with a 15-second crawl
  delay)
- **Creator:** Town of Griffith, Indiana.
- **License:** A public notice issued by a municipality, with no license stated. Indiana local
  government works are not automatically public domain, so only facts are used (titles and
  dates). No copy is committed.
- **Used for:** `examples/town-bids.yaml`, the title-only town feed case.

## Screenshots, GIF and sample workbooks

- `samples/site-contractor-2026-12-08.xlsx` and `samples/video-studio-2026-12-08.xlsx` are
  derived from the 2026-12-08 snapshot above: `lead-hunter run --from-snapshot` with the
  recorded `claude-haiku-5-5` answers (`--answers qwen3.5-9b` gives the `qwen3.5:9b` run;
  those workbooks are in `samples/qwen/`). Contact fields are scrubbed as described above.
- `docs/demo.gif`, `docs/site-contractor-leads.png`, `docs/video-studio-leads.png` and
  `docs/overview.png` are renderings of those workbooks made by `scripts/make_demo.sh`. The GIF's
  first frame is an excerpt of `examples/site-contractor.yaml` (header comments, criteria and
  settings left out).
- No photos, logos or third-party media are used.

## What is model output

- The **Why it fits (model)** and **Summary (model)** columns in a workbook are written by the
  language model from the notice text.
- `snapshots/2026-12-08/answers/claude-haiku-5-5/*.json` are the answers Claude Haiku 5.5 gave
  for each snapshot item on 2026-12-09, with the API's token counts per call.
  `answers/qwen3.5-9b/*.json` are the answers `qwen3.5:9b` (run locally through Ollama) gave on
  2026-12-08. Both are saved unedited, so the runs can be replayed without a model.
- Everything else in a workbook comes from the source or is computed in code:
  - titles, agencies and due dates;
  - days left;
  - the "closed per source" and "re-post" reasons on the Filtered out sheet.

## Fictional data

The offline demos (`lead-hunter demo`, `lead-hunter demo --agency`) use invented
organizations on `.example` domains, with replayed sample answers. They are not real data, and
no committed screenshot or GIF comes from them. The unit-test fixtures outside
`tests/fixtures/real/` are synthetic too.
