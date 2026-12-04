# cohort: retrieval quality and Meko self-learning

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

The held-out probes got worse, so the loop's notes were removed again: {'cohort-brand': 3, 'cohort-learnings': 4}.
