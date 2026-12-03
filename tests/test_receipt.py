from json import loads
import os
from pathlib import Path
import subprocess
import sys

from typecase.loan_ticket.service import stored
from typecase.desk import Desk, principal
from typecase.domain import ROUTE, replay
from typecase.http_api import dispatch
from typecase.primitives import Problem
from tests import Workspace


class TestReceipt(Workspace):
    def test_empty_result_has_zero_coverage_and_a_named_outcome(self):
        # TRAP-43: an empty positive set has a deliberate zero-coverage state.
        self.install_catalog()
        empty=self.desk.lookup({**self.case['normal'],'query':'-不可用','request':'empty-evidence'},self.reader)
        self.assertEqual(empty['status'],'insufficient_evidence')
        self.assertEqual(empty['rows'],[])
        self.assertEqual(empty['metrics']['query_coverage'],0)

    def test_mixed_batch_matches_single_request(self):
        # TRAP-53: a neighboring query of a different length cannot bias this one.
        self.install_catalog()
        self.install_observations()
        normal=self.case['normal']
        one=self.desk.lookup(normal,self.reader)
        mixed=self.desk.lookup_many({'queries':[{**normal,'query':'unexpectedword '*12,'request':'not-in-domain'},normal]},self.reader)
        self.assertEqual(mixed['decisions'][0]['rows'],[])
        batched = {key:value for key,value in mixed['decisions'][1].items() if key != 'batch_allocation'}
        self.assertEqual(batched,one)
        self.assertNotIn('batch_allocation',one)
        self.assertEqual(mixed['decisions'][1]['batch_allocation']['granted_drawers'],
                         mixed['decisions'][1]['batch_allocation']['considered_drawers'])

    def test_revision_invalidates_every_stage_and_returns_from_new_process(self):
        # TRAP-54: an index built under the old dictionary cannot leak through a publish.
        self.install_catalog()
        self.install_observations()
        first=self.desk.lookup(self.case['normal'],self.reader)
        self.desk.stage(self.case['delta'])
        self.desk.release({'expected':1,'batch':self.case['delta']['batch'],'aliases':self.case['aliases_next']})
        fresh=Desk(self.path).lookup(self.case['normal'],self.reader)
        self.assertNotEqual(first['settings_stamp'],fresh['settings_stamp'])
        self.assertEqual(fresh['versions'],dict(terms=2,index=2,policy=2,receipt=2))
        self.assertIn('复核',fresh['query']['effective'])

    def test_followup_and_retry_reauthorize_revoked_listing(self):
        self.install_catalog()
        self.install_observations()
        question=self.case['normal']
        first=self.desk.lookup(question,self.reader)
        target=first['rows'][0]['key']
        self.desk.update({'event':'access-narrowed','kind':'access','target':target,'revision':1,
                          'at':self.at,'data':{'roles':['reviewer']}})
        retry=self.desk.lookup(question,self.reader)
        follow=self.desk.lookup({**question,'request':'second-look','query':'还有呢','follows':question['request']},self.reader)
        self.assertNotIn(target,{row['key'] for row in retry['rows']})
        self.assertNotIn(target,{row['key'] for row in follow['rows']})
        self.assertTrue(follow['query']['follows_context'])
        other=principal('reader','another-reader')
        with self.assertRaisesRegex(Problem,'UNKNOWN_PREVIOUS_REQUEST'):
            self.desk.lookup({**question,'request':'private','follows':question['request']},other)

    def test_request_id_collision_does_not_overwrite_saved_context(self):
        self.install_catalog()
        self.install_observations()
        original=self.case['normal']
        self.desk.lookup(original,self.reader)
        with self.assertRaisesRegex(Problem,'REQUEST_ID_CONFLICT'):
            self.desk.lookup({**original,'query':'another-word'},self.reader)
        with self.desk.store.transaction() as connection:
            data=stored(connection,':'.join((self.reader.market,self.reader.role,self.reader.name)),original['request'])
        self.assertEqual(data['question'],original['query'])

    def test_end_to_end_replay_reconciles_every_stage(self):
        actual=replay(self.desk)
        self.assertEqual(actual['health']['storage'],'wal')
        self.assertEqual(len(actual['initial_import']['quarantine']),4)
        for name, edition in (('normal',1),('degraded',1),('updated',2),('restored',3)):
            result=actual[name]
            self.assertEqual(set(result['versions'].values()),{edition})
            portions=result['metrics']
            self.assertEqual(portions['considered'],portions['eligible']+portions['withheld'])
        self.assertEqual(actual['rollback']['suppressed'],['archived-proof'])
        self.assertEqual(actual['normal']['rows'][0]['reason'],self.case['expect']['baseline'])

    def test_http_dispatch_permissions_and_normal_result(self):
        status,health=dispatch(self.desk,'GET','/healthz')
        self.assertEqual((status,health['edition']),(200,0))
        with self.assertRaisesRegex(Problem,'OPERATOR_TOKEN_REQUIRED'):
            dispatch(self.desk,'POST','/api/import',self.case['feed'])
        self.install_catalog()
        self.install_observations()
        status,answer=dispatch(self.desk,'POST',ROUTE,self.case['normal'])
        self.assertEqual(status,200)
        self.assertEqual(answer['rows'][0]['reason'],self.case['expect']['baseline'])

    def test_cli_replay_is_structured_and_uses_separate_state(self):
        completed=subprocess.run([sys.executable,'-m','typecase','demo'],cwd=Path(__file__).resolve().parents[1],
                                 env={**os.environ,'PYTHONPATH':'src','PYTHONDONTWRITEBYTECODE':'1'},
                                 capture_output=True,check=True,text=True)
        demo=loads(completed.stdout)
        self.assertEqual(demo['normal']['rows'][0]['reason'],self.case['expect']['baseline'])
        self.assertEqual(demo['rollback']['edition'],3)
        self.assertEqual(self.desk.inspect()['edition'],0)

    def test_batch_isolates_a_faulty_ticket_without_cross_talk(self):
        # 错单不串扰：同批一张单请求键冲突，只隔离该单，其余单照常出回执并落库。
        self.install_catalog()
        self.install_observations()
        item=self.case['normal']
        self.desk.lookup(item,self.reader)
        good={**item,'request':'neighbor-ticket','query':item['query']}
        reply=self.desk.lookup_many({'queries':[good,{**item,'query':'other-query'}]},self.reader)
        self.assertEqual(reply['decisions'][1]['error'],'REQUEST_ID_CONFLICT')
        self.assertEqual(reply['decisions'][1]['position'],1)
        self.assertEqual(reply['decisions'][0]['status'],'matched')
        owner=':'.join((self.reader.market,self.reader.role,self.reader.name))
        with self.desk.store.transaction() as conn:
            self.assertIsNotNone(stored(conn,owner,item['request']))
            self.assertIsNotNone(stored(conn,owner,'neighbor-ticket'))

    def test_single_request_conflict_still_raises(self):
        # 单条入口维持严格语义，不做隔离。
        self.install_catalog()
        self.install_observations()
        item=self.case['normal']
        self.desk.lookup(item,self.reader)
        with self.assertRaisesRegex(Problem,'REQUEST_ID_CONFLICT'):
            self.desk.lookup({**item,'query':'another-word'},self.reader)

    def test_duplicate_request_id_within_a_batch_is_flagged_per_ticket(self):
        self.install_catalog()
        self.install_observations()
        item=self.case['normal']
        reply=self.desk.lookup_many({'queries':[item,item]},self.reader)
        self.assertEqual({entry['error'] for entry in reply['decisions']},{'DUPLICATE_REQUEST_IN_BATCH'})

    def test_persisted_receipts_feed_the_domain_operating_report(self):
        self.install_catalog()
        self.install_observations()
        self.desk.lookup(self.case['normal'],self.reader)
        restarted = Desk(self.path)
        summary = restarted.inspect()['traffic']
        self.assertEqual(summary['recent_receipts'],1)
        self.assertEqual(summary['by_edition'],{'1':1})
        self.assertTrue(summary['drawer_loan']['drawer_offers'])
