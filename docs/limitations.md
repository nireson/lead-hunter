# Limitations

## Seen on real government data

- **More than half of "active" SAM.gov notices are already closed.** In the 2026-12-08 extract, 1,143 of
  2,088 notices marked Active (construction and site-work codes, nationwide, posted in the last
  45 days) were already past their response date. They're dropped
  in code before the model, but the extract still has to be downloaded and read: about 230 MB a
  day.
- **SAM.gov repeats itself.** One VA grounds contract had 8 notices in the snapshot (the original
  plus amendments), and republished notices get a `1-` prefix on the solicitation number. Re-posts
  are folded into the newest, but a re-post with a new number and a reworded title would get
  through as a second lead.
- **NYC reuses PINs.** The same PIN can belong to different projects, so the number alone can't
  be trusted to merge notices; the titles have to be similar too. NYC text also contains stray
  control characters (`\x1a` where an apostrophe belongs), which the workbook writer cleans.
- **LA RAMP is title-only.** The dataset has a title, category, department and dates, no
  description. The model judges fit from the title, so the keyword list does most of the work.
- **Grants.gov keyword search is noisy.** It isn't boolean, so a search returns loosely related
  programs. The examples filter by category instead. Its data also holds forecasts posted years
  ago that never opened, and `01/01/2099` placeholder close dates; both are handled in code.
- **Federal video work is sparse.** The clearest federal video lead in the snapshot, DTRA
  DOCUSERIES, had been posted three times and was closed by the snapshot day. Expect a handful of leads a week, not dozens.
- **Town feeds can be bare.** The Griffith, Indiana feed gives a title and a link per bid. The
  tool reads each posting page for the due date, which is slow with a 15-second crawl delay, and
  that feed returned 0 relevant leads on the day I ran it.
- **Some sites block unusual user agents.** Griffith's firewall answered HTTP 520 to a user agent
  containing a URL. The default user agent works.

## The model

- **It makes mistakes in both directions.** On the snapshot, the local qwen3.5:9b wrongly turned down a
  brush-clearance bid for the site contractor; both it and Claude Haiku 5.5 kept a
  nonprofit-only grant for the video studio, and Haiku also kept a billboard-only ad buy even
  though its own reason said it was billboards. The Filtered out sheet shows every rejection with the model's reason, so you can catch
  these.
- **Its answers vary.** An unrecorded earlier qwen run on the same 12 site-contractor items kept 11;
  the recorded run kept 9, and two later reruns kept 9 again. Claude kept 8. Snapshot replays are repeatable because they replay recorded answers.
- **Per-piece pay is an estimate.** Turning "$1.50/word" into an hourly figure depends on the
  model's guess at hours. Those cells are marked `~`.

## The tool

- **Feeds and open data only.** There is no generic HTML scraper. A board with no feed, API or
  download isn't covered. Paid bid aggregators aren't either.
- **Name scrubbing is pattern-based.** Emails and phone numbers are removed reliably; a person's
  name is removed only where the notice marks it as a contact. A name elsewhere in the prose can
  remain.
- **Undated feed items skip the lookback window**, because there's no date to compare. The run
  says how many items had no date.
- **Link checks are shallow.** A 200 response means the page exists, not that the bid is open.
- **One request at a time per host**, for politeness. Fine at tens to low hundreds of leads.
- **No scheduler or delivery is built in.** Use cron (see [configuration.md](configuration.md));
  email or shared-sheet delivery is added per setup.
- **An interrupted run starts over.** Answers from a run stopped during the model step aren't kept.
