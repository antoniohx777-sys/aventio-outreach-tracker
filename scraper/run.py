#!/usr/bin/env python3
"""Aventio lead scraper — one run = find, filter, qualify, export.

    python scraper/run.py                 # full run (YouTube + Instagram)
    python scraper/run.py --no-instagram  # free YouTube-only run
    python scraper/run.py --dry-run       # no Claude calls; shows who would be judged

Env: YOUTUBE_API_KEY, APIFY_TOKEN (optional), ANTHROPIC_API_KEY
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import signal
import sys
import time
import uuid
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import requests
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from leadgen import funnel, instagram, youtube  # noqa: E402
from leadgen.models import Candidate, Verdict  # noqa: E402
from leadgen.state import State  # noqa: E402

ROOT = Path(__file__).parent
log = logging.getLogger("leadgen")


def all_queries(cfg: dict) -> list[tuple[str, str]]:
    """(niche, query) pairs, interleaved so every run covers every niche."""
    if "niches" not in cfg:
        return [("Trading", q) for q in cfg["youtube"].get("queries", [])]
    lists = [[(n, q) for q in v.get("queries", [])] for n, v in cfg["niches"].items()]
    out = []
    for i in range(max(map(len, lists), default=0)):
        out += [l[i] for l in lists if i < len(l)]
    return out


def human(n: int) -> str:
    return f"{n/1000:.1f}K".replace(".0K", "K") if n >= 1000 else str(n)


def to_tracker(c: Candidate, v: Verdict) -> dict:
    """Shape a lead exactly like a prospect in index.html (plus a few extras)."""
    stats = [
        f"{c.platform.upper()} · {human(c.audience)} {'subs' if c.platform == 'youtube' else 'followers'}",
        f"typical views/video: {human(c.typical_views or 0)} (mean {human(c.mean_views or 0)})",
        f"posts last 30d: {c.posts_last_30d} · last post {c.last_post_days_ago}d ago",
    ]
    if c.engagement_rate is not None:
        stats.append(f"engagement: {c.engagement_rate*100:.1f}%")
    if c.funnel_signals:
        stats.append("funnel seen: " + ", ".join(c.funnel_signals))
    stats.append(f"location: {v.location}")
    if v.proof:
        stats.append(f"proof: {v.proof}")
    stats.append(f"AI confidence {v.confidence} — {v.reason}")
    links = {
        "youtube": c.url if c.platform == "youtube" else (c.youtube_url or ""),
        "instagram": c.url if c.platform == "instagram" else (f"https://www.instagram.com/{c.instagram_handle}/" if c.instagram_handle else ""),
        "funnel": c.links[0] if c.links else "",
    }
    return {
        "id": uuid.uuid4().hex[:16],
        "name": c.name,
        "handle": c.handle,
        "niche": v.niche,
        "followers": human(c.audience),
        "offer": v.offer,
        "price": v.price,
        "tier": str(v.tier),
        "status": "identified",
        "gap": v.gap,
        "hook": v.hook,
        "notes": "\n".join(stats + [f"{k}: {u}" for k, u in links.items() if u]),
        "date": date.today().strftime("%d %b %Y"),
        "source": c.platform,
        "links": links,
        "confidence": v.confidence,
    }


class Run:
    def __init__(self, cfg: dict, state: State, dry_run: bool):
        self.cfg, self.state, self.dry = cfg, state, dry_run
        self.http = requests.Session()
        self.leads: list[dict] = []
        self.judged: set[str] = set()   # one Claude look per creator per run
        self.stats = {"looked_at": 0, "passed_numbers": 0, "sent_to_claude": 0, "qualified": 0}
        self.qualifier = None
        # Finish well inside the 30-minute GitHub job limit so results always get saved.
        self.deadline = time.monotonic() + 60 * cfg.get("max_run_minutes", 20)
        self.timed_out = False
        if not dry_run:
            from leadgen.qualify import Qualifier
            self.qualifier = Qualifier(cfg)

    @property
    def done(self) -> bool:
        if not self.timed_out and time.monotonic() > self.deadline:
            self.timed_out = True
            log.warning("Time budget (%s min) reached — wrapping up and saving.", self.cfg.get("max_run_minutes", 20))
        return self.timed_out or len(self.leads) >= self.cfg["target_qualified_per_run"]

    def _claude_budget_left(self) -> bool:
        b, cc = self.cfg["budget"], self.cfg["claude"]
        if self.qualifier and self.qualifier.disabled:
            return False
        spent = self.state.spent("claude") + (self.qualifier.usd if self.qualifier else 0)
        calls = self.qualifier.calls if self.qualifier else self.stats["sent_to_claude"]
        return spent < b["monthly_claude_usd"] and calls < cc["max_llm_calls_per_run"]

    def process(self, cand: Candidate | None, key: str, reason: str) -> None:
        self.stats["looked_at"] += 1
        if cand is None:
            self.state.mark(key, reason)
            return
        self.stats["passed_numbers"] += 1

        # Look at their funnel (free) before deciding if they sell anything.
        for url in cand.links[:2]:
            text, links, signals = funnel.fetch(url, self.http)
            if text:
                cand.funnel_text += f"\n[{url}]\n{text}"
                cand.funnel_links += links
                cand.funnel_signals = sorted(set(cand.funnel_signals) | set(signals))
        blob = " ".join([cand.funnel_text, *cand.funnel_links])
        cand.keyword_hits = sorted(set(cand.keyword_hits) | set(
            str(k) for k in self.cfg["offer_keywords"] if str(k).lower() in blob.lower()))
        if not cand.keyword_hits:
            self.state.mark(key, "no offer signal")
            return

        if key in self.judged:
            return
        if not self._claude_budget_left():
            log.info("Claude cap reached — %s left for next run", cand.handle)
            return  # not marked: gets picked up next run
        self.judged.add(key)
        self.stats["sent_to_claude"] += 1
        if self.dry:
            log.info("[dry-run] would judge %s %s (%s, %s views, hits=%s)", cand.platform, cand.handle,
                     human(cand.audience), human(cand.typical_views or 0), cand.keyword_hits[:5])
            return

        v = self.qualifier.judge(cand)
        if v is None:
            return  # transient error; retry next run
        self.state.mark(key, ("QUALIFIED " if v.qualified else "rejected: ") + v.reason, final=True)
        if v.qualified:
            self.stats["qualified"] += 1
            self.leads.append(to_tracker(cand, v))
            log.info("✅ %s %s — %s", cand.platform, cand.handle, v.offer)
        else:
            log.info("✗ %s %s — %s (%d)", cand.platform, cand.handle, v.reason, v.confidence)

    # ── sources ─────────────────────────────────────────────
    def run_youtube(self, ig_handles: list[str]) -> None:
        key = (os.environ.get("YOUTUBE_API_KEY") or "").strip()
        if not key:
            log.warning("YOUTUBE_API_KEY not set — skipping YouTube")
            return
        yt = youtube.YouTube(key, self.http, order=self.cfg["youtube"].get("search_order", "viewCount"))
        queries = self.state.rotate("yt_query_cursor", all_queries(self.cfg),
                                    self.cfg["youtube"]["max_searches_per_run"])
        try:
            for cand, k, reason in youtube.discover(yt, queries, self.cfg, self.state.seen):
                self.process(cand, k, reason)
                if cand and cand.instagram_handle:
                    ig_handles.append(cand.instagram_handle)
                if self.done:
                    break
        except youtube.QuotaExceeded as e:
            log.warning(str(e))
        log.info("YouTube API units used: %d / 10000", yt.units)

    def run_instagram(self, extra_handles: list[str]) -> None:
        icfg, b = self.cfg["instagram"], self.cfg["budget"]
        token = (os.environ.get("APIFY_TOKEN") or "").strip()
        if not (icfg.get("enabled") and token):
            log.info("Instagram skipped (disabled or APIFY_TOKEN not set)")
            return
        apify = instagram.Apify(token, self.http)
        left = b["monthly_apify_usd"] - self.state.spent("apify")
        tags = self.state.rotate("ig_hashtag_cursor", icfg["hashtags"], 3)
        tag_cost = len(tags) * icfg["posts_per_hashtag"] * b["apify_usd_per_hashtag_post"]
        if left < tag_cost + 5 * b["apify_usd_per_profile"]:
            log.warning("Apify monthly budget used ($%.2f left) — skipping Instagram", left)
            return
        try:
            owners = instagram.hashtag_owners(apify, icfg["hashtag_actor"], tags, icfg["posts_per_hashtag"])
        except requests.RequestException as e:
            log.warning("hashtag scrape failed: %s", e)
            owners = []
        self.state.add_spend("apify", apify.items_fetched * b["apify_usd_per_hashtag_post"])
        left -= apify.items_fetched * b["apify_usd_per_hashtag_post"]

        users = [u for u in dict.fromkeys(extra_handles + owners) if not self.state.seen(f"ig:{u}")]
        cap = min(icfg["max_profiles_per_run"], int(left / b["apify_usd_per_profile"]))
        users = users[:max(cap, 0)]
        log.info("IG: %d hashtags -> %d owners -> %d new profiles to scrape", len(tags), len(owners), len(users))
        if not users:
            return
        before = apify.items_fetched
        try:
            profs = instagram.profiles(apify, icfg["profile_actor"], users)
        except requests.RequestException as e:
            log.warning("profile scrape failed: %s", e)
            return
        self.state.add_spend("apify", (apify.items_fetched - before) * b["apify_usd_per_profile"])
        now = instagram.now_utc()
        for p in profs:
            cand, reason = instagram.build_candidate(p, self.cfg, now)
            self.process(cand, f"ig:{(p.get('username') or '').lower()}", reason)
            if self.done:
                break


def export(leads: list[dict], out_dir: Path) -> Path | None:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not leads:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    jp = out_dir / f"leads-{stamp}.json"
    jp.write_text(json.dumps(leads, indent=1, ensure_ascii=False))
    cols = ["date", "name", "handle", "source", "followers", "niche", "offer", "price", "tier",
            "confidence", "gap", "hook", "youtube", "instagram", "funnel"]
    master = out_dir / "all-leads.csv"
    new = not master.exists()
    with master.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        if new:
            w.writeheader()
        for l in leads:
            w.writerow({**{k: l.get(k, "") for k in cols}, **l["links"]})
    return jp


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--state", default=str(ROOT / "data" / "state.json"))
    ap.add_argument("--out", default=str(ROOT / "output"))
    ap.add_argument("--no-instagram", action="store_true")
    ap.add_argument("--no-youtube", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    cfg = yaml.safe_load(Path(a.config).read_text())
    state = State(Path(a.state))
    run = Run(cfg, state, a.dry_run)
    ig_from_yt: list[str] = []

    def _stop(signum, frame):  # GitHub cancels/timeouts send SIGTERM/SIGINT
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _stop)

    path = None
    try:
        if not a.no_youtube:
            run.run_youtube(ig_from_yt)
        if not a.no_instagram and not run.done:
            run.run_instagram(ig_from_yt)
    except KeyboardInterrupt:
        log.warning("Stopped early — saving what was found so far.")
    finally:
        # Always save leads + state, even when the run is cut short.
        path = export(run.leads, Path(a.out))
        if run.qualifier:
            state.add_spend("claude", run.qualifier.usd)
        state.save()

    month = state._month()
    summary = (
        f"## Lead run {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n\n"
        f"- looked at: {run.stats['looked_at']} · passed numbers: {run.stats['passed_numbers']} · "
        f"judged by Claude: {run.stats['sent_to_claude']} · **qualified: {len(run.leads)}**\n"
        f"- spend this month: Claude ${month['claude']:.2f} / ${cfg['budget']['monthly_claude_usd']} · "
        f"Apify ${month['apify']:.2f} / ${cfg['budget']['monthly_apify_usd']}\n"
        f"- import file: `{path.relative_to(ROOT.parent) if path else 'none (0 leads)'}`\n\n"
        + "\n".join(f"- **{l['name']}** {l['handle']} ({l['followers']}, {l['source']}) — {l['offer']}\n  - gap: {l['gap']}\n  - hook: {l['hook']}" for l in run.leads)
        + "\n"
    )
    (Path(a.out) / "LATEST.md").write_text(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(summary)
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
