"""Offline tests: fake YouTube / Apify / Claude, real filtering + export logic.

    python -m unittest discover -s scraper/tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import run as runner  # noqa: E402
from leadgen import instagram, youtube  # noqa: E402
from leadgen.qualify import Qualifier, build_qualification  # noqa: E402
from leadgen.state import State  # noqa: E402

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
Qualification = build_qualification(list(CFG["niches"]))

# Qualifier downloads thumbnails itself; serve a fake JPEG for every image URL.
import leadgen.qualify as qualify_mod  # noqa: E402
_IMG = SimpleNamespace(status_code=200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8" + b"0" * 2000)
qualify_mod.requests.Session = lambda: SimpleNamespace(get=lambda *a, **k: _IMG)


def iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def channel(cid, subs, desc, title="Trader Joe", country=None):
    sn = {"title": title, "description": desc, "customUrl": f"@{cid.lower()}",
          "thumbnails": {"high": {"url": f"https://yt3.example/{cid}.jpg"}}}
    if country:
        sn["country"] = country
    return {"id": cid, "snippet": sn,
            "statistics": {"subscriberCount": str(subs)},
            "contentDetails": {"relatedPlaylists": {"uploads": f"UU{cid}"}}}


def videos(views: list[int], first_age=3, gap=3, dur="PT12M"):
    return [{"id": f"v{i}", "snippet": {"title": f"How I trade gold for my students #{i}",
                                         "thumbnails": {"medium": {"url": f"https://i.ytimg.example/v{i}.jpg"}},
                                         "description": "Join my mentorship https://whop.com/joe ig: instagram.com/joetrades",
                                         "publishedAt": iso(first_age + i * gap)},
             "statistics": {"viewCount": str(v), "likeCount": "80", "commentCount": "10"},
             "contentDetails": {"duration": dur}} for i, v in enumerate(views)]


class YouTubeFilterTests(unittest.TestCase):
    def test_qualifying_channel(self):
        c, why = youtube.build_candidate(channel("A", 8000, "Forex mentor. Apply for my mentorship"),
                                         videos([3000] * 10), CFG, NOW)
        self.assertEqual(why, "ok")
        self.assertEqual(c.typical_views, 3000)
        self.assertEqual(c.instagram_handle, "joetrades")
        self.assertIn("https://whop.com/joe", c.links)
        self.assertIn("mentorship", c.keyword_hits)

    def test_one_viral_video_does_not_pass_median(self):
        c, why = youtube.build_candidate(channel("B", 8000, "mentor"),
                                         videos([90000] + [400] * 9), CFG, NOW)
        self.assertIsNone(c)
        self.assertIn("low views", why)

    def test_inactive(self):
        c, why = youtube.build_candidate(channel("C", 8000, "mentor"), videos([5000] * 10, first_age=45), CFG, NOW)
        self.assertIsNone(c)
        self.assertIn("inactive", why)

    def test_negative_keyword_is_whole_word(self):
        c, why = youtube.build_candidate(channel("E", 8000, "Both my students and my newsletter readers win"),
                                         videos([5000] * 10), CFG, NOW)
        self.assertEqual(why, "ok")   # 'bot' in 'both', 'news' in 'newsletter' must not reject

    def test_stated_country_outside_market(self):
        c, why = youtube.build_candidate(channel("F", 8000, "Forex mentor", country="IN"), videos([5000] * 10), CFG, NOW)
        self.assertIsNone(c)
        self.assertEqual(why, "country IN")

    def test_out_of_market_signal(self):
        c, why = youtube.build_candidate(channel("G", 8000, "Join my mentorship, fees ₹4999 only"),
                                         videos([5000] * 10), CFG, NOW)
        self.assertIsNone(c)
        self.assertIn("out of market", why)

    def test_non_english_titles(self):
        vids = videos([5000] * 10)
        for v in vids:
            v["snippet"]["title"] = "Mein Trading Alltag als Daytrader, so handle ich den DAX live mit Gewinn"
        c, why = youtube.build_candidate(channel("H", 8000, "Trading Club Mitglieder"), vids, CFG, NOW)
        self.assertEqual(why, "not English")

    def test_images_collected(self):
        c, _ = youtube.build_candidate(channel("I", 8000, "mentor"), videos([5000] * 10), CFG, NOW)
        self.assertEqual(c.image_urls[0], "https://yt3.example/I.jpg")
        self.assertEqual(len(c.image_urls), CFG["claude"]["images_per_lead"])

    def test_negative_keyword(self):
        c, why = youtube.build_candidate(channel("D", 8000, "Daily forex news and broker reviews"),
                                         videos([5000] * 10), CFG, NOW)
        self.assertIsNone(c)
        self.assertIn("negative", why)


class InstagramFilterTests(unittest.TestCase):
    def profile(self, followers=30000, views=5000, age=2):
        return {"username": "goldqueen", "fullName": "Gold Queen", "followersCount": followers,
                "biography": "I teach women to trade gold 📈 Mentorship below 👇 DM 'GOLD'",
                "externalUrl": "https://stan.store/goldqueen",
                "latestPosts": [{"timestamp": iso(age + i), "videoPlayCount": views, "likesCount": 900,
                                 "commentsCount": 40, "caption": "My student just passed her funded challenge"}
                                for i in range(8)]}

    def test_ok(self):
        c, why = instagram.build_candidate(self.profile(), CFG, NOW)
        self.assertEqual(why, "ok")
        self.assertEqual(c.links, ["https://stan.store/goldqueen"])
        self.assertIn("mentorship", c.keyword_hits)

    def test_followers_out_of_range(self):
        self.assertIsNone(instagram.build_candidate(self.profile(followers=120000), CFG, NOW)[0])

    def test_low_reel_views(self):
        self.assertIsNone(instagram.build_candidate(self.profile(views=500), CFG, NOW)[0])


class StateTests(unittest.TestCase):
    def test_soft_vs_final(self):
        with tempfile.TemporaryDirectory() as d:
            s = State(Path(d) / "s.json")
            s.mark("yt:a", "subs 500")
            s.mark("yt:b", "rejected", final=True)
            s.data["seen"]["yt:a"]["date"] = "2026-01-01"
            s.data["seen"]["yt:b"]["date"] = "2026-01-01"
            self.assertFalse(s.seen("yt:a"))   # soft reject expired -> re-check
            self.assertTrue(s.seen("yt:b"))    # Claude verdicts are permanent

    def test_rotation_wraps(self):
        with tempfile.TemporaryDirectory() as d:
            s = State(Path(d) / "s.json")
            self.assertEqual(s.rotate("yt_query_cursor", [1, 2, 3], 2), [1, 2])
            self.assertEqual(s.rotate("yt_query_cursor", [1, 2, 3], 2), [3, 1])


class FakeHTTP:
    """Routes requests.Session.get/post to canned responses."""

    def __init__(self):
        self.calls = []

    def _resp(self, payload, status=200, text=None):
        return SimpleNamespace(status_code=status, text=text if text is not None else json.dumps(payload),
                               json=lambda: payload, raise_for_status=lambda: None)

    def get(self, url, params=None, **kw):
        self.calls.append(url)
        if url.endswith("/search"):
            return self._resp({"items": [{"snippet": {"channelId": c}} for c in ("GOOD", "SMALL", "NOMENTOR")]})
        if url.endswith("/channels"):
            return self._resp({"items": [
                channel("GOOD", 9000, "Futures trader. Join the mentorship: https://joe.com/apply"),
                channel("SMALL", 300, "mentorship"),
                channel("NOMENTOR", 9000, "I just share my trades for fun", title="Bob"),
            ]})
        if url.endswith("/playlistItems"):
            return self._resp({"items": [{"contentDetails": {"videoId": f"v{i}"}} for i in range(10)]})
        if url.endswith("/videos"):
            return self._resp({"items": videos([4000] * 10)})
        # funnel page
        return self._resp({}, text="<html><h1>Apply for mentorship</h1><a href=\"https://calendly.com/joe\">Book a call</a></html>")


def fake_claude(qualified=True, face=True, location="US (mentions NYC open)", offer_type="coaching_or_mentorship",
                ticket="high", proof="212 students funded, testimonials page"):
    q = Qualification(qualified=qualified, confidence=88, niche="Trading", offer="Joe's Futures Mentorship",
                      face_visible=face, location=location, offer_type=offer_type, ticket=ticket, proof=proof,
                      price="", tier=1, gap="Application page with no VSL", hook="Saw your NQ breakdown video",
                      reason="sells a 1:1 futures mentorship")
    resp = SimpleNamespace(parsed_output=q, stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=2000, output_tokens=400,
                                                 cache_creation_input_tokens=0, cache_read_input_tokens=0))
    client = mock.MagicMock()
    client.beta.messages.parse.return_value = resp
    return client


class EndToEndTests(unittest.TestCase):
    def test_full_run_exports_tracker_leads(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cfg = json.loads(json.dumps(CFG))
            cfg["youtube"]["max_searches_per_run"] = 1
            state = State(d / "state.json")
            r = runner.Run.__new__(runner.Run)
            r.cfg, r.state, r.dry = cfg, state, False
            r.http = FakeHTTP()
            r.deadline, r.timed_out = float("inf"), False
            r.leads, r.judged, r.stats = [], set(), {"looked_at": 0, "passed_numbers": 0, "sent_to_claude": 0, "qualified": 0}
            r.qualifier = Qualifier(cfg, client=fake_claude())
            with mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "x"}), \
                    mock.patch.object(youtube.time, "sleep"), \
                    mock.patch.object(youtube, "datetime", wraps=datetime) as dt:
                dt.now.return_value = NOW
                r.run_youtube([])
            # SMALL dropped on numbers; GOOD + NOMENTOR (same fake videos mention mentorship) judged.
            self.assertTrue(state.seen("yt:SMALL"))
            self.assertGreaterEqual(len(r.leads), 1)
            lead = r.leads[0]
            for f in ("id", "name", "handle", "niche", "followers", "offer", "tier", "status", "gap", "hook", "notes", "date"):
                self.assertIn(f, lead)
            self.assertEqual(lead["status"], "identified")
            self.assertEqual(lead["niche"], "Trading")
            self.assertIn("location: US", lead["notes"])
            self.assertIn("proof: 212 students funded", lead["notes"])
            self.assertIn("booking calendar", lead["notes"])
            self.assertGreater(r.qualifier.usd, 0)
            path = runner.export(r.leads, d / "out")
            self.assertTrue(path.exists())
            self.assertTrue((d / "out" / "all-leads.csv").read_text().startswith("date,name"))
            # second run: nobody is re-judged
            r.leads, r.judged = [], set()
            r.deadline, r.timed_out = float("inf"), False
            calls = r.qualifier.calls
            with mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "x"}), mock.patch.object(youtube.time, "sleep"):
                r.run_youtube([])
            self.assertEqual(r.qualifier.calls, calls)

    def test_bad_key_stops_claude_and_no_double_judging(self):
        import anthropic
        client = mock.MagicMock()
        resp = mock.MagicMock(status_code=401, headers={})
        client.beta.messages.parse.side_effect = anthropic.AuthenticationError(
            "invalid x-api-key", response=resp, body=None)
        with tempfile.TemporaryDirectory() as d:
            r = runner.Run.__new__(runner.Run)
            r.cfg, r.state, r.dry = CFG, State(Path(d) / "s.json"), False
            r.http = FakeHTTP()
            r.leads, r.judged = [], set()
            r.deadline, r.timed_out = float("inf"), False
            r.stats = {"looked_at": 0, "passed_numbers": 0, "sent_to_claude": 0, "qualified": 0}
            r.qualifier = Qualifier(CFG, client=client)
            with mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "x"}), mock.patch.object(youtube.time, "sleep"):
                r.run_youtube([])
            self.assertEqual(client.beta.messages.parse.call_count, 1)   # stopped after first 401
            self.assertFalse(r.state.seen("yt:GOOD"))                      # retried next run

    def _cand(self):
        return youtube.build_candidate(channel("A", 8000, "mentor"), videos([3000] * 10), CFG, NOW)[0]

    def test_rules_block_faceless_and_out_of_market(self):
        for kw, expect in ((dict(face=False), "no face"), (dict(location="Ukraine (Kyiv mentioned)"), "location"),
                           (dict(location="India (Hindi titles)"), "location"),
                           (dict(location="Australia (Sydney)"), "location"),
                           (dict(offer_type="community_membership"), "community_membership"),
                           (dict(offer_type="partnership_jv"), "partnership_jv"),
                           (dict(ticket="low"), "low-ticket"), (dict(ticket="unknown"), "unknown-ticket"),
                           (dict(proof=""), "no proof")):
            v = Qualifier(CFG, client=fake_claude(**kw)).judge(self._cand())
            self.assertFalse(v.qualified, kw)
            self.assertIn(expect, v.reason)
        v = Qualifier(CFG, client=fake_claude(location="unknown")).judge(self._cand())
        self.assertTrue(v.qualified)

    def test_retries_without_images_on_bad_image(self):
        import anthropic
        client = fake_claude()
        ok = client.beta.messages.parse.return_value
        bad = anthropic.BadRequestError("could not fetch image", response=mock.MagicMock(status_code=400, headers={}), body=None)
        client.beta.messages.parse.side_effect = [bad, ok]
        v = Qualifier(CFG, client=client).judge(self._cand())
        self.assertTrue(v.qualified)
        first, second = [c.kwargs["messages"][0]["content"] for c in client.beta.messages.parse.call_args_list]
        self.assertEqual(first[0]["type"], "image")
        self.assertTrue(all(b["type"] == "text" for b in second))

    def test_youtube_retries_429(self):
        ok = SimpleNamespace(status_code=200, text="{}", json=lambda: {"items": [{"snippet": {"channelId": "C1"}}]},
                             raise_for_status=lambda: None)
        busy = SimpleNamespace(status_code=429, text="rateLimitExceeded", json=lambda: {}, raise_for_status=lambda: None)
        http = mock.MagicMock()
        http.get.side_effect = [busy, ok]
        yt = youtube.YouTube("k", http)
        with mock.patch.object(youtube.time, "sleep") as sl:
            self.assertEqual(yt.search_channels("q", NOW), ["C1"])
        self.assertEqual(http.get.call_count, 2)
        self.assertEqual(http.get.call_args.kwargs["params"]["order"], "viewCount")
        sl.assert_any_call(5)

    def test_youtube_gives_up_after_repeated_429(self):
        busy = SimpleNamespace(status_code=429, text="rateLimitExceeded", json=lambda: {}, raise_for_status=lambda: None)
        http = mock.MagicMock()
        http.get.return_value = busy
        yt = youtube.YouTube("k", http)
        with mock.patch.object(youtube.time, "sleep"):
            with self.assertRaises(youtube.QuotaExceeded):
                list(youtube.discover(yt, ["a", "b", "c", "d"], CFG, lambda k: False, now=NOW))
        self.assertEqual(http.get.call_count, 9)   # 3 searches × 3 tries, then stop

    def test_time_budget_stops_run(self):
        with tempfile.TemporaryDirectory() as d:
            r = runner.Run(CFG, State(Path(d) / "s.json"), dry_run=True)
            self.assertFalse(r.done)
            r.deadline = 0
            self.assertTrue(r.done)

    def test_queries_interleave_niches(self):
        qs = runner.all_queries(CFG)
        self.assertEqual([n for n, _ in qs[:5]], list(CFG["niches"]))

    def test_claude_call_shape(self):
        client = fake_claude()
        Qualifier(CFG, client=client).judge(
            youtube.build_candidate(channel("A", 8000, "mentor"), videos([3000] * 10), CFG, NOW)[0])
        kw = client.beta.messages.parse.call_args.kwargs
        self.assertEqual(kw["model"], CFG["claude"]["model"])
        self.assertEqual(kw["output_format"].__name__, "Qualification")
        img = kw["messages"][0]["content"][0]
        self.assertEqual(img["type"], "image")
        self.assertEqual(img["source"]["type"], "base64")
        self.assertEqual(kw["output_config"], {"effort": "low"})


if __name__ == "__main__":
    unittest.main()
