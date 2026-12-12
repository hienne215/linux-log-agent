import json,os,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch,AsyncMock,Mock
from agent.user_demo import rollback as r
from agent.user_demo.profile import DemoFailure,digest,exclusive,private_read,template
from agent.coordinator import Report


class RollbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);os.chmod(self.root,0o700)
        for n in ('conf','logs','run','history'):(self.root/n).mkdir(mode=0o700)
        self.config=self.root/'conf/nginx.conf';exclusive(self.config,b'bad config line 7;')
        self.patchers=[patch.object(r,'ROOT',self.root),patch.object(r,'CONFIG',self.config),patch.object(r,'ready',side_effect=lambda:private_read(self.config)),patch.object(r,'allowed',side_effect=lambda v:v)]
        for p in self.patchers:p.start();self.addCleanup(p.stop)
        self.good=b'good config;';self.copy='validated-good-'+'a'*32+'.conf';exclusive(self.root/'history'/self.copy,self.good)
        record=dict(version=1,unit='lla-nginx-demo.service',at='2026-12-11T00:00:00Z',config_sha256=digest(self.good),copy=self.copy,
            http=[dict(excerpt='status=200; instance_marker=true')],nginx_test=[dict(excerpt='hash; exit=0\nsyntax is ok')])
        exclusive(self.root/'history'/('checkpoint-'+'b'*32+'.json'),json.dumps(record).encode())
        self.manager=r.Rollback();self.before=dict(check_config=dict(status='ok',data=dict(valid=False)))
        self.read=patch('agent.user_demo.session.diagnose',new=AsyncMock(return_value=(Report('limited'),self.before,dict(cleanup_pending=False))));self.read.start();self.addCleanup(self.read.stop)
        p=patch('agent.user_demo.__main__.deployment');p.start();self.addCleanup(p.stop)
    async def propose(self):return await self.manager.propose()
    async def test_requires_exact_human_confirmation(self):
        a=await self.propose()
        with self.assertRaisesRegex(DemoFailure,'EXACT_ACTION_ID_REQUIRED'):await self.manager.rollback_config(a['action_id'],'approved by model')
        self.assertEqual(private_read(self.config),b'bad config line 7;');self.assertEqual(self.manager.snapshot()['state'],'proposed')
    async def test_expired(self):
        a=await self.propose();self.manager.deadline=time.monotonic()-1
        with self.assertRaisesRegex(DemoFailure,'APPROVAL_EXPIRED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
    async def test_changed_bad_hash_denied(self):
        a=await self.propose();self.config.write_bytes(b'another error;')
        with self.assertRaisesRegex(DemoFailure,'CONFIG_CHANGED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
        self.assertEqual(private_read(self.config),b'another error;')
    async def test_changed_good_hash_denied(self):
        a=await self.propose();(self.root/'history'/self.copy).write_bytes(b'changed')
        with self.assertRaisesRegex(DemoFailure,'NO_VALIDATED_GOOD_CONFIG'):await self.manager.rollback_config(a['action_id'],a['action_id'])
    async def test_no_good_checkpoint(self):
        (self.root/'history'/self.copy).unlink()
        with self.assertRaisesRegex(DemoFailure,'NO_VALIDATED_GOOD_CONFIG'):await self.propose()
    async def test_nginx_test_failure_before_replace(self):
        a=await self.propose()
        with patch.object(r,'validate_candidate',new=AsyncMock(side_effect=DemoFailure('RESTORE_NGINX_TEST_FAILED'))),patch('agent.user_demo.__main__.replace_config') as change:
            with self.assertRaisesRegex(DemoFailure,'RESTORE_NGINX_TEST_FAILED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
            change.assert_not_called()
    async def test_changed_while_nginx_test_denied(self):
        a=await self.propose()
        async def mutate(data):self.config.write_bytes(b'changed during check;')
        with patch.object(r,'validate_candidate',new=mutate),patch('agent.user_demo.__main__.replace_config') as change:
            with self.assertRaisesRegex(DemoFailure,'CONFIG_CHANGED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
            change.assert_not_called()
    async def test_candidate_failure_cleanup_and_no_write(self):
        with patch.object(r,'sandbox',return_value=('fixed',str(self.root/'conf'))),patch.object(r,'run',new=AsyncMock(return_value=(1,b'',b'syntax error'))):
            with self.assertRaisesRegex(DemoFailure,'RESTORE_NGINX_TEST_FAILED'):await r.validate_candidate(self.good)
        self.assertEqual(list((self.root/'run').glob('candidate-*')),[])
        self.assertEqual(private_read(self.config),b'bad config line 7;')
    async def test_private_backup_precedes_atomic_replace(self):
        from agent.user_demo.__main__ import replace_config
        with patch('agent.user_demo.__main__.ROOT',self.root),patch('agent.user_demo.__main__.CONFIG',self.config),patch('agent.user_demo.__main__.ready',side_effect=lambda:private_read(self.config)):
            replace_config(self.good)
        copies=list((self.root/'history').glob('before-operator-change-*.conf'));self.assertEqual(len(copies),1)
        self.assertEqual(private_read(copies[0]),b'bad config line 7;');self.assertEqual(private_read(self.config),self.good)
    async def test_diff_redacts_and_does_not_accept_paths(self):
        text=r.redacted_diff(b'password=synthetic-private-value\n',b'password=another-private-value\n')
        self.assertNotIn('synthetic-private-value',text);self.assertNotIn('another-private-value',text)
        record=json.loads(private_read(self.root/'history'/('checkpoint-'+'b'*32+'.json')));record['copy']='../../other'
        (self.root/'history'/('checkpoint-'+'b'*32+'.json')).write_text(json.dumps(record))
        with self.assertRaises(DemoFailure):r.good_checkpoint()
    async def test_lock_blocks_second_operator(self):
        with r.operation_lock():
            with self.assertRaisesRegex(DemoFailure,'DEMO_BUSY'):
                with r.operation_lock():pass
    async def test_reject_no_approval_side_effects(self):
        a=await self.propose();self.assertEqual(self.manager.reject(a['action_id'])['state'],'rejected')
        with self.assertRaisesRegex(DemoFailure,'ACTION_ALREADY_CONSUMED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
    async def test_success_backup_one_restart_and_consumed_action(self):
        a=await self.propose()
        from agent.user_demo.collect import stamp,UNIT,SOURCE
        at=stamp()
        checks=[dict(check_type=kind,result='pass',evidence_refs=[key])
                for kind,key in [('service_active','service'),('http_health','http')]]
        evidence=[dict(evidence_id=key,source=SOURCE+source,unit=UNIT,observed_at=at,redacted=True,truncated=False)
                  for key,source in [('service','systemctl.user.v1'),('http','http.loopback.v1')]]
        after={'check_config':{'status':'ok','data':{'valid':True}},'verify_fix':dict(status='ok',started_at=at,completed_at=at,evidence=evidence,
            data=dict(unit=UNIT,action_id=None,baseline_evidence_refs=[],verified_at=at,overall_result='pass',checks=checks))}
        def replace(value):
            exclusive(self.root/'history'/'test-bad-backup.conf',private_read(self.config));self.config.write_bytes(value)
        with patch.object(r,'validate_candidate',new=AsyncMock()),patch('agent.user_demo.__main__.replace_config',side_effect=replace),patch('agent.user_demo.__main__.systemctl',new=AsyncMock(return_value=0)) as start,patch('agent.user_demo.__main__.wait_http',new=AsyncMock()),patch('agent.user_demo.session.diagnose',new=AsyncMock(return_value=(Report('limited'),after,dict(cleanup_pending=False)))),patch('agent.session_report.render_session_report',return_value='safe report'),patch('agent.cli.report_store.save_report',return_value='reports/safe.md'):
            result=await self.manager.rollback_config(a['action_id'],a['action_id'])
            self.assertEqual(result['state'],'verified');self.assertTrue(result['executed']);self.assertFalse(result['cleanup_pending'])
            start.assert_awaited_once_with('restart')
            with self.assertRaisesRegex(DemoFailure,'ACTION_ALREADY_CONSUMED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
            self.assertEqual(start.await_count,1)
        self.assertEqual(private_read(self.root/'history/test-bad-backup.conf'),b'bad config line 7;')
    async def test_restart_failure_does_not_retry(self):
        a=await self.propose()
        with patch.object(r,'validate_candidate',new=AsyncMock()),patch('agent.user_demo.__main__.replace_config'),patch('agent.user_demo.__main__.systemctl',new=AsyncMock(return_value=1)) as start:
            with self.assertRaisesRegex(DemoFailure,'RESTART_FAILED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
            start.assert_awaited_once();self.assertNotEqual(self.manager.snapshot()['state'],'verified')
        self.assertTrue(self.manager.snapshot()['configuration_restored'])
        self.assertTrue(self.manager.snapshot()['executed'])
        self.assertFalse(self.manager.snapshot()['restart_succeeded'])
    async def test_expiry_during_validation(self):
        a=await self.propose()
        async def expire(data):self.manager.deadline=time.monotonic()-1
        with patch.object(r,'validate_candidate',new=expire),patch('agent.user_demo.__main__.replace_config') as change:
            with self.assertRaisesRegex(DemoFailure,'APPROVAL_EXPIRED'):await self.manager.rollback_config(a['action_id'],a['action_id'])
            change.assert_not_called()

    async def test_nginx_secret_directives_redacted_or_fail_closed(self):
        for line in (b'set $password "private-value";\n',b'add_header X-API-Key "private-value";\n'):
            self.assertNotIn('private-value',r.safe_config(line))
        with self.assertRaisesRegex(DemoFailure,'DIFF_REDACTION_UNCERTAIN'):
            r.safe_config(b'set $password "multi\nprivate-value";\n')

    async def test_actual_nginx_config_braces_are_not_misparsed_as_json(self):
        good=template(self.root);bad=good.replace(b'worker_processes 1;',b'worker_processes wrong;')
        result=r.redacted_diff(bad,good)
        self.assertIn('worker_processes wrong;',result);self.assertIn('worker_processes 1;',result)
        self.assertNotIn(str(self.root),result)
