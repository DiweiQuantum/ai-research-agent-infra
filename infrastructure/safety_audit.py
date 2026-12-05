"""Read-only limited text safety scan. Output never contains matched values.

Not a full repository/history, dependency, or secret-manager audit.
Findings hold path, line and category only; a hit is a candidate for review, not a confirmed leak.
--tracked scans `git ls-files` in the working tree (not history). Never reads .env, config.yaml,
credential or key files, agent state/session/memory, logs, binaries, files > 2 MB or symlinks.
Existing --output is refused. No entropy scan: a clean result does not prove there are no secrets.
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

TEXT_SUFFIXES = {'.md', '.txt', '.py', '.js', '.ts', '.sh', '.yaml', '.yml', '.toml', '.json', '.plist', '.cfg', '.ini'}
EXCLUDED_PARTS = {'.git', '__pycache__', 'node_modules', '.venv', 'logs', 'results', 'sessions', 'memories', 'cache', 'strain-audit', 'protocol-validation-20261012'}
SECRET_NAMES = {'auth.json', 'credentials.json', 'secrets.json', 'config.yaml', 'state.db'}
RULES = [
    ('private_key_header_review', re.compile(r'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----')),
    ('provider_token_review', re.compile(r'\b(?:sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})\b')),
    ('generic_secret_assignment_review', re.compile(r'''(?i)\b(?:api[_-]?key|access[_-]?token|token|password|secret)\s*[:=]\s*["']([^"'\n]{8,})["']''')),
    ('private_host_address_review', re.compile(r'\b(?:100\.(?:\d{1,3}\.){2}\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|10\.(?:\d{1,3}\.){2}\d{1,3})\b')),
]
PLACEHOLDER = re.compile(r'(?i)(YOUR_|EXAMPLE|PLACEHOLDER|DUMMY|REDACTED|\$\{|\.\.\.|<[^>]+>)')


def scan_text(path, text):
    findings = []
    for line_number, line in enumerate(text.splitlines(), 1):
        for category, pattern in RULES:
            for match in pattern.finditer(line):
                value = match.group(1) if match.lastindex else match.group(0)
                classified = 'placeholder_false_positive' if PLACEHOLDER.search(value) else category
                entry = {'path': str(path), 'line': line_number, 'category': classified}
                if entry not in findings:
                    findings.append(entry)
    return findings


def select_files(root, candidates):
    root = Path(root).resolve()
    accepted, skipped = [], []
    for relative in sorted(set(candidates)):
        rel = Path(relative)
        reason = None
        path = root / rel
        if rel.is_absolute() or '..' in rel.parts:
            reason = 'outside_scope'
        elif any(part in EXCLUDED_PARTS for part in rel.parts):
            reason = 'artifact_or_state'
        elif any(part == '.env' or part.startswith('.env.') for part in rel.parts) or rel.name in SECRET_NAMES or re.search(r'(?i)(credentials|secrets|id_rsa|id_ed25519)', rel.name) or rel.suffix in {'.pem', '.key', '.p12', '.pfx'}:
            reason = 'sensitive_path_not_read'
        elif path.is_symlink() or any((root / Path(*rel.parts[:i])).is_symlink() for i in range(1, len(rel.parts))):
            reason = 'symlink_not_followed'
        elif path.suffix not in TEXT_SUFFIXES and rel.name != '.gitignore':
            reason = 'not_selected_text'
        elif not path.is_file():
            reason = 'missing_or_not_file'
        elif path.stat().st_size > 2_000_000:
            reason = 'size_limit'
        else:
            data = path.read_bytes()
            try:
                data.decode('utf-8')
            except UnicodeDecodeError:
                reason = 'not_utf8'
            if b'\0' in data:
                reason = 'binary'
        if reason:
            skipped.append({'path': str(rel), 'reason': reason})
        else:
            accepted.append(path)
    return accepted, skipped


def scan_root(root, tracked=False):
    root = Path(root).resolve()
    if tracked:
        result = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=True, timeout=15)
        candidates = result.stdout.decode().rstrip('\0').split('\0') if result.stdout else []
    else:
        # Enumerate only this project, pruning artifact and state directories.
        import os
        candidates = []
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d not in EXCLUDED_PARTS and not (Path(base) / d).is_symlink()]
            candidates.extend(str((Path(base) / f).relative_to(root)) for f in files)
    paths, skipped = select_files(root, candidates)
    findings = []
    inventory = []
    import hashlib
    for path in paths:
        data = path.read_bytes()
        inventory.append({'path': str(path.relative_to(root)), 'sha256': hashlib.sha256(data).hexdigest()})
        findings.extend(scan_text(path.relative_to(root), data.decode('utf-8')))
    return {'root': str(root), 'scope': 'tracked_worktree_text_only' if tracked else 'project_owned_selected_text_only', 'files_scanned': len(paths), 'inventory': inventory, 'skipped': skipped, 'findings': findings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--tracked', action='store_true')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = scan_root(args.root, args.tracked)
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
    print(json.dumps({'files_scanned': report['files_scanned'], 'findings': len(report['findings']), 'output': str(args.output)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
