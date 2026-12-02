"""python -m cohort.headless"""
import time as _time

from .app import build

if __name__ == "__main__":
    app = build()
    print("meko:", app.meko.mode)
    app.reset(); app.tracer.reset()
    for s in ("load", "cycle1", "learn1", "cycle2"):
        if s == "cycle2" and app.meko.mode == "cloud":
            _time.sleep(15)  # hosted Meko's search index lag: let the last learnings become searchable
        print(s, app.run(s) or "ok", flush=True)
    for m in app.metrics():
        print(m.get("label") or m["note"], m.get("values", ""))
    for p in app.memory_panels():
        print(p["title"], len(p["cards"]))
