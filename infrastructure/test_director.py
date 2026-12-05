import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path

from infrastructure import delivery_check
from infrastructure.director import (AUTO, NEEDS_USER, answer_decision, audience_of, brief,
                                     check_review_packet, classify, close_run, correct, load_gates,
                                     main, must_report, new_decision, open_decisions, record_usage,
                                     report_action, write_brief, current_lease, set_lease)

T0 = dt.datetime(2026, 12, 5, 8, 0, tzinfo=dt.timezone.utc)
OPTS = [dict(label='Run it', consequence='Lab time is used.'),
        dict(label='Wait', consequence='Nothing happens.')]


def make_run(root, ok=True, status='ok'):
    root.mkdir(parents=True)
    if ok:
        (root / 'result.json').write_text(json.dumps({'status': status}), encoding='utf-8')
        delivery_check.write_sums(root, ['result.json'])
    else:
        (root / 'progress.txt').write_text('still working', encoding='utf-8')
    return root


class GateTests(unittest.TestCase):
    def test_human_gates_need_user(self):
        for kind in ('lab_experiment', 'spend', 'publish', 'production_change', 'delete_data'):
            self.assertEqual(classify(kind), NEEDS_USER, kind)

    def test_commander_decides_direction_but_must_report(self):
        for kind in ('change_main_line', 'finalize_conclusion', 'park_line', 'run_escalation'):
            self.assertEqual(classify(kind), AUTO, kind)
            self.assertTrue(must_report(kind), kind)
            self.assertEqual(audience_of(kind), 'commander', kind)
        self.assertFalse(must_report('compute_run'))
        self.assertTrue(must_report('unknown_kind'))
        self.assertEqual(audience_of('direction_review'), 'director')
        self.assertEqual(audience_of('unknown_kind'), 'user')

    def test_reversible_work_is_auto(self):
        for kind in ('literature', 'compute_run', 'retry_run', 'idea_card', 'run_escalation'):
            self.assertEqual(classify(kind), AUTO, kind)

    def test_unknown_kind_fails_closed(self):
        self.assertEqual(classify('launch_rocket'), NEEDS_USER)

    def test_gate_file_is_valid(self):
        gates = load_gates()
        self.assertTrue(all('needs_user' in v and v['reason'] for v in gates.values()))


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def open_lab(self, question='Run experiment E-02?'):
        return new_decision(self.root, 'project-b', 'lab_experiment', question, OPTS, 0,
                            'Unblocks R2.', 'Do nothing', evidence=['card.md'], now=T0)

    def test_user_gate_card_goes_to_user(self):
        path, created = self.open_lab()
        self.assertTrue(created)
        card = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(card['audience'], 'user')
        self.assertEqual(card['deadline'], '2026-12-08T08:00:00Z')

    def test_auto_kind_goes_to_named_audience(self):
        path, _ = new_decision(self.root, 'project-a', 'direction_review', 'Accept parameter X?', OPTS, 1,
                               'r', 'Wait', now=T0)
        self.assertEqual(json.loads(path.read_text())['audience'], 'director')
        path, _ = new_decision(self.root, 'project-a', 'change_main_line', 'Swap main line?', OPTS, 1,
                               'r', 'Wait', now=T0)
        self.assertEqual(json.loads(path.read_text())['audience'], 'commander')

    def test_report_action_logs_and_refuses_user_gates(self):
        rec = report_action(self.root, 'project-b', 'park_line', 'Parked R3 after two null results', ['r3.md'], now=T0)
        line = json.loads((self.root / 'ledger' / 'actions.jsonl').read_text())
        self.assertEqual((line['id'], line['kind'], line['actor']), (rec['id'], 'park_line', 'commander'))
        with self.assertRaises(PermissionError):
            report_action(self.root, 'project-b', 'spend', 'Ordered a sample', now=T0)
        with self.assertRaises(ValueError):
            report_action(self.root, 'project-b', 'park_line', ' ', now=T0)

    def test_correction_goes_to_commander_and_needs_no_quote(self):
        path, created = correct(self.root, 'project-a', 'claude-director', 'parameter X sign',
                                'Use the C_i anchor convention', ['lit.md'], now=T0)
        card = json.loads(path.read_text())
        self.assertEqual((card['audience'], card['kind'], created), ('commander', 'correction', True))
        self.assertEqual(card['deadline'], '2026-12-06T08:00:00Z')
        answer_decision(self.root, card['id'], 1, 'hermes-astra', now=T0)
        self.assertEqual(open_decisions(self.root, now=T0), [])

    def test_same_open_question_is_deduplicated(self):
        p1, c1 = self.open_lab()
        p2, c2 = self.open_lab()
        self.assertEqual((p1, c2), (p2, False))
        self.assertEqual(len(list((self.root / 'inbox').glob('*.json'))), 1)

    def test_silence_cannot_approve_user_gate(self):
        with self.assertRaises(ValueError):
            new_decision(self.root, 'project-b', 'spend', 'Order sample?', OPTS, 0, 'r', 'Run it')

    def test_option_validation(self):
        with self.assertRaises(ValueError):
            new_decision(self.root, 'p', 'literature', 'q', OPTS[:1], 0, 'r', 'x')
        with self.assertRaises(ValueError):
            new_decision(self.root, 'p', 'literature', 'q', OPTS, 5, 'r', 'x')

    def test_user_answer_needs_quote_and_is_single(self):
        path, _ = self.open_lab()
        did = json.loads(path.read_text())['id']
        with self.assertRaises(ValueError):
            answer_decision(self.root, did, 0, 'director')
        answer_decision(self.root, did, 0, 'director', quote='两步连着做', now=T0)
        with self.assertRaises(FileExistsError):
            answer_decision(self.root, did, 1, 'director', quote='不做了')
        self.assertEqual(open_decisions(self.root, now=T0), [])

    def test_answered_question_can_be_reopened_as_new_card(self):
        path, _ = self.open_lab()
        did = json.loads(path.read_text())['id']
        answer_decision(self.root, did, 1, 'director', quote='先等等', now=T0)
        later = T0 + dt.timedelta(days=1)
        _, created = new_decision(self.root, 'project-b', 'lab_experiment', 'Run experiment E-02?',
                                  OPTS, 0, 'r', 'Do nothing', now=later)
        self.assertTrue(created)

    def test_expiry_flag(self):
        self.open_lab()
        cards = open_decisions(self.root, now=T0 + dt.timedelta(days=4))
        self.assertTrue(cards[0]['expired'])

    def test_answer_unknown_id(self):
        with self.assertRaises(KeyError):
            answer_decision(self.root, 'nope', 0, 'x', quote='q')


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / 'director'

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self):
        return [json.loads(l) for l in (self.root / 'ledger' / 'runs.jsonl').read_text().splitlines()]

    def test_passed_run_is_accepted(self):
        run = make_run(self.base / 'run')
        rec = close_run(self.root, run, 'project-b', 'K-v1', now=T0)
        self.assertEqual((rec['verdict'], rec['action']), ('PASSED', 'accept'))
        self.assertTrue((run / delivery_check.VERDICT_NAME).is_file())
        self.assertEqual(self.ledger()[0]['run_key'], 'K-v1')

    def test_progress_only_run_is_retried_with_new_key(self):
        run = make_run(self.base / 'run', ok=False)
        rec = close_run(self.root, run, 'project-b', 'K-v1__a01', attempt=1, now=T0)
        self.assertEqual((rec['verdict'], rec['action'], rec['next_key'], rec['next_attempt']),
                         ('FAILED', 'retry', 'K-v1__a02', 2))

    def test_status_completed_is_overwritten_by_verdict(self):
        run = make_run(self.base / 'run', ok=False)
        status = self.base / 'status.json'
        status.write_text(json.dumps({'status': 'completed'}))
        close_run(self.root, run, 'project-b', 'K', status_file=status, now=T0)
        data = json.loads(status.read_text())
        self.assertEqual((data['status'], data['reported_status']), ('FAILED', 'completed'))

    def test_repeated_failure_escalates_to_commander_not_user(self):
        run = make_run(self.base / 'run', ok=False)
        rec = close_run(self.root, run, 'project-b', 'K-v1__a03', attempt=3, now=T0)
        self.assertEqual(rec['action'], 'escalated')
        cards = open_decisions(self.root, now=T0)
        self.assertEqual([c['audience'] for c in cards], ['commander'])
        self.assertIn('K-v1 failed delivery 3 times', cards[0]['question'])

    def test_failed_status_in_result_is_failed(self):
        run = make_run(self.base / 'run', status='error')
        self.assertEqual(close_run(self.root, run, 'p', 'K', now=T0)['verdict'], 'FAILED')


class BudgetAndBriefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_over_threshold_warns(self):
        self.assertTrue(record_usage(self.root, 'project-b', 'review', 'RV-29', 1_400_000, now=T0)['warn'])
        self.assertFalse(record_usage(self.root, 'project-b', 'compute', 'K', 1_400_000, now=T0)['warn'])
        with self.assertRaises(ValueError):
            record_usage(self.root, 'project-b', 'review', 'x', -1)

    def test_review_packet_limit(self):
        small = self.root / 'a.md'; small.write_text('x' * 100)
        big = self.root / 'b.md'; big.write_text('x' * 70_000)
        self.assertTrue(check_review_packet([small])['ok'])
        self.assertFalse(check_review_packet([small, big])['ok'])
        self.assertFalse(check_review_packet([self.root / 'missing.md'])['ok'])

    def test_brief_puts_user_decisions_first(self):
        new_decision(self.root, 'project-b', 'lab_experiment', 'Run E-02?', OPTS, 0, '解锁 R2。',
                     'Do nothing', now=T0)
        base = self.root / 'runs'; base.mkdir()
        close_run(self.root, make_run(base / 'ok'), 'project-b', 'A', now=T0)
        close_run(self.root, make_run(base / 'bad', ok=False), 'project-b', 'B__a03', attempt=3, now=T0)
        record_usage(self.root, 'project-b', 'review', 'RV-1', 500_000, 10_000, now=T0)
        report_action(self.root, 'project-b', 'change_main_line', 'Promoted O5 to main line', now=T0)
        correct(self.root, 'project-b', 'chatgpt-advisor', 'O5 promotion', 'Check C1 confound first', now=T0)
        text = brief(self.root, now=T0 + dt.timedelta(days=2))
        self.assertLess(text.index('需要你决定（1）'), text.index('指挥官自主决定'))
        self.assertLess(text.index('指挥官自主决定'), text.index('近 7 天运行'))
        self.assertIn('change_main_line：Promoted O5 to main line', text)
        self.assertIn('纠偏中（1）', text)
        self.assertIn('指挥官逾期未回应', text)
        self.assertIn('推荐：Run it', text)
        self.assertIn('project-b: 交付通过 1，失败 1', text)
        self.assertIn('已交指挥官处理：B__a03', text)
        self.assertIn('超过 300k 的审阅 1 次', text)
        path = write_brief(self.root, now=T0)
        self.assertTrue(path.read_text(encoding='utf-8').startswith('# Director 简报'))

    def test_brief_tolerates_torn_ledger_line(self):
        (self.root / 'ledger').mkdir()
        (self.root / 'ledger' / 'runs.jsonl').write_text('{"bad json\n')
        self.assertIn('无运行记录', brief(self.root, now=T0))


class CliTests(unittest.TestCase):
    def test_cli_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / 'card.json'
            spec.write_text(json.dumps(dict(project='project-a', kind='spend', question='Order a sample?',
                                            options=OPTS, recommended=1, reason='r',
                                            default_action='Do not order')))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(['--root', str(root), 'decide', str(spec)]), 0)
                self.assertEqual(main(['classify', 'publish']), 0)
                self.assertEqual(main(['--root', str(root), 'open']), 0)
                run = make_run(root / 'run', ok=False)
                self.assertEqual(main(['--root', str(root), 'close-run', str(run),
                                       '--project', 'project-a', '--key', 'K']), 1)
                self.assertEqual(main(['--root', str(root), 'brief']), 0)
                self.assertEqual(main(['--root', str(root), 'report', '--project', 'project-a',
                                       '--kind', 'spend', '--summary', 'x']), 3)
                self.assertEqual(main(['--root', str(root), 'report', '--project', 'project-a',
                                       '--kind', 'park_line', '--summary', 'Parked CT']), 0)
                self.assertEqual(main(['--root', str(root), 'correct', '--project', 'project-a',
                                       '--by', 'user', '--about', 'CT', '--instruction', 'Revive CT']), 0)
            text = out.getvalue()
            self.assertIn('needs_user', text)
            self.assertIn('Order a sample?', text)
            self.assertIn('需要你决定（1）', text)


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def hand_file(self, name, **data):
        folder = self.root / 'leases' / 'ao'; folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(data), encoding='utf-8')

    def test_no_lease_uses_default(self):
        cur = current_lease(self.root, 'ao', default='hermes-sol', now=T0)
        self.assertEqual((cur['holder'], cur['status']), ('hermes-sol', 'default'))

    def test_user_sets_and_holder_hands_off(self):
        set_lease(self.root, 'ao', 'hermes-sol', 'user', now=T0)
        set_lease(self.root, 'ao', 'chatgpt-advisor', 'hermes-sol', now=T0 + dt.timedelta(minutes=1))
        cur = current_lease(self.root, 'ao', now=T0 + dt.timedelta(minutes=2))
        self.assertEqual(cur['holder'], 'chatgpt-advisor')
        self.assertEqual(cur['fallback'], 'hermes-sol')

    def test_non_holder_cannot_take_lease(self):
        set_lease(self.root, 'ao', 'hermes-sol', 'user', now=T0)
        with self.assertRaises(PermissionError):
            set_lease(self.root, 'ao', 'claude', 'claude', now=T0 + dt.timedelta(minutes=1))
        # a hand-written grab is ignored, not obeyed
        self.hand_file('20261205T090000Z-claude.json', project='ao', holder='claude',
                       set_by='claude', set_at='2026-12-05T09:00:00Z')
        cur = current_lease(self.root, 'ao', now=T0 + dt.timedelta(hours=2))
        self.assertEqual(cur['holder'], 'hermes-sol')
        self.assertIn('does not hold', cur['ignored'][0]['reason'])

    def test_expiry_falls_back_instead_of_freezing(self):
        set_lease(self.root, 'ao', 'hermes-sol', 'user', now=T0)
        set_lease(self.root, 'ao', 'claude', 'user', hours=2, now=T0 + dt.timedelta(minutes=1))
        self.assertEqual(current_lease(self.root, 'ao', now=T0 + dt.timedelta(hours=1))['holder'], 'claude')
        cur = current_lease(self.root, 'ao', now=T0 + dt.timedelta(hours=3))
        self.assertEqual((cur['holder'], cur['status']), ('hermes-sol', 'fallback'))
        # after expiry the fallback holder may hand off again
        set_lease(self.root, 'ao', 'chatgpt-advisor', 'hermes-sol', now=T0 + dt.timedelta(hours=4))
        self.assertEqual(current_lease(self.root, 'ao', now=T0 + dt.timedelta(hours=5))['holder'],
                         'chatgpt-advisor')

    def test_bad_files_are_ignored_not_fatal(self):
        set_lease(self.root, 'ao', 'hermes-sol', 'user', now=T0)
        (self.root / 'leases' / 'ao' / 'zz-broken.json').write_text('{oops', encoding='utf-8')
        self.hand_file('zz-future.json', project='ao', holder='x', set_by='user',
                       set_at='2027-01-01T00:00:00Z')
        self.hand_file('zz-noproj.json', holder='x', set_by='user', set_at='2026-12-05T09:00:00Z')
        cur = current_lease(self.root, 'ao', now=T0 + dt.timedelta(hours=2))
        self.assertEqual(cur['holder'], 'hermes-sol')
        self.assertEqual(len(cur['ignored']), 3)

    def test_hand_written_user_lease_and_action_file_show_in_brief(self):
        self.hand_file('20261205T080000Z-chatgpt-advisor.json', project='ao', holder='chatgpt-advisor',
                       set_by='user', set_at='2026-12-05T08:00:00Z', expires='2026-12-06T08:00:00Z',
                       fallback='hermes-sol')
        acts = self.root / 'ledger' / 'actions'; acts.mkdir(parents=True)
        (acts / 'a1.json').write_text(json.dumps(dict(at='2026-12-05T08:30:00Z', project='ao',
            kind='change_main_line', actor='chatgpt-advisor', summary='Switch to line B')))
        (acts / 'a2.json').write_text(json.dumps(dict(at='2026-12-05T08:31:00Z', project='ao',
            kind='spend', actor='chatgpt-advisor', summary='Bought time')))
        text = brief(self.root, now=T0 + dt.timedelta(hours=1))
        self.assertIn('- ao: chatgpt-advisor，到期 2026-12-06T08:00:00Z', text)
        self.assertIn('chatgpt-advisor change_main_line：Switch to line B', text)
        self.assertIn('越权', text)

    def test_cli_lease(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(['--root', str(self.root), 'lease', 'set', '--project', 'ao',
                                   '--holder', 'hermes-sol', '--by', 'user']), 0)
            self.assertEqual(main(['--root', str(self.root), 'lease', 'set', '--project', 'ao',
                                   '--holder', 'claude', '--by', 'claude']), 3)
            self.assertEqual(main(['--root', str(self.root), 'lease', 'show', '--project', 'ao']), 0)
        self.assertIn('"holder": "hermes-sol"', out.getvalue())


if __name__ == '__main__':
    unittest.main()
