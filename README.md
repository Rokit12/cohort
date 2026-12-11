# Cohort: campaigns that know the customer

**Theme 4 · Agentic marketing.** A campaign team of six agents over 1,200 synthetic customers (CRM table in SQLite, or YugabyteDB via `DATABASE_URL`) and a brand kit. Two campaign cycles; cycle 2 uses what cycle 1 learned.

**Key tools:** **numpy** (Bayesian estimates of each variant's chance of being best, used to allocate traffic) · **Jinja2** (renders the email, SMS and push messages, checked against channel rules).

**Live demo:** [rokit12.github.io/cohort/](https://rokit12.github.io/cohort/). It's a recorded run on hosted Meko with Claude: click the numbered steps to replay what the agents did, and open any item to see its Meko decision trace. To run it live, follow [Setup](#setup).

## Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Results](#results-offline-local-meko-stand-in)
4. [Retrieval quality and Meko self-learning](#retrieval-quality-and-meko-self-learning)
5. [Live with Claude on hosted Meko](#live-with-claude-on-hosted-meko)
6. [Demo video](#demo-video)
7. [Run](#run)
8. [Setup](#setup)
9. [Bayesian learnings and rendered assets](#bayesian-learnings-and-rendered-assets)
10. [How it's built](#how-its-built)
11. [Models](#models)
12. [What running on hosted Meko taught us](#what-running-on-hosted-meko-taught-us)
13. [Meko plan limits](#meko-plan-limits)
14. [Notes](#notes)

## Overview

![Cohort](docs/screenshots/cohort.png)

| Datapack | Holds | Who may read |
|---|---|---|
| `cohort-customers` | one memory per customer (profile, stated preferences and opt-outs, interaction history, learned preference) + segment profiles | research, segmentation, channel (read); profile agent (write) |
| `cohort-brand` | brand voice, product sheets, research (KB) | research, copy, brand QA |
| `cohort-learnings` | campaign results learnings, brand learnings | research, segmentation, channel, copy, analyst |

**Per-customer shared memory.** At load, the profile agent writes one Meko memory per customer, e.g. `CUSTOMER C-0042 (Lea, tier lapsed, …). Stated preferences: opted out of push. Interaction history: 2026-02 sms/discount clicked; 2026-05 email/newness no response; …`. After every send, the outcome is appended to that customer's memory (`memory_update`). After cycle 1 the profile agent re-reads each history from Meko and adds `Learned: responds to sms with the discount angle (3 of 4 sms touches engaged)` where the evidence is clear. In cycle 2 the channel agent picks each customer's channel from their memory (learned preference, then stated preference, then the segment learning) and never uses an opted-out channel.

Each agent calls Meko as its own user with only the roles it needs ([docs/ACCESS.md](docs/ACCESS.md)); `python -m mekokit.verify_access cohort` passes 21/21 on the local stand-in (not yet verified on hosted Meko, which needs one Meko user per agent). The copy agent is **not** allowed customer data; its attempt to read first names is refused and recorded in the trace, and it uses a `{first_name}` merge tag instead. The analyst writes a learning only when a result is clear at an adequate sample size (otherwise "keep testing"). Brand QA flags a banned word once; the copy agent avoids it afterwards.

## Architecture

```mermaid
flowchart LR
  CRM[CRM export] --> CU[(cohort-customers)]
  BK[Brand kit + products] --> BR[(cohort-brand)]
  ST[Strategist] -->|context_search| LE[(cohort-learnings)]
  ST --> CW[Copy agent<br/>Claude + Jinja2 templates]
  CW -->|brand facts| BR
  CW -.->|denied| CU
  CW --> QA[Brand QA<br/>channel rules]
  QA --> SEND[Email / SMS / push]
  SEND --> RES[Responses]
  RES --> AN[Analyst<br/>numpy Beta P best]
  AN -->|learnings| LE
  AN -->|per-customer memory| CU
  SL[Meko self-learning] -.->|weak searches → context notes| LE & BR
```

Solid arrows are what agents read and write in Meko; dotted ones are traces and the self-learning loop.

## Results (offline, local Meko stand-in)

| | Cycle 1 | Cycle 2 | Cycle 2, segment-level only |
|---|---:|---:|---:|
| Messages | 1,200 | 1,200 | 1,200 |
| Conversion | 10.6% | **20.7%** | 16.7% |
| Unsubscribes | 16 | 3 | 30 |
| Customers messaged per their own memory | 170 | 589 | 0 |
| Sends on an opted-out channel | 0 | 0 | 34 |

503 customers got an individual learned preference after cycle 1. "Segment-level only" is the earlier design (segment learnings, no per-customer memory), run with `build(personal=False)`. An earlier live run of that segment-level design on hosted Meko matched its offline numbers (9.4% → 17.3%). **Live on hosted Meko, per-customer version** (Standard tier, Nov 28, 2026, [log](docs/live/cohort-live-2026-11-28.log)): **identical to offline**. Conversion went from 10.6% to 20.7%, unsubscribes from 16 to 3, and 589 customers in cycle 2 were messaged on their own memory (503 with a learned individual preference). No send went to an opted-out channel, and the copy agent's 4 attempts to read customer data were denied. It took 58 minutes: 1,200 customer memories, about 2,400 updates and four full reads of the customer datapack, written 4 at a time. Two earlier attempts stopped on a `502` and a dropped connection; the client now retries those.

Responses come from a hidden model of what each segment prefers; agents only see results. Assets (segments, messages, channel plan) are stored as a campaign-plan artifact with traces.

## Retrieval quality and Meko self-learning

Every repo ships `mekokit/learning.py`, which uses Meko's self-learning tools on the hosted service. It runs in five steps:

1. `selflearning_query_log` lists the agents' searches that Meko rated low or mid.
2. For each one, Claude checks whether any stored memory or knowledge document answers it.
3. If one does, the loop adds a `CONTEXT NOTE` memory that pairs the question with that answer word for word.
4. `selflearning_verify` asks Meko to replay the original search and say whether its score went up.
5. Eight held-out probes (`cohort/probes.py`) score retrieval before and after, with hit@1, hit@3 and MRR. If those probes get worse, the loop deletes its own notes.

Run on hosted Meko, 2026-12-04 ([json](docs/live/selflearning-cloud-2026-12-04.json)):

| Probes (held out) | hit@1 | hit@3 | MRR |
|---|---:|---:|---:|
| Before · as agents ask today | 100% | 100% | 1.00 |
| Before · as a plain question | 88% | 100% | 0.94 |
| After loop · as agents ask today | 100% | 100% | 1.00 |
| After loop · as a plain question | 88% | 100% | 0.94 |

| Datapack (Meko's replay of real agent searches) | Weak searches | Note added | Score up | Mean score gain | Band up | Reached high |
|---|---:|---:|---:|---:|---:|---:|
| cohort-brand | 3 | 3 | 3 | +0.76 | 3 | 2 |
| cohort-learnings | 6 | 4 | 1 | +0.02 | 0 | 0 |

On brand searches, notes lifted Meko's replay scores by +0.76 on average, and 2 searches reached high. However, the held-out probes got worse with the notes in place, so the loop removed all 7 notes, as it is designed to do. The figures after the loop are therefore the same as before.

Run it yourself: `MEKO_MODE=cloud python -m mekokit.learning cohort`. Use `--seed` for the local stand-in.

## Live with Claude on hosted Meko

Nov 29, 2026: hosted Meko (Standard tier) plus `claude-sonnet-5-5`, every model call real (0 fallbacks), [log](docs/live/cohort-live-claude-2026-11-29.log).

Identical campaign results (conversion 10.6% → 20.7%, unsubscribes 16 → 3, 589 customers messaged on their own memory, 0 sends on opted-out channels, 4 denied customer-data reads by the copy agent). The 16 campaign messages are now written by the model from the brand rules, product facts and learnings, and brand QA found no banned words in them. The simulated customers respond to channel and angle, not wording, so better copy doesn't change conversion here.

**Dec 1 rerun with Bayesian allocation and Jinja2 assets** ([log](docs/live/cohort-live-claude-2026-12-01.log)): conversion 10.6% → **19.9%**, unsubscribes 16 → 3, all 4 segments tailored, 589 customers messaged on their own memory, 0 sends on opted-out channels. Brand QA flagged 24 of 95 rendered assets, a real bug the deterministic copy never triggered: the model sometimes put the `{first_name}` merge tag in the *subject*, and the email heading and push templates only filled it in the body. Fixed, with a test; rerun with the real model (local Meko stand-in, [log](docs/live/cohort-claude-local-2026-12-01.log)): **95/95 assets within channel rules**, same conversion.

## Demo video
[docs/demo/cohort.mp4](docs/demo/cohort.mp4): narrated, captioned walk-through of every step (captions also in [cohort.srt](docs/demo/cohort.srt)). It is recorded from the dashboard on the local Meko stand-in, so anyone can regenerate it, and ends on the numbers from the live run on hosted Meko with Claude.
```bash
python scripts/demo_video.py          # add --live to record against hosted Meko and the model
```
Narration is in `docs/demo/narration.json`. The voice is Piper (`pip install piper-tts`, set `PIPER_VOICE` to an .onnx voice), or espeak-ng if Piper is not installed. Needs ffmpeg and playwright's Chromium.

Shot list for a longer hand-recorded version:
Governed datapacks → cycle 1 (open a segment: even test split, access denial, brand QA catch) → analyst learnings (sample sizes shown) → cycle 2 (lapsed customers move to SMS with the reason cited) → scoreboard.

## Run
```bash
uvicorn cohort.server:app --port 8004     # or: python -m cohort.headless
```

To record a run as a static demo page (this is how the live demo was made):

```bash
MEKO_MODE=cloud python -m mekokit.snapshot cohort load cycle1 learn1 cycle2 --sleep-before cycle2 --out demo-site
```

## Setup

```bash
pip install -r requirements.txt
python -m pytest -q                              # no keys needed
uvicorn cohort.server:app --port 8004         # dashboard at http://localhost:8004
python -m cohort.headless                        # or headless, printing the metrics
```

Open the dashboard, press the numbered steps left to right, then click any item. The timeline shows every agent step (retrievals, memory writes, access denials, tool calls) with timing and tokens. **Replay from Meko trace** re-runs the decision from the trace stored in Meko, and **Raw Meko trace** shows `conversation_get`.

**Connect real Meko.** `cp .env.example .env` and set `MEKO_API_KEY` (from your Meko account → API keys). The app then uses hosted Meko and creates its datapacks on first use. `ANTHROPIC_API_KEY` is optional: with it, agents that write text use Claude and real token usage is recorded. `DATABASE_URL` (YugabyteDB/Postgres, see `docker-compose.yml`) is optional for the app's own tables; SQLite otherwise. On a Free-tier account that can't create more datapacks, map them onto an existing one: `MEKO_DATAPACK_MAP="*=meko_default_datapack"`.

## Bayesian learnings and rendered assets

**The analyst decides with Bayesian statistics.** It used a hand-tuned rule (40+ sends, 5+ conversions, a 1.4× lead). Now each channel and angle gets a Beta(1+conversions, 1+misses) posterior, and the analyst estimates each option's probability of being best by sampling (numpy, as Thompson-sampling bandits do). An option becomes a firm "use X" learning only at P(best) ≥ 95%. Every segment's learning records those probabilities, and the channel agent splits cycle-2 sends in proportion to them (Thompson-style allocation, at least 5% per channel). A likely winner gets most sends; the others keep being tested.

| Cycle 2 | Old hand-tuned rule | Strict 95% test only | Bayesian allocation (now) |
|---|---:|---:|---:|
| Conversion | 20.7% | 17.3% | **19.9%** |
| Segments with a tailored plan | 4 | 2 | **4** |

The Bayesian version gives up 0.8 points against the old rule, the cost of continuing to test channels the hand-tuned rule had already dropped. In exchange, no learning claims more certainty than the data supports. Replays reproduce the allocation exactly from the trace.

**Channel assets are rendered with Jinja2** ([cohort/templates](cohort/templates)). The copy agent writes one message per angle with no customer data. At send time the channel agent renders it for each channel and customer: an HTML email with an unsubscribe footer (autoescaped), an SMS of at most 160 characters ending "Reply STOP to opt out", and a push of at most 110 characters. Brand QA checks every rendered asset against those rules: 95/95 pass. Two rendered examples per channel and angle are saved to Meko as `assets_c<cycle>_<segment>.md`.

KMeans segmentation was considered and left out: the four tiers come from the CRM and campaigns are planned per tier, so clusters would add segments nothing acts on.

## How it's built

```
cohort/        the agents, data, app, dashboard server, headless runner, tests
mekokit/       the Meko layer: MCP client, typed Meko client, local stand-in with Meko's tool surface (tests and keyless
               runs), per-agent datapack scopes and roles, decision traces (one Meko conversation per decision),
               knowledge seeding, plain-English explanations, Postgres in the datapack (AMP), token accounting, dashboard
tests/         tests for mekokit
scripts/       screenshots.py: runs the dashboard and captures docs/screenshots/cohort.png
```

Offline runs use `mekokit`'s local stand-in, which implements Meko's tool names and the response shapes verified on hosted Meko. Live runs use the same code against `https://mcp.mekodata.ai/mcp` (logs in [docs/live](docs/live)).

## Models

With `ANTHROPIC_API_KEY` set, agents call Claude (`claude-sonnet-5-5` by default; set `LLM_MODEL` to change it). Here the model writes each campaign message from the brand rules, product facts and last cycle's learnings; it has no customer data. What stays deterministic, so results are auditable and replayable: segmentation, channel and angle choice, the per-customer memory logic, and the brand-QA check that flags banned words in the model's copy.

Without a key, each model call is replaced by deterministic text built from the same retrieved context, and tokens are estimated from the exact prompt. Every run with a key ends with a line like `llm: claude-sonnet-5-5 · 96 model calls · 0 fallbacks`. Any call that failed is counted as a fallback and its error is shown, never hidden. Extended thinking is off for these short, structured turns (`LLM_THINKING=1` turns it on).

## What running on hosted Meko taught us

All of these are handled in `mekokit` and pinned by tests against the local stand-in:

1. **Stored turns become memories.** Meko auto-extracts memories from conversation turns, and memory search spans every agent in a datapack. Traces therefore live in a separate `cohort-traces` datapack, and evidence only counts if it carries our metadata `kind`, or comes from one of our agents and *starts with* our header (extracted text can quote headers).
2. **`context_search`'s knowledge bucket came back empty for promoted knowledge**, while `knowledgebase_search` found it; the client falls back automatically and labels it. Hosted KB search also trims results relative to the best match, so agents query per concern.
3. **Document upload never indexed** (S3 upload accepted, document stayed `awaiting_upload`), while `memory_promote` makes content searchable immediately, so knowledge is seeded via promote.
4. **Response shapes differ by tool**: `memory_add` takes metadata as a JSON string; `memory_get_all` returns `memories` / `promoted_memories` with `data` and no metadata; tool results can be JSON text inside `structuredContent`; `conversation_get` returns JSON already parsed.
5. **Eventual consistency**: new conversations can 404 for seconds; new memories take seconds to become searchable. Writes retry with backoff; agents keep a write-through view of their own recent writes.
6. **`memory_delete_all` removes ~1 row per call**, so reset deletes by id in parallel.
7. **`conversation_add_message` is accepted asynchronously**: a trace read right after writing can miss the last messages (an audit read 7 s after billing found 0 of 5 denials; re-read later, 5 of 5). `from_meko` now waits until Meko holds every step that was written.
8. **Each API key is rate-limited.** Eight apps running at once got `PAT_RATE_LIMITED` ("retry after 60s"). The client now waits the time Meko asks for and retries.
9. **`context_search` only searches the current conversation.** Its conversation bucket came back empty for earlier sessions that were stored in the same datapack. Recalling past conversations now lists the datapack's conversations and reads them (`recall_conversations`). Meko does extract memories from those turns automatically, and memory search finds them.
10. **Long write runs meet gateway errors.** Writing about 3,600 customer-memory updates hit a `502 Bad Gateway` once and a dropped connection once. The client now retries those for calls that are safe to repeat (searches, reads, updates), but not for adds, where a retry could create a duplicate.

## Meko plan limits

The live runs of Nov 28, 2026 used the **Standard** tier (50 datapacks, 10,000 conversations, 30,000 memory adds; mekodata.ai/pricing). The notes below are from the Free tier, where development started.


Free accounts can create 10 datapacks **over the account's lifetime** (deleting datapacks does not free slots: measured) and get 1,000 lifetime calls each for `conversation_add_message`, `context_search`, `memory_search` and `knowledgebase_search` (Meko docs). Traces are therefore written as **one Meko message per decision** containing every step (set `MEKO_TRACE_MODE=step` for one message per step). One full live pass of all eight apps needs about 18 datapacks and ~460 trace messages, ~345 `context_search`, ~250 `memory_search` calls. Before recording all eight live, upgrade to Standard or ask Yugabyte (Discord) for hackathon credits; or use `MEKO_DATAPACK_MAP="*=<existing datapack>"` to run apps inside one existing datapack (at the cost of server-side separation and some retrieval quality).

## Notes

- All data is synthetic. Any ground-truth labels are used only for scoring; agents never see them.
- Without an LLM key, agents are deterministic: they build the real prompts, retrieve from Meko and follow its context, but generation is rule- or template-based, and tokens are estimated from the exact prompts. The effect of shared context is measured the same way with or without a model.
- Access separation is enforced twice: by the app's scopes, and by Meko roles once each agent has its own Meko user and key ([docs/ACCESS.md](docs/ACCESS.md)). Meko-side enforcement is verified on the local stand-in's role model; on hosted Meko it needs one invited user per agent.
