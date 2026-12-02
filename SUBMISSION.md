# Cohort · ContextCon submission

**Theme:** Theme 4 · Agentic marketing
**One line:** Every agent on the campaign team works from the same governed customer context.
**Repository:** https://github.com/<your-account>/cohort
**Demo video:** [docs/demo/cohort.mp4](docs/demo/cohort.mp4)

## Problem
Strategy, copy, QA and analytics agents each work from partial customer data, and learnings from one campaign are lost before the next.

## Solution
CRM and brand kit load into three governed datapacks. The copy agent writes per-segment email, SMS and push from Jinja templates; brand QA checks channel rules. The analyst writes learnings with Bayesian P(best) per variant, and campaign 2 allocates traffic by those probabilities. The copy agent is denied direct customer-data reads.

## How it uses Meko
3 datapacks with separate access, per-customer memories, shared learnings, conversations per decision.

## Third-party tools
numpy (Beta posteriors, Thompson-style allocation), Jinja2 (asset templates), Claude for copy; Anthropic Claude (`claude-sonnet-5-5`), FastAPI dashboard, Playwright, Piper TTS + ffmpeg (demo video).

## Results
- Live with Claude: conversion 10.6% → 19.9%; unsubscribes 16 → 3; all 4 segments tailored
- Brand QA caught a real merge-tag bug in the model's subjects; after the fix 95/95 assets pass
- 0 sends on opted-out channels; 4 denied customer-data reads

Logs for every live run are in `docs/live/`. The dashboard and tests also run fully offline on a local Meko stand-in.

## Run it
```bash
pip install -r requirements.txt && cp .env.example .env   # add MEKO_API_KEY, ANTHROPIC_API_KEY
uvicorn cohort.server:app --port 8000                      # or: python -m cohort.headless
```

## Known limits
Customer responses are simulated.
