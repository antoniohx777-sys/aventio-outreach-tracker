"""Fetch the creator's link-in-bio / offer page to see what their funnel looks like.

This is what turns a lead into a Loom: we learn whether they have a VSL, an
application form, a booking calendar, a checkout-only Whop, or just 'DM me'.
"""
from __future__ import annotations

import html
import logging
import re

import requests

log = logging.getLogger(__name__)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
TAG_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.S | re.I)
HREF_RE = re.compile(r'href=["\'](https?://[^"\']+)["\']', re.I)

SIGNALS = {
    "vsl / video": ("vimeo.com", "wistia", "vidalytics", "youtube.com/embed", "<video"),
    "booking calendar": ("calendly.com", "cal.com", "tidycal", "oncehub", "leadconnectorhq", "msgsndr", "book a call"),
    "application form": ("typeform", "jotform", "tally.so", "forms.gle", "apply now", "application"),
    "checkout": ("whop.com", "stripe.com", "checkout", "gumroad", "stan.store", "launchpass", "kajabi", "skool.com"),
    "discord": ("discord.gg", "discord.com/invite"),
    "telegram": ("t.me/",),
    "dm-only": ("dm me", "dm \"", "dm '", "send me a dm", "message me"),
}


def fetch(url: str, http: requests.Session | None = None, max_chars: int = 2500) -> tuple[str, list[str], list[str]]:
    """Return (visible_text, outbound_links, detected_signals)."""
    http = http or requests.Session()
    try:
        r = http.get(url, headers={"User-Agent": UA}, timeout=15, allow_redirects=True)
        raw = r.text[:400_000]
    except requests.RequestException as e:
        log.info("funnel fetch failed %s: %s", url, e)
        return "", [], []
    low = raw.lower()
    signals = [name for name, needles in SIGNALS.items() if any(n in low for n in needles)]
    links = list(dict.fromkeys(HREF_RE.findall(raw)))[:40]
    text = TAG_RE.sub(" ", raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:max_chars], links, signals
