"""Stage 2 qualification with Claude: is this a real, personally-branded operator
selling their own program, in a target market?

Only candidates that already passed every hard numeric/market filter AND have
at least one offer keyword get here, so Claude calls stay few and cheap.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Literal

import anthropic
import requests
from pydantic import BaseModel, Field

from .models import Candidate, Verdict

log = logging.getLogger(__name__)

IN_MARKET = {"us", "usa", "united states", "uk", "united kingdom", "england", "scotland", "wales",
             "northern ireland", "canada", "ireland", "new zealand", "unknown"}
OK_OFFERS = {"coaching_or_mentorship", "mastermind"}

SYSTEM = """You qualify sales prospects for Aventio, an agency that builds and runs \
client-acquisition funnels (VSL / webinar funnels, paid ads, email+SMS follow-up, \
application + booked-call flows) for creators who sell their own programs.

Ideal customer profile:
{icp}

Niches in scope:
{niches}

You get one creator's public data plus images: their profile picture and recent \
video/post thumbnails. Decide strictly. The owner would rather see 5 great leads \
than 20 maybes. ALL of these must hold to qualify:

1. PERSONAL BRAND: one identifiable person is the face of the brand. Their face \
appears in the profile picture or in most thumbnails, and their own name or nickname \
is the brand or is clearly attached to it. Reject faceless, voice-over, screen-only \
or clip channels, and company/academy brands where no single person fronts it.
2. TARGET MARKET: based in, and selling to, the US, UK, Canada, Ireland or New \
Zealand. Australia is OUT. Use every clue: accent and spelling hints, currency (₹, R$, € only), \
city names, time zones, the language of the content, phone/WhatsApp country codes, \
and the location the channel states. If clues point elsewhere (India, Pakistan, \
Nigeria, Brazil, Philippines, the Middle East, continental Europe, Australia...), reject. If \
there are no clues at all, location = "unknown" and decide on the rest.
3. OWN HIGH-TICKET COACHING: they sell THEIR OWN coaching or mentorship (1-on-1, \
group coaching, mastermind, done-with-you program) at roughly $1,000+. Signs of \
high-ticket: "apply", application forms, "book a call" / strategy call, 1-on-1, \
done-with-you, a mastermind, or a stated price of $1k+. Reject low-ticket offers: \
monthly Skool/Whop/Discord/Patreon memberships, cheap courses, ebooks or templates, \
signals subscriptions. Also reject partnership/JV/deal-sharing models, free \
communities, and creators whose only money is affiliate links or sponsorships.
4. PROOF: they visibly show results, such as client wins, testimonials, case studies, \
or numbers like "186+ clients, $101M+ closed" or "300 students funded". Their \
own results alone are not enough.
5. IN NICHE: one of the niches above.

Do NOT reject only because the exact price is hidden. Many high-ticket coaches \
only reveal it on the call, so judge it from the signs in rule 3.

Fields:
- face_visible: true only if you can see the same real person's face in the images.
- location: best guess ("US", "UK", "Canada", "Australia", "India", ... or "unknown"), \
followed by a short reason in brackets.
- niche: one of the niche names above, or "Other".
- offer_type: what they mainly sell (coaching_or_mentorship, mastermind, course, \
community_membership, partnership_jv, signals, service, none).
- ticket: "high" (clear $1k+ or strong high-ticket signs), "low", or "unknown".
- proof: quote the proof you saw (e.g. "186+ Aces, $101M+ closed"), or "" if none.
- offer: the paid product as they name it ("unknown" if you can't see one).
- price: only if visible in the data, else "".
- tier: 1 = clear high-ticket offer AND an obvious funnel gap; 2 = sells something, \
but the offer or gap is less clear; 3 = borderline.
- gap: ONE concrete, observed weakness in their acquisition funnel that Aventio fixes, \
grounded in the data (e.g. "Link-in-bio goes straight to a $97 Whop checkout — no \
VSL, no application, no call booking"). Never invent what you can't see.
- hook: ONE Loom opening line referencing something specific and recent (a video \
title or post). Casual and peer-to-peer, with no flattery clichés, max 30 words.
- reason: one sentence explaining why they qualify or why they're rejected.
"""


def build_qualification(niches: list[str]):
    class Qualification(BaseModel):
        qualified: bool
        confidence: int = Field(description="0-100")
        face_visible: bool
        location: str
        offer_type: Literal["coaching_or_mentorship", "mastermind", "course", "community_membership",
                            "partnership_jv", "signals", "service", "none"]
        ticket: Literal["high", "low", "unknown"]
        proof: str
        niche: Literal[tuple(niches + ["Other"])]  # type: ignore[valid-type]
        offer: str
        price: str
        tier: Literal[1, 2, 3]
        gap: str
        hook: str
        reason: str
    return Qualification


def _payload(c: Candidate) -> str:
    d = {
        "platform": c.platform,
        "name": c.name,
        "handle": c.handle,
        "found_via_niche_search": c.niche_hint,
        "stated_country": c.country,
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
        self.http = requests.Session()
        self.calls = 0
        self.usd = 0.0
        niches = cfg.get("niches") or {"Trading": {"about": "trading mentorships"}}
        self.model_cls = build_qualification(list(niches))
        self.system = SYSTEM.format(
            icp=cfg["icp"]["description"].strip(),
            niches="\n".join(f"- {n}: {v.get('about', '')}" for n, v in niches.items()),
        )

    def _cost(self, usage) -> float:
        b = self.cfg["budget"]
        inp = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) \
            + 0.1 * (getattr(usage, "cache_read_input_tokens", 0) or 0)
        return inp / 1e6 * b["claude_input_usd_per_mtok"] + (usage.output_tokens or 0) / 1e6 * b["claude_output_usd_per_mtok"]

    def _images(self, c: Candidate) -> list[dict]:
        """Download images ourselves (Instagram CDN links often can't be fetched by
        the API) and send them inline as base64."""
        out = []
        for u in c.image_urls:
            try:
                r = self.http.get(u, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            except requests.RequestException:
                continue
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip()
            if r.status_code != 200 or ctype not in ("image/jpeg", "image/png", "image/webp", "image/gif") \
                    or not 500 < len(r.content) < 4_500_000:
                continue
            out.append({"type": "image", "source": {"type": "base64", "media_type": ctype,
                                                    "data": base64.b64encode(r.content).decode()}})
        return out

    def _call(self, c: Candidate, with_images: bool):
        content: list[dict] = []
        imgs = self._images(c) if with_images else []
        if imgs:
            content += imgs
            content.append({"type": "text", "text": "Images above: profile picture first, then recent thumbnails."})
        else:
            content.append({"type": "text", "text": "No images available. Judge face_visible from the text; if unsure, false."})
        content.append({"type": "text", "text": _payload(c)})
        cc = self.cfg["claude"]
        return self.client.beta.messages.parse(
            model=cc["model"],
            max_tokens=4000,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_format=self.model_cls,
            output_config={"effort": cc.get("effort", "low")},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )

    def judge(self, c: Candidate) -> Verdict | None:
        self.calls += 1
        try:
            try:
                resp = self._call(c, with_images=True)
            except anthropic.BadRequestError as e:
                if not c.image_urls:
                    raise
                # An image URL the API couldn't fetch fails the whole request; retry without.
                log.info("retrying %s without images (%s)", c.handle, e.message[:120])
                resp = self._call(c, with_images=False)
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

        self.usd += self._cost(resp.usage)
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            log.info("no verdict for %s (stop_reason=%s)", c.handle, resp.stop_reason)
            return None
        q = resp.parsed_output
        loc = q.location.strip()
        in_market = loc.split("(")[0].strip().strip(".").lower() in IN_MARKET
        checks = (("no face visible", not q.face_visible), (f"location {loc}", not in_market),
                  ("niche out of scope", q.niche == "Other"),
                  (f"offer is {q.offer_type}", q.offer_type not in OK_OFFERS),
                  (f"{q.ticket}-ticket", q.ticket != "high"),
                  ("no proof", not q.proof.strip()))
        ok = (q.qualified and q.confidence >= self.cfg["icp"]["min_confidence"]
              and not any(bad for _, bad in checks))
        reason = q.reason
        if q.qualified and not ok:
            why = [w for w, bad in checks + (
                                    (f"confidence {q.confidence}", q.confidence < self.cfg["icp"]["min_confidence"]),) if bad]
            reason = f"blocked by rules ({', '.join(why)}): {q.reason}"
        return Verdict(
            qualified=ok, confidence=q.confidence, niche=q.niche, offer=q.offer, price=q.price,
            tier=q.tier, gap=q.gap, hook=q.hook, reason=reason, location=loc, face_visible=q.face_visible,
            proof=q.proof, ticket=q.ticket, offer_type=q.offer_type,
        )
