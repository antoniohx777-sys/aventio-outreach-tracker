"""YouTube discovery via the official Data API v3 (free: 10,000 units/day).

Cost per run with defaults: 40 searches × 100 units + ~1 unit per channel/
video batch ≈ 4,200 units — well inside the free quota.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Iterator

import requests

from .models import Candidate
from .textutil import (
    extract_instagram, extract_urls, funnel_links, keyword_hits, looks_english,
    parse_iso_duration, typical, whole_words,
)

API = "https://www.googleapis.com/youtube/v3"
log = logging.getLogger(__name__)


class QuotaExceeded(RuntimeError):
    pass


class RateLimited(RuntimeError):
    pass


class YouTube:
    def __init__(self, api_key: str, session: requests.Session | None = None,
                 order: str = "viewCount", pause: float = 1.0):
        self.key = api_key
        self.order = order      # viewCount surfaces channels that actually get views
        self.pause = pause      # seconds between searches; YouTube 429s on bursts
        self.http = session or requests.Session()
        self.units = 0

    def _get(self, path: str, cost: int, **params) -> dict:
        params["key"] = self.key
        for wait in (5, 15, None):
            r = self.http.get(f"{API}/{path}", params=params, timeout=30)
            self.units += cost
            if r.status_code == 403 and "quota" in r.text.lower():
                raise QuotaExceeded("YouTube daily quota used up — the rest runs tomorrow.")
            if r.status_code == 429 and wait:
                log.info("YouTube rate limit — waiting %ds", wait)
                time.sleep(wait)
                continue
            break
        if r.status_code == 429:
            raise RateLimited(f"YouTube still rate-limiting {path}")
        r.raise_for_status()
        return r.json()

    # ── discovery ───────────────────────────────────────────
    def search_channels(self, query: str, published_after: datetime) -> list[str]:
        """Channel ids that uploaded a matching video recently."""
        data = self._get(
            "search", 100, part="snippet", type="video", q=query, order=self.order,
            maxResults=50, relevanceLanguage="en",
            publishedAfter=published_after.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        if self.pause:
            time.sleep(self.pause)
        ids = []
        for it in data.get("items", []):
            cid = it.get("snippet", {}).get("channelId")
            if cid and cid not in ids:
                ids.append(cid)
        return ids

    def channels(self, ids: list[str]) -> Iterator[dict]:
        for i in range(0, len(ids), 50):
            data = self._get(
                "channels", 1, part="snippet,statistics,contentDetails",
                id=",".join(ids[i:i + 50]), maxResults=50,
            )
            yield from data.get("items", [])

    def recent_videos(self, uploads_playlist: str, n: int) -> list[dict]:
        items = self._get(
            "playlistItems", 1, part="contentDetails", playlistId=uploads_playlist,
            maxResults=min(50, n + 5),
        ).get("items", [])
        vids = [it["contentDetails"]["videoId"] for it in items]
        if not vids:
            return []
        data = self._get("videos", 1, part="snippet,statistics,contentDetails", id=",".join(vids))
        out = data.get("items", [])
        out.sort(key=lambda v: v["snippet"]["publishedAt"], reverse=True)
        return out


def _age_days(iso: str, now: datetime) -> float:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (now - t).total_seconds() / 86400


def build_candidate(ch: dict, videos: list[dict], cfg: dict, now: datetime) -> tuple[Candidate | None, str]:
    """Turn raw API data into a Candidate, or (None, reason) if it fails the hard ICP."""
    icp, yt = cfg["icp"], cfg["icp"]["youtube"]
    sn, st = ch["snippet"], ch.get("statistics", {})
    subs = int(st.get("subscriberCount", 0))
    country = (sn.get("country") or "").upper() or None
    allowed = [c.upper() for c in icp.get("allowed_countries") or []]
    if country and allowed and country not in allowed:
        return None, f"country {country}"

    if not videos:
        return None, "no videos"
    last_age = _age_days(videos[0]["snippet"]["publishedAt"], now)
    if last_age > icp["active_within_days"]:
        return None, f"inactive ({int(last_age)}d)"

    # Views: prefer long-form (>3 min). Shorts views say little about a funnel.
    settled = [v for v in videos if _age_days(v["snippet"]["publishedAt"], now) >= yt["ignore_videos_newer_than_days"]]
    longform = [v for v in settled if parse_iso_duration(v.get("contentDetails", {}).get("duration", "")) > 180]
    sample = (longform if len(longform) >= 3 else settled)[: yt["videos_sampled"]]
    views = [int(v.get("statistics", {}).get("viewCount", 0)) for v in sample]
    typ, avg = typical(views, yt["views_metric"])
    if typ is None or typ < yt["min_typical_views"]:
        return None, f"low views ({typ})"

    eng = None
    tot_views = sum(views)
    if tot_views:
        inter = sum(int(v.get("statistics", {}).get("likeCount", 0)) + int(v.get("statistics", {}).get("commentCount", 0)) for v in sample)
        eng = round(inter / tot_views, 4)

    titles = [v["snippet"]["title"] for v in videos[:10]]
    desc_blob = sn.get("description", "") + "\n" + "\n".join(v["snippet"].get("description", "") for v in videos[:5])
    urls = extract_urls(desc_blob)
    text_all = " ".join([sn.get("title", ""), sn.get("description", ""), *titles, *urls])

    if icp.get("require_english") and not looks_english(" ".join([sn.get("description", ""), *titles])):
        return None, "not English"

    neg = keyword_hits(sn.get("title", "") + " " + sn.get("description", ""), cfg["negative_keywords"], whole_word=True)
    if neg:
        return None, f"negative keyword {neg}"
    oom = whole_words(" ".join([sn.get("title", ""), sn.get("description", ""), *titles]),
                      cfg.get("out_of_market_signals") or [])
    if oom:
        return None, f"out of market {oom}"

    def thumb(obj: dict) -> str | None:
        th = obj.get("thumbnails") or {}
        for size in ("high", "medium", "default"):
            if th.get(size, {}).get("url"):
                return th[size]["url"]
        return None
    images = [u for u in [thumb(sn)] + [thumb(v["snippet"]) for v in videos[:6]] if u]

    handle = sn.get("customUrl") or ch["id"]
    return Candidate(
        platform="youtube",
        key=f"yt:{ch['id']}",
        name=sn.get("title", ""),
        handle=handle if handle.startswith("@") else f"@{handle}",
        url=f"https://www.youtube.com/channel/{ch['id']}",
        audience=subs,
        bio=sn.get("description", "")[:1500],
        typical_views=typ,
        mean_views=avg,
        last_post_days_ago=int(last_age),
        posts_last_30d=sum(1 for v in videos if _age_days(v["snippet"]["publishedAt"], now) <= 30),
        engagement_rate=eng,
        recent_titles=titles,
        links=funnel_links(urls)[:15],
        instagram_handle=extract_instagram(desc_blob),
        keyword_hits=keyword_hits(text_all, cfg["offer_keywords"]),
        image_urls=images[: cfg.get("claude", {}).get("images_per_lead", 4)],
        country=country,
    ), "ok"


def discover(yt: YouTube, queries: list, cfg: dict, is_seen, now: datetime | None = None) -> Iterator[tuple[Candidate | None, str, str]]:
    """Yield (candidate|None, key, reason) for every new channel found.

    queries: list of "query" or (niche, "query")."""
    now = now or datetime.now(timezone.utc)
    after = now - timedelta(days=cfg["icp"]["active_within_days"])
    ycfg = cfg["icp"]["youtube"]
    limited = 0
    for item in queries:
        niche, q = item if isinstance(item, (list, tuple)) else (None, item)
        try:
            ids = [c for c in yt.search_channels(q, after) if not is_seen(f"yt:{c}")]
        except QuotaExceeded:
            raise
        except RateLimited:
            limited += 1
            if limited >= 3:
                raise QuotaExceeded("YouTube keeps rate-limiting (3 searches in a row) — stopping YouTube for this run.")
            continue
        except requests.RequestException as e:
            log.warning("search %r failed: %s", q, e)
            continue
        limited = 0
        log.info("yt search %-38r -> %d new channels", q, len(ids))
        for ch in yt.channels(ids):
            key = f"yt:{ch['id']}"
            st = ch.get("statistics", {})
            if st.get("hiddenSubscriberCount"):
                yield None, key, "hidden subs"
                continue
            subs = int(st.get("subscriberCount", 0))
            if not ycfg["min_subscribers"] <= subs <= ycfg["max_subscribers"]:
                yield None, key, f"subs {subs}"
                continue
            uploads = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
            try:
                vids = yt.recent_videos(uploads, ycfg["videos_sampled"] + 5) if uploads else []
            except QuotaExceeded:
                raise
            except (RateLimited, requests.RequestException) as e:
                log.warning("videos for %s failed: %s", key, e)
                continue
            cand, reason = build_candidate(ch, vids, cfg, now)
            if cand:
                cand.niche_hint = niche
            yield cand, key, reason
