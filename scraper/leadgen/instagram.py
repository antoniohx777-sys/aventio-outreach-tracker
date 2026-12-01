"""Instagram discovery through Apify actors (pay per result, no IG login needed).

Flow: hashtag posts -> unique owner usernames (+ IG handles found on YouTube)
      -> profile scraper -> hard ICP filter.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from statistics import mean

import requests

from .models import Candidate
from .textutil import extract_urls, funnel_links, keyword_hits, looks_english, typical, whole_words

APIFY = "https://api.apify.com/v2"
log = logging.getLogger(__name__)


class Apify:
    def __init__(self, token: str, session: requests.Session | None = None):
        self.token = token
        self.http = session or requests.Session()
        self.items_fetched = 0

    def run(self, actor: str, payload: dict, timeout: int = 600) -> list[dict]:
        r = self.http.post(
            f"{APIFY}/acts/{actor}/run-sync-get-dataset-items",
            params={"token": self.token}, json=payload, timeout=timeout,
        )
        r.raise_for_status()
        items = r.json()
        self.items_fetched += len(items)
        return items


def hashtag_owners(apify: Apify, actor: str, hashtags: list[str], per_tag: int) -> list[str]:
    items = apify.run(actor, {"hashtags": hashtags, "resultsLimit": per_tag, "resultsType": "posts"})
    owners: list[str] = []
    for it in items:
        u = (it.get("ownerUsername") or "").lower()
        if u and u not in owners:
            owners.append(u)
    return owners


def _ts(p: dict) -> datetime | None:
    t = p.get("timestamp")
    if not t:
        return None
    try:
        return datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    except ValueError:
        return None


def build_candidate(p: dict, cfg: dict, now: datetime) -> tuple[Candidate | None, str]:
    icp, ig = cfg["icp"], cfg["icp"]["instagram"]
    user = (p.get("username") or "").lower()
    if p.get("private"):
        return None, "private"
    followers = int(p.get("followersCount") or 0)
    if not ig["min_followers"] <= followers <= ig["max_followers"]:
        return None, f"followers {followers}"

    posts = [x for x in (p.get("latestPosts") or []) if _ts(x)]
    posts.sort(key=_ts, reverse=True)
    if not posts:
        return None, "no posts"
    last_age = (now - _ts(posts[0])).days
    if last_age > icp["active_within_days"]:
        return None, f"inactive ({last_age}d)"

    reels = [x for x in posts if (x.get("videoViewCount") or x.get("videoPlayCount"))]
    views = [int(x.get("videoPlayCount") or x.get("videoViewCount") or 0) for x in reels]
    if len(views) < ig["min_reels_sampled"]:
        return None, f"only {len(views)} reels"
    typ, avg = typical(views, icp["youtube"]["views_metric"])
    if typ < ig["min_typical_reel_views"]:
        return None, f"low reel views ({typ})"

    inter = [int(x.get("likesCount") or 0) + int(x.get("commentsCount") or 0) for x in posts]
    eng = round(mean(inter) / followers, 4) if followers and inter else None

    bio = p.get("biography") or ""
    ext = [p.get("externalUrl") or ""] + [e.get("url", "") for e in (p.get("externalUrls") or []) if isinstance(e, dict)]
    urls = [u for u in dict.fromkeys(ext + extract_urls(bio)) if u]
    captions = [(x.get("caption") or "").split("\n")[0][:140] for x in posts[:10]]

    if icp.get("require_english") and not looks_english(bio + " " + " ".join(captions)):
        return None, "not English"
    neg = keyword_hits((p.get("fullName") or "") + " " + bio, cfg["negative_keywords"], whole_word=True)
    if neg:
        return None, f"negative keyword {neg}"
    oom = whole_words(bio + " " + " ".join(captions), cfg.get("out_of_market_signals") or [])
    if oom:
        return None, f"out of market {oom}"
    images = [u for u in [p.get("profilePicUrlHD") or p.get("profilePicUrl")]
              + [x.get("displayUrl") for x in posts[:6]] if u]

    yt = next((u for u in urls if "youtube.com" in u or "youtu.be" in u), None)
    return Candidate(
        platform="instagram",
        key=f"ig:{user}",
        name=p.get("fullName") or user,
        handle=f"@{user}",
        url=f"https://www.instagram.com/{user}/",
        audience=followers,
        bio=bio,
        typical_views=typ,
        mean_views=avg,
        last_post_days_ago=last_age,
        posts_last_30d=sum(1 for x in posts if (now - _ts(x)).days <= 30),
        engagement_rate=eng,
        recent_titles=captions,
        links=funnel_links(urls),
        youtube_url=yt,
        keyword_hits=keyword_hits(" ".join([bio, *captions, *urls]), cfg["offer_keywords"]),
        image_urls=images[: cfg.get("claude", {}).get("images_per_lead", 4)],
    ), "ok"


def profiles(apify: Apify, actor: str, usernames: list[str]) -> list[dict]:
    if not usernames:
        return []
    return apify.run(actor, {"usernames": usernames})


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
