#!/usr/bin/env python3
"""Tokens per accepted stage, measured from run receipts (stdlib only).

Reads every ``_runs/*.json`` receipt of a project, finds the token meters in
it and classifies the stage outcome, then reports

    tokens per accepted stage = all metered tokens in the window
                                / stages whose outcome is accepted or clean_fail

Every token spent counts in the numerator, including failed, blocked and
no-delivery attempts: that is the cost of getting the accepted stages.
A clean FAIL of a preregistered test counts as useful output (PRJB RULES §7).

Receipts today use about twenty different token layouts, and many record no
tokens at all. This script reads them defensively and reports coverage, so the
number is never shown without how much of the spend it actually saw. Receipts
that carry the canonical block below are read exactly and need no heuristics::

    "stage_outcome": "accepted" | "clean_fail" | "revise" | "no_delivery"
                     | "engineering_fail" | "blocked" | "delivered_unreviewed",
    "usage_v1": {"input_tokens": 0, "cache_read_tokens": 0,
                 "output_tokens": 0, "complete": true}

``input_tokens`` excludes cache reads. ``complete`` is false when some child or
session in the stage was not metered.

Usage::

    python3 stage_cost.py /path/to/project-b/_runs --since 2026-12-04 --track T
    python3 stage_cost.py /path/to/project-b/_runs --json
    python3 stage_cost.py /path/to/project-b/_runs --budget-jsonl out.jsonl --project project-b
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

ACCEPTED, CLEAN_FAIL = 'accepted', 'clean_fail'
USEFUL = {ACCEPTED, CLEAN_FAIL}
OUTCOMES = {ACCEPTED, CLEAN_FAIL, 'revise', 'no_delivery', 'engineering_fail',
            'blocked', 'delivered_unreviewed', 'unknown'}

# Fields that name a stage outcome, checked in this order at the top level and
# then one level down (e.g. ``five_states.execution``).
_OUTCOME_KEYS = ('stage_outcome', 'status', 'verdict', 'result', 'outcome', 'decision',
                 'execution')

# Each outcome text gets the first rule it matches; across several texts the
# most severe outcome (earliest rule) wins. Order matters: "PASS_CANDIDATE" is not a pass,
# "FAILED" is an engineering failure while a bare "FAIL" is a clean verdict.
_RULES = [
    ('no_delivery', r'NODELIVERY|NO_DELIVERY'),
    ('engineering_fail', r'FAILED|TIMEOUT|ERROR|CRASH'),
    ('blocked', r'BLOCKED|NOT_ADMITTED|(?<![A-Z])HOLD|STOPPED|NOT_STARTED|ADMINISTRATIVE'),
    ('revise', r'CORRECT|PENDING|AWAITING|CANDIDATE|DRAFT|INCONCLUSIVE|PARTIAL|'
               r'UNASSESSABLE|QUALIFIED'),
    (CLEAN_FAIL, r'\bFAIL\b|^FAIL|KILL|DEMOTE|REFUTED|NOT_SUPPORTED'),
    (ACCEPTED, r'PASS|APPROVE|VERIFIED|ACCEPTED|\bDONE\b'),
    ('delivered_unreviewed', r'COMPLETE|SUCCESS'),
]

_IN_FRESH = ('input_tokens_uncached', 'uncached_input_tokens', 'input_tokens')
_IN_TOTAL = ('input_tokens_including_cache', 'input_tokens_including_cache_reads')
_CACHE = ('cache_read_tokens', 'cached_input_tokens')
_OUT = ('output_tokens',)
_FLAT = re.compile(r'^(?P<role>[a-z_]+?)_(?P<kind>input|output)_tokens$')
_SKIP_PATH = re.compile(r'cumulative|snapshot|cap\b|_cap', re.I)
_STAMP = re.compile(r'(20\d{6})')
_TRACK = re.compile(r'-(T\d+)-')
_STAGE = re.compile(r'__s(\d+)__a(\d+)')


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def _block(d):
    """(fresh_in, cache_read, out) from one dict, or None if it meters nothing."""
    fresh = next((_num(d[k]) for k in _IN_FRESH if _num(d.get(k)) is not None), None)
    cache = next((_num(d[k]) for k in _CACHE if _num(d.get(k)) is not None), 0)
    total = next((_num(d[k]) for k in _IN_TOTAL if _num(d.get(k)) is not None), None)
    out = next((_num(d[k]) for k in _OUT if _num(d.get(k)) is not None), None)
    if fresh is None and total is not None:
        fresh = max(total - cache, 0)
    if fresh is None and out is None:
        return None
    return (int(fresh or 0), int(cache or 0), int(out or 0))


def _flat_blocks(d):
    """``reviewer_input_tokens`` / ``reviewer_output_tokens`` style pairs."""
    roles = {}
    for k, v in d.items():
        m = _FLAT.match(k)
        if m and _num(v) is not None and m.group('role') not in ('cache', 'input'):
            roles.setdefault(m.group('role'), {})[m.group('kind')] = int(v)
    return {r: (x.get('input', 0), 0, x.get('output', 0)) for r, x in roles.items()}


def find_meters(obj, path=''):
    """All token meters in a receipt as {path: (fresh_in, cache_read, out)}."""
    found = {}
    if isinstance(obj, dict):
        if not _SKIP_PATH.search(path):
            b = _block(obj)
            if b is not None:
                found[path or '.'] = b
            for role, fb in _flat_blocks(obj).items():
                found[f'{path}.{role}' if path else role] = fb
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                found.update(find_meters(v, f'{path}.{k}' if path else k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.update(find_meters(v, f'{path}[{i}]'))
    return found


def dedupe_meters(meters):
    """Drop repeats of one meter and parts already summed by a ``*total*`` meter."""
    totals = {p: b for p, b in meters.items() if 'total' in p.rsplit('.', 1)[-1].lower()}
    kept = {}
    for p, b in sorted(meters.items(), key=lambda x: (x[0].count('.'), x[0])):
        if any(p != tp and p.startswith(tp.rsplit('.', 1)[0] + '.') and 'total' not in p.lower()
               for tp in totals):
            continue  # a sibling *total* meter already includes it
        if b in kept.values():
            continue  # same numbers recorded twice under two names
        kept[p] = b
    return kept


def classify(receipt, name=''):
    """(outcome, source) where source is 'explicit' or 'heuristic'."""
    if isinstance(receipt, dict) and receipt.get('stage_outcome') in OUTCOMES:
        return receipt['stage_outcome'], 'explicit'
    if 'NODELIVERY' in name.upper():
        return 'no_delivery', 'heuristic'
    texts = []
    if isinstance(receipt, dict):
        for k in _OUTCOME_KEYS:
            if isinstance(receipt.get(k), str):
                texts.append(receipt[k])
        if not texts:
            for v in receipt.values():
                if isinstance(v, dict):
                    for k in _OUTCOME_KEYS:
                        x = v.get(k)
                        if isinstance(x, dict):
                            x = x.get('status') or x.get('verdict')
                        if isinstance(x, str):
                            texts.append(x)
                    if texts:
                        break
    ranks = []
    for text in texts:
        up = text.upper().replace(' ', '_')
        for rank, (outcome, pattern) in enumerate(_RULES):
            if re.search(pattern, up):
                ranks.append(rank)
                break
    return (_RULES[min(ranks)][0] if ranks else 'unknown'), 'heuristic'


def read_receipt(path):
    name = Path(path).stem
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return dict(name=name, error=str(exc), outcome='unknown', source='unreadable',
                    meters={}, tokens=None, complete=None, date=None, track=None,
                    stage=None, attempt=None, logical_key=name)
    outcome, source = classify(data, name)
    explicit = data.get('usage_v1') if isinstance(data, dict) else None
    if isinstance(explicit, dict) and _block(explicit) is not None:
        meters = {'usage_v1': _block(explicit)}
        complete = bool(explicit.get('complete', True))
    else:
        meters = dedupe_meters(find_meters(data))
        complete = None
    tokens = None
    if meters:
        tokens = tuple(sum(b[i] for b in meters.values()) for i in range(3))
    stamp = _STAMP.search(name)
    track = _TRACK.search(name)
    stage = _STAGE.search(name)
    logical = _STAGE.split(name)[0] if stage else re.sub(r'(__a\d+|-NODELIVERY|__verify)$', '', name)
    return dict(name=name, date=stamp.group(1) if stamp else None,
                track=track.group(1) if track else None,
                stage=int(stage.group(1)) if stage else None,
                attempt=int(stage.group(2)) if stage else None,
                logical_key=logical, outcome=outcome, source=source,
                meters=meters, tokens=tokens, complete=complete)


def drop_carried(receipts):
    """A meter copied into a later receipt (e.g. author tokens quoted by the
    reviewer) is counted once, in the earliest receipt that holds it."""
    seen = set()
    for r in sorted(receipts, key=lambda r: (r['date'] or '', r['name'])):
        fresh = {}
        for p, b in r['meters'].items():
            sig = b if b[0] + b[2] >= 1000 else None
            if sig is not None and sig in seen:
                continue
            if sig is not None:
                seen.add(sig)
            fresh[p] = b
        r['carried'] = len(r['meters']) - len(fresh)
        r['meters'] = fresh
        r['tokens'] = tuple(sum(b[i] for b in fresh.values()) for i in range(3)) if fresh else None
    return receipts


def scan(runs_dir, since=None, track=None):
    rs = [read_receipt(p) for p in sorted(Path(runs_dir).glob('*.json'))]
    if since:
        cut = since.replace('-', '')
        rs = [r for r in rs if r['date'] and r['date'] >= cut]
    if track:
        rs = [r for r in rs if r['track'] and (track == 'T' or r['track'] == track)]
    return drop_carried(rs)


def summarize(receipts):
    def agg(rs):
        metered = [r for r in rs if r['tokens']]
        fi = sum(r['tokens'][0] for r in metered)
        cr = sum(r['tokens'][1] for r in metered)
        out = sum(r['tokens'][2] for r in metered)
        useful = [r for r in rs if r['outcome'] in USEFUL]
        n = len(useful)
        return dict(receipts=len(rs), metered=len(metered),
                    coverage=round(len(metered) / len(rs), 3) if rs else 0.0,
                    accepted=sum(r['outcome'] == ACCEPTED for r in rs),
                    clean_fail=sum(r['outcome'] == CLEAN_FAIL for r in rs),
                    useful_metered=sum(1 for r in useful if r['tokens']),
                    fresh_input=fi, cache_read=cr, output=out,
                    tokens_per_useful_stage=round((fi + out) / n) if n else None,
                    cache_read_per_useful_stage=round(cr / n) if n else None,
                    outcomes={o: sum(r['outcome'] == o for r in rs)
                              for o in sorted({r['outcome'] for r in rs})},
                    heuristic_outcomes=sum(r['source'] == 'heuristic' for r in rs))
    by_track = {}
    for r in receipts:
        by_track.setdefault(r['track'] or '-', []).append(r)
    return dict(all=agg(receipts), by_track={k: agg(v) for k, v in sorted(by_track.items())})


def _fmt_m(n):
    return f'{n / 1e6:.2f}M' if n >= 1e5 else f'{n / 1e3:.0f}k'


def report(summary, receipts, since=None):
    a = summary['all']
    lines = [f"# Tokens per accepted stage{' since ' + since if since else ''}", '']
    tps = a['tokens_per_useful_stage']
    lines.append(f"- Useful stages (accepted + clean FAIL): {a['accepted']} + {a['clean_fail']}"
                 f" of {a['receipts']} receipts")
    lines.append(f"- Metered tokens: fresh input {_fmt_m(a['fresh_input'])}, cache read "
                 f"{_fmt_m(a['cache_read'])}, output {_fmt_m(a['output'])}")
    lines.append(f"- Tokens per useful stage (fresh input + output): "
                 f"{_fmt_m(tps) if tps is not None else 'n/a'}; cache read per useful stage "
                 f"{_fmt_m(a['cache_read_per_useful_stage'] or 0)}")
    lines.append(f"- Coverage: {a['metered']}/{a['receipts']} receipts carry token meters "
                 f"({a['coverage']:.0%}). The figure above is a LOWER BOUND while coverage < 100%.")
    lines.append(f"- Outcomes: {a['outcomes']}; {a['heuristic_outcomes']} classified by "
                 f"heuristic (no `stage_outcome` field).")
    lines += ['', '| track | receipts | metered | useful | fresh in | cache read | out | tokens/useful |',
              '|---|---|---|---|---|---|---|---|']
    for t, s in summary['by_track'].items():
        tp = s['tokens_per_useful_stage']
        lines.append(f"| {t} | {s['receipts']} | {s['metered']} | {s['accepted'] + s['clean_fail']} | "
                     f"{_fmt_m(s['fresh_input'])} | {_fmt_m(s['cache_read'])} | {_fmt_m(s['output'])} | "
                     f"{_fmt_m(tp) if tp is not None else 'n/a'} |")
    lines += ['', '## Receipts', '', '| receipt | outcome | fresh in | cache | out |', '|---|---|---|---|---|']
    for r in receipts:
        t = r['tokens']
        cells = (_fmt_m(t[0]), _fmt_m(t[1]), _fmt_m(t[2])) if t else ('-', '-', '-')
        lines.append(f"| {r['name']} | {r['outcome']} | {cells[0]} | {cells[1]} | {cells[2]} |")
    return '\n'.join(lines) + '\n'


def budget_records(receipts, project, now=None):
    """Records in the shape of director.record_usage, for ledger/budget.jsonl."""
    at = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec='seconds')
    return [dict(at=at, project=project, role='run', ref=r['name'],
                 input_tokens=r['tokens'][0] + r['tokens'][1], output_tokens=r['tokens'][2],
                 cpu_seconds=0.0, outcome=r['outcome'], source='stage_cost')
            for r in receipts if r['tokens']]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('runs_dir')
    ap.add_argument('--since', help='YYYY-MM-DD, by the date stamp in the run key')
    ap.add_argument('--track', help="'T' for every T item, or one id such as T4")
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--budget-jsonl', help='append ledger records to this file')
    ap.add_argument('--project', default='project-b')
    args = ap.parse_args(argv)
    receipts = scan(args.runs_dir, args.since, args.track)
    summary = summarize(receipts)
    if args.budget_jsonl:
        with open(args.budget_jsonl, 'a', encoding='utf-8') as f:
            for rec in budget_records(receipts, args.project):
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    if args.json:
        slim = [{k: v for k, v in r.items() if k != 'meters'} for r in receipts]
        print(json.dumps(dict(summary=summary, receipts=slim), indent=1, ensure_ascii=False))
    else:
        sys.stdout.write(report(summary, receipts, args.since))
    return 0


if __name__ == '__main__':
    sys.exit(main())
