#!/usr/bin/env python3
"""Single-door Director control plane (stdlib only).

Architecture v2 (user decision 2026-12-05): each project's commander decides
and acts on its own. The Director, advisors and the user supervise: they audit
reported actions, give external judgement and send corrections, which the
commander must accept or rebut with evidence. Only the hard gates in
``director_gates.json`` (lab, spend, publish, production, delete data) wait for
the user. Completion is decided by code (``delivery_check``), not by an agent's
own report. See ``docs/architecture/director-single-door.md``.

Layout under ``root`` (a Dropbox folder such as ``AI-Workspace/_director``)::

    inbox/<ts>-<project>-<kind>-<id>.json   decision and correction cards, never edited
    answers/<id>.json                       one answer per card, never edited
    ledger/runs.jsonl                       delivery verdicts, append-only
    ledger/budget.jsonl                     token / CPU usage, append-only
    ledger/actions.jsonl                    commander actions to audit, append-only
    ledger/actions/<ts>-<project>-<by>.json same, one file each (for agents that can only create files)
    leases/<project>/<ts>-<holder>.json     who is Director now; newest valid file wins
    briefs/<ts>.md                          Chinese brief for the user

Single writer assumption: one process (the Hermes host) writes ``ledger/``.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

try:  # imported as infrastructure.director
    from infrastructure import delivery_check
except ImportError:  # run as a script from infrastructure/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import delivery_check  # noqa: E402

GATES_PATH = Path(__file__).resolve().parent / 'director_gates.json'
NEEDS_USER, AUTO = 'needs_user', 'auto'
AUDIENCES = ('user', 'commander', 'director')
MAX_ATTEMPTS = 3
REVIEW_PACKET_MAX_BYTES = 60_000
REVIEW_TOKEN_WARN = 300_000
_SLUG = re.compile(r'[^A-Za-z0-9_.-]+')


# ---------------------------------------------------------------- helpers
def _now(now=None):
    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)


def _iso(now=None):
    return _now(now).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _parse_iso(text):
    return dt.datetime.fromisoformat(text.replace('Z', '+00:00'))


def _slug(text):
    return _SLUG.sub('-', str(text)).strip('-')[:40] or 'x'


def _write_new(path, data):
    """Create a JSON file exclusively; never overwrite (newest-file-wins rule)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'x', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    return path


def _append_jsonl(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')


def _read_jsonl(path):
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # a torn last line must not break the brief
    return out


# ---------------------------------------------------------------- gates
def load_gates(path=None):
    data = json.loads(Path(path or GATES_PATH).read_text(encoding='utf-8'))
    return data['kinds']


def classify(kind, gates=None):
    """Return needs_user or auto. Unknown kinds fail closed to needs_user."""
    gates = gates if gates is not None else load_gates()
    entry = gates.get(kind)
    if entry is None or entry.get('needs_user', True):
        return NEEDS_USER
    return AUTO


def must_report(kind, gates=None):
    """True if the commander must log this action for supervisors (unknown kinds: True)."""
    gates = gates if gates is not None else load_gates()
    return bool(gates.get(kind, {}).get('report', True))


def audience_of(kind, gates=None):
    gates = gates if gates is not None else load_gates()
    if classify(kind, gates) == NEEDS_USER:
        return 'user'
    aud = gates.get(kind, {}).get('audience', 'commander')
    return aud if aud in AUDIENCES and aud != 'user' else 'commander'


# ---------------------------------------------------------------- decisions
def decision_id(project, kind, question):
    return hashlib.sha256(f'{project}|{kind}|{question.strip()}'.encode()).hexdigest()[:12]


def _cards(root):
    inbox = Path(root) / 'inbox'
    cards = []
    for path in sorted(inbox.glob('*.json')) if inbox.is_dir() else []:
        try:
            card = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            continue
        card['_path'] = str(path)
        cards.append(card)
    return cards


def _answer(root, did):
    path = Path(root) / 'answers' / f'{did}.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def new_decision(root, project, kind, question, options, recommended, reason,
                 default_action, evidence=(), deadline_hours=72, gates=None, now=None):
    """Open a decision card, or return the existing open card for the same question.

    Cards whose kind needs the user go to audience 'user'; the rest go to the
    audience named in the gates (the commander unless a supervisor reviews).
    ``default_action`` is what happens if nobody answers by the
    deadline and must not be one of the options when the kind needs the user
    (silence never approves an irreversible step).
    """
    if not (2 <= len(options) <= 4):
        raise ValueError('a decision needs 2 to 4 options')
    if not all(isinstance(o, dict) and o.get('label') and o.get('consequence') for o in options):
        raise ValueError('each option needs label and consequence')
    if not (0 <= recommended < len(options)):
        raise ValueError('recommended index out of range')
    if not str(question).strip() or not str(default_action).strip():
        raise ValueError('question and default_action are required')
    audience = audience_of(kind, gates)
    if audience == 'user' and default_action in {o['label'] for o in options}:
        raise ValueError('for a user gate, the default action cannot be an option')
    did = decision_id(project, kind, question)
    for card in _cards(root):
        if card.get('id') == did and _answer(root, did) is None:
            return Path(card['_path']), False
    opened = _now(now)
    card = dict(id=did, project=project, kind=kind, audience=audience,
                question=question.strip(), options=list(options), recommended=recommended,
                reason=reason, evidence=list(evidence), default_action=default_action,
                opened_at=_iso(opened),
                deadline=_iso(opened + dt.timedelta(hours=deadline_hours)))
    name = f"{opened.strftime('%Y%m%dT%H%M%SZ')}-{_slug(project)}-{_slug(kind)}-{did}.json"
    return _write_new(Path(root) / 'inbox' / name, card), True


def answer_decision(root, did, chose, answered_by, quote=None, now=None):
    """Record one answer. A user-gate answer must quote the user's own words."""
    card = next((c for c in _cards(root) if c.get('id') == did), None)
    if card is None:
        raise KeyError(f'no decision {did}')
    if _answer(root, did) is not None:
        raise FileExistsError(f'decision {did} already answered')
    if not (0 <= chose < len(card['options'])):
        raise ValueError('chosen option out of range')
    if card['audience'] == 'user' and not (quote and quote.strip()):
        raise ValueError('a user-gate answer needs the user\'s verbatim words')
    record = dict(id=did, chose=chose, label=card['options'][chose]['label'],
                  answered_by=answered_by, quote=quote, answered_at=_iso(now))
    return _write_new(Path(root) / 'answers' / f'{did}.json', record)


def open_decisions(root, audience=None, now=None):
    current = _now(now)
    out = []
    for card in _cards(root):
        if _answer(root, card['id']) is not None:
            continue
        if audience and card.get('audience') != audience:
            continue
        card['expired'] = _parse_iso(card['deadline']) < current
        out.append(card)
    return out


def report_action(root, project, kind, summary, evidence=(), actor='commander',
                  gates=None, now=None):
    """Log an action the commander took on its own, for supervisors to audit.

    Refused for hard-gate kinds: those need a user card and an answer first.
    """
    if classify(kind, gates) == NEEDS_USER:
        raise PermissionError(f'{kind} is a user gate: open a decision card and wait')
    if not str(summary).strip():
        raise ValueError('summary is required')
    at = _iso(now)
    rid = hashlib.sha256(f'{project}|{kind}|{summary}|{at}'.encode()).hexdigest()[:12]
    rec = dict(id=rid, at=at, project=project, kind=kind, actor=actor,
               summary=str(summary).strip(), evidence=list(evidence))
    _append_jsonl(Path(root) / 'ledger' / 'actions.jsonl', rec)
    return rec


def correct(root, project, by, about, instruction, evidence=(), deadline_hours=24, now=None):
    """A supervisor's correction. The commander must accept it or rebut it with evidence.

    Unanswered past the deadline, it shows in the user's brief as overdue.
    """
    question = f'[{by}] {about}: {instruction}'
    return new_decision(
        root, project, 'correction', question,
        [dict(label='Accept and fix', consequence='Commander applies the correction and reports the action.'),
         dict(label='Rebut with evidence', consequence='Commander keeps its course and cites evidence; the supervisor may escalate to the user.')],
        recommended=0, reason=f'Correction from {by}.', default_action='Escalate to the user',
        evidence=evidence, deadline_hours=deadline_hours, now=now)


# ---------------------------------------------------------------- lease
# Who is Director for a project is a file, not a prompt (user, 2026-12-05:
# "持有 lease 的做 director，其他的做 advisor"). The commander is always the
# project's Hermes profile running in the background (astra; sol for
# project-c) and is not leased. Any supervisor (chatgpt-advisor,
# chatgpt-hourly, claude, ...) or the user can hold the lease. Switching is one
# new file; every supervisor reads the holder on each run: the holder is
# Director (corrections, user cards, briefs), everyone else is advisor (notes
# to the Director only). Rules, replayed oldest first:
#   * a file is valid when it parses, names the project and a holder, and is set
#     by 'user' or by whoever holds the lease at that moment (a handoff);
#     the first lease must be set by 'user';
#   * an expired lease does not freeze work: the holder becomes its
#     ``fallback`` (default: the previous holder, else the same holder);
#   * invalid files are ignored and listed, never fatal.
LEASE_USER = 'user'
LEASE_CLOCK_SKEW = dt.timedelta(minutes=10)  # agents' clocks and Dropbox sync differ


def _lease_files(root, project):
    folder = Path(root) / 'leases' / _slug(project)
    entries = []
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            entries.append((None, path.name, None, 'not JSON')); continue
        try:
            at = _parse_iso(data['set_at'])
        except (KeyError, TypeError, ValueError):
            entries.append((None, path.name, None, 'missing or bad set_at')); continue
        entries.append((at, path.name, data, None))
    bad = [e for e in entries if e[0] is None]
    good = sorted((e for e in entries if e[0] is not None), key=lambda e: (e[0], e[1]))
    return good, bad


def current_lease(root, project, default=None, now=None):
    """Effective commander for ``project``; never raises on bad files."""
    current = _now(now)
    good, bad = _lease_files(root, project)
    ignored = [dict(file=name, reason=why) for _, name, _, why in bad]
    state = None

    def settle(st, at):
        if st and st.get('expires') and _parse_iso(st['expires']) <= at:
            st = dict(st, holder=st['fallback'], status='fallback', since=st['expires'],
                      expires=None, note=f"lease of {st['holder']} expired; fallback")
        return st

    for at, name, data, _ in good:
        if at > current + LEASE_CLOCK_SKEW:
            ignored.append(dict(file=name, reason='set_at in the future')); continue
        state = settle(state, at)
        holder, by = str(data.get('holder') or '').strip(), str(data.get('set_by') or '').strip()
        if data.get('project') != project or not holder or not by:
            ignored.append(dict(file=name, reason='needs project, holder, set_by')); continue
        try:
            expires = _iso(_parse_iso(data['expires'])) if data.get('expires') else None
        except (TypeError, ValueError):
            ignored.append(dict(file=name, reason='bad expires')); continue
        prev = state['holder'] if state else None
        if by != LEASE_USER and by != prev:
            ignored.append(dict(file=name, reason=f'set by {by}, who does not hold the lease ({prev})'))
            continue
        state = dict(project=project, holder=holder, set_by=by, since=_iso(at), expires=expires,
                     fallback=str(data.get('fallback') or prev or holder), note=data.get('note', ''),
                     file=name, status='active')
    state = settle(state, current)
    if state is None:
        state = dict(project=project, holder=default, set_by=None, since=None, expires=None,
                     fallback=default, note='no valid lease file; using default',
                     file=None, status='default' if default else 'none')
    state['ignored'] = ignored
    return state


def set_lease(root, project, holder, by, hours=None, fallback=None, note='', now=None):
    """Write a new lease file. Refused unless ``by`` is the user or the current holder."""
    at = _now(now)
    cur = current_lease(root, project, now=at)
    if by != LEASE_USER and by != cur['holder']:
        raise PermissionError(f"{by} does not hold the {project} lease ({cur['holder']}); ask the user or the holder")
    data = dict(project=project, holder=holder, set_by=by, set_at=_iso(at),
                expires=_iso(at + dt.timedelta(hours=hours)) if hours else None,
                fallback=fallback or cur['holder'] or holder, note=note)
    name = f"{at.strftime('%Y%m%dT%H%M%SZ')}-{_slug(holder)}.json"
    return _write_new(Path(root) / 'leases' / _slug(project) / name, data)


def lease_projects(root):
    folder = Path(root) / 'leases'
    return sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def _actions(root):
    """Reported actions: the append-only log plus one-file-per-action reports."""
    out = list(_read_jsonl(Path(root) / 'ledger' / 'actions.jsonl'))
    folder = Path(root) / 'ledger' / 'actions'
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        try:
            rec = json.loads(path.read_text(encoding='utf-8'))
            _parse_iso(rec['at']); rec['project']; rec['kind']; rec['summary']
        except (ValueError, KeyError, TypeError):
            continue
        rec.setdefault('id', path.stem)
        if classify(rec['kind']) == NEEDS_USER:
            rec['summary'] = '【越权：硬闸门事项未经你批准】' + rec['summary']
        out.append(rec)
    return sorted(out, key=lambda a: a['at'])


# ---------------------------------------------------------------- runs
def close_run(root, run_dir, project, run_key, attempt=1, max_attempts=MAX_ATTEMPTS,
              result_name='result.json', task_id=None, status_file=None, now=None):
    """Judge a finished run by its artifacts and decide the next step.

    Returns a dict with ``verdict`` (PASSED/FAILED) and ``action``:
    ``accept`` | ``retry`` (with ``next_key``) | ``escalated`` (Director card opened).
    """
    verdict = delivery_check.verify_run(run_dir, result_name=result_name, task_id=task_id)
    delivery_check.record_verdict(verdict, status_file=status_file)
    base_key = re.sub(r'__a\d+$', '', run_key)
    record = dict(at=_iso(now), project=project, run_key=run_key, attempt=attempt,
                  verdict=verdict['verdict'], errors=verdict['errors'][:10],
                  result_sha256=verdict['result_sha256'], run_dir=str(run_dir))
    if verdict['verdict'] == delivery_check.PASSED:
        record['action'] = 'accept'
    elif attempt < max_attempts:
        record['action'] = 'retry'
        record['next_attempt'] = attempt + 1
        record['next_key'] = f'{base_key}__a{attempt + 1:02d}'
    else:
        record['action'] = 'escalated'
        path, _ = new_decision(
            root, project, 'run_escalation',
            f'{base_key} failed delivery {attempt} times: what next?',
            [dict(label='Fix and rerun', consequence='Commander diagnoses the runner or PREREG and dispatches the next attempt.'),
             dict(label='Park the run', consequence='The question stays open; no further compute is spent.')],
            recommended=0, reason='Repeated FAILED verdicts usually mean a runner or spec bug, not physics.',
            default_action='Park the run', evidence=[str(run_dir)], now=now)
        record['escalation'] = str(path)
    _append_jsonl(Path(root) / 'ledger' / 'runs.jsonl', record)
    return record


# ---------------------------------------------------------------- budget
def record_usage(root, project, role, ref, input_tokens, output_tokens=0,
                 cpu_seconds=0.0, now=None):
    if min(input_tokens, output_tokens, cpu_seconds) < 0:
        raise ValueError('usage cannot be negative')
    rec = dict(at=_iso(now), project=project, role=role, ref=ref,
               input_tokens=int(input_tokens), output_tokens=int(output_tokens),
               cpu_seconds=float(cpu_seconds))
    rec['warn'] = role in {'review', 'director'} and input_tokens > REVIEW_TOKEN_WARN
    _append_jsonl(Path(root) / 'ledger' / 'budget.jsonl', rec)
    return rec


def check_review_packet(paths, max_bytes=REVIEW_PACKET_MAX_BYTES):
    """A Director review reads a bounded packet, never the whole archive."""
    sizes, missing = {}, []
    for p in paths:
        path = Path(p)
        if path.is_file():
            sizes[str(path)] = path.stat().st_size
        else:
            missing.append(str(path))
    total = sum(sizes.values())
    return dict(ok=not missing and total <= max_bytes, total_bytes=total,
                max_bytes=max_bytes, sizes=sizes, missing=missing)


# ---------------------------------------------------------------- brief
def brief(root, days=7, now=None):
    """Chinese brief: what the user must decide first, then outcomes and cost."""
    current = _now(now)
    since = current - dt.timedelta(days=days)
    runs = [r for r in _read_jsonl(Path(root) / 'ledger' / 'runs.jsonl')
            if _parse_iso(r['at']) >= since]
    usage = [u for u in _read_jsonl(Path(root) / 'ledger' / 'budget.jsonl')
             if _parse_iso(u['at']) >= since]
    user_cards = open_decisions(root, audience='user', now=now)
    corrections = [c for c in open_decisions(root, audience='commander', now=now)
                   if c.get('kind') == 'correction']
    other_cards = [c for c in open_decisions(root, now=now)
                   if c['audience'] != 'user' and c.get('kind') != 'correction']
    actions = [a for a in _actions(root) if _parse_iso(a['at']) >= since]
    leases = [current_lease(root, p, now=now) for p in lease_projects(root)]

    lines = [f'# Director 简报 {current.strftime("%Y-%m-%d %H:%M")} UTC', '']
    lines.append(f'## 需要你决定（{len(user_cards)}）')
    if not user_cards:
        lines.append('- 无。')
    for c in user_cards:
        rec = c['options'][c['recommended']]['label']
        flag = '（已过期，按默认处理：%s）' % c['default_action'] if c['expired'] else ''
        lines.append(f"- [{c['project']}] {c['question']} 推荐：{rec}。{c['reason']}{flag} `id={c['id']}`")
    if leases:
        lines += ['', '## 当前 Director（租约）']
        for l in leases:
            tail = f"，到期 {l['expires']}" if l['expires'] else ''
            tag = {'fallback': '（原租约已过期，已回退）', 'none': '（无有效租约）'}.get(l['status'], '')
            lines.append(f"- {l['project']}: {l['holder']}{tag}{tail}")
            for bad in l['ignored'][-3:]:
                lines.append(f"  - 忽略 {bad['file']}：{bad['reason']}")
    lines += ['', f'## 指挥官自主决定（供监督，{len(actions)}）']
    if not actions:
        lines.append('- 无。')
    for a in actions[-10:]:
        who = f"{a['actor']} " if a.get('actor') and a['actor'] != 'commander' else ''
        lines.append(f"- [{a['project']}] {who}{a['kind']}：{a['summary']} `id={a['id']}`")
    lines += ['', f'## 纠偏中（{len(corrections)}）']
    if not corrections:
        lines.append('- 无。')
    for c in corrections:
        late = '（指挥官逾期未回应，请你看一下）' if c['expired'] else ''
        lines.append(f"- [{c['project']}] {c['question']}{late}")
    lines += ['', f'## 指挥官 / Director 待处理（{len(other_cards)}）']
    if not other_cards:
        lines.append('- 无。')
    for c in other_cards:
        lines.append(f"- [{c['project']}] ({c['audience']}) {c['question']}")

    lines += ['', f'## 近 {days} 天运行']
    by_project = {}
    for r in runs:
        stats = by_project.setdefault(r['project'], {'PASSED': 0, 'FAILED': 0})
        stats[r['verdict']] = stats.get(r['verdict'], 0) + 1
    if not by_project:
        lines.append('- 无运行记录。')
    for project, s in sorted(by_project.items()):
        lines.append(f"- {project}: 交付通过 {s['PASSED']}，失败 {s['FAILED']}")
    for r in runs:
        if r.get('action') == 'escalated':
            lines.append(f"  - 已交指挥官处理：{r['run_key']}（{'; '.join(r['errors'][:2])}）")

    lines += ['', '## Token / 算力']
    totals = {}
    for u in usage:
        t = totals.setdefault(u['project'], [0, 0, 0.0])
        t[0] += u['input_tokens']; t[1] += u['output_tokens']; t[2] += u['cpu_seconds']
    if not totals:
        lines.append('- 无记账。')
    for project, (i, o, c) in sorted(totals.items()):
        lines.append(f'- {project}: 输入 {i/1e6:.2f}M，输出 {o/1e6:.2f}M token，CPU {c/3600:.1f} h')
    warns = [u for u in usage if u.get('warn')]
    if warns:
        lines.append(f'- 超过 {REVIEW_TOKEN_WARN//1000}k 的审阅 {len(warns)} 次：' +
                     ', '.join(f"{u['project']}/{u['ref']}" for u in warns[:5]))
    return '\n'.join(lines) + '\n'


def write_brief(root, days=7, now=None):
    text = brief(root, days=days, now=now)
    path = Path(root) / 'briefs' / f"{_now(now).strftime('%Y%m%dT%H%M%SZ')}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'x', encoding='utf-8') as fh:
        fh.write(text)
    return path


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--root', default=os.environ.get('DIRECTOR_ROOT'),
                    help='director folder (or env DIRECTOR_ROOT)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('classify'); p.add_argument('kind')
    p = sub.add_parser('decide'); p.add_argument('card_json', help='JSON file with project, kind, question, options, recommended, reason, default_action, evidence')
    p = sub.add_parser('answer'); p.add_argument('id'); p.add_argument('chose', type=int)
    p.add_argument('--by', required=True); p.add_argument('--quote')
    sub.add_parser('open')
    p = sub.add_parser('report'); p.add_argument('--project', required=True); p.add_argument('--kind', required=True)
    p.add_argument('--summary', required=True); p.add_argument('--evidence', nargs='*', default=[])
    p.add_argument('--actor', default='commander')
    p = sub.add_parser('correct'); p.add_argument('--project', required=True); p.add_argument('--by', required=True)
    p.add_argument('--about', required=True); p.add_argument('--instruction', required=True)
    p.add_argument('--evidence', nargs='*', default=[])
    p = sub.add_parser('close-run'); p.add_argument('run_dir'); p.add_argument('--project', required=True)
    p.add_argument('--key', required=True); p.add_argument('--attempt', type=int, default=1)
    p.add_argument('--result', default='result.json'); p.add_argument('--task-id')
    p.add_argument('--status-file')
    p = sub.add_parser('usage'); p.add_argument('--project', required=True); p.add_argument('--role', required=True)
    p.add_argument('--ref', required=True); p.add_argument('--input', type=int, required=True)
    p.add_argument('--output', type=int, default=0); p.add_argument('--cpu', type=float, default=0.0)
    p = sub.add_parser('packet'); p.add_argument('paths', nargs='+')
    p.add_argument('--max-bytes', type=int, default=REVIEW_PACKET_MAX_BYTES)
    p = sub.add_parser('lease'); p.add_argument('action', choices=['show', 'set'])
    p.add_argument('--project', required=True); p.add_argument('--holder'); p.add_argument('--by')
    p.add_argument('--hours', type=float); p.add_argument('--fallback'); p.add_argument('--note', default='')
    p.add_argument('--default', help='holder to report when no valid lease file exists')
    p = sub.add_parser('brief'); p.add_argument('--days', type=int, default=7)
    p.add_argument('--write', action='store_true')
    args = ap.parse_args(argv)

    if args.cmd == 'classify':
        print(classify(args.kind)); return 0
    if args.cmd == 'packet':
        res = check_review_packet(args.paths, args.max_bytes)
        print(json.dumps(res, indent=2)); return 0 if res['ok'] else 1
    if not args.root:
        ap.error('--root or DIRECTOR_ROOT is required')
    root = Path(args.root)
    if args.cmd == 'decide':
        spec = json.loads(Path(args.card_json).read_text(encoding='utf-8'))
        path, created = new_decision(root, **spec)
        print(json.dumps(dict(path=str(path), created=created))); return 0
    if args.cmd == 'answer':
        print(answer_decision(root, args.id, args.chose, args.by, args.quote)); return 0
    if args.cmd == 'open':
        for c in open_decisions(root):
            print(f"{c['id']}  {c['audience']:8}  {c['project']}  {c['question']}")
        return 0
    if args.cmd == 'report':
        try:
            rec = report_action(root, args.project, args.kind, args.summary, args.evidence, args.actor)
        except PermissionError as exc:
            print(json.dumps(dict(error=str(exc)))); return 3
        print(json.dumps(rec, ensure_ascii=False)); return 0
    if args.cmd == 'correct':
        path, created = correct(root, args.project, args.by, args.about, args.instruction, args.evidence)
        print(json.dumps(dict(path=str(path), created=created))); return 0
    if args.cmd == 'close-run':
        rec = close_run(root, args.run_dir, args.project, args.key, args.attempt,
                        result_name=args.result, task_id=args.task_id, status_file=args.status_file)
        print(json.dumps(rec, indent=2, ensure_ascii=False))
        return 0 if rec['verdict'] == delivery_check.PASSED else 1
    if args.cmd == 'usage':
        print(json.dumps(record_usage(root, args.project, args.role, args.ref,
                                      args.input, args.output, args.cpu))); return 0
    if args.cmd == 'lease':
        if args.action == 'show':
            print(json.dumps(current_lease(root, args.project, args.default), indent=2, ensure_ascii=False))
            return 0
        if not (args.holder and args.by):
            ap.error('lease set needs --holder and --by')
        try:
            path = set_lease(root, args.project, args.holder, args.by, args.hours, args.fallback, args.note)
        except PermissionError as exc:
            print(json.dumps(dict(error=str(exc)))); return 3
        print(json.dumps(dict(path=str(path), lease=current_lease(root, args.project)), indent=2,
                         ensure_ascii=False)); return 0
    if args.cmd == 'brief':
        if args.write:
            print(write_brief(root, args.days))
        else:
            sys.stdout.write(brief(root, args.days))
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
