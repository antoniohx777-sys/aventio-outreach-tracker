"""Persistent state: who we've already looked at, query rotation, monthly spend."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

RECHECK_AFTER_DAYS = 60


class State:
    def __init__(self, path: Path):
        self.path = path
        if path.exists():
            self.data = json.loads(path.read_text())
        else:
            self.data = {}
        self.data.setdefault("seen", {})          # key -> {"date", "verdict"}
        self.data.setdefault("yt_query_cursor", 0)
        self.data.setdefault("ig_hashtag_cursor", 0)
        self.data.setdefault("spend", {})         # "YYYY-MM" -> {"claude": x, "apify": y}

    # ── dedupe ──────────────────────────────────────────────
    def seen(self, key: str) -> bool:
        e = self.data["seen"].get(key.lower())
        if not e:
            return False
        if e.get("final"):
            return True
        # Soft rejects (too small, inactive, low views...) get re-checked later:
        # a 900-sub channel today can be in the ICP in two months.
        return (date.today() - date.fromisoformat(e["date"])).days < RECHECK_AFTER_DAYS

    def mark(self, key: str, verdict: str, final: bool = False) -> None:
        self.data["seen"][key.lower()] = {"date": date.today().isoformat(), "verdict": verdict[:80], "final": final}

    # ── spend ───────────────────────────────────────────────
    def _month(self) -> dict:
        m = date.today().strftime("%Y-%m")
        return self.data["spend"].setdefault(m, {"claude": 0.0, "apify": 0.0})

    def spent(self, kind: str) -> float:
        return self._month()[kind]

    def add_spend(self, kind: str, usd: float) -> None:
        self._month()[kind] = round(self._month()[kind] + usd, 5)

    # ── rotation ────────────────────────────────────────────
    def rotate(self, cursor_name: str, items: list, n: int) -> list:
        """Return the next n items (wrapping) and advance the cursor."""
        if not items:
            return []
        start = self.data[cursor_name] % len(items)
        n = min(n, len(items))
        picked = [items[(start + i) % len(items)] for i in range(n)]
        self.data[cursor_name] = (start + n) % len(items)
        return picked

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True))
