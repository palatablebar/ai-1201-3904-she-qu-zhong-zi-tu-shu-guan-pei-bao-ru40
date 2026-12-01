"""M8 出苗失败回执风控裁决与当日配包回归。

覆盖任务给出的三条硬规则：

- 样本不足的科属不能因一次失败被判死（转探索位）；
- 证据充分且持续越界的种源不能留在主篮；
- 解除风控后再失败，主篮与风控状态在同一次裁决中同步。

另外覆盖窗口滑出、旧库迁移、CLI/HTTP 入口与重启持久化。
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request as Call, urlopen

from seedround.http_api import Server
from seedround.loan_manifest.service import Receipts
from seedround.model import Conflict
from seedround.risk_round.adjudicate import (
    adjudicate,
    exploration_keys,
    main_denials,
)
from seedround.risk_round.contracts import ReleaseMarker, RiskPolicy
from seedround.risk_round.scenario import load_risk_sample, replay_shift
from seedround.flow import Desk

ROOT = Path(__file__).resolve().parents[1]
RISK_DATA = ROOT / 'sample_data' / 'risk'


def marker(subject='tomato_lot', at=400, kind='source'):
    return ReleaseMarker(at, kind, subject, 'operator', 'manual release', 1)


class RiskScenarioTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.desk = Desk(self.home)
        self.packet = load_risk_sample('shift.json')
        self.register = load_risk_sample('register.json')
        self.replay = replay_shift(self.desk, self.packet, register=self.register)
        self.daily = self.replay['daily']

    def test_daily_partitions_main_basket_and_exploration_slots(self):
        daily = self.daily
        self.assertEqual(daily['status'], 'ready')
        # 主篮只保留无硬风控、且未被稀疏证据改道的种源。
        self.assertEqual(set(daily['main_keys']), {'good_bean', 'old_brassica'})
        main_keys = [item['key'] for item in daily['main_basket']['items']]
        self.assertNotIn('bad_pea', main_keys)
        self.assertNotIn('tomato_lot', main_keys)
        self.assertNotIn('fern_trial', main_keys)
        # 探索位承接样本稀少的实验科属（含同科属无回执的新批）。
        self.assertEqual(set(daily['exploration_keys']),
                         {'fern_trial', 'fern_seedling', 'moss_trial'})
        self.assertEqual(len(daily['exploration_slots']['items']), 3)
        # 风险剔除计数进入现有配包的 filtered 证据。
        filtered = daily['main_basket']['filtered']
        self.assertEqual(filtered['RISK_CONTROLLED_SOURCE'], 2)
        self.assertEqual(filtered['RISK_SPARSE_EVIDENCE'], 3)
        # 每个展出条目都附带裁决注解。
        for item in daily['main_basket']['items'] + daily['exploration_slots']['items']:
            self.assertIn('risk', item)
            self.assertIn('source_verdict', item['risk'])

    def test_sparse_taxon_single_failure_is_not_condemned(self):
        sources = self.daily['adjudication']['sources']
        taxa = self.daily['adjudication']['taxa']
        fern = sources['fern_trial']
        self.assertEqual(fern['samples'], 1)
        self.assertEqual(fern['failures'], 1)
        self.assertEqual(fern['computed'], 'EXPERIMENT')
        self.assertEqual(fern['effective'], 'exploration')
        self.assertNotEqual(fern['effective'], 'controlled')
        # 科属层面同样裁决为样本不足，并庇护同科属的新批 fern_seedling。
        self.assertEqual(taxa['fern']['computed'], 'EXPERIMENT')
        self.assertIn('fern_seedling', self.daily['exploration_candidates'])
        self.assertIn('INSUFFICIENT_SAMPLES', fern['reasons'])
        self.assertIn('SINGLE_FAILURE_CANNOT_CONDEMN', fern['reasons'])

    def test_sufficient_persistent_source_leaves_main_basket(self):
        bad = self.daily['adjudication']['sources']['bad_pea']
        self.assertEqual(bad['samples'], 3)
        self.assertEqual(bad['streak'], 3)
        self.assertTrue(bad['evidence_sufficient'])
        self.assertTrue(bad['persistent'])
        self.assertEqual(bad['computed'], 'CONTROL')
        self.assertEqual(bad['effective'], 'controlled')
        self.assertEqual(bad['disposition'], 'main_blocked')
        self.assertEqual(self.daily['blocked_keys'], ['bad_pea', 'tomato_lot'])
        controls = {(c['kind'], c['subject']): c['state']
                   for c in self.daily['risk_controls']}
        self.assertEqual(controls[('source', 'bad_pea')], 'controlled')

    def test_incidents_sliding_out_of_window_clear_source(self):
        old = self.daily['adjudication']['sources']['old_brassica']
        self.assertEqual(old['samples'], 0)
        self.assertTrue(old['incident_slid_out'])
        self.assertEqual(old['disposition'], 'window_cleared')
        self.assertIn('INCIDENT_SLID_OUT_OF_WINDOW', old['reasons'])
        self.assertIn('old_brassica', self.daily['main_keys'])
        self.assertNotIn('old_brassica', self.daily['blocked_keys'])

    def test_post_release_failure_syncs_basket_and_control_state(self):
        tomato = self.daily['adjudication']['sources']['tomato_lot']
        self.assertEqual(tomato['release_at'], 359800)
        self.assertTrue(tomato['post_release_failure'])
        self.assertEqual(tomato['effective'], 'controlled')
        self.assertEqual(tomato['disposition'], 'main_blocked')
        syncs = self.daily['syncs']
        self.assertEqual(len(syncs), 1)
        sync = syncs[0]
        self.assertEqual(sync['subject'], 'tomato_lot')
        self.assertEqual(sync['from'], 'released')
        self.assertEqual(sync['to'], 'controlled')
        self.assertEqual(sync['reason'], 'POST_RELEASE_FAILURE')
        self.assertEqual(sync['failure_at'], 363400)
        # 风控视图与主篮使用同一次裁决，结论必须一致。
        control = next(c for c in self.daily['risk_controls']
                       if c['kind'] == 'source' and c['subject'] == 'tomato_lot')
        self.assertEqual(control['state'], 'controlled')
        self.assertEqual(control['sync']['reason'], 'POST_RELEASE_FAILURE')
        self.assertNotIn('tomato_lot', self.daily['main_keys'])
        # 台账材料化状态已落盘。
        states = {(s['kind'], s['subject']): s['state'] for s in self.desk.risk.states()}
        self.assertEqual(states[('source', 'tomato_lot')], 'controlled')

    def test_adjudication_survives_restart_and_is_reproducible(self):
        restarted = Desk(self.home)
        markers = restarted.risk.markers()
        self.assertEqual(markers[('source', 'tomato_lot')].release_at, 359800)
        again = restarted.daily(self.packet)
        self.assertEqual(again['main_keys'], self.daily['main_keys'])
        self.assertEqual(again['exploration_keys'], self.daily['exploration_keys'])
        self.assertEqual(len(again['syncs']), 1)
        board = restarted.risk_board({'at': 365200})
        self.assertEqual(board['sources']['bad_pea']['effective'], 'controlled')
        self.assertTrue(board['syncs_pending'][0]['subject'] == 'tomato_lot')

    def test_release_guards_revision_and_epoch(self):
        # 场景中的 tomato 释放已落修订号 1；同号再解除属于陈旧修订。
        with self.assertRaisesRegex(Conflict, 'STALE_RISK_RELEASE'):
            self.desk.risk_release({'at': 400000, 'subject': 'tomato_lot', 'revision': 1})
        # 激活代际不匹配时先被代际校验拒绝。
        with self.assertRaisesRegex(Conflict, 'STALE_EPOCH'):
            self.desk.risk_release({'at': 400000, 'subject': 'good_bean',
                                    'expected_epoch': 99})
        # 新主体以修订号 1 解除可以落账；更大的修订号可再次更新。
        first = self.desk.risk_release({'at': 400000, 'subject': 'good_bean',
                                       'revision': 1, 'expected_epoch': 1})
        self.assertEqual(first['revision'], 1)
        second = self.desk.risk_release({'at': 400100, 'subject': 'good_bean', 'revision': 3})
        self.assertEqual(second['revision'], 3)
        with self.assertRaisesRegex(Conflict, 'STALE_RISK_RELEASE'):
            self.desk.risk_release({'at': 400200, 'subject': 'good_bean', 'revision': 2})

    def test_http_routes_serve_daily_and_board(self):
        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'

                def post(path, payload):
                    req = Call(base + path, data=json.dumps(payload).encode(),
                               headers={'Content-Type': 'application/json'})
                    with urlopen(req, timeout=5) as res:
                        self.assertEqual(res.status, 200)
                        return json.load(res)

                routes = json.loads(urlopen(base + '/routes', timeout=5).read())
                self.assertIn('/daily-basket', routes['POST'])
                self.assertIn('/risk-controls', routes['POST'])
                daily = post('/daily-basket', self.packet)
                self.assertEqual(set(daily['main_keys']), {'good_bean', 'old_brassica'})
                board = post('/risk-controls', {'at': 365200})
                self.assertEqual(board['sources']['tomato_lot']['effective'], 'controlled')
                released = post('/risk-release', {'at': 400000, 'subject': 'good_bean'})
                self.assertEqual(released['action'], 'release')
            finally:
                server.shutdown()
                runner.join(timeout=3)


class AdjudicationEngineTest(unittest.TestCase):
    def evaluate(self, events, rows=None, policy=None, at=1000, markers=None):
        policy = policy or RiskPolicy()
        rows = rows if rows is not None else {'x': {'group': 'g'}}
        key_group = {key: row['group'] for key, row in rows.items()}
        return adjudicate(events, rows, key_group, policy, at, markers or {})

    def test_sparse_single_failure_is_experiment_not_control(self):
        events = [{'event': 'e1', 'at': 100, 'failed': True, 'key': 'x', 'taxon': None}]
        sources, taxa, syncs = self.evaluate(events)
        verdict = sources['x']
        self.assertEqual(verdict['computed'], 'EXPERIMENT')
        self.assertEqual(verdict['effective'], 'exploration')
        self.assertEqual(syncs, [])
        slots = exploration_keys({'x': {'group': 'g'}}, sources, taxa)
        self.assertEqual(slots, ('x',))
        denials = main_denials(sources, slots)
        self.assertEqual(denials['x'], 'RISK_SPARSE_EVIDENCE')

    def test_sufficient_consecutive_failures_block(self):
        policy = RiskPolicy(min_samples=3, streak_limit=2)
        events = [{'event': f'e{i}', 'at': 100 + i * 100, 'failed': True, 'key': 'bad'}
                  for i in range(3)]
        rows = {'bad': {'group': 'g'}}
        sources, taxa, _ = self.evaluate(events, rows=rows, policy=policy)
        verdict = sources['bad']
        self.assertEqual(verdict['computed'], 'CONTROL')
        self.assertEqual(verdict['disposition'], 'main_blocked')
        slots = exploration_keys(rows, sources, taxa)
        self.assertEqual(slots, ())
        self.assertEqual(main_denials(sources, slots)['bad'], 'RISK_CONTROLLED_SOURCE')

    def test_rate_breach_without_long_streak(self):
        policy = RiskPolicy(min_samples=4, streak_limit=9, failure_rate=0.6, min_failures=2)
        events = [
            {'event': 'f1', 'at': 100, 'failed': True, 'key': 'x'},
            {'event': 's1', 'at': 200, 'failed': False, 'key': 'x'},
            {'event': 'f2', 'at': 300, 'failed': True, 'key': 'x'},
            {'event': 'f3', 'at': 400, 'failed': True, 'key': 'x'},
        ]
        sources, _, _ = self.evaluate(events, policy=policy)
        self.assertEqual(sources['x']['streak'], 2)
        self.assertEqual(sources['x']['computed'], 'CONTROL')

    def test_old_incidents_slide_out(self):
        policy = RiskPolicy(window_seconds=1000)
        events = [{'event': f'e{i}', 'at': 100 + i * 100, 'failed': True, 'key': 'old'}
                  for i in range(3)]
        rows = {'old': {'group': 'g'}}
        sources, taxa, _ = self.evaluate(events, rows=rows, policy=policy, at=100000)
        verdict = sources['old']
        self.assertEqual(verdict['samples'], 0)
        self.assertTrue(verdict['incident_slid_out'])
        self.assertEqual(verdict['disposition'], 'window_cleared')
        self.assertEqual(exploration_keys(rows, sources, taxa), ())
        self.assertEqual(main_denials(sources, ()), {})

    def test_release_without_recurrence_restores_main(self):
        events = [{'event': f'e{i}', 'at': 100 + i * 100, 'failed': True, 'key': 'x'}
                  for i in range(3)]
        mark = marker(at=400)
        sources, _, syncs = self.evaluate(events, markers={('source', 'x'): mark})
        self.assertEqual(sources['x']['effective'], 'released')
        self.assertEqual(sources['x']['disposition'], 'released_main')
        self.assertEqual(syncs, [])
        self.assertEqual(main_denials(sources, ()), {})

    def test_post_release_failure_resyncs(self):
        events = [{'event': f'e{i}', 'at': 100 + i * 100, 'failed': True, 'key': 'x'}
                  for i in range(3)]
        events.append({'event': 'post', 'at': 500, 'failed': True, 'key': 'x'})
        mark = marker(at=400)
        sources, _, syncs = self.evaluate(events, markers={('source', 'x'): mark})
        self.assertTrue(sources['x']['post_release_failure'])
        self.assertEqual(sources['x']['effective'], 'controlled')
        self.assertEqual(syncs[0]['reason'], 'POST_RELEASE_FAILURE')
        self.assertEqual(syncs[0]['failure_at'], 500)

    def test_sparse_taxon_protects_sibling_source(self):
        rows = {'a': {'group': 'g'}, 'b': {'group': 'g'}}
        events = [{'event': 'e1', 'at': 100, 'failed': True, 'key': 'a'}]
        sources, taxa, _ = self.evaluate(events, rows=rows)
        self.assertEqual(taxa['g']['computed'], 'EXPERIMENT')
        self.assertEqual(exploration_keys(rows, sources, taxa), ('a', 'b'))

    def test_unattributed_receipts_do_not_condemn(self):
        events = [{'event': 'u', 'at': 100, 'failed': True, 'key': None, 'taxon': None}]
        rows = {'x': {'group': 'g'}}
        sources, taxa, _ = self.evaluate(events, rows=rows)
        self.assertEqual(sources['x']['computed'], 'INACTIVE')
        self.assertEqual(taxa['g']['computed'], 'INACTIVE')


class CorrelationMigrationTest(unittest.TestCase):
    def test_old_schema_migrates_and_allows_multiple_receipts_per_run(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as scratch:
            db = Path(scratch) / 'service.db'
            conn = sqlite3.connect(db)
            conn.executescript(
                '''
                CREATE TABLE decisions (
                    release INTEGER NOT NULL, ticket TEXT NOT NULL, at INTEGER NOT NULL,
                    destination TEXT NOT NULL, token TEXT NOT NULL, contents TEXT NOT NULL,
                    PRIMARY KEY(release,ticket)) WITHOUT ROWID;
                CREATE TABLE correspondence (
                    ticket TEXT NOT NULL, release INTEGER NOT NULL, verified_at INTEGER NOT NULL,
                    handle TEXT NOT NULL UNIQUE, outcome INTEGER NOT NULL,
                    PRIMARY KEY(release,ticket),
                    FOREIGN KEY(release,ticket) REFERENCES decisions(release,ticket)
                ) WITHOUT ROWID;
                INSERT INTO decisions VALUES (1,'run-old',100,'standard','hash','{}');
                INSERT INTO correspondence VALUES ('run-old',1,120,'evt-old',1);
                ''')
            conn.commit()
            conn.close()

            receipts = Receipts(db)
            events = receipts.risk_events(1000)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['event'], 'evt-old')
            self.assertTrue(events[0]['failed'])
            self.assertIsNone(events[0]['key'])

            # 迁移后同一 run 可挂多条归因回执，handle 仍幂等。
            for handle, key, at in (('evt-new-1', 'k1', 130), ('evt-new-2', 'k2', 140)):
                reply = receipts.record_outcome(
                    {'event': handle, 'run': 'run-old', 'epoch': 1,
                     'at': at, 'failed': True, 'key': key})
                self.assertFalse(reply['duplicate'])
            again = receipts.record_outcome(
                {'event': 'evt-new-1', 'run': 'run-old', 'epoch': 1,
                 'at': 130, 'failed': True, 'key': 'k1'})
            self.assertTrue(again['duplicate'])
            self.assertEqual(len(receipts.risk_events(1000)), 3)


class RiskDemoCliTest(unittest.TestCase):
    def test_risk_demo_command_prints_daily_result(self):
        env = dict(os.environ)
        env['PYTHONPATH'] = str(ROOT / 'src')
        output = subprocess.check_output(
            [sys.executable, '-m', 'seedround', 'risk-demo'],
            cwd=str(ROOT), env=env, text=True, timeout=30)
        result = json.loads(output)
        daily = result['daily']
        self.assertEqual(set(daily['main_keys']), {'good_bean', 'old_brassica'})
        self.assertEqual(set(daily['exploration_keys']),
                         {'fern_trial', 'fern_seedling', 'moss_trial'})
        self.assertEqual(len(daily['syncs']), 1)


if __name__ == '__main__':
    unittest.main()
