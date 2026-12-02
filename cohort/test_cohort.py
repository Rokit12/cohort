import json

import pytest

from mekokit import Settings

from .app import BRAND, CUST, LEARN, build


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    s = Settings()
    s.meko_mode, s.meko_api_key, s.anthropic_api_key, s.data_dir = "local", "", "", str(tmp_path_factory.mktemp("co"))
    a = build(s)
    for step in ("load", "cycle1", "learn1", "cycle2"):
        a.run(step)
    return a


def vals(app, label):
    return next(m["values"] for m in app.metrics() if m.get("label") == label)


def test_cycle2_uses_cycle1_learnings(app):
    assert vals(app, "Conversion rate")["Cycle 2"] > vals(app, "Conversion rate")["Cycle 1"] * 1.3
    assert vals(app, "Segments with tailored channel/angle")["Cycle 2"] >= 3
    d = json.loads(app.crm.one("SELECT data FROM decisions WHERE id='c2-lapsed'")["data"])
    assert d["why"].startswith("learning") and max(d["mix"], key=d["mix"].get) == "sms"


def test_governance_copy_agent_cannot_read_customers(app):
    denials = app.scopes["copy"].denials
    assert denials and all(d["datapack"] == CUST for d in denials)
    assert CUST not in app.scopes["copy"].read and {BRAND, LEARN} <= app.scopes["copy"].read


def test_brand_learning_shared_across_cycles(app):
    c1 = json.loads(app.crm.one("SELECT data FROM decisions WHERE id='c1-vip'")["data"])
    c2 = [json.loads(r["data"]) for r in app.crm.query("SELECT data FROM decisions WHERE cycle=2 AND kind='segment'")]
    assert all("unbeatable" not in m["body"].lower() for d in c2 for m in d["copies"].values())


def test_assets_have_traces_and_artifact(app):
    plan = app.crm.one("SELECT case_id FROM decisions WHERE id='c2-plan'")
    assert app.tracer.artifacts(plan["case_id"])
    r = app.replay("c2-lapsed")
    assert r["source"] == "meko" and r["reproduced"]


def test_per_customer_memory_drives_cycle2(app):
    from .app import parse_customer
    mems = [m for m in app.meko.memory_get_all(CUST) if m["memory"].startswith("CUSTOMER ")]
    assert len(mems) == 1200
    one = parse_customer(next(m["memory"] for m in mems if " Learned:" in m["memory"]))
    assert one["learned"] and any(h["month"].endswith("-c1") for h in one["history"])  # cycle-1 send recorded
    assert vals(app, "Customers messaged per their own memory")["Cycle 2"] > vals(app, "Customers messaged per their own memory")["Cycle 1"]
    assert vals(app, "Sends on an opted-out channel") == {"Cycle 1": 0, "Cycle 2": 0}


def test_per_customer_beats_segment_only(app, tmp_path):
    s = Settings()
    s.meko_mode, s.meko_api_key, s.anthropic_api_key, s.data_dir = "local", "", "", str(tmp_path)
    seg = build(s, personal=False)
    for step in ("load", "cycle1", "learn1", "cycle2"):
        seg.run(step)
    assert vals(app, "Conversion rate")["Cycle 2"] > vals(seg, "Conversion rate")["Cycle 2"]
    assert vals(seg, "Sends on an opted-out channel")["Cycle 2"] > 0


def test_rendered_assets_fill_merge_tags_everywhere():
    from .app import asset_problems, render_asset, templates
    env = templates()
    msg = {"subject": "{first_name}, your trail kit is waiting", "body": "Hi {first_name}, the Ridgeline 2P is back. " * 6}
    for ch in ("email", "sms", "push"):
        text = render_asset(env, ch, msg, "Lea", segment="lapsed", angle="discount", cycle=2)
        assert asset_problems(ch, text) == [] and "Lea" in text
