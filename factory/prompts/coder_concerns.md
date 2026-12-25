Review concerns to answer. There is one full review round. After verification, a fresh reviewer may check
eligible claimed fixes of any kind once. Only unresolved correctness or compatibility concerns hold a PR
in draft on CI. This focused check cannot add findings or
start another repair loop. A human reads your answers.
Answer each concern by its number in $answers_file in the repository root (UTF-8, never committed), also when you change nothing: a JSON array of {"concern": <number>, "answer": "fixed" or "declined", "detail": "<fixed: what you changed and how it is tested; declined: why>"}. A concern without a valid answer counts as unanswered. Fix a concern with the smallest change that resolves it and keep the rest of the code as it is. Declining is right for a cosmetic, speculative or out-of-scope concern; give the reason. The same root cause raised twice gets one fix, answered under both numbers.$revert
$concerns
