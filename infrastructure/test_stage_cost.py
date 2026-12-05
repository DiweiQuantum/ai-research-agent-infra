import json
import tempfile
import unittest
from pathlib import Path

from infrastructure import stage_cost as sc


def write(d, name, obj):
    (Path(d) / f'{name}.json').write_text(json.dumps(obj), encoding='utf-8')


class ClassifyTest(unittest.TestCase):
    def check(self, obj, want, name='X'):
        self.assertEqual(sc.classify(obj, name)[0], want, obj)

    def test_explicit_field_wins(self):
        self.assertEqual(sc.classify({'stage_outcome': 'revise', 'status': 'PASS'}),
                         ('revise', 'explicit'))

    def test_heuristics(self):
        self.check({'status': 'PASS'}, 'accepted')
        self.check({'verdict': 'APPROVE'}, 'accepted')
        self.check({'verdict': 'PASS (L0 deliverable only)'}, 'accepted')
        self.check({'status': 'PASS_CANDIDATE_L0_ONLY'}, 'revise')
        self.check({'status': 'candidate_pass'}, 'revise')
        self.check({'status': 'CORRECT'}, 'revise')
        self.check({'status': 'QUALIFICATION_PENDING'}, 'revise')
        self.check({'status': 'FAILED'}, 'engineering_fail')
        self.check({'execution': 'timeout'}, 'engineering_fail')
        self.check({'verdict': 'FAIL'}, 'clean_fail')
        self.check({'verdict': 'DEMOTE'}, 'clean_fail')
        self.check({'status': 'BLOCKED_PREREG'}, 'blocked')
        self.check({'status': 'COMPLETE_DOCUMENTARY_ERRATUM'}, 'delivered_unreviewed')
        self.check({'five_states': {'execution': 'PASS'}}, 'accepted')
        self.check({}, 'unknown')
        # several fields: the most severe wins; a bare 'completed' never hides a verdict
        self.check({'status': 'complete', 'verdict': 'PASS_WITHIN_STAGE_1'}, 'accepted')
        self.check({'execution': 'completed', 'verdict': 'INCONCLUSIVE'}, 'revise')
        self.check({'execution': 'timeout', 'verdict': 'PASS'}, 'engineering_fail')
        self.check({'status': 'PASS'}, 'no_delivery', name='K__s1__a01-NODELIVERY')


class MeterTest(unittest.TestCase):
    def meters(self, obj):
        return sc.dedupe_meters(sc.find_meters(obj))

    def test_cache_split_from_including_total(self):
        m = self.meters({'token_usage': {'input_tokens_including_cache': 619105,
                                         'input_tokens_uncached': 105057,
                                         'cache_read_tokens': 514048, 'output_tokens': 15884,
                                         'input_token_cap': 3000000}})
        self.assertEqual(list(m.values()), [(105057, 514048, 15884)])

    def test_including_only(self):
        m = self.meters({'u': {'input_tokens_including_cache': 1000, 'cache_read_tokens': 600,
                               'output_tokens': 5}})
        self.assertEqual(list(m.values()), [(400, 600, 5)])

    def test_flat_role_pairs_and_duplicates(self):
        m = self.meters({'reviewer': {'token_usage': {'input_tokens': 466750, 'output_tokens': 5116}},
                         'token_usage': {'reviewer_input_tokens': 466750,
                                         'reviewer_output_tokens': 5116}})
        self.assertEqual(list(m.values()), [(466750, 0, 5116)])

    def test_total_replaces_parts(self):
        m = self.meters({'token_usage': {
            'terra_calls': [{'input_tokens': 73205, 'output_tokens': 243},
                            {'input_tokens': 160108, 'output_tokens': 3350},
                            {'input_tokens': 274523, 'output_tokens': 3916}],
            'terra_total': {'input_tokens': 507836, 'output_tokens': 7509}}})
        self.assertEqual(list(m.values()), [(507836, 0, 7509)])

    def test_distinct_roles_add(self):
        m = self.meters({'usage': {'terra': {'input_tokens': 10, 'output_tokens': 1},
                                   'sol': {'input_tokens': 20, 'output_tokens': 2}}})
        self.assertEqual(sorted(m.values()), [(10, 0, 1), (20, 0, 2)])

    def test_session_snapshot_and_caps_ignored(self):
        m = self.meters({'token_usage_current_task_session_snapshot': {
            'uncached_input_tokens': 1, 'output_tokens': 1},
            'cumulative_tokens': {'input_tokens': 5, 'output_tokens': 5}})
        self.assertEqual(m, {})

    def test_bool_and_negative_ignored(self):
        self.assertEqual(self.meters({'u': {'input_tokens': -1, 'output_tokens': True}}), {})


class ScanTest(unittest.TestCase):
    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, 'PRJB-T5-Build-20261204__s1__a01',
                  {'status': 'candidate_pass', 'usage': {'input_tokens': 507836, 'output_tokens': 7509}})
            write(d, 'PRJB-T5-Signoff-20261205__s1__a01',
                  {'status': 'PASS', 'usage': {
                      'reviewer': {'input_tokens': 128326, 'output_tokens': 2733},
                      'author_builder': {'input_tokens': 507836, 'output_tokens': 7509}}})
            write(d, 'PRJB-T6-Stage1-20261204__s1__a01-NODELIVERY',
                  {'status': 'NODELIVERY', 'usage': {'input_tokens': 187109, 'output_tokens': 6355}})
            write(d, 'PRJB-T6-Verify-20261205__s1__a01', {'verdict': 'FAIL'})
            write(d, 'PRJB-R2-Old-20261120-v1', {'status': 'PASS'})
            (Path(d) / 'broken.json').write_text('{', encoding='utf-8')

            rs = sc.scan(d, since='2026-12-04', track='T')
            self.assertEqual(len(rs), 4)
            s = sc.summarize(rs)['all']
            # author tokens quoted again by the reviewer are counted once
            self.assertEqual(s['fresh_input'], 507836 + 128326 + 187109)
            self.assertEqual(s['output'], 7509 + 2733 + 6355)
            self.assertEqual((s['accepted'], s['clean_fail']), (1, 1))
            self.assertEqual(s['tokens_per_useful_stage'],
                             round((507836 + 128326 + 187109 + 7509 + 2733 + 6355) / 2))
            self.assertEqual((s['metered'], s['receipts']), (3, 4))
            sig = next(r for r in rs if 'Signoff' in r['name'])
            self.assertEqual(sig['carried'], 1)
            self.assertEqual(sig['logical_key'], 'PRJB-T5-Signoff-20261205')
            self.assertIn('LOWER BOUND', sc.report(sc.summarize(rs), rs))

            recs = sc.budget_records(rs, 'project-b')
            self.assertEqual(len(recs), 3)
            self.assertTrue(all({'at', 'project', 'role', 'ref', 'input_tokens', 'output_tokens',
                                 'cpu_seconds'} <= set(r) for r in recs))

    def test_canonical_block_is_exact(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, 'PRJB-T1-X-20261205__s1__a01',
                  {'stage_outcome': 'accepted',
                   'usage_v1': {'input_tokens': 100, 'cache_read_tokens': 900,
                                'output_tokens': 10, 'complete': False},
                   'child': {'input_tokens': 5, 'output_tokens': 5}})
            r = sc.scan(d)[0]
            self.assertEqual(r['tokens'], (100, 900, 10))
            self.assertIs(r['complete'], False)
            self.assertEqual(r['source'], 'explicit')

    def test_unreadable_receipt_is_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'PRJB-T1-bad-20261205.json').write_text('{', encoding='utf-8')
            r = sc.scan(d)[0]
            self.assertEqual((r['outcome'], r['source']), ('unknown', 'unreadable'))


if __name__ == '__main__':
    unittest.main()
