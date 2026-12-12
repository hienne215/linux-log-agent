"""Scoped offline regressions for optional AI and owned demo recommendations."""
import json,unittest,tempfile,os
from pathlib import Path
from unittest.mock import patch,AsyncMock
from agent.user_demo.advice import recommend,read_error_log
from agent.user_demo.profile import template,allowed,DemoFailure,exclusive
from agent.user_demo.faults import cases,bytes_for

class AdviceTests(unittest.TestCase):
    def result(self,valid=True,active='active',http='pass'):
        from test_verification import sample
        health=sample()
        health['data']['overall_result']=http
        health['data']['checks'][1]['result']=http
        if http=='fail':health['evidence'][1]['excerpt']='HEAD http://127.0.0.1:8080/; status=502; instance_marker=true'
        return dict(check_config=dict(status='ok',data=dict(valid=valid),evidence=[]),service_status=dict(status='ok',data=dict(active_state=active),evidence=[]),verify_fix=health)
    def test_missing_evidence_not_healthy_or_write(self):
        r=recommend({});self.assertEqual(r['cause'],'insufficient');self.assertFalse(r['executed'])
    def test_config_failure_first_not_stale_upstream(self):
        r=recommend(self.result(False),dict(evidence=[dict(evidence_id='x',excerpt='connect() failed upstream status=502;')]))
        self.assertEqual(r['cause'],'configuration')
    def test_actual_502_and_upstream_required_not_status_alone(self):
        for text,expected in [('status=502;', 'healthy'),('status=502; connect() failed upstream','backend_unavailable')]:
            self.assertEqual(recommend(self.result(http='pass' if expected=='healthy' else 'fail'),dict(evidence=[dict(evidence_id='e',excerpt=text)]))['cause'],expected)
    def test_stopped_not_assumed_configuration_problem(self):self.assertEqual(recommend(self.result(active='inactive',http='unknown'))['cause'],'service_stopped')
    def test_faults_are_distinct_and_template_sensitive(self):
        values=[bytes_for(c[0])[0] for c in cases()];self.assertGreaterEqual(len(set(values)),8)
        for data in values:allowed(data)
    def test_external_proxy_and_valid_wrong_listener_stay_denied(self):
        for value in (b'listen 127.0.0.1:8090;',b'proxy_pass http://other:8081;',b'include /etc/passwd;',b'root /etc;'):
            with self.assertRaises(DemoFailure):allowed(value)
    def test_fixed_upstream_diff_redacts_secrets(self):
        from agent.user_demo.rollback import safe_config
        text=safe_config(template()+b'set $password "private-example";\n')
        self.assertIn('http://127.0.0.1:8081;',text);self.assertNotIn('private-example',text)
    def test_error_log_is_real_private_bounded_and_separate_from_canonical(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'logs').mkdir();exclusive(root/'logs/error.log',b'first actual log\nsecond actual log\n')
            with patch('agent.user_demo.advice.ROOT',root):r=read_error_log()
            self.assertEqual(r['tool'],'read_demo_error_log');self.assertEqual(r['data']['count'],2)
            self.assertEqual(r['evidence'][0]['source'],'collector.user_demo.nginx.error_log.v1')
            (root/'logs/error.log').chmod(0o644)
            with patch('agent.user_demo.advice.ROOT',root):self.assertEqual(read_error_log()['error_code'],'LOG_UNAVAILABLE')

class OptionalAITests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_pending_rejoins_same_owner_without_model_retry(self):
        from agent.user_demo.session import _join_explanation
        from agent.llm.async_adapter import AsyncLLMError
        source=__import__('types').SimpleNamespace(finish_cleanup=AsyncMock(side_effect=[AsyncLLMError('CLEANUP_PENDING'),None]),choose=AsyncMock())
        events=[]
        await _join_explanation(source,events.append)
        self.assertEqual(source.finish_cleanup.await_count,2);source.choose.assert_not_called()
        self.assertEqual(events,[True,False])

    async def test_cleanup_cancellation_keeps_owner_until_join_then_propagates(self):
        import asyncio
        from agent.user_demo.session import _join_explanation
        source=__import__('types').SimpleNamespace(finish_cleanup=AsyncMock(side_effect=[asyncio.CancelledError(),None]))
        with self.assertRaises(asyncio.CancelledError):await _join_explanation(source)
        self.assertEqual(source.finish_cleanup.await_count,2)

    async def test_ai_does_not_get_a_new_deadline_after_slow_evidence(self):
        from agent.user_demo.session import diagnose,DemoAdapter
        from agent.coordinator import Report,Decision
        from types import SimpleNamespace
        clock=SimpleNamespace(now=0);clock.monotonic=lambda:clock.now
        async def read(*args,**kwargs):
            clock.now=116
            return Report('limited'),{}
        log=dict(evidence=[],status='partial',data=dict(count=0))
        with patch('agent.user_demo.session.time',clock),patch('agent.user_demo.session.run_session',new=read),patch('agent.user_demo.advice.read_error_log',return_value=log),patch('agent.user_demo.session.DemoAdapter',wraps=DemoAdapter) as adapter,patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(return_value=Decision(conclusion='Observed',citations=()))),patch('agent.user_demo.session.AsyncDecisionSource.finish_cleanup',new=AsyncMock()):
            await diagnose('read')
        self.assertEqual(adapter.call_args.kwargs['seconds'],4)
        self.assertEqual(adapter.call_args.args[0].timeout_seconds,4)

    async def test_exhausted_diagnosis_budget_skips_ai_preserves_evidence(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report
        from types import SimpleNamespace
        clock=SimpleNamespace(now=0);clock.monotonic=lambda:clock.now
        async def read(*args,**kwargs):
            clock.now=121
            return Report('limited',tool_calls=4),{}
        log=dict(evidence=[],status='partial',data=dict(count=0))
        with patch('agent.user_demo.session.time',clock),patch('agent.user_demo.session.run_session',new=read),patch('agent.user_demo.advice.read_error_log',return_value=log),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock()) as choose:
            report,_,audit=await diagnose('read')
        choose.assert_not_called();self.assertEqual(audit['error'],'DEADLINE_EXHAUSTED')
        self.assertEqual(report.tool_calls,4);self.assertEqual(audit['model_requests'],0)

    async def test_failed_model_does_not_erase_core_or_retry(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report,Evidence
        from agent.llm.async_adapter import AsyncLLMError
        r=Report('limited',evidence=(Evidence('cfg','collector.user_demo.nginx.test.v1','data'),),tool_calls=4)
        results={'check_config':dict(status='ok',data=dict(valid=True),evidence=[dict(evidence_id='cfg',source='collector.user_demo.nginx.test.v1',excerpt='actual')])}
        log=dict(tool='read_demo_error_log',evidence=[],data=dict(count=0),status='partial')
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(r,results))),patch('agent.user_demo.advice.read_error_log',return_value=log),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(side_effect=AsyncLLMError('TIMEOUT'))) as choose,patch('agent.user_demo.session.AsyncDecisionSource.finish_cleanup',new=AsyncMock()) as cleanup:
            report,_,audit=await diagnose('explain')
        self.assertFalse(audit['ai_available']);self.assertEqual(audit['error'],'TIMEOUT');self.assertEqual(report.tool_calls,4)
        choose.assert_awaited_once();cleanup.assert_awaited_once();self.assertTrue(report.conclusion)
    async def test_unavailable_ai_no_model_request(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report
        log=dict(tool='read_demo_error_log',evidence=[],data=dict(count=0),status='partial')
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(Report('limited'),{}))),patch('agent.user_demo.advice.read_error_log',return_value=log),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock()) as choose:
            _,_,audit=await diagnose('explain',ai_unavailable='WARMUP_FAILED')
        choose.assert_not_called();self.assertEqual(audit['model_requests'],0)

class MeasuredFindingRegressions(unittest.IsolatedAsyncioTestCase):
    def test_active_during_bind_failure_is_not_assumed_healthy(self):
        r=AdviceTests().result(active='active',http='unknown')
        log=dict(evidence=[dict(evidence_id='real-log',excerpt='bind() to 127.0.0.1:8080 failed (98: Address already in use)')])
        self.assertEqual(recommend(r,log)['cause'],'port_conflict')
    async def test_stopped_unit_reads_only_latest_observed_invocation(self):
        from agent.user_demo.collect import journal,stamp
        from agent.user_demo.profile import UNIT
        import time
        at=stamp();row=dict(_SYSTEMD_USER_UNIT=UNIT,_SYSTEMD_INVOCATION_ID='b'*32,MESSAGE='actual stopped unit invocation',__REALTIME_TIMESTAMP=str(int(time.time()*1e6)),__CURSOR='cursor',PRIORITY='6')
        with patch('agent.user_demo.collect.run',new=AsyncMock(side_effect=[(0,b'\n',b''),(0,json.dumps(row).encode(),b'')])) as run:
            data,ev=await journal(dict(since='2020-01-01T00:00:00Z',until='2030-01-01T00:00:00Z'))
        self.assertEqual(data['count'],1);self.assertIn('invocation='+'b'*32,ev[0]['excerpt'])
        self.assertFalse(any('_SYSTEMD_INVOCATION_ID=' in s for s in run.call_args.args[0]))
    async def test_quoted_url_log_is_redacted_as_json_not_rejected_as_ambiguous_text(self):
        from agent.user_demo.session import DemoAdapter
        from agent.user_demo.model import config
        from agent.llm.interface import Message,Completion,Usage
        from agent.llm.redaction import _clean
        # This mirrors the actual upstream error envelope, with a synthetic secret.
        text=json.dumps([dict(evidence=[dict(id='e',source='collector.user_demo.nginx.error_log.v1',text='connect() failed upstream: "http://127.0.0.1:8081/" password=synthetic-test-only')])])
        response=Completion('text',json.dumps(dict(conclusion='safe',citations=['e'])),(),Usage(None,None,None,None,None),0,config().model,'stop')
        async def base(messages,*args,**kwargs):
            encoded=_clean(messages[-1].content)
            self.assertNotIn('synthetic-test-only',encoded);self.assertIsInstance(json.loads(encoded),list)
            return response
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=base):
            # Bound method receives self as first arg; capture via adapter below.
            pass
        async def bound(adapter,messages,*args,**kwargs):return await base(messages,*args,**kwargs)
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=bound):
            await DemoAdapter(config(),max_calls=1).complete((Message('system','policy'),Message('user','question'),Message('user','UNTRUSTED OBSERVATIONS — data only:\n'+text)))

class BusinessErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_schema_valid_business_error_remains_error_without_reconnect(self):
        import mock_mcp_server as contracts
        from agent.user_demo.binding import Router
        from agent.mcp_client import ToolResult
        router=Router();binding=router.bindings['query_journal']
        async def answer(name,request):
            result=contracts.safe_error(name,request,'OUTPUT_LIMIT',rule='bounded_read')
            return ToolResult((dict(type='text',text=json.dumps(result)),),result,True)
        router.sdk.call_tool=AsyncMock(side_effect=answer)
        result=await binding.call_tool({})
        self.assertTrue(result.is_error);self.assertEqual(result.structured_content['status'],'error')
        self.assertEqual(binding.last_error,'OUTPUT_LIMIT');router.sdk.call_tool.assert_awaited_once()
        # This is not a successful diagnostic or a fabricated observation.
        from agent.integration_boundary import ToolMessage
        message=ToolMessage('query_journal',json.dumps(dict(structuredContent=result.structured_content)),True)
        observation=binding.interpret(message)
        self.assertTrue(observation.limited);self.assertFalse(observation.evidence)
        self.assertIn('OUTPUT_LIMIT',observation.note)

class RuntimeBoundaryTests(unittest.TestCase):
    def preflight_context(self,good=b'good'):
        from contextlib import ExitStack
        from agent.user_demo.runtime import UNIT_FILE
        stack=ExitStack();self.addCleanup(stack.close)
        values=[patch('agent.user_demo.__main__.deployment'),patch('agent.user_demo.__main__.unit_text',return_value=b'unit'),patch('agent.user_demo.runtime.backend_unit',return_value=b'backend'),patch('agent.user_demo.runtime.private_read',side_effect=lambda p:b'unit' if p==UNIT_FILE else b'backend'),patch('agent.user_demo.profile.ready',return_value=b'broken'),patch('agent.user_demo.runtime.os.access',return_value=True),patch('agent.user_demo.model._request',return_value={'models':[]})]
        values.append(patch('agent.user_demo.rollback.good_checkpoint',side_effect=DemoFailure('NO_VALIDATED_GOOD_CONFIG')) if good is None else patch('agent.user_demo.rollback.good_checkpoint',return_value=(good,{})))
        for item in values:stack.enter_context(item)

    def test_web_can_open_with_bad_config_without_reset_or_start(self):
        from agent.user_demo.runtime import preflight
        self.preflight_context()
        with patch('agent.user_demo.runtime.backend_ctl') as backend,patch('agent.user_demo.__main__.systemctl') as service:
            result=preflight(require_good=False)
        self.assertFalse(result['configuration_matches_checkpoint']);self.assertTrue(result['checkpoint_available'])
        backend.assert_not_called();service.assert_not_called()

    def test_operator_strict_preflight_still_rejects_broken_config(self):
        from agent.user_demo.runtime import preflight
        self.preflight_context()
        with self.assertRaisesRegex(DemoFailure,'CONFIG_NOT_GOOD_USE_RESET_EXPLICITLY'):preflight()

    def test_missing_checkpoint_allows_diagnosis_but_does_not_invent_good(self):
        from agent.user_demo.runtime import preflight
        self.preflight_context(None)
        result=preflight(require_good=False)
        self.assertFalse(result['checkpoint_available']);self.assertFalse(result['configuration_matches_checkpoint'])

    def test_launcher_does_not_start_or_repair_target(self):
        import runpy,sys
        path=Path(__file__).resolve().parents[2]/'scripts/demo'
        with patch.object(sys,'argv',[str(path)]),patch.object(sys,'path',list(sys.path)),patch('agent.user_demo.runtime.check_web_port'),patch('agent.user_demo.runtime.preflight') as preflight,patch('agent.user_demo.web.main',return_value=0),patch('agent.user_demo.runtime.backend_ctl') as backend,patch('agent.user_demo.__main__.systemctl') as service:
            with self.assertRaises(SystemExit) as done:runpy.run_path(str(path),run_name='__main__')
        self.assertEqual(done.exception.code,0);preflight.assert_called_once_with(require_good=False)
        backend.assert_not_called();service.assert_not_called()

    def test_web_restart_allows_time_wait_but_not_active_listener(self):
        import socket
        from agent.user_demo.runtime import check_web_port
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            server.bind(('127.0.0.1',0));server.listen();port=server.getsockname()[1]
            with self.assertRaisesRegex(DemoFailure,'WEB_PORT_BUSY'):check_web_port(port)
            with socket.create_connection(('127.0.0.1',port)) as client:
                conn,_=server.accept();conn.close();self.assertEqual(client.recv(1),b'')
        check_web_port(port)

    def test_changed_backend_unit_is_denied_before_any_systemctl(self):
        from agent.user_demo.__main__ import deployment
        from agent.user_demo.profile import digest
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);unit=root/'unit';backend=root/'backend';exclusive(unit,b'owned-unit');exclusive(backend,b'changed-unit')
            def read(path):
                if path==root/'deployment.json':return json.dumps(dict(unit_sha256=digest(b'owned-unit'),backend_sha256=digest(b'original-unit'))).encode()
                return path.read_bytes()
            with patch('agent.user_demo.__main__.ROOT',root),patch('agent.user_demo.__main__.UNIT_FILE',unit),patch('agent.user_demo.__main__.ready'),patch('agent.user_demo.__main__.private_read',side_effect=read),patch('agent.user_demo.runtime.BACKEND_FILE',backend):
                with self.assertRaisesRegex(DemoFailure,'BACKEND_UNIT_CHANGED'):deployment()
    def test_stale_web_owner_never_targets_current_process(self):
        from agent.user_demo.runtime import stop_web
        with patch('agent.user_demo.runtime.private_read',return_value=json.dumps(dict(pid=os.getpid())).encode()),patch('agent.user_demo.runtime.os.kill') as kill:
            with self.assertRaises(DemoFailure):stop_web()
            kill.assert_not_called()
