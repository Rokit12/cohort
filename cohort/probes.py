"""Held-out relevance probes: each asked as the agents ask today (keywords) and as a plain question.
They are never used to choose fixes in the self-learning loop (mekokit/learning.py)."""
from mekokit.learning import Probe

DP = "cohort-brand"
# datapacks whose real agent searches the self-learning loop works through
LEARN_DPS = ['cohort-brand', 'cohort-learnings']
PROBES = [
    Probe('Which words are banned in Ridgeline marketing copy?', 'banned words brand voice', DP, 'cheap|unbeatable|guaranteed'),
    Probe('How long can an SMS be, and what must it include?', 'SMS channel rules length opt-out', DP, '160|STOP'),
    Probe('How must we phrase sustainability claims?', 'sustainability claim certification', DP, 'bluesign'),
    Probe('What must a waterproof claim state?', 'waterproof claim rating', DP, '20,000|mm'),
    Probe('What tone should Ridgeline copy use?', 'tone brand voice', DP, 'plain-spoken|Confident|trail'),
    Probe('What are the product facts for the Trailhead Pro jacket?', 'Trailhead Pro jacket product facts offer brand voice', DP, 'Trailhead'),
    Probe('What is the offer in the Winter Layering sale?', 'Winter Layering sale product facts offer brand voice', DP, 'Winter Layering'),
    Probe('How long can an email subject line be?', 'email subject line length', DP, '50 characters|subject line'),
]
