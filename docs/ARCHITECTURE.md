# Architecture: one door, code-enforced gates, layered execution

## Problem

Several agent harnesses and models run research projects across a laptop, an always-on
mini PC and a GPU box. The human's attention is the scarcest resource in the system,
yet early on it was spent on administrative round-trips:

1. **Completion was self-reported.** Runners returned `completed` with progress text and no files.
2. **Rules lived in prose.** Each review re-read history and rules; a single review could cost
   0.4–1.4 M tokens, most of it not on scientific judgment.
3. **Many doors.** Each project had its own director, advisors and chats, and they disagreed.

## Layers

| Layer | Who | Does | Does not |
|---|---|---|---|
| L0 user | the human | answers decision cards in one inbox | read run logs, check files |
| L1 supervisors | strong-model sessions | audit reported actions, external judgement, corrections, daily brief | dispatch work |
| L2 commander (one per project) | long-running agent | sets direction, preregisters, dispatches, retries, parks lines; reports directional actions | cross a hard gate; ignore a correction |
| L3 execution | cheaper agents on owned machines | compute, emit `result.json` + `SHA256SUMS` | declare themselves done |
| L4 checks (code) | `delivery_check`, gates, ledgers | PASSED/FAILED, gate classification, budget accounting | scientific judgement |

## Hard gates

Defined in `infrastructure/director_state/director_gates.json`. Only five kinds wait for the human:
`lab_experiment`, `spend`, `publish`, `production_change`, `delete_data`. Everything else is decided
by the commander and, where `report: true`, logged for supervisors to audit. **Unknown kinds fail closed.**

## One door

```
_director/
  inbox/<ts>-<project>-<kind>-<id>.json   decision and correction cards, append-only
  answers/<id>.json                       one answer per card
  ledger/runs.jsonl                       delivery verdict per run
  ledger/budget.jsonl                     tokens per run / review
  briefs/<ts>.md                          what the human needs to know or decide
```

Conversations may happen anywhere; a decision lands in the inbox once, and agents only trust the inbox.

## Run loop

```
PREREG(hash) -> runner -> delivery_check -> ledger
                            | PASSED -> commander reads result
                            | FAILED -> retry same run key, next attempt (bounded) -> escalate to commander
```

Only a PASSED run can be cited as evidence. A run submitted without a run directory is `UNCHECKED`.

## BLOCK rule

Audits showed workers abstaining on demands nobody could satisfy (proofs of absence, cloud
read-back, acknowledgements), burning millions of tokens for zero runs. Now a BLOCK is valid only
if `admission.py block` runs a named check that currently fails **and** names an owner who was
notified. Otherwise the agent proceeds with the reversible work and records the risk.
Reviews of one result are capped at two rounds.

## Text budgets

`agent_text_audit.py` treats agent-facing Markdown like code: the boot set has a byte budget,
superseded files are flagged, and prose that calls an open gate closed (or vice versa) fails CI.
New rules go into a check, schema or test first; `AGENTS.md` is capped at 1.5 KB by a test.
