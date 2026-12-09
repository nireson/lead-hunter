# lead-hunter

Every morning, a workbook of open public bids and grants that fit your business, soonest due first, with a line on why each one fits. It reads federal contract notices (SAM.gov), federal grants (Grants.gov), city bid lists (NYC, Los Angeles) and town bid feeds, has a language model judge each notice against a plain-English description of your work, and drops closed bids and duplicate notices in code.

From the real 2026-12-08 run for a small Southern California site-work contractor:

- Grounds maintenance for Riverside National Cemetery (VA), due Dec 9
- Sidewalk Repair Program, Package 88 (LA Public Works), due Dec 9
- NWS Hanford weather office landscaping (NOAA), due Dec 15

Replay that run on your machine, offline, with no API key (add `--html board.html` for the board):

```bash
git clone https://github.com/nireson/lead-hunter.git && cd lead-hunter && uv sync
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
```

Want it set up for your business? See [Want this for your team?](#want-this-for-your-team)

Live demo: [docs/demo/](docs/demo/) (will be published on GitHub Pages). It is the board below, built by the tool from the committed 2026-12-08 run; open `docs/demo/index.html` in a browser. A [video-studio board](docs/demo/video-studio.html) sits beside it.

![The lead board for the real 2026-12-08 site-contractor run: nine open bids with fit, due date, agency and the model's reason, plus counts by source and what was filtered out](docs/board-desktop.png)

<img src="docs/board-phone.png" alt="The same board on a phone: each lead is a card with its fit, due date and reason" width="240">

Every run can write that board with `--html board.html`: sortable and filterable, each lead's reason and a link to the real public listing, and a header with counts by source and why items were dropped. It is one static file with no server.

![Terminal: the real video-studio run from the 2026-12-08 snapshot, with counts per source and the funnel from 32 notices to 5 leads](docs/terminal-run.png)

*Terminal output of the real command, replayed offline from the committed snapshot (SAM.gov, Grants.gov, NYC City Record, LA RAMP data and the recorded qwen3.5:9b answers); nothing fetched live.*

The Excel workbook below is the same run in spreadsheet form.

![Six steps of the real 2026-12-08 site-contractor run: the config, the run in a terminal, the All leads sheet, the Overview's top leads, the funnel and per-source counts, and the Filtered out sheet](docs/demo.gif)

## Why I built it

I'm a journalist. The best freelance work I found never showed up on the big job boards: it was in association feeds, newsletter roundups and calls for pitches that vanished in a week. I wrote the first version to read all of that for me and show only what cleared my rate. Small contractors have the same problem with public bids, spread across federal, city and county sites, most of them closed or irrelevant. So I moved the specifics into a config file and pointed it at public bid data.

## What the real runs found

Both trade examples ran on public data retrieved 2026-12-08, with a local `qwen3.5:9b` model. The data and the model's answers are committed, so the replay above gives the same counts.

| Profile | Sources | Collected | Dropped before the model | Kept |
| --- | --- | ---: | ---: | ---: |
| [Site contractor](examples/site-contractor.yaml) | SAM.gov, LA RAMP | 34 | 3 closed, 19 re-posts | 9 |
| [Video studio](examples/video-studio.yaml) | SAM.gov, Grants.gov, NYC City Record, LA RAMP | 32 | 11 closed, 5 re-posts | 5 |

![All leads sheet from the site-contractor run: nine open site-work bids from the VA, LA Public Works, the Forest Service, NOAA and LA County, with due dates, days left and the model's reason](docs/site-contractor-leads.png)

I checked every lead by hand. All 9 site-contractor leads are on target; the model wrongly turned down one brush-clearance bid. For the video studio, 3 of 5 are what the profile asks for and 2 are a stretch. Details in [docs/real-runs.md](docs/real-runs.md); sources and licenses in [SOURCES.md](SOURCES.md).

![All leads sheet from the video-studio run: five media and communications leads from the NEA, Port of Long Beach, Ginnie Mae, the Housing Authority of LA and the NEH](docs/video-studio-leads.png)

The workbook opens on an Overview with the top leads, the funnel and counts by source. A Filtered out sheet lists every dropped item with its reason ("closed 2026-12-04 15:00, per source"), so you can check the filter instead of trusting it. Columns marked (model) are written by the model.

![Overview sheet from the site-contractor run: top leads, criteria, the funnel from 34 notices to 9 leads, and counts by source](docs/overview.png)

## Run it on live data

Requires [uv](https://docs.astral.sh/uv/). With a local model through [Ollama](https://ollama.com), nothing leaves your machine:

```bash
ollama pull qwen3.5:9b
uv run lead-hunter run -c examples/site-contractor.yaml --ollama qwen3.5:9b
```

Or put an `ANTHROPIC_API_KEY` in `.env` and run with `uv run --env-file .env` to use Claude. Each run writes a dated workbook to `output/`. The first SAM.gov run downloads its daily public extract (about 230 MB), cached for 20 hours. Flags, every config option and a cron line for a daily run are in [docs/configuration.md](docs/configuration.md).

## How it works

```mermaid
flowchart LR
    A[Collect<br/>SAM.gov, Grants.gov,<br/>NYC, LA, RSS] --> B[Drop in code<br/>closed, re-posts,<br/>keywords]
    B --> C[Model reads<br/>each notice<br/>vs your profile]
    C --> D[Your criteria<br/>in code, dedupe,<br/>link check]
    D --> E[Excel workbook]
```

The model only reads text and judges fit. Due dates, re-post folding, pay thresholds and dedupe happen in Python, so they are testable and do what the config says. All HTTP obeys `robots.txt` and crawl delays, and SAM.gov is read from its public extract, never scraped. Contact emails, phone numbers and named contacts are scrubbed from every notice. More in [docs/how-it-works.md](docs/how-it-works.md).

## Point it at your trade and town

1. Copy the closest example and rewrite the profile in your own words, including what you don't do.
2. Set your state(s) and swap in your NAICS industry codes.
3. Replace the city source with your town's bid RSS feed or open-data bid list.
4. Run with `--collect-only` to see what comes in, then with a model.
5. Read the Filtered out sheet and adjust the profile or keywords.

[docs/adapt-to-your-trade.md](docs/adapt-to-your-trade.md) walks through each step with the site contractor as the worked example. Other examples cover [one town's bid feed](examples/town-bids.yaml), a [small automation agency](examples/agency-leads.yaml), and the [journalism](examples/journalism.yaml) and [freelance developer](examples/freelance-dev.yaml) searches this started as.

## Limitations

- The model makes mistakes both ways and its answers vary between runs. Check the Filtered out sheet.
- LA RAMP gives titles only, and many town feeds do too, so fit is judged from little text.
- No scraper: a site without a feed, API or data download isn't covered.
- No scheduler or email delivery is built in; use cron.
- Federal video and creative work is thin: expect a handful of leads a week.

The full list, with cases from the real data, is in [docs/limitations.md](docs/limitations.md).

## Want this for your team?

I set up lead searches like this for small teams through [Tidemill](https://tidemillworks.com) or [Upwork](https://www.upwork.com/freelancers/~013b6b47ed435118a5): your profile and service area, the feeds your market publishes, a daily scheduled run, and the workbook or a shared sheet delivered where your team looks. [docs/setup-checklist.md](docs/setup-checklist.md) lists what I'd need from you and what it won't do.

---

Python 3.11+, httpx, Pydantic, openpyxl, Anthropic SDK or any OpenAI-compatible API (Ollama). Tests: `uv run pytest`. MIT license, copyright (c) 2026 Nelson Ireson.
