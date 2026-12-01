from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Candidate:
    """A creator found on YouTube or Instagram, before qualification."""

    platform: str                     # "youtube" | "instagram"
    key: str                          # unique id: yt channel id or ig username
    name: str
    handle: str                       # @handle as shown publicly
    url: str
    audience: int                     # subscribers / followers
    bio: str = ""
    typical_views: Optional[int] = None
    mean_views: Optional[int] = None
    last_post_days_ago: Optional[int] = None
    posts_last_30d: int = 0
    engagement_rate: Optional[float] = None   # (likes+comments)/views or /followers
    recent_titles: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)     # external links (bio, descriptions)
    instagram_handle: Optional[str] = None             # cross-platform links found
    youtube_url: Optional[str] = None
    funnel_text: str = ""             # text scraped from link-in-bio page
    funnel_links: list[str] = field(default_factory=list)
    funnel_signals: list[str] = field(default_factory=list)
    keyword_hits: list[str] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)  # avatar + thumbnails (face check)
    country: Optional[str] = None                        # self-declared, if any
    niche_hint: Optional[str] = None                     # niche whose search found them


@dataclass
class Verdict:
    qualified: bool
    confidence: int
    niche: str
    offer: str
    price: str
    tier: int
    gap: str
    hook: str
    reason: str
    location: str = "unknown"
    face_visible: bool = True
    proof: str = ""
    ticket: str = "unknown"
    offer_type: str = ""
