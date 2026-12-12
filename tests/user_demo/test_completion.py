"""Incomplete results and historical logs must not become fresh health claims."""
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock,patch
from agent.user_demo.advice import recommend
from agent.user_demo.profile import DemoFailure,exclusive
from test_verification import sample
import test_rollback as _rollback_tests


def healthy():
    return dict(check_config=dict(status='ok',data=dict(valid=True),evidence=[]),
        service_status=dict(status='ok',data=dict(active_state='active'),evidence=[]),
        verify_fix=sample())


class RecommendationCompletionTests(unittest.TestCase):
    def test_partial_error_or_unknown_cannot_be_healthy(self):
        for tool in ('check_config','verify_fix'):
            for status in ('partial','error'):
                value=healthy();value[tool]['status']=status
                with self.subTest(tool=tool,status=status):self.assertNotEqual(recommend(value)['cause'],'healthy')
        value=healthy();value['verify_fix']['data']['overall_result']='unknown'
        self.assertNotEqual(recommend(value)['cause'],'healthy')
        value=healthy();value['verify_fix']['data']['checks'].pop()
        self.assertNotEqual(recommend(value)['cause'],'healthy')

    def test_later_verified_health_overrides_earlier_inactive_snapshot(self):
        value=healthy();value['service_status']['data']['active_state']='inactive'
        self.assertEqual(recommend(value)['cause'],'healthy')

    def test_old_502_log_does_not_override_fresh_passing_http(self):
        log=dict(evidence=[dict(evidence_id='old-log',excerpt='status=502; connect() failed upstream')])
        self.assertEqual(recommend(healthy(),log)['cause'],'healthy')


class RollbackCompletionTests(unittest.IsolatedAsyncioTestCase):
    setUp = _rollback_tests.RollbackTests.setUp
    async def test_failed_or_partial_config_does_not_authorize_proposal(self):
        for value in (dict(status='error',data=None),dict(status='partial',data=dict(valid=False))):
            with patch('agent.user_demo.session.diagnose',new=AsyncMock(return_value=(__import__('agent.coordinator',fromlist=['Report']).Report('limited'),dict(check_config=value),dict(cleanup_pending=False)))):
                with self.subTest(value=value),self.assertRaisesRegex(DemoFailure,'NO_CONFIRMED_CONFIG_FAILURE'):
                    await self.manager.propose()
            self.assertIsNone(self.manager.action)

    async def test_naive_checkpoint_timestamp_is_skipped(self):
        record=json.loads((self.root/'history'/('checkpoint-'+'b'*32+'.json')).read_text())
        record['at']='2026-12-12T00:00:00'
        exclusive(self.root/'history'/('checkpoint-'+'c'*32+'.json'),json.dumps(record).encode())
        from agent.user_demo.rollback import good_checkpoint
        self.assertEqual(good_checkpoint()[1]['at'],'2026-12-11T00:00:00Z')

    async def test_audit_cleanup_pending_cannot_certify_recovery(self):
        from agent.coordinator import Report
        from agent.user_demo import rollback as rollback
        action=await self.manager.propose()
        with patch.object(rollback,'validate_candidate',new=AsyncMock()),patch('agent.user_demo.__main__.replace_config'),patch('agent.user_demo.__main__.systemctl',new=AsyncMock(return_value=0)),patch('agent.user_demo.__main__.wait_http',new=AsyncMock()),patch('agent.user_demo.session.diagnose',new=AsyncMock(return_value=(Report('limited'),healthy(),dict(cleanup_pending=True)))),patch('agent.session_report.render_session_report',return_value='fixture only'),patch('agent.cli.report_store.save_report',return_value='reports/fixture.md'):
            result=await self.manager.rollback_config(action['action_id'],action['action_id'])
        self.assertEqual(result['state'],'verification_incomplete')
        self.assertTrue(result['cleanup_pending'])

class StartupDiagnosticTests(unittest.TestCase):
    def test_service_precheck_relays_only_actual_checked_diagnostic(self):
        import contextlib,io
        from agent.user_demo import profile
        for valid,expected in ((False,1),(True,0)):
            sink=io.StringIO()
            with self.subTest(valid=valid),patch.object(profile.sys,'argv',['profile','--test']),patch.object(profile.os,'geteuid',return_value=1000),patch.object(profile,'ready',return_value=b'private'),patch.object(profile,'allowed'),patch.object(profile.os,'execve') as execute,patch('agent.user_demo.collect.config',new=AsyncMock(return_value=(dict(valid=valid,message='actual bounded diagnostic'),[]))) as check,contextlib.redirect_stderr(sink):
                self.assertEqual(profile.serve(),expected)
            execute.assert_not_called();check.assert_awaited_once()
            self.assertEqual(sink.getvalue(),'actual bounded diagnostic\n')

    def test_startup_error_does_not_echo_exception_or_claim_check_passed(self):
        import contextlib,io
        from agent.user_demo import profile
        sink=io.StringIO()
        with patch.object(profile.sys,'argv',['profile','--test']),patch.object(profile.os,'geteuid',return_value=1000),patch.object(profile,'ready',return_value=b'private'),patch.object(profile,'allowed'),patch.object(profile.os,'execve'),patch('agent.user_demo.collect.config',new=AsyncMock(side_effect=RuntimeError('private-synthetic-canary'))),contextlib.redirect_stderr(sink):
            self.assertEqual(profile.serve(),2)
        self.assertNotIn('private-synthetic-canary',sink.getvalue())
