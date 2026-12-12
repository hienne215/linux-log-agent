"""Negative canonical results must never certify demo recovery."""
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock

from agent.user_demo.binding import Router
from agent.user_demo.collect import SOURCE, UNIT, stamp
from agent.mcp_client import ToolResult, MCPClientError


def sample():
    at=stamp()
    evidence=[dict(evidence_id='ev-'+key,source=SOURCE+source,observed_at=at,
        unit=UNIT,excerpt='offline fixture only',redacted=True,truncated=False)
        for key,source in [('service','systemctl.user.v1'),('http','http.loopback.v1')]]
    return dict(tool='verify_fix',status='ok',started_at=at,completed_at=at,evidence=evidence,
        data=dict(action_id=None,unit=UNIT,overall_result='pass',verified_at=at,baseline_evidence_refs=[],
            checks=[dict(check_type=kind,result='pass',summary='offline fixture only',evidence_refs=['ev-'+ref])
                    for kind,ref in [('service_active','service'),('http_health','http')]]))


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def dispatch(self, mutate=lambda r:r):
        router=Router();binding=router.bindings['verify_fix']
        async def answer(name,request):
            import mock_mcp_server as contracts
            value=sample();mutate(value)
            result=contracts.make_response(name,request['trace_id'],request['logical_tool_call_id'],
                request['attempt_id'],value['data'],request['session_id'],
                status=value['status'],evidence=value['evidence'])
            result['started_at']=value['started_at']
            return ToolResult((dict(type='text',text=json.dumps(result)),),result,False)
        router.sdk.call_tool=AsyncMock(side_effect=answer)
        return await binding.call_tool({})

    async def test_valid_actual_required_checks_accepted(self):
        self.assertEqual((await self.dispatch()).structured_content['data']['overall_result'],'pass')

    async def test_duplicate_missing_unrequested_and_wrong_source_rejected(self):
        def duplicate(r):r['data']['checks'][1]=deepcopy(r['data']['checks'][0])
        def missing(r):r['data']['checks'].pop()
        def unexpected(r):r['data']['checks'][1]['check_type']='port_listening'
        def wrong(r):r['data']['checks'][1]['evidence_refs']=['ev-service']
        def empty(r):r['data']['checks'][1]['evidence_refs']=[]
        def unknown(r):r['data']['overall_result']='unknown'
        for mutate in (duplicate,missing,unexpected,wrong,empty,unknown):
            with self.subTest(case=mutate.__name__),self.assertRaises(MCPClientError):
                await self.dispatch(mutate)

    def test_only_consistent_ok_result_can_certify_repair(self):
        from agent.user_demo.verification import recovery_passed
        after=dict(check_config=dict(status='ok',data=dict(valid=True)),verify_fix=sample())
        self.assertTrue(recovery_passed(after))
        for status in ('partial','error'):
            value=deepcopy(after);value['verify_fix']['status']=status
            self.assertFalse(recovery_passed(value))
        for overall in ('unknown','fail'):
            value=deepcopy(after);value['verify_fix']['data']['overall_result']=overall
            self.assertFalse(recovery_passed(value))

    async def test_consistent_unknown_is_preserved_not_certified(self):
        def unknown(r):
            r['data']['checks'][1]['result']='unknown';r['data']['overall_result']='unknown'
        response=(await self.dispatch(unknown)).structured_content
        self.assertEqual(response['data']['overall_result'],'unknown')
