# AI Research Agent Infrastructure

A small, standard-library-only control plane for running **autonomous AI research agents**
(several LLM harnesses, several machines) without trusting the agents' own word.

It comes from a private workspace where agent "commanders" run multi-week research projects
mostly on their own. The recurring failures were not about intelligence:

- runs that reported `completed` but produced no artifact;
- rules written as prose that every agent re-read (and re-interpreted) on every turn;
- agents that **blocked** on things nobody could check ("prove there is no concurrent run");
- no idea what a useful result actually cost in tokens.

So the rule here is: **judgment goes to strong models, checking goes to code, execution goes to cheap models.**

| Module | What it enforces |
|---|---|
| [`delivery_check.py`](infrastructure/delivery_check.py) | A run is PASSED only if `result.json` + `SHA256SUMS` exist and hash-match. Self-reported "done" is never evidence. |
| [`director.py`](infrastructure/director.py) | Single-door control plane: append-only decision cards, answers, run ledger, token budget ledger, daily brief, supervisor corrections. |
| [`director_gates.json`](infrastructure/director_state/director_gates.json) | The only hard human gates (lab work, spend, publish, production change, delete data). Unknown action kinds fail closed. |
| [`admission.py`](infrastructure/admission.py) | Verdicts an agent obeys instead of re-deriving rules from text: gate checks, canonical run keys, retries, and *a BLOCK is valid only if a runnable check fails and a named owner was notified.* |
| [`agent_text_audit.py`](infrastructure/agent_text_audit.py) | Lints agent-facing Markdown: boot-set byte budgets, superseded files, prose that contradicts the machine-readable gate state. |
| [`stage_cost.py`](infrastructure/stage_cost.py) | Tokens per accepted stage, from heterogeneous run receipts (reports meter coverage, so a lower bound is labelled as one). |
| [`task_runtime.py`](infrastructure/task_runtime.py), [`macmini/run_job.py`](infrastructure/macmini/run_job.py) | Finite task protocol: atomic status files, process-group timeouts, success only from a matching result JSON. |
| [`safety_audit.py`](infrastructure/safety_audit.py), [`check_large_files.py`](infrastructure/check_large_files.py), [`data_manifest.py`](infrastructure/data_manifest.py), [`backup_manifest.py`](infrastructure/backup_manifest.py) | Secret-pattern scan that never prints matches; size guard; sha256 manifests so git can reference data it does not hold. |

Design notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Run the tests

```bash
python -m unittest discover -s infrastructure -t .
```

Python 3.11+, no dependencies.

## About this repository

This is an automatically published, sanitized mirror of the infrastructure part of a private
research workspace. Research projects, data, lab gates and machine details are not included;
project names in tests are replaced by `project-a`, `project-b`, `project-c`, and the per-project
gate file is a synthetic example. Each update is gated by a privacy scan, gitleaks and the test
suite before it is pushed. Issues are welcome; pull requests are read but changes are made upstream.

---

**中文简介**：这是一个让多个 AI 科研 agent 自主跑长期项目、又不靠"模型自述"的轻量控制层：交付用哈希判定、
人工关卡写在 JSON 里（未知动作一律拦下）、BLOCK 必须附可运行检查和负责人、提示词散文有字节预算和矛盾检查、
按"每个被接受阶段的 token"计成本。本仓库由私有工作区自动脱敏同步，不含任何科研项目内容与数据。

License: MIT
