# Agent rules (only what code cannot check)

Checked by code, not by reading: delivery (`result.json` + `SHA256SUMS`, delivery_check), user gates
(`infrastructure/director_state/director_gates.json`, `infrastructure/admission.py`), secrets
(`safety_audit.py`), doc budgets (`agent_text_audit.py`, tests). Run `python3 -m unittest discover -s infrastructure -t .`

Judgment that stays with you:
1. Synced storage holds the project record; git holds reviewed code; the agent runner holds runtime state and secrets. Never copy one into another.
2. One machine is the main writer for project files; avoid editing the same file from two devices.
3. A new rule goes into a check, schema or test first. Add prose here only if no check can express it.
4. Ask the user before deploying, deleting data, spending, or publishing.
