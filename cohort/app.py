"""Cohort — Theme 4, "Campaigns That Know the Customer"."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import random
import re
from collections import defaultdict
from pathlib import Path

from mekokit import AccessDenied, App, Ctx, Scope, kb, trusted
from mekokit.access import provision
from mekokit.db import DB

from .data import ANGLES, CHANNELS, customers, respond

HERE = Path(__file__).parent
CUST, BRAND, LEARN = "cohort-customers", "cohort-brand", "cohort-learnings"
CAMPAIGNS = {1: ("Trailhead Pro launch", 289.0, "Trailhead Pro jacket"), 2: ("Winter Layering sale", 120.0, "Winter Layering sale")}
DEFAULT = ("email", "newness")
TEMPLATES = {
    "newness": ("New: {product}", "Meet the {product}. {fact} Built for wet ridgelines and city commutes alike."),
    "discount": ("{offer}", "{product}: {offer}. {fact}"),
    "sustainability": ("Made to last, made better", "{product} uses bluesign® certified fabric. {fact}"),
    "exclusivity": ("Early access for you", "Members see the {product} first. Unbeatable craftsmanship. {fact}"),
}
LEARN_AUTHORS = {"cohort:analyst", "cohort:brand_qa"}
COPY_SYSTEM = ("You are the copy agent of an outdoor-gear brand. Write one short marketing message in the brand voice: "
               "plain, concrete, no hype, and never a banned word. Personalise only with the merge tag {first_name}; you "
               "have no customer data. Reply with JSON only, like {\"subject\": \"...\", \"body\": \"...\"}. "
               "Body under 45 words.")
PROFILE_AGENT = "cohort:profile"
WORKERS = 4  # parallel customer-memory writes
CUST_RE = re.compile(r"^CUSTOMER (C-\d+)")


def customer_text(c: dict, history: list[dict], learned: str = "") -> str:
    """One Meko memory per customer: profile, stated preferences, interaction history, learned preference.
    Kept as plain parseable text because hosted memory_get_all doesn't return metadata."""
    st = c["stated"]
    prefs = "; ".join(x for x in [f"prefers {st['prefers']}" if st.get("prefers") else "",
                                   f"opted out of {st['opt_out']}" if st.get("opt_out") else ""] if x) or "none stated"
    hist = "; ".join(f"{h['month']} {h['channel']}/{h['angle']} {h['result']}" for h in history)
    return (f"CUSTOMER {c['id']} ({c['first_name']}, tier {c['tier']}, affinity {c['affinity']}, {c['orders']} orders). "
            f"Stated preferences: {prefs}. Interaction history: {hist}." + (f" Learned: {learned}." if learned else ""))


def parse_customer(text: str) -> dict:
    m = CUST_RE.match(text)
    if not m:
        return {}
    pref = re.search(r"prefers (\w+)", text)
    opt = re.search(r"opted out of (\w+)", text)
    hist = [dict(zip(("month", "channel", "angle", "result"), (h[0], h[1], h[2], h[3])))
            for h in re.findall(r"(\d{4}-\d{2}(?:-c\d)?) (\w+)/(\w+) (purchased|clicked|no response|unsubscribed)", text)]
    learned = re.search(r"Learned: responds to (\w+)(?: with the (\w+) angle)?", text)
    return {"id": m.group(1), "prefers": pref.group(1) if pref else None, "opt_out": opt.group(1) if opt else None,
            "history": hist, "learned": (learned.group(1), learned.group(2) or "") if learned else None}


def learn_customer(hist: list[dict]) -> tuple[str, str, str] | None:
    """Per-customer preference from their own history: a channel with 2+ engagements and more than any other."""
    eng = defaultdict(int)
    ang = defaultdict(int)
    for h in hist:
        if h["result"] in ("clicked", "purchased"):
            eng[h["channel"]] += 1
            ang[h["angle"]] += 1
    if not eng:
        return None
    ch = max(eng, key=eng.get)
    if eng[ch] < 2 or sum(1 for v in eng.values() if v == eng[ch]) > 1:
        return None
    an = max(ang, key=ang.get) if ang and sum(1 for v in ang.values() if v == max(ang.values())) == 1 else None
    sent = sum(1 for h in hist if h["channel"] == ch)
    return ch, an or "", f"{eng[ch]} of {sent} {ch} touches engaged"


P_BEST = 0.95  # how sure the analyst must be that an option is best before it becomes a learning


SMS_LIMIT, PUSH_LIMIT, BRAND_NAME = 160, 110, "Ridgeline"
SMS_TAIL = " Reply STOP to opt out"


def _shorten(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: max(0, n - 1)].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def templates():
    """Jinja2 environment for the channel assets in cohort/templates (autoescaped HTML for email)."""
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(str(HERE / "templates")), autoescape=select_autoescape(["html"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.filters["shorten_to"] = _shorten
    return env


def render_asset(env, channel: str, msg: dict, first_name: str, **ctx) -> str:
    sms_room = SMS_LIMIT - len(f"{BRAND_NAME}: ") - len(SMS_TAIL)
    name = {"email": "email.html.j2", "sms": "sms.txt.j2", "push": "push.txt.j2"}[channel]
    return env.get_template(name).render(subject=msg["subject"], body=msg["body"], first_name=first_name, brand=BRAND_NAME,
                                         sms_room=sms_room, push_limit=PUSH_LIMIT,
                                         unsubscribe_url="https://example.com/unsubscribe", **ctx).strip()


def asset_problems(channel: str, text: str) -> list[str]:
    """Brand QA's channel rules for a rendered asset."""
    out = []
    if channel == "sms" and (len(text) > SMS_LIMIT or "Reply STOP" not in text):
        out.append(f"SMS must be ≤{SMS_LIMIT} chars with opt-out text ({len(text)} chars)")
    if channel == "push" and len(text) > PUSH_LIMIT:
        out.append(f"push must be ≤{PUSH_LIMIT} chars ({len(text)})")
    if channel == "email" and "Unsubscribe" not in text:
        out.append("email needs an unsubscribe link")
    if "{first_name}" in text or "{{" in text:
        out.append("unrendered merge tag")
    return out


def allocate(learning_text: str, floor: float = 0.05) -> dict[str, float]:
    """Channel mix from a learning: each channel's P(best), with a floor so every channel keeps being tested."""
    pb = {c: int(v) / 100 for c, v in re.findall(r"\b(email|sms|push) [\d.]+% \(n=\d+, P\(best\) (\d+)%\)", learning_text)}
    raw = {c: max(pb.get(c, 0.0), floor) for c in CHANNELS}
    return {c: v / sum(raw.values()) for c, v in raw.items()}


def hash_seed(*parts: str) -> int:
    import zlib
    return zlib.crc32("|".join(parts).encode())


def p_best(counts: dict[str, list[int]], seed: int, draws: int = 20000) -> dict[str, float]:
    """Probability each option has the highest conversion rate, from Beta(1+conv, 1+n-conv) posteriors
    (Monte Carlo, the same sampling Thompson-sampling bandits use)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    keys = sorted(counts)
    samples = np.stack([rng.beta(1 + counts[k][1], 1 + counts[k][0] - counts[k][1], draws) for k in keys])
    wins = np.bincount(samples.argmax(axis=0), minlength=len(keys)) / draws
    return {k: float(w) for k, w in zip(keys, wins)}


class Cohort(App):
    slug = "cohort"
    name = "Cohort"
    theme = "Theme 4 · Agentic marketing"
    tagline = "every agent on the campaign team works from the same customer context"
    feed_title = "Campaign decisions"
    steps = [
        {"id": "load", "label": "Load CRM + brand kit", "sub": "3 governed datapacks"},
        {"id": "cycle1", "label": "Run campaign 1", "sub": "Trailhead Pro launch"},
        {"id": "learn1", "label": "Analyst writes learnings", "sub": "results → shared memory"},
        {"id": "cycle2", "label": "Run campaign 2", "sub": "Winter sale, uses learnings"},
    ]
    metric_columns = ["Cycle 1", "Cycle 2"]

    def __init__(self, ctx: Ctx, personal: bool = True):
        super().__init__(ctx)
        self.personal = personal  # False = segment-level only (the earlier design), for comparison
        self._asset_stats: dict[int, list[int]] = {}
        self.crm = DB(ctx.s.database_url, str(Path(ctx.s.data_dir) / "cohort_crm.db"),
                      """CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, first_name TEXT, email TEXT, tier TEXT,
                         affinity TEXT, orders INTEGER, spend DOUBLE PRECISION);
                         CREATE TABLE IF NOT EXISTS sends(cycle INTEGER, customer TEXT, segment TEXT, channel TEXT, angle TEXT,
                         converted INTEGER, unsub INTEGER, revenue DOUBLE PRECISION);
                         CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY, cycle INTEGER, kind TEXT, data TEXT, case_id TEXT);
                         CREATE TABLE IF NOT EXISTS customer_memory(customer TEXT PRIMARY KEY, memory_id TEXT)""")
        self.people = {c["id"]: c for c in customers()}
        # Governance: each agent sees only the datapacks it needs
        self.scopes = {
            "research": Scope(self.meko, "cohort:research", read={CUST, BRAND, LEARN}),
            "segmentation": Scope(self.meko, "cohort:segmentation", read={CUST, LEARN}, write={CUST}),
            "channel": Scope(self.meko, "cohort:channel", read={LEARN, CUST}),
            "profile": Scope(self.meko, PROFILE_AGENT, read={CUST}, write={CUST}),
            "copy": Scope(self.meko, "cohort:copy", read={BRAND, LEARN}),
            "brand_qa": Scope(self.meko, "cohort:brand_qa", read={BRAND}, write={LEARN}),
            "analyst": Scope(self.meko, "cohort:analyst", read={LEARN}, write={LEARN}),
        }
        self.access_plan = provision(self.meko, self.scopes)  # each agent its own Meko identity and roles

    def meta(self) -> dict:
        return {**super().meta(), "feed_title": self.feed_title}

    # -- setup ---------------------------------------------------------------------------
    def do_load(self, _: dict) -> dict:
        self.crm.execute("DELETE FROM customers")
        self.crm.executemany("INSERT INTO customers VALUES(?,?,?,?,?,?,?)",
                             [(c["id"], c["first_name"], c["email"], c["tier"], c["affinity"], c["orders"], c["spend"])
                              for c in self.people.values()])
        docs = {p.name: p.read_text() for p in sorted((HERE / "brand").glob("*.md"))}
        out = {"crm_customers": len(self.people), **kb.seed(self.meko, BRAND, docs, "cohort:librarian")}
        # one shared memory per customer: profile, stated preferences, past interactions
        case = self.tracer.case("load:customers", "customer memories")
        sc = self.scopes["profile"]
        have = {r["customer"] for r in self.crm.query("SELECT customer FROM customer_memory")}
        todo = [c for c in self.people.values() if c["id"] not in have]
        with ThreadPoolExecutor(WORKERS if self.meko.mode == "cloud" else 1) as ex:  # 1,200 writes: in parallel, results recorded in order
            mids = ex.map(lambda c: sc.remember(customer_text(c, c["history"]), CUST, case, {"kind": "customer", "customer": c["id"]}), todo)
            for i, (c, mid) in enumerate(zip(todo, mids)):
                if i % 100 == 0:
                    self.progress("customer memories", i, len(todo))
                self.crm.execute("INSERT OR REPLACE INTO customer_memory VALUES(?,?)", (c["id"], mid))
        case.step("profile", "write customer memories", {"customers": len(self.people), "datapack": CUST},
                  {"written": len(todo), "example": customer_text(next(iter(self.people.values())), next(iter(self.people.values()))["history"])},
                  f"{len(todo)} customer memories (stated preferences + interaction history) in {CUST}", kind="memory_write")
        out["customer_memories"] = len(self.people)
        return out

    def _customer_memory(self, sc: Scope, case) -> dict[str, dict]:
        """All customer memories, read through an agent's scope (denied if it lacks access)."""
        out = {}
        for m in sc.memory_get_all(CUST, case):
            p = parse_customer(m["memory"])
            if p:
                out[p["id"]] = p | {"memory_id": m["id"], "text": m["memory"]}
        return out

    def reset(self) -> None:
        for t in ("sends", "decisions"):
            self.crm.execute(f"DELETE FROM {t}")
        self.meko.delete_memories(LEARN, LEARN_AUTHORS)
        self._flagged = set()
        self.meko.delete_memories(CUST, {"cohort:segmentation", PROFILE_AGENT})
        self.crm.execute("DELETE FROM customer_memory")

    # -- a campaign cycle ----------------------------------------------------------------------
    def _learnings(self, sc: Scope, query: str, case) -> list[dict]:
        res = sc.context_search(query, LEARN, case, limit=12)
        return [m for m in res["memory"] if trusted(m, {"learning", "brand_learning"}, LEARN_AUTHORS,
                                                    {"learning": "LEARNING [", "brand_learning": "BRAND LEARNING"})]

    def _cycle(self, cyc: int) -> None:
        name, aov, product = CAMPAIGNS[cyc]
        plan = self.tracer.case(f"cycle{cyc}:plan", f"campaign {cyc} plan · {name}")
        # research: brief from brand kit + past learnings
        r = self.scopes["research"]
        brand = r.context_search(f"{product} product facts offer brand voice", BRAND, plan, limit=6)
        facts = next((kb.strip_marker(k["chunk_text"]) for k in brand["knowledge"] if product.split()[0] in k.get("chunk_text", "")), "")
        past = self._learnings(r, f"campaign learnings what worked channel angle", plan)
        plan.step("research", "campaign brief", {"campaign": name, "datapacks": [BRAND, LEARN]},
                  {"product_facts": facts[:300], "learnings_found": [m["memory"][:120] for m in past]},
                  f"brief for {name}; {len(past)} learning(s) from past campaigns", kind="retrieval")
        # segmentation over the CRM table
        segs = self.crm.query("SELECT tier AS segment, COUNT(*) AS n, ROUND(AVG(spend), 2) AS avg_spend FROM customers GROUP BY tier ORDER BY tier")
        seg_sc = self.scopes["segmentation"]
        for s in segs:
            if cyc == 1:
                seg_sc.remember(f"SEGMENT PROFILE [{s['segment']}] {s['n']} customers, average lifetime spend ${s['avg_spend']}. "
                                f"Source: CRM table customers (cohort-crm).", CUST, plan, {"kind": "segment_profile", "segment": s["segment"]})
        plan.step("segmentation", "segment the CRM", {"sql": "SELECT tier, COUNT(*), AVG(spend) FROM customers GROUP BY tier"}, segs,
                  f"{len(segs)} segments from {sum(s['n'] for s in segs)} customers", kind="tool")
        rnd = random.Random(100 + cyc)
        assets = [f"# Campaign {cyc}: {name}", ""]
        for s in segs:
            assets += self._segment(cyc, s, facts, aov, product, rnd)
        plan.artifact(f"campaign_{cyc}_plan.md", "\n".join(assets).encode())
        plan.step("research", "publish campaign plan", {}, {"artifact": f"campaign_{cyc}_plan.md"}, "segments, messages and channel plan stored as an artifact")
        self.crm.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?)", (f"c{cyc}-plan", cyc, "plan", json.dumps({"segments": segs}), plan.id))

    def _segment(self, cyc: int, s: dict, facts: str, aov: float, product: str, rnd: random.Random) -> list[str]:
        seg = s["segment"]
        case = self.tracer.case(f"cycle{cyc}:{seg}", f"campaign {cyc} · segment {seg}")
        # channel agent: exploit learnings, else explore
        learned = self._learnings(self.scopes["channel"], f"LEARNING segment {seg} best channel angle", case)
        mine = [m for m in learned if (m.get("metadata") or {}).get("segment") == seg or f"[segment {seg}]" in m["memory"]]
        if mine:
            # Thompson-style allocation: send in proportion to each channel's probability of being best
            mix = allocate(mine[0]["memory"])
            ch = max(mix, key=mix.get)
            why = (f"learning {mine[0]['id'][:8]}: allocate by P(best) "
                   + ", ".join(f"{c} {mix[c]:.0%}" for c in sorted(mix, key=lambda c: -mix[c])))
        else:
            mix = {"email": 1 / 3, "sms": 1 / 3, "push": 1 / 3}
            why = f"no learnings for {seg}: test email, SMS and push evenly"
        case.step("channel", "plan channels", {"segment": seg, "learnings": [
            {"id": m["id"], "text": m["memory"], "best_channel": (m.get("metadata") or {}).get("best_channel")} for m in mine]},
            mix, why, kind="retrieval")
        # copy agent: no access to customer data (governed); angles from learnings
        cp = self.scopes["copy"]
        try:
            cp.memory_search(f"first names of {seg} customers", CUST, case)
        except AccessDenied:
            pass  # recorded in the trace as an access denial; copy uses a merge tag instead
        if mine:
            best_angle = (mine[0].get("metadata") or {}).get("best_angle") or DEFAULT[1]
            angles = {best_angle: 0.9, rnd.choice([a for a in ANGLES if a != best_angle]): 0.1}
        else:
            alt = {"new": "discount", "active": "sustainability", "lapsed": "discount", "vip": "exclusivity"}[seg]
            angles = {DEFAULT[1]: 0.5, alt: 0.5}
        brand_rules = self._brand_rules(case)
        offer = "Free shipping and returns" if cyc == 1 else "20% off for 10 days"
        copies = {}
        for ang in angles:
            subj, body = TEMPLATES[ang]
            text = body.format(product=product, fact=facts.split("\n")[-1][:110] if facts else "", offer=offer)
            draft = {"subject": subj.format(product=product, offer=offer), "body": f"Hi {{first_name}}, {text}"}
            worked = "; ".join(m["memory"][:160] for m in mine) or "no results yet"
            c = self.llm.complete(
                COPY_SYSTEM,
                f"Segment: {seg} customers\nAngle: {ang}\nOffer: {offer}\nProduct: {product}\n"
                f"Product facts (knowledge base):\n{facts}\n\nBanned words: {', '.join(brand_rules['banned'])}\n"
                f"Phrases brand QA flagged before: {', '.join(brand_rules['learned']) or 'none'}\n"
                f"What worked last cycle: {worked}",
                lambda: json.dumps(draft), want_json=True, max_tokens=300)
            msg = c.data if isinstance(c.data, dict) and c.data.get("subject") and c.data.get("body") else draft
            msg = {"subject": str(msg["subject"]), "body": str(msg["body"])}
            if "{first_name}" not in msg["body"]:
                msg["body"] = "Hi {first_name}, " + msg["body"]
            msg["model"] = c.model
            bad = [w for w in brand_rules["banned"] if w.lower() in (msg["subject"] + msg["body"]).lower()]
            avoid = [b for b in brand_rules["learned"] if b.lower() in msg["body"].lower()]
            if avoid:  # copy agent already knows this phrase was flagged before
                for w in avoid:
                    msg["body"] = re.sub(w, "fine", msg["body"], flags=re.I)
                case.step("copy", f"write {ang} copy", {"angle": ang, "avoided": avoid}, msg,
                          f"avoided {', '.join(avoid)} (brand learning from QA)")
                bad = []
            else:
                case.step("copy", f"write {ang} copy", {"angle": ang}, msg, f"{ang} angle for {seg}")
            if bad:
                case.step("brand_qa", "brand check", {"rules": brand_rules["banned"]}, {"violations": bad},
                          f"flagged {', '.join(bad)}: banned by brand voice; rewritten", kind="tool")
                for w in bad:
                    msg["body"] = re.sub(w, "fine", msg["body"], flags=re.I)
                if bad[0] in getattr(self, "_flagged", set()):
                    copies[ang] = msg
                    continue
                self._flagged = getattr(self, "_flagged", set()) | {bad[0]}
                self.scopes["brand_qa"].remember(
                    f"BRAND LEARNING — the copy agent used '{bad[0]}' in a {ang} message for {seg}; it is banned by the brand voice. "
                    f"Use concrete product facts instead.", LEARN, case, {"kind": "brand_learning", "phrase": bad[0]})
            copies[ang] = msg
        # per-customer choice from each customer's shared memory (channel agent may read customer context)
        mem = self._customer_memory(self.scopes["channel"], case) if self.personal else {}
        members = [c for c in self.people.values() if c["tier"] == seg]
        why_c = defaultdict(int)
        results = defaultdict(lambda: {"sent": 0, "conv": 0, "unsub": 0})
        rows = []
        for c in members:
            cm = mem.get(c["id"])
            ch = rnd.choices(list(mix), weights=list(mix.values()))[0]
            ang = rnd.choices(list(angles), weights=list(angles.values()))[0]
            if cm and cm["learned"] and cm["learned"][0] != cm["opt_out"]:
                ch, reason = cm["learned"][0], "learned from own history"
                if cm["learned"][1] in copies:
                    ang = cm["learned"][1]
            elif cm and cm["prefers"]:
                ch, reason = cm["prefers"], "stated preference"
            else:
                reason = "segment plan"
            if cm and ch == cm["opt_out"]:
                ch, reason = max((x for x in mix if x != cm["opt_out"]), key=mix.get), "segment plan (opt-out respected)"
            why_c[reason] += 1
            conv, unsub = respond(c, ch, ang, True, rnd)
            k = f"{ch}/{ang}"
            results[k]["sent"] += 1
            results[k]["conv"] += conv
            results[k]["unsub"] += unsub
            rows.append((cyc, c["id"], seg, ch, ang, int(conv), int(unsub), aov if conv else 0.0))
        self.crm.executemany("INSERT INTO sends VALUES(?,?,?,?,?,?,?,?)", rows)
        self._render_assets(cyc, seg, rows, copies, case)
        if self.personal:
            case.step("channel", "choose channel per customer", {"customers": len(members), "datapack": CUST}, dict(why_c),
                      ", ".join(f"{n} by {w}" for w, n in why_c.items()), kind="retrieval")
            self._record_interactions(cyc, rows, mem, case)
        conv = sum(r["conv"] for r in results.values())
        case.step("channel", "send + results", {"audience": len(members)}, dict(results),
                  f"sent {len(members)} messages; {conv} conversions ({conv / max(1, len(members)):.1%})", kind="tool")
        self.crm.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?)",
                         (f"c{cyc}-{seg}", cyc, "segment", json.dumps({"segment": seg, "mix": mix, "angles": angles, "copies": copies,
                                                                       "results": dict(results), "why": why,
                                                                       "per_customer": dict(why_c)}), case.id))
        return [f"## Segment: {seg} ({len(members)} customers)", f"Channel mix: {mix}", f"Angles: {angles}"] + \
               [f"- **{a}** · {m['subject']} — {m['body']}" for a, m in copies.items()] + [""]

    def _render_assets(self, cyc: int, seg: str, rows: list, copies: dict, case) -> None:
        """Channel agent renders the real assets (Jinja2) for two customers per channel/angle sent; brand QA checks them."""
        env, seen, parts, problems = templates(), {}, [f"# Campaign {cyc} assets · {seg}", ""], 0
        for (_, cid, _s, ch, ang, *_rest) in rows:
            if ang not in copies or seen.get((ch, ang), 0) >= 2:
                continue
            seen[(ch, ang)] = seen.get((ch, ang), 0) + 1
            text = render_asset(env, ch, copies[ang], self.people[cid]["first_name"], segment=seg, angle=ang, cycle=cyc)
            bad = asset_problems(ch, text)
            problems += len(bad)
            parts += [f"## {ch} · {ang} · {cid}", "```" + ("html" if ch == "email" else "text"), text, "```"]
            parts += [f"- brand QA: {b}" for b in bad] + [""]
        case.artifact(f"assets_c{cyc}_{seg}.md", "\n".join(parts).encode())
        case.step("brand_qa", "check rendered assets", {"assets": len(seen) * 2}, {"problems": problems},
                  f"{sum(seen.values())} rendered assets (Jinja2) checked against channel rules: {problems} problem(s)", kind="tool")
        self._asset_stats[cyc] = [a + b for a, b in zip(self._asset_stats.get(cyc, [0, 0]), [sum(seen.values()), problems])]

    def _record_interactions(self, cyc: int, rows: list, mem: dict, case) -> None:
        """Write each send and its outcome back into that customer's memory (memory_update)."""
        sc = self.scopes["profile"]
        todo = []
        for (_, cid, _seg, ch, ang, conv, unsub, _rev) in rows:
            cm = mem.get(cid)
            if not cm:
                continue
            res = "unsubscribed" if unsub else "purchased" if conv else "no response"
            head, _, tail = cm["text"].partition(" Learned:")  # keep the learned line at the end
            head = head.rstrip(".") + f"; 2026-11-c{cyc} {ch}/{ang} {res}."
            cm["text"] = head + (f" Learned:{tail}" if tail else "")
            todo.append((cm["memory_id"], cm["text"]))
        with ThreadPoolExecutor(WORKERS if self.meko.mode == "cloud" else 1) as ex:
            list(ex.map(lambda x: sc.update(x[0], x[1], CUST, case), todo))
        case.step("profile", "record interactions", {"cycle": cyc, "customers": len(rows)}, {"updated": len(rows)},
                  f"appended this send and its outcome to {len(rows)} customer memories", kind="memory_write")

    def _learn_customers(self, case) -> int:
        """Per-customer learnings: re-read each customer's history from Meko and record what they respond to."""
        sc = self.scopes["profile"]
        mem = self._customer_memory(sc, case)
        n, todo = 0, []
        for cid, cm in mem.items():
            got = learn_customer(cm["history"])
            if not got or cm["learned"]:
                continue
            ch, an, ev = got
            line = f"responds to {ch}" + (f" with the {an} angle" if an else "") + f" ({ev})"
            text = cm["text"].split(" Learned:")[0] + f" Learned: {line}."
            todo.append((cm["memory_id"], text))
            n += 1
        with ThreadPoolExecutor(WORKERS if self.meko.mode == "cloud" else 1) as ex:
            list(ex.map(lambda x: sc.update(x[0], x[1], CUST, case), todo))
        case.step("profile", "per-customer learnings", {"customers": len(mem)}, {"learned": n},
                  f"{n} customers have a clear individual channel preference in their own history", kind="memory_write")
        return n

    def _brand_rules(self, case) -> dict:
        res = self.scopes["copy"].context_search("banned words brand voice", BRAND, case, limit=6)
        text = " ".join(k.get("chunk_text", "") for k in res["knowledge"])
        line = next((l for l in text.splitlines() if l.strip().lower().startswith("never use")), "")
        banned = re.findall(r'"([^"]+)"', line) or ["unbeatable"]
        learned = [(m.get("metadata") or {}).get("phrase") or re.search(r"used '([^']+)'", m["memory"]).group(1)
                   for m in self._learnings(self.scopes["copy"], "BRAND LEARNING banned phrase flagged", case)
                   if "BRAND LEARNING" in m["memory"]]
        return {"banned": [b for b in banned if b and b != "!!"], "learned": [x for x in learned if x]}

    def do_cycle1(self, _: dict) -> None:
        self._cycle(1)

    def do_cycle2(self, _: dict) -> None:
        self._cycle(2)

    def do_learn1(self, _: dict) -> dict:
        """Analyst: turn cycle-1 results into per-segment learnings."""
        case = self.tracer.case("cycle1:learn", "analyst writes cycle 1 learnings")
        out = []
        for seg in ("new", "active", "lapsed", "vip"):
            rows = self.crm.query("SELECT channel, angle, COUNT(*) AS n, SUM(converted) AS conv FROM sends WHERE cycle=1 AND segment=? "
                                  "GROUP BY channel, angle", (seg,))
            by_ch, by_an = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
            for r in rows:
                by_ch[r["channel"]][0] += r["n"]; by_ch[r["channel"]][1] += r["conv"]
                by_an[r["angle"]][0] += r["n"]; by_an[r["angle"]][1] += r["conv"]
            rate = lambda d: {k: (v[1] / v[0] if v[0] else 0) for k, v in d.items()}  # noqa: E731
            rc, ra = rate(by_ch), rate(by_an)
            # Bayesian test: Beta(1+conversions, 1+misses) per option; a learning needs P(best) >= 95%
            pc, pa = p_best(by_ch, seed=hash_seed(seg, "ch")), p_best(by_an, seed=hash_seed(seg, "an"))
            bc, ba = max(pc, key=pc.get), max(pa, key=pa.get)
            ok_c, ok_a = pc[bc] >= P_BEST, pa[ba] >= P_BEST
            stats = ("by channel " + ", ".join(f"{k} {v:.1%} (n={by_ch[k][0]}, P(best) {pc[k]:.0%})" for k, v in sorted(rc.items(), key=lambda x: -x[1]))
                     + "; by angle " + ", ".join(f"{k} {v:.1%} (n={by_an[k][0]}, P(best) {pa[k]:.0%})" for k, v in sorted(ra.items(), key=lambda x: -x[1])))
            if not (ok_c or ok_a):
                text = (f"LEARNING [segment {seg}] from campaign 1 ({CAMPAIGNS[1][0]}): {stats}. No option is best with "
                        f"{P_BEST:.0%} confidence yet: allocate channels by P(best) and keep testing.")
            else:
                bc = bc if ok_c else DEFAULT[0]
                ba = ba if ok_a else DEFAULT[1]
                text = (f"LEARNING [segment {seg}] from campaign 1 ({CAMPAIGNS[1][0]}): {stats}. "
                        f"Use {bc.upper()} with the {ba} angle for {seg} next time"
                        + ("" if ok_c and ok_a else " (only the " + ("channel" if ok_c else "angle") + " result was conclusive)") + ".")
            mid = self.scopes["analyst"].remember(text, LEARN, case, {"kind": "learning", "segment": seg,
                                                                      "best_channel": bc if ok_c else None,
                                                                      "best_angle": ba if ok_a else None, "campaign": 1,
                                                                      "p_best_channel": pc, "p_best_angle": pa})
            case.step("analyst", f"learning · {seg}", {"rows": rows}, {"memory_id": mid, "text": text},
                      (f"{seg}: {bc} + {ba} worked best" if ok_c or ok_a else f"{seg}: no sure winner; P(best) recorded for allocation"),
                      kind="memory_write")
            out.append(text)
        per = self._learn_customers(case) if self.personal else 0
        self.crm.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?)", ("c1-learn", 1, "learn",
                         json.dumps({"learnings": out, "customer_learnings": per}), case.id))
        return {"learnings": len(out), "customer_learnings": per}

    # -- read side -----------------------------------------------------------------------------
    def metrics(self) -> list[dict]:
        cols = {}
        for cyc in (1, 2):
            r = self.crm.one("SELECT COUNT(*) AS n, SUM(converted) AS conv, SUM(unsub) AS unsub, SUM(revenue) AS rev FROM sends WHERE cycle=?", (cyc,))
            if not r or not r["n"]:
                continue
            decs = [json.loads(d["data"]) for d in self.crm.query("SELECT data FROM decisions WHERE cycle=? AND kind='segment'", (cyc,))]
            tailored = sum(1 for d in decs if max(d["mix"], key=d["mix"].get) != DEFAULT[0] or max(d["angles"], key=d["angles"].get) != DEFAULT[1])
            optv = sum(1 for x in self.crm.query("SELECT customer, channel FROM sends WHERE cycle=?", (cyc,))
                       if x["channel"] == self.people[x["customer"]]["stated"]["opt_out"])
            indiv = sum(sum(v for k, v in d.get("per_customer", {}).items() if k in ("learned from own history", "stated preference"))
                        for d in decs)
            cols[f"Cycle {cyc}"] = {"sent": r["n"], "rate": round((r["conv"] or 0) / r["n"], 3), "conv": r["conv"] or 0,
                                    "unsub": r["unsub"] or 0, "rev": round(r["rev"] or 0, 2), "tailored": tailored,
                                    "optv": optv, "indiv": indiv}
        row = lambda l, k, b=None, u=None: {"label": l, "values": {c: v[k] for c, v in cols.items()}, **({"better": b} if b else {}), **({"unit": u} if u else {})}  # noqa: E731
        return [row("Messages sent", "sent"), row("Conversion rate", "rate", "higher", "%"), row("Conversions", "conv", "higher"),
                row("Unsubscribes", "unsub", "lower"), row("Segments with tailored channel/angle", "tailored", "higher"),
                row("Customers messaged per their own memory", "indiv", "higher"),
                row("Sends on an opted-out channel", "optv", "lower"),
                {"label": "Rendered assets within channel rules", "values": {f"Cycle {c}": f"{v[0] - v[1]}/{v[0]}"
                                                                             for c, v in sorted(self._asset_stats.items())}},
                {"note": "Revenue per cycle is shown per segment in each decision. Conversions come from a hidden response model: "
                         "agents never see customers' true channel/angle preferences, only campaign results."}]

    def items(self) -> list[dict]:
        out = []
        for d in self.crm.query("SELECT * FROM decisions ORDER BY cycle DESC, id"):
            data = json.loads(d["data"])
            if d["kind"] == "segment":
                sent = sum(v["sent"] for v in data["results"].values())
                conv = sum(v["conv"] for v in data["results"].values())
                ch = max(data["mix"], key=data["mix"].get)
                an = max(data["angles"], key=data["angles"].get)
                out.append({"id": d["id"], "title": f"segment {data['segment']}", "subtitle": f"{ch} · {an}",
                            "group": f"C{d['cycle']}", "badge": f"{conv / max(1, sent):.1%} conv", "tone": "good" if d["cycle"] == 2 else "info"})
            else:
                out.append({"id": d["id"], "title": {"plan": "campaign plan", "learn": "analyst learnings"}[d["kind"]],
                            "group": f"C{d['cycle']}", "badge": d["kind"], "tone": "neutral"})
        return out

    def item(self, item_id: str) -> dict:
        d = self.crm.one("SELECT * FROM decisions WHERE id=?", (item_id,))
        if not d:
            return {}
        data = json.loads(d["data"])
        if d["kind"] == "segment":
            rows = [[k, v["sent"], v["conv"], f"{v['conv'] / max(1, v['sent']):.1%}", v["unsub"]] for k, v in sorted(data["results"].items())]
            return {"title": f"Campaign {d['cycle']} · segment {data['segment']}", "summary": data["why"], "case_id": d["case_id"],
                    "badge": f"cycle {d['cycle']}", "tone": "info",
                    "sections": [{"title": "Messages", "kind": "cards", "data": [{"kind": a, "text": f"{m['subject']} — {m['body']}", "tone": "info"} for a, m in data["copies"].items()]},
                                 {"title": "Results by channel/angle", "kind": "table", "data": {"columns": ["channel/angle", "sent", "conv", "rate", "unsub"], "rows": rows}}]}
        if d["kind"] == "learn":
            return {"title": "Cycle 1 learnings", "case_id": d["case_id"], "sections": [{"title": "Written to shared memory", "kind": "list", "data": data["learnings"]}]}
        return {"title": f"Campaign {d['cycle']} plan", "case_id": d["case_id"],
                "sections": [{"title": "Segments (CRM)", "kind": "table", "data": {"columns": ["segment", "customers", "avg spend"],
                                                                                    "rows": [[s["segment"], s["n"], s["avg_spend"]] for s in data["segments"]]}}]}

    def replay(self, item_id: str) -> dict:
        d = self.crm.one("SELECT * FROM decisions WHERE id=?", (item_id,))
        if not d or d["kind"] != "segment":
            return {"error": "replay is for segment decisions"}
        steps = self.tracer.from_meko(d["case_id"])
        ch = next((s for s in steps if s.get("label") == "plan channels"), None)
        if not ch:
            return {"error": "no channel step"}
        orig = max(json.loads(d["data"])["mix"], key=json.loads(d["data"])["mix"].get)
        learned = ch["input"]["learnings"]
        rep = max((m := allocate(learned[0]["text"])), key=m.get) if learned else "test evenly"
        orig = orig if learned else "test evenly"
        return {"source": "meko", "original": orig, "replayed": rep, "reproduced": orig == rep,
                "note": "re-derived the channel choice from the learnings recorded in the trace"}

    def memory_panels(self) -> list[dict]:
        learn = [m for m in self.meko.memory_get_all(LEARN) if trusted(m, {"learning", "brand_learning"}, LEARN_AUTHORS,
                                                                            {"learning": "LEARNING [", "brand_learning": "BRAND LEARNING"})]
        allc = self.meko.memory_get_all(CUST)
        prof = [m for m in allc if m["agent_id"] == "cohort:segmentation"]
        learned = [m for m in allc if CUST_RE.match(m["memory"]) and " Learned:" in m["memory"]]
        cust = (learned or [m for m in allc if CUST_RE.match(m["memory"])])[:3]
        denials = [d for sc in self.scopes.values() for d in sc.denials]
        return [
            {"title": "Campaign learnings", "datapack": LEARN, "cards": [{"kind": "learning", "text": m["memory"], "by": m["agent_id"].split(":")[-1], "tone": "good"} for m in learn],
             "empty": "Run the analyst after cycle 1."},
            {"title": "Customer context (governed)", "datapack": CUST,
             "cards": [{"kind": "segment profile", "text": m["memory"], "tone": "info"} for m in prof] +
                      [{"kind": "customer memory", "text": m["memory"], "tone": "good" if " Learned:" in m["memory"] else "neutral"} for m in cust],
             "empty": "Run campaign 1."},
            {"title": "Access denials (governance)", "datapack": "audit", "cards": [{"kind": "denied", "text": f"{d['agent']} tried to {d['mode']} {d['datapack']}: {d['what']}", "tone": "bad"} for d in denials[-4:]],
             "empty": "No denials yet."},
        ]


def build(settings=None, personal: bool = True) -> Cohort:
    return Cohort(Ctx.build("cohort", settings), personal)
