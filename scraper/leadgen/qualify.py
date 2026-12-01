"""Stage 2 qualification with Claude: is this a real trading-mentorship operator?

Only candidates that already passed every hard numeric filter AND have at
least one offer keyword get here, so Claude calls stay few and cheap.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from .models import Candidate, Verdict

log = logging.getLogger(__name__)

SYSTEM = """You qualify sales prospects for Aventio, an agency that builds and runs \
client-acquisition funnels (VSL / webinar funnels, paid ads, email+SMS follow-up, \
application + booked-call flows) for trading educators.

Ideal customer profile:
{icp}

You get one creator's public data. Decide strictly. Reject when unsure — the \
owner would rather see 4 great leads than 20 maybes. Reject:
- media/news brands, brokers, prop firms, exchanges, signal bots, EA sellers, affiliates whose only offer is a broker/prop-firm link
- people who only trade/teach for free with nothing to sell
- teams/companies where no single trader is the face
- anyone outside trading (generic 'make money online', real estate, betting)

Fields to fill:
- offer: the paid product as they name it (e.g. "XYZ Mentorship", "Inner Circle Discord"). "unknown" if you can't see one.
- price: only if visible in the data, else "".
- tier: 1 = sells a clear high-ticket mentorship and has a weak/obvious funnel gap; 2 = sells something but price/offer less clear; 3 = borderline.
- gap: ONE concrete observation about their acquisition funnel that Aventio fixes, grounded in the data (e.g. "Link-in-bio goes straight to a $97 Whop checkout — no VSL, no application, no call booking", "Channel description says 'DM me MENTORSHIP' — no landing page at all"). Never invent things you can't see.
- hook: ONE opening line for a personalised Loom, referencing something specific and recent (a video title, a student result, a post) — casual, peer-to-peer, no flattery clichés, max 30 words.
- reason: one sentence why qualified / rejected.
"""


class Qualification(BaseModel):
    qualified: bool
    confidence: int = Field(description="0-100")
    niche: Literal["forex", "futures", "crypto", "options", "stocks", "mixed", "other"]
    offer: str
    price: str
    tier: Literal[1, 2, 3]
    gap: str
    hook: str
    reason: str


def _payload(c: Candidate) -> str:
    d = {
        "platform": c.platform,
        "name": c.name,
        "handle": c.handle,
        "audience": c.audience,
        "typical_views_per_video": c.typical_views,
        "posts_last_30_days": c.posts_last_30d,
        "days_since_last_post": c.last_post_days_ago,
        "bio_or_channel_description": c.bio[:1500],
        "recent_titles_or_captions": c.recent_titles[:10],
        "links_in_bio_and_descriptions": c.links[:12],
        "link_in_bio_page_text": c.funnel_text[:2500],
        "link_in_bio_page_outbound_links": c.funnel_links[:25],
        "detected_funnel_elements": c.funnel_signals,
        "cross_platform": {"instagram": c.instagram_handle, "youtube": c.youtube_url},
    }
    return json.dumps(d, ensure_ascii=False, indent=1)


class Qualifier:
    def __init__(self, cfg: dict, client: anthropic.Anthropic | None = None):
        self.cfg = cfg
        self.client = client or anthropic.Anthropic(api_key=(os.environ.get("ANTHROPIC_API_KEY") or "").strip() or None)
        self.disabled = False   # set on a bad key so we stop calling at once
        self.calls = 0
        self.usd = 0.0
        self.system = SYSTEM.format(icp=cfg["icp"]["description"].strip())

    def _cost(self, usage) -> float:
        b = self.cfg["budget"]
        inp = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) \
            + 0.1 * (getattr(usage, "cache_read_input_tokens", 0) or 0)
        return inp / 1e6 * b["claude_input_usd_per_mtok"] + (usage.output_tokens or 0) / 1e6 * b["claude_output_usd_per_mtok"]

    def judge(self, c: Candidate) -> Verdict | None:
        cc = self.cfg["claude"]
        try:
            resp = self.client.beta.messages.parse(
                model=cc["model"],
                max_tokens=4000,
                system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": _payload(c)}],
                output_format=Qualification,
                output_config={"effort": cc.get("effort", "low")},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            log.error("Claude rejected the API key (%s) — stopping Claude calls for this run. "
                      "Check the ANTHROPIC_API_KEY secret and your Anthropic billing.", e.status_code)
            self.disabled = True
            return None
        except anthropic.RateLimitError as e:
            log.warning("Claude rate limited on %s: %s", c.handle, e)
            return None
        except anthropic.APIStatusError as e:
            log.warning("Claude error %s on %s: %s", e.status_code, c.handle, e.message)
            return None
        except anthropic.APIConnectionError as e:
            log.warning("Claude connection error on %s: %s", c.handle, e)
            return None
        finally:
            self.calls += 1

        cost = self._cost(resp.usage)
        self.usd += cost
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            log.info("no verdict for %s (stop_reason=%s)", c.handle, resp.stop_reason)
            return None
        q: Qualification = resp.parsed_output
        ok = q.qualified and q.confidence >= self.cfg["icp"]["min_confidence"]
        return Verdict(
            qualified=ok, confidence=q.confidence, niche=q.niche, offer=q.offer, price=q.price,
            tier=q.tier, gap=q.gap, hook=q.hook, reason=q.reason,
        )
