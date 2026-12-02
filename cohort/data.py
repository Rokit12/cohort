"""Synthetic customers (CRM) and a hidden response model.

The response model is the "market": each customer has a preferred channel
and message angle the agents cannot see. Agents only learn them from
campaign results.
"""
from __future__ import annotations

import random

TIERS = {"new": 0.06, "active": 0.09, "lapsed": 0.025, "vip": 0.12}  # base conversion
AFFINITY = ["outdoor", "travel", "city"]
CHANNELS = ["email", "sms", "push"]
ANGLES = ["newness", "discount", "sustainability", "exclusivity"]

# Hidden truth: what each segment actually responds to (with individual noise)
TRUE_PREFS = {
    "new": ("push", "newness"), "active": ("email", "sustainability"),
    "lapsed": ("sms", "discount"), "vip": ("email", "exclusivity"),
}
FIRST = ["Ana", "Ben", "Chen", "Dara", "Eli", "Fay", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lea", "Mo", "Nia", "Oz", "Pia"]


def customers(n: int = 1200, seed: int = 4) -> list[dict]:
    r = random.Random(seed)
    out = []
    for i in range(n):
        tier = r.choices(list(TIERS), weights=[25, 40, 25, 10])[0]
        ch, ang = TRUE_PREFS[tier]
        if r.random() < 0.2:
            ch = r.choice(CHANNELS)
        if r.random() < 0.2:
            ang = r.choice(ANGLES)
        out.append({"id": f"C-{i:04d}", "first_name": r.choice(FIRST), "email": f"c{i:04d}@example.com",
                    "tier": tier, "affinity": r.choice(AFFINITY), "orders": r.randint(0, 2) if tier in ("new", "lapsed") else r.randint(3, 30),
                    "spend": round(r.uniform(40, 400) if tier != "vip" else r.uniform(1500, 6000), 2),
                    "_channel": ch, "_angle": ang, "_seed": r.random()})
    for c in out:  # separate generator, so the customers above are unchanged
        _history(c, random.Random(f"{seed}:{c['id']}"))
    return out


MONTHS = ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]


def _history(c: dict, r: random.Random) -> None:
    """What the CRM/ESP already knows about this customer: past touches and stated preferences.
    Engagement in past touches follows the same hidden preferences as the market."""
    hist = []
    for m in r.sample(MONTHS, r.randint(4, 9)):
        ch, ang = r.choice(CHANNELS), r.choice(ANGLES)
        p = (0.5 if ch == c["_channel"] else 0.1) * (1.3 if ang == c["_angle"] else 0.8)
        hist.append({"month": m, "channel": ch, "angle": ang,
                     "result": "purchased" if r.random() < p * 0.35 else "clicked" if r.random() < p else "no response"})
    c["history"] = sorted(hist, key=lambda h: h["month"])
    others = [x for x in CHANNELS if x != c["_channel"]]
    c["stated"] = {"prefers": c["_channel"] if r.random() < 0.15 else None,
                   "opt_out": r.choice(others) if r.random() < 0.10 else None}


def respond(c: dict, channel: str, angle: str, brand_ok: bool, rnd: random.Random) -> tuple[bool, bool]:
    """(converted, unsubscribed) for one message."""
    if channel == c.get("stated", {}).get("opt_out"):
        return False, rnd.random() < 0.4  # messaged on a channel they opted out of
    p = TIERS[c["tier"]] * (1.9 if channel == c["_channel"] else 0.6) * (1.8 if angle == c["_angle"] else 0.75)
    p *= 1.0 if brand_ok else 0.8
    unsub = rnd.random() < (0.004 if channel == c["_channel"] else 0.015)
    return rnd.random() < p, unsub
