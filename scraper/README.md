# Aventio Lead Scraper

Finds personally-branded creators selling their own program in **trading, investing,
real estate, buying businesses and online business**, on **YouTube + Instagram**, who match the ICP,
checks their funnel, and hands you **only qualified leads**, each with a funnel
gap and a Loom opener already written. Runs by itself every weekday morning.

```
YouTube search (free API) ─┐                       ┌─ hard numbers filter (subs/followers, last post ≤30d,
                           ├─► new creators only ─►│  median views ≥2K, English, no brokers/news/bots)
IG hashtags (Apify) ───────┘   (never repeats)      └─► open their link-in-bio page (VSL? calendar? Whop? DM-only?)
                                                       └─► offer-keyword check ─► Claude verdict (confidence ≥75)
                                                             └─► leads-*.json  →  "⇪ Import Leads" in the tracker
```

## ICP (edit `config.yaml`)

| | YouTube | Instagram |
|---|---|---|
| Audience | 1K – 20K subs | 15K – 60K followers |
| Active | posted in the last 30 days | posted in the last 30 days |
| Views | **median** ≥ 2,000 over last 10 long-form videos | median ≥ 2,000 over recent reels |
| Offer | sells their OWN mentorship / coaching / course / paid community (not affiliate-only) | same |
| Person | their face is on camera (Claude checks profile picture + thumbnails); no faceless or company brands | same |
| Market | US, UK, CA, AU, IE, NZ (stated country, ₹/Hindi/etc. signals, and Claude's location read) | same |

Niches and their search phrases live under `niches:` in `config.yaml`. Add a niche by adding a block there.

The median is used instead of the average so one viral video can't sneak a dead
channel through. Set `views_metric: mean` if you want the plain average.

## Monthly cost (hard-capped in `config.yaml → budget`)

| Piece | Cost |
|---|---|
| YouTube Data API | **free** (≈4,200 of 10,000 daily units per run) |
| GitHub Actions (scheduler) | **free** (≈5 min/run, ~110 min/month of the 2,000 free) |
| Claude qualification | ~$0.015–0.02 per creator judged (incl. thumbnails), max 60/run → **≈ $15–25/mo**, capped at $30 |
| Apify (Instagram, optional) | ~120 hashtag posts + ≤60 profiles per run → **≈ $8–10/mo**, capped at $15 |
| **Total** | **≈ €15–25/mo YouTube-only, never above ~€42 with Instagram** |

The run checks the month's spend before each paid call and stops at the cap.
Spend is logged in `data/state.json`. Apify's per-result price is in the config as
an estimate; check the actor pages in your Apify console and update it if it differs.

For a free run, use the **YouTube only** option. It costs only the Claude calls.

## Setup (≈10 minutes, one time)

1. **YouTube API key** (free): console.cloud.google.com → new project → *APIs & Services* →
   enable **YouTube Data API v3** → *Credentials* → *Create API key*.
2. **Apify token**: apify.com → sign up → *Settings → Integrations → API token*.
   The free plan's monthly credit covers testing. Add a card when you want the daily volume.
3. **Anthropic API key**: platform.claude.com → *API keys*. Put ~$15 of credit on it.
4. In GitHub: repo → *Settings → Secrets and variables → Actions → New repository secret*,
   add `YOUTUBE_API_KEY`, `APIFY_TOKEN`, `ANTHROPIC_API_KEY`.
5. Merge this to `main`. Scheduled runs only fire from the default branch. Then open
   *Actions → Lead scraper → Run workflow* to try it right away.

## Daily use

1. Open *Actions → latest run* for the summary: who qualified, the gap, the hook, and spend so far.
2. Download `scraper/output/leads-<date>.json` from the repo.
3. In the tracker, click **⇪ Import Leads** and pick the file. Duplicates are skipped.
4. Each lead lands as *Identified* with a tier, offer, gap, hook, stats and clickable YouTube / IG / funnel links.
   Do your final 30-second check, record the Loom, and advance it.

`scraper/output/all-leads.csv` keeps every lead ever found, so you can open it in Sheets.

## Tuning

- **Too few leads:** add queries/hashtags, raise `max_searches_per_run` (≤90 stays in the free quota),
  or lower `min_confidence` to 70.
- **Too many weak leads:** raise `min_confidence` to 85, or add words to `negative_keywords`.
- **Cheaper Claude:** set `claude.model: claude-haiku-5-5` and the token prices to 0.10 / 0.50.
  That brings it to about $1/month, at the cost of somewhat less sharp gaps and hooks.
- Rejected-on-numbers creators are re-checked after 60 days (they may have grown into the ICP).
  Anyone Claude has judged is never shown again.

## Local run

```bash
pip install -r scraper/requirements.txt
export YOUTUBE_API_KEY=... ANTHROPIC_API_KEY=... APIFY_TOKEN=...
python scraper/run.py --no-instagram      # or --dry-run to skip Claude
python -m unittest discover -s scraper/tests
```
