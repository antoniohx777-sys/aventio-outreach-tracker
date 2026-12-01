from __future__ import annotations

import re
from statistics import mean, median
from typing import Iterable, Optional

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
IG_RE = re.compile(r"instagram\.com/([A-Za-z0-9_.]{2,30})", re.I)
IG_RESERVED = {"p", "reel", "reels", "explore", "stories", "accounts", "tv", "about"}

# Domains that are never the creator's funnel.
NOISE_DOMAINS = (
    "youtube.com", "youtu.be", "tradingview.com", "amzn.to", "amazon.",
    "google.com", "goo.gl", "bit.ly/subscribe", "facebook.com", "x.com", "twitter.com",
    "tiktok.com", "spotify.com", "apple.com", "epidemicsound", "envato",
)


def extract_urls(text: str) -> list[str]:
    out = []
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!?")
        if u not in out:
            out.append(u)
    return out


def extract_instagram(text: str) -> Optional[str]:
    for h in IG_RE.findall(text or ""):
        h = h.strip(".").lower()
        if h and h not in IG_RESERVED:
            return h
    return None


def funnel_links(urls: Iterable[str]) -> list[str]:
    """Links that could be the creator's own offer / link-in-bio page."""
    return [u for u in urls if not any(d in u.lower() for d in NOISE_DOMAINS)]


def keyword_hits(text: str, keywords: Iterable[str], whole_word: bool = False) -> list[str]:
    t = (text or "").lower()
    if whole_word:
        return sorted({str(k) for k in keywords
                       if re.search(r"(?<![a-z0-9])" + re.escape(str(k).lower()) + r"(?![a-z0-9])", t)})
    return sorted({str(k) for k in keywords if str(k).lower() in t})


def typical(values: list[int], metric: str) -> tuple[Optional[int], Optional[int]]:
    """Return (typical, mean) where typical uses the configured metric."""
    if not values:
        return None, None
    m = int(mean(values))
    return (int(median(values)) if metric == "median" else m), m


def looks_english(text: str) -> bool:
    """Cheap heuristic: mostly ASCII letters and some common English words."""
    t = (text or "").lower()
    if not t.strip():
        return True
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isascii() for c in letters) / len(letters) < 0.85:
        return False
    common = (" the ", " and ", " to ", " my ", " you ", " how ", " i ", " for ", " trading", " trade")
    return any(w in f" {t} " for w in common)


def parse_iso_duration(d: str) -> int:
    """PT1H2M3S -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    days, h, mi, s = (int(x or 0) for x in m.groups())
    return days * 86400 + h * 3600 + mi * 60 + s
