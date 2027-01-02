# lead-hunter

lead-hunter finds open public bids and grants that fit your business and says why each one fits. It is for small contractors, studios and freelancers who can't check every federal, city and town site themselves.

**[Live demo: the lead board](https://nireson.github.io/lead-hunter/demo/)**

<picture>
  <source media="(max-width: 600px)" srcset="docs/board-top-phone.png">
  <img src="docs/board-top.png" alt="First three leads on the site-contractor board, each with a fit score, due date and reason: brush clearance (due Dec 8), sidewalk repair (Dec 9), Pacific Crest Trail bridge replacement (Dec 11)">
</picture>

The first three of eight leads from a saved real run of December 8, 2026 for a small Southern California site-work contractor, scored by Claude Haiku 5.5 (`claude-haiku-5-5`) on December 9. The earliest bids have since closed.

Replay that run offline, with no API key (add `--html board.html` for the board):

```bash
git clone https://github.com/nireson/lead-hunter.git && cd lead-hunter && uv sync
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
```

lead-hunter can read federal contract notices (SAM.gov), federal grants (Grants.gov), city bid lists (NYC, Los Angeles) and town bid feeds. You pick the sources for each search in its config file; the run shown above used only SAM.gov and Los Angeles bids (LA RAMP). It drops closed bids and duplicate notices in code and has a language model judge the rest against a plain-English description of your work. The board lists leads soonest due first. The workbook lists hourly rates first, then bids with stated pay by deadline, then pay not stated.

Also: a [video-studio board](https://nireson.github.io/lead-hunter/demo/video-studio.html) and the local-model versions in [docs/demo/qwen/](docs/demo/qwen/).

The board is sortable and filterable, with links to each listing and counts by source and drop reason. The video-studio one:

<img src="docs/board-video-studio.png" alt="Lead board for the video-studio profile: six media and communications leads" width="520">

![Terminal: the video-studio run, 32 notices to 6 leads](docs/terminal-run.png)

Each run also writes the same results as an Excel workbook.

![Six steps of the site-contractor run](docs/demo.gif)

## Why I built it

I'm a journalist. The best freelance work I found never showed up on the big job boards: it was in association feeds and newsletter roundups, gone in a week. I wrote the first version to read all of that and show only what cleared my rate. Small contractors have the same problem with public bids, spread across federal, city and county sites. So I moved the specifics into a config file and pointed it at public bid data.

## What the real runs found

Both trade examples ran on public data retrieved 2026-12-08, scored with Claude Haiku 5.5 on 2026-12-09 (the headline) and earlier with a local `qwen3.5:9b`. Both sets of answers are committed. Replay qwen with `--answers qwen3.5-9b`.

| Profile | Sources | Collected | Dropped before the model | Kept (Claude / qwen) |
| --- | --- | ---: | ---: | ---: |
| [Site contractor](examples/site-contractor.yaml) | SAM.gov, LA RAMP | 34 | 3 closed, 19 re-posts | 8 / 9 |
| [Video studio](examples/video-studio.yaml) | SAM.gov, Grants.gov, NYC City Record, LA RAMP | 32 | 11 closed, 5 re-posts | 6 / 5 |

![All leads sheet: eight open site-work bids](docs/site-contractor-leads.png)

### Claude Haiku 5.5 against qwen3.5:9b

Same snapshot, prompt and code; only the model changed. Tokens are from the API's `usage` field. They agreed on 22 of 28 items.

| | Claude Haiku 5.5 | qwen3.5:9b, local |
| --- | --- | --- |
| Tokens per run (site / video) | 14,086 in, 6,210 out / 15,333 in, 5,593 out | 8,290 in, 4,644 out / 8,907 in, 5,103 out |
| Cost per run | $0.0045 / $0.0043 | free |
| Run time | 25 s / 22 s | 80 s / 86 s |

Cost is at $0.10 per million input and $0.50 per million output tokens, no prompt caching; both runs together $0.0088. The qwen figures are from a rerun on my laptop; the tokenizers count differently.

What I saw reading every lead:

- **Claude fixed qwen's one clear miss:** it kept the brush-clearance bid qwen turned down. It also turned down a cemetery grounds bid for its service-disabled-veteran set-aside, a real catch qwen missed.
- **Claude's reasons cite the notice** (set-aside, eligibility, due date) and its confidence ran 60% to 90%. qwen scored most items 95%.
- **Both slip on the video studio:** both kept a nonprofit-only grant, and Claude kept a billboard-only ad buy despite its own reason saying so. 2 of Claude's 6 video leads fit; 4 are a stretch. qwen's reason for keeping Ginnie Mae cites a video mention that is not in the notice.
- **Site contractor:** 8 of 8 Claude leads are on target, and 9 of 9 for qwen.

Details in [docs/real-runs.md](docs/real-runs.md); sources and licenses in [SOURCES.md](SOURCES.md).

The workbook opens on an Overview. A Filtered out sheet lists every dropped item with its reason, so you can check the filter.

![Overview sheet: funnel from 34 notices to 8 leads](docs/overview.png)

## Run it on live data

Requires [uv](https://docs.astral.sh/uv/). Claude is the default model. Set `ANTHROPIC_API_KEY` (in `.env`, run with `uv run --env-file .env`), or sign in with `ant auth login`; the Anthropic SDK finds either on its own:

```bash
uv run lead-hunter run -c examples/site-contractor.yaml
```

The free, local option is a model through [Ollama](https://ollama.com), so nothing leaves your machine:

```bash
ollama pull qwen3.5:9b
uv run lead-hunter run -c examples/site-contractor.yaml --ollama qwen3.5:9b
```
Each run writes a dated workbook to `output/`, and a board if you add `--html`. The first SAM.gov run downloads a public extract (about 230 MB). Flags, every config option and a cron line for a daily run are in [docs/configuration.md](docs/configuration.md).

## How it works

```mermaid
flowchart LR
    A[Collect<br/>SAM.gov, Grants.gov,<br/>NYC, LA, RSS] --> B[Drop in code<br/>closed, re-posts,<br/>keywords]
    B --> C[Model reads<br/>each notice<br/>vs your profile]
    C --> D[Your criteria<br/>in code, dedupe,<br/>link check]
    D --> E[HTML board<br/>and Excel workbook]
```

The model only reads text and judges fit. Due dates, re-post folding, pay thresholds and dedupe happen in Python, so they are testable. HTTP obeys `robots.txt` and crawl delays, and SAM.gov is read from its public extract. Contact details are scrubbed from every notice. More in [docs/how-it-works.md](docs/how-it-works.md).

## Point it at your trade and town

Copy the closest example, rewrite the profile in your own words (including what you don't do), set your state and NAICS codes, swap in your town's bid feed, run with `--collect-only` to see what comes in, then with a model. [docs/adapt-to-your-trade.md](docs/adapt-to-your-trade.md) walks through it. Other examples: [town bids](examples/town-bids.yaml), [agency leads](examples/agency-leads.yaml), [journalism](examples/journalism.yaml), [freelance developer](examples/freelance-dev.yaml).

## Limitations

- Both models make mistakes in both directions and answers vary between runs (see the comparison above). Check the Filtered out sheet.
- LA RAMP and many town feeds give titles only, so fit is judged from little text.
- No scraper, scheduler or email delivery: use feeds, APIs and cron.
- Federal video and creative work is thin: a handful of leads a week.

The full list, with cases from the real data, is in [docs/limitations.md](docs/limitations.md).

## Want this for your team?

I set up lead searches like this for small teams through [Tidemill](https://tidemillworks.com) or [Upwork](https://www.upwork.com/freelancers/~013b6b47ed435118a5): your profile and service area, the feeds your market publishes, a daily scheduled run, and the workbook or a shared sheet delivered where your team looks. [docs/setup-checklist.md](docs/setup-checklist.md) lists what I'd need from you and what it won't do.

---

Python 3.11+, httpx, Pydantic, openpyxl, Anthropic SDK (default, Claude Haiku 5.5) or any OpenAI-compatible API (Ollama). Tests: `uv run pytest`. MIT license, copyright (c) 2026 Nelson Ireson.
