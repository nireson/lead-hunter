# docs

- [real-runs.md](real-runs.md): the 2026-12-08 runs, a hand check of every lead, earlier live runs
- [adapt-to-your-trade.md](adapt-to-your-trade.md): profile, federal codes and local bid sources, with a worked example
- [configuration.md](configuration.md): every config option, the commands, local models, a daily cron line
- [how-it-works.md](how-it-works.md): each pipeline stage, the workbook, and what a 9B model gets wrong
- [limitations.md](limitations.md): failure cases seen on real government data
- [setup-checklist.md](setup-checklist.md): what a setup involves, for a client to read before a call

## Images

Screenshots and the demo GIF used in the top-level README. All of them come from real public
data: the 2026-12-08 snapshot in `snapshots/2026-12-08/` (SAM.gov, Grants.gov, NYC City Record
and LA RAMP; see [SOURCES.md](../SOURCES.md)), replayed offline with the `qwen3.5:9b` answers
recorded when both trade configs were run live that day. `scripts/make_demo.sh` regenerates
them, and the two sample workbooks in `samples/`, without network access or a model.

They are not Excel screenshots. `scripts/render_workbook.py` draws each sheet as HTML from the
workbook's own cells, widths and styles, and headless Chrome screenshots that. The **Why it
fits (model)** column is written by the language model; everything else shown is from the
source or computed in code.

- `demo.gif`: six captioned steps from the site-contractor run
  (`examples/site-contractor.yaml`): the config (an excerpt: profile and sources), the run in a
  terminal, the All leads sheet, the Overview's top leads, the funnel and per-source counts,
  and the first rows of the Filtered out sheet (bids closed per source, folded re-posts)
- `site-contractor-leads.png`: All leads sheet from `samples/site-contractor-2026-12-08.xlsx`,
  first six columns (title, organization, due, days left, type, why it fits)
- `video-studio-leads.png`: the same for `samples/video-studio-2026-12-08.xlsx`
- `overview.png`: Overview sheet from the site-contractor workbook, down to the per-source counts
