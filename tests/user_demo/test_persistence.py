"""Crash/reopen state is history, never a renewed approval or an auto retry."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock

from agent.user_demo.state_store import StateStore
from agent.user_demo.profile import exclusive,DemoFailure
from agent.user_demo.rollback import Rollback
from agent.user_demo.web import Workspace


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);os.chmod(self.root,0o700)
        for name in ('run','history','conf','logs'):(self.root/name).mkdir(mode=0o700)
        exclusive(self.root/'conf/nginx.conf',b'private test config')
        for module in ('agent.user_demo.state_store','agent.user_demo.rollback','agent.user_demo.web'):
            p=patch(module+'.ROOT',self.root);p.start();self.addCleanup(p.stop)

    def action(self,state='proposed'):
        return dict(action_id='a'*32,tool='rollback_config',unit='lla-nginx-demo.service',
                    bad_sha256='b'*64,good_sha256='c'*64,state=state,cleanup_pending=False,
                    expires_at='2099-01-01T00:00:00Z',executed=None)

    def test_atomic_private_roundtrip_and_bad_target_refused(self):
        store=StateStore('demo');store.save(dict(state=dict(phase='done'),report=None))
        self.assertEqual(store.load()['state']['phase'],'done')
        self.assertEqual(store.path.stat().st_mode&0o777,0o600)
        store.path.unlink();target=self.root/'private';exclusive(target,b'unchanged')
        store.path.symlink_to(target)
        with self.assertRaises(DemoFailure):store.save(dict(state={}))
        self.assertEqual(target.read_bytes(),b'unchanged')
        self.assertFalse(list((self.root/'run').glob('pending-state-*')))

    def test_no_plain_secret_or_duplicate_json_is_loaded(self):
        store=StateStore('demo')
        with self.assertRaises(DemoFailure):store.save(dict(question='MYSQL_PWD=private-canary'))
        self.assertFalse(store.path.exists())
        exclusive(store.path,b'{"version":1,"version":1,"payload":{}}')
        with self.assertRaises(DemoFailure):store.load()

    def test_proposal_expires_on_restart_never_reinstates_confirmation(self):
        StateStore('rollback').save(dict(action=self.action()))
        recovered=Rollback(persistent=True).snapshot()
        self.assertEqual(recovered['state'],'expired');self.assertTrue(recovered['recovered'])
        self.assertFalse(recovered['cleanup_pending'])

    def test_unknown_execution_stays_blocked_after_reopen(self):
        a=self.action('executing');a['cleanup_pending']=True
        StateStore('rollback').save(dict(action=a))
        with patch('agent.user_demo.web.diagnose') as diagnose:
            owner=Workspace(persistent=True)
        diagnose.assert_not_called()
        self.assertTrue(owner.snapshot()['cleanup_pending'])
        self.assertEqual(owner.snapshot()['error'],'RECOVERY_REQUIRED')
        with self.assertRaises(Exception):owner.start('propose',{})

    def test_reopens_completed_snapshot_and_report_as_historical(self):
        from agent.cli.report_store import save_report
        report=save_report('saved.md','safe retained report',parent_path=self.root)
        state=dict(phase='done',cleanup_pending=False,report=str(report),timeline=[],results={},operation='diagnose')
        StateStore('demo').save(dict(state=state,report=str(report)))
        owner=Workspace(persistent=True)
        self.assertTrue(owner.snapshot()['recovered_history']);self.assertEqual(owner.report,'safe retained report')
        self.assertIsNone(owner.worker)

    def test_interrupted_diagnosis_is_not_dispatched_on_load(self):
        StateStore('demo').save(dict(state=dict(phase='running',operation='diagnose',cleanup_pending=True),report=None))
        with patch('agent.user_demo.web.diagnose') as diagnose:owner=Workspace(persistent=True)
        diagnose.assert_not_called();self.assertEqual(owner.snapshot()['error'],'SESSION_INTERRUPTED')
        self.assertTrue(owner.snapshot()['cleanup_pending'])

    def test_reset_closes_unknown_without_claiming_old_execution(self):
        from agent.user_demo.state_store import retire_after_operator_reset
        StateStore('rollback').save(dict(action=self.action('execution_unknown')))
        retire_after_operator_reset()
        self.assertIsNone(Rollback(persistent=True).snapshot())
        self.assertEqual(StateStore('rollback').load()['event'],'operator_reset')

    def test_test_local_approval_objects_do_not_touch_production_snapshot(self):
        store=StateStore('rollback');store.save(dict(action=self.action()))
        manager=Rollback();manager.action=self.action('verified');manager.record('test')
        self.assertEqual(store.load()['action']['state'],'proposed')

    def test_invalid_saved_action_fails_closed(self):
        for value in ({},dict(self.action(),state='auto_approved'),dict(self.action(),cleanup_pending='false')):
            with self.subTest(value=value):
                StateStore('rollback').save(dict(action=value))
                with self.assertRaises(DemoFailure):Rollback(persistent=True)

    def test_system_history_and_report_reopen_without_dispatch(self):
        import asyncio
        from agent.web import DiagnosisOwner
        from agent.coordinator import Report
        async def fixture(*a,**kw):return Report('limited'),{}
        store=StateStore('system');owner=DiagnosisOwner(runner=fixture,store=store)
        job=owner.start(dict(question='Đọc dữ liệu fixture',scope='service'))
        owner.thread.join(10);self.assertFalse(owner.thread.is_alive())
        self.assertEqual(owner.snapshot()['phase'],'done')
        with patch('agent.web.drive') as drive:reopened=DiagnosisOwner(store=store)
        drive.assert_not_called();self.assertIsNone(reopened.thread)
        self.assertEqual(reopened.history_list()[0]['id'],job)
        self.assertEqual(reopened.artifact(job),owner.artifact(job))
        self.assertTrue(reopened.snapshot()['recovered_history'])

    def test_interrupted_system_session_remains_unknown_not_retried(self):
        from agent.web import DiagnosisOwner,WebError
        store=StateStore('system');store.save(dict(state=dict(phase='running',cleanup_pending=True),history=[],report=None))
        reopened=DiagnosisOwner(store=store)
        self.assertEqual(reopened.snapshot()['error'],'SESSION_INTERRUPTED')
        self.assertTrue(reopened.snapshot()['cleanup_pending'])
        with self.assertRaises(WebError):reopened.start(dict(question='Read',scope='service'))

    def test_invalid_or_duplicate_system_history_rejected(self):
        from agent.web import DiagnosisOwner,WebError
        store=StateStore('system');store.save(dict(state=dict(phase='done'),history=[[{},'fake']],report='fake'))
        with self.assertRaises(WebError):DiagnosisOwner(store=store)

    def test_escaped_markdown_is_separate_from_filtered_snapshot(self):
        from agent.web import DiagnosisOwner
        owner=DiagnosisOwner(store=StateStore('system'))
        owner.state.update(id='a'*32,phase='done')
        owner.report_text='Already-rendered safe artifact: http\\:\\/\\/127\\.0\\.0\\.1\\:8080'
        owner._persist()
        saved=StateStore('system').load()
        self.assertEqual(saved['report'],'system-'+('a'*32)+'.md')
        self.assertNotIn('Already-rendered',json.dumps(saved))
        self.assertEqual(DiagnosisOwner(store=StateStore('system')).artifact('a'*32),owner.report_text)

    def test_failed_intent_save_never_dispatches_and_is_not_stuck_running(self):
        from agent.web import DiagnosisOwner,WebError
        owner=Workspace();owner.store=Mock();owner.store.save.side_effect=DemoFailure('STATE_SAVE_FAILED')
        with patch.object(owner,'_work') as work,self.assertRaises(WebError):
            owner.start('diagnose',dict(question='read',direct=True))
        work.assert_not_called();self.assertIsNone(owner.worker)
        self.assertEqual(owner.snapshot()['phase'],'error');self.assertFalse(owner.snapshot()['cleanup_pending'])
        system=DiagnosisOwner();system.store=Mock();system.store.save.side_effect=OSError()
        with patch.object(system,'_work') as work,self.assertRaises(WebError):
            system.start(dict(question='read',scope='service'))
        work.assert_not_called();self.assertIsNone(system.thread)
        self.assertFalse(system.snapshot()['cleanup_pending'])

    def test_config_diff_roundtrip_uses_config_filter_not_json_parser(self):
        from agent.user_demo.rollback import redacted_diff
        from agent.user_demo.profile import template
        good=template();bad=good.replace(b'worker_processes 1;',b'worker_processes 1')
        diff=redacted_diff(bad,good)
        store=StateStore('rollback');store.save(dict(action=dict(self.action(),diff=diff)))
        self.assertEqual(store.load()['action']['diff'],diff)
        for secret in ('MYSQL_PWD=persistence-diff-canary','https://user:persistence-diff-canary@example.test/'):
            with self.subTest(secret_type=secret.split('=')[0]),self.assertRaises(DemoFailure):
                store.save(dict(action=dict(self.action(),diff=diff+'\n+'+secret)))
        self.assertNotIn('persistence-diff-canary',store.path.read_text())

    def test_checked_nginx_source_line_roundtrip_and_secret_fail_closed(self):
        snippet='events { worker_connectionz 64; }'
        x=dict(file='<demo>/conf/nginx.conf',line=4,context_status='HASH_MATCHED',line_preview=snippet)
        store=StateStore('demo')
        payload=dict(state=dict(phase='done',extraction=x,audit=dict(extraction=x)),report=None)
        store.save(payload)
        self.assertEqual(store.load()['state']['extraction']['line_preview'],snippet)
        for secret in ('MYSQL_PWD=persistence-source-canary','https://user:persistence-source-canary@example.test/',
                       'set $MYSQL_PWD persistence-source-canary;', '{"token":"persistence-source-canary"}'):
            with self.subTest(kind=secret[:10]):
                bad=dict(x,line_preview=secret)
                with self.assertRaises(DemoFailure):
                    store.save(dict(state=dict(extraction=bad,audit=dict(extraction=bad))))
        self.assertNotIn('persistence-source-canary',store.path.read_text())
