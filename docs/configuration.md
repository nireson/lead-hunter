# Configuration and commands

A config is a YAML file with a `profile` (plain-language description sent to the model),
`criteria`, and a list of `sources`. Unknown keys are errors, so a typo like `min_hourly_rte` is
caught with a suggestion. `lead-hunter check-config FILE` validates a file and shows what a run
would do.

## criteria

| Key | What it does | Default |
| --- | --- | --- |
| `lookback_days` | Ignore items posted before this many days ago | 14 |
| `include_keywords` | An item must mention at least one (whole words) | none |
| `exclude_keywords` | Drop items that mention any of these | none |
| `min_hourly_rate` | Minimum USD per hour, after conversion | none |
| `include_unknown_pay` | Keep leads that don't state pay | true |
| `remote_only` | Drop onsite and hybrid leads | false |
| `lead_types` | Any of `fulltime`, `parttime`, `freelance`, `contract`, `call_for_pitches`, `fellowship`, `rfp`, `grant`, `other` | all |
| `min_confidence` | Drop leads the model is unsure are real, open opportunities | 0.6 |
| `drop_past_deadlines` | Drop leads whose due date has passed (source dates before the model, model dates after) | true |
| `max_forecast_age_days` | Drop grant forecasts announced longer ago than this with no close date | 365 |

## Sources

Every source takes `name`, `enabled` and `keywords` (keep only items that mention one of these;
checked in code before the model).

| Type | Reads | Main options |
| --- | --- | --- |
| `samgov` | SAM.gov's public Contract Opportunities CSV extract (federal bids, no key) | `naics` (a prefix like `2389` matches every code under it), `states`, `include_no_state`, `notice_types` (`solicitation`, `combined_synopsis`, `presolicitation`, `sources_sought`, ...), `set_aside_only`, `file` (use a local copy), `max_age_hours` (20) |
| `grantsgov` | Open and forecast federal funding through the Grants.gov API | `keyword`, `categories`, `eligibility`, `agencies`, `include_forecasts`, `details`, `limit` |
| `nyc_city_record` | NYC City Record Online solicitations (Socrata open data) | `categories`, `agencies`, `limit` |
| `la_ramp` | LA RAMP open bids: City and County of LA, LADWP, LAUSD, the ports (Socrata) | `categories` (`Construction`, `Personal Services`, `Commodity`), `departments`, `apply_lookback`, `limit` |
| `rss` | Any RSS or Atom feed, including town bid feeds | `url`, `limit` (100), `roundup` |
| `substack` | A Substack publication's public feed | `publication`, `limit`, `roundup` |
| `mastodon` | A public hashtag timeline, no account needed | `instance`, `hashtag`, `limit` |
| `hackernews` | Comments through the Algolia API | `query`, `thread: who_is_hiring` or `story_id`, `limit` |

New source types are small modules in `src/leadhunter/sources/`.

## Other blocks

- `llm`: `provider` (`anthropic` or `openai`), `model`, `base_url`, `api_key_env`,
  `reasoning_effort`, `batch_size` (up to 20), `max_chars_per_lead`, `max_items_per_run`,
  `read_thin_posts`, `max_tokens`, `timeout_seconds`.
- `http`: `user_agent`, `min_delay_seconds`, `timeout_seconds`, `max_retries`.
- `validation`: `enabled`, `generic_paths` (redirect targets treated as dead links).
- `output`: `path` (quote it if it contains `{date}`), `include_filtered_out`.
- `state`: `path` of the seen-posts cache, or null to turn it off.

Paths are relative to the directory you run from.

## Commands

```bash
uv run lead-hunter check-config examples/site-contractor.yaml
uv run lead-hunter run -c examples/site-contractor.yaml --collect-only   # fetch and pre-filter; no model
uv run lead-hunter run -c examples/site-contractor.yaml --ollama qwen3.5:9b
uv run lead-hunter run -c examples/site-contractor.yaml   # Claude; ANTHROPIC_API_KEY or 'ant auth login'
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
uv run lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08 --answers qwen3.5-9b
uv run lead-hunter demo            # fictional journalism sample, offline
uv run lead-hunter demo --agency   # fictional agency sample, offline
```

`run` flags: `-o PATH` (an existing file is never overwritten; `-2` is added), `--html PATH` (also write a single-file HTML lead board; rebuilt each run), `--no-validate`
(skip the link check), `--no-state` (ignore the seen cache), `--strict` (exit 1 if any source
fails, not only all of them), `--from-snapshot DIR` with `--answers MODEL` (replay that model's
recorded answers; default is the snapshot's `default_answers`), `--live` (call the configured
model instead of replaying) and `--record` (with `--live` or `--ollama`, save the answers, token
usage and run time under `answers/<model>/` for offline replay), `-v` (log each step and why each lead was dropped). A run exits with status
1 if every source failed or a model batch failed.

To make a new snapshot of your own config's sources:

```bash
uv run python scripts/fetch_snapshot.py examples/your-config.yaml --out snapshots/$(date +%F)
```

## Claude credentials

With `provider: anthropic` (the default) the Anthropic SDK finds the credentials itself: an
`ANTHROPIC_API_KEY` environment variable, or a login made with `ant auth login`. No key is read
or passed by this tool unless `llm.api_key_env` names a variable. If neither is found the run
stops before fetching anything and says: set ANTHROPIC_API_KEY or run 'ant auth login'.
Tested with anthropic Python SDK 2.18.0.

## Local and OpenAI-compatible models

`--ollama MODEL` points the run at Ollama on `localhost:11434`. Any OpenAI-compatible server works
through the config: `provider: openai`, `base_url`, `model`, and `api_key_env` if it needs a key.
For a local reasoning model set `reasoning_effort: none`; with thinking on, one two-post batch on
qwen3.5 took 106 seconds instead of 10. The tool sends `none` automatically for an Ollama server
on port 11434.

## Running it every morning

```cron
# 7:00 every weekday; the workbook lands in output/ with the date in its name
0 7 * * 1-5  cd ~/lead-hunter && ~/.local/bin/uv run lead-hunter run -c examples/site-contractor.yaml --ollama qwen3.5:9b >> output/cron.log 2>&1
```

Cron runs with a short `PATH`, so give the full path to `uv` (`which uv` prints it). Delivery by
email or to a shared sheet isn't built in.
