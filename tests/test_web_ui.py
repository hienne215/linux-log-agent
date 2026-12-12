"""Local HTTP/security/lifecycle and canonical SDK fixtures. No live model."""
import asyncio
import http.client
import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

from agent.coordinator import Report
from agent.web import DiagnosisOwner, LocalServer, WebError, WEB_SCOPES, QUICK_CHECKS
from agent.model_profile import MODEL, interactive_config


def wait(owner):
    owner.thread.join(20)
    if owner.thread.is_alive(): raise AssertionError('WORKER_NOT_JOINED')
    return owner.snapshot()


async def limited(question, backend, scope, **kwargs):
    return Report('limited'), {}


class OwnerTests(unittest.TestCase):
    def test_evidence_preview_redacts_before_clipping_preserves_reference(self):
        from agent.web import evidence_preview
        from agent.coordinator import Evidence
        item=evidence_preview(Evidence('actual-id','actual-source','MYSQL_PWD=synthetic-preview-canary\n'+'x'*2200))
        self.assertEqual(item['id'],'actual-id');self.assertEqual(item['source'],'actual-source')
        self.assertNotIn('synthetic-preview-canary',item['text'])
        self.assertEqual(len(item['text']),2048);self.assertTrue(item['preview_truncated'])

    def test_evidence_preview_retains_actual_observation_without_inventing_it(self):
        from agent.web import evidence_preview
        from agent.coordinator import Evidence
        text='{"observed_at":"2026-12-12T00:00:00Z","excerpt":"actual observed state"}'
        item=evidence_preview(Evidence('actual-id','actual-source',text))
        self.assertEqual(item['text'],text);self.assertFalse(item['preview_truncated'])

    def test_model_is_15b_and_original_sync_default_preserved(self):
        from agent.llm.ollama import OllamaConfig
        from agent.read_only import ReadOnlySession
        self.assertEqual(interactive_config().model, MODEL)
        self.assertEqual(ReadOnlySession(scope='disk').adapter.config.model, MODEL)
        self.assertEqual(OllamaConfig().model, 'qwen3:4b-instruct-2507-q4_K_M')
        with self.assertRaises(ValueError): interactive_config(model='untrusted')

    def test_web_entry_uses_existing_launcher(self):
        from agent.read_only import main
        with patch('agent.web.main', return_value=0) as web:
            self.assertEqual(main(['web', '--port', '8888']), 0)
        web.assert_called_once_with(['--port', '8888'])

    def test_every_button_scope_is_read_only(self):
        from agent.read_only import SCOPES
        self.assertEqual({t for scope in WEB_SCOPES for t in SCOPES[scope]}, set(SCOPES['all']))
        self.assertNotIn('actions', WEB_SCOPES)
        self.assertNotIn('restart_service', SCOPES['all'])
        self.assertEqual(len({x[0] for x in QUICK_CHECKS}), len(QUICK_CHECKS))
        from agent.read_only import write_requested
        for _,_,question in QUICK_CHECKS: self.assertFalse(write_requested(question))

    def test_write_and_arbitrary_scope_rejected_before_agent(self):
        runner = AsyncMock(side_effect=limited)
        owner = DiagnosisOwner(runner=runner)
        for body in ({'question':'restart nginx','scope':'all'},
                     {'question':'sudo id','scope':'service'},
                     {'question':'Read','scope':'actions'},
                     {'question':'Read','scope':'service','endpoint':'evil'},
                     {'question':'Read\nrestart nginx','scope':'all'},
                     {'question':'x'*2049,'scope':'all'},
                     {'question':'Read','scope':['all']}):
            with self.subTest(body=type(body['scope'])), self.assertRaises(WebError):owner.start(body)
        runner.assert_not_awaited()

    def test_redaction_before_session_state_and_runner(self):
        runner = AsyncMock(side_effect=limited);owner = DiagnosisOwner(runner=runner)
        owner.start({'question':'Nginx MYSQL_PWD=synthetic-canary','scope':'service'})
        state=wait(owner)
        self.assertNotIn('synthetic-canary',json.dumps(state))
        self.assertNotIn('synthetic-canary',runner.await_args.args[0])
        self.assertFalse(state['cleanup_pending']);self.assertFalse(owner.thread.daemon)
        self.assertEqual(runner.await_count,1)

    def test_health_uses_existing_profile_but_not_a_fake_tool_call(self):
        runner=AsyncMock(side_effect=limited);owner=DiagnosisOwner(runner=runner)
        question='Kiểm tra Nginx và HTTP loopback'
        owner.start({'question':question,'scope':'all'});wait(owner)
        self.assertEqual(runner.await_args.args,(question,'ollama','health'))

    def test_report_is_memory_only_validated_and_old_id_not_reused(self):
        owner=DiagnosisOwner(runner=limited)
        first=owner.start({'question':'Đọc Nginx','scope':'service'});wait(owner)
        self.assertIn('Full canonical ledger',owner.artifact(first))
        owner.start({'question':'Đọc ổ đĩa','scope':'disk'});wait(owner)
        with self.assertRaises(WebError):owner.artifact(first)
        self.assertNotIn('report_path',owner.snapshot())

    def test_busy_cancel_sent_once_and_close_joins_cleanup(self):
        started, cleanup, release = threading.Event(),threading.Event(),threading.Event()
        cancellations=[]
        async def slow(*args, **kwargs):
            started.set()
            try:await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellations.append(1);cleanup.set()
                while not release.is_set(): await asyncio.sleep(.01)
            return Report('cancelled'),{}
        owner=DiagnosisOwner(runner=slow)
        job=owner.start({'question':'Nginx','scope':'service'})
        self.assertTrue(started.wait(3))
        owner.cancel(job);owner.cancel(job);self.assertTrue(cleanup.wait(3))
        with self.assertRaises(WebError):owner.start({'question':'Disk','scope':'disk'})
        self.assertEqual(owner.snapshot()['phase'],'cancelling')
        closed=threading.Event()
        closer=threading.Thread(target=lambda:(owner.close(),closed.set()))
        closer.start();self.assertFalse(closed.wait(.05))
        release.set();closer.join(3);self.assertTrue(closed.is_set())
        self.assertFalse(owner.thread.is_alive());self.assertEqual(cancellations,[1])
        self.assertEqual(owner.snapshot()['phase'],'cancelled')
        self.assertFalse(owner.snapshot()['cleanup_pending'])

    def test_pending_cleanup_latches_admission(self):
        async def pending(*args,**kwargs):return Report('limited',cleanup_pending=True),{}
        owner=DiagnosisOwner(runner=pending)
        owner.start({'question':'Read','scope':'disk'});state=wait(owner)
        self.assertEqual(state['error'],'CLEANUP_PENDING');self.assertTrue(state['cleanup_pending'])
        with self.assertRaises(WebError):owner.start({'question':'Read','scope':'disk'})

    def test_exception_never_reflects_secret_or_claims_cleanup(self):
        async def broken(*args,**kwargs):raise RuntimeError('MYSQL_PWD=synthetic-private-canary')
        owner=DiagnosisOwner(runner=broken)
        owner.start({'question':'Read','scope':'disk'});state=wait(owner)
        self.assertEqual(state['error'],'SESSION_FAILED');self.assertTrue(state['cleanup_pending'])
        self.assertNotIn('synthetic-private-canary',json.dumps(state))

    def test_invalid_model_response_is_clear_without_tool_dispatch_or_retry(self):
        async def invalid(*args,**kwargs):return Report('data_policy'),{}
        runner=AsyncMock(side_effect=invalid);owner=DiagnosisOwner(runner=runner)
        owner.start({'question':'Kiểm tra HTTP','scope':'health'});state=wait(owner)
        self.assertEqual(state['status'],'data_policy')
        self.assertIn('AI chưa tạo được',state['text'])
        self.assertEqual(state['tools'],[]);runner.assert_awaited_once()
        self.assertFalse(state['cleanup_pending'])

    def test_timeout_status_not_upgraded_to_success_or_retried(self):
        async def timeout(*args,**kwargs):return Report('budget_exhausted',execution_state='unknown'),{}
        runner=AsyncMock(side_effect=timeout);owner=DiagnosisOwner(runner=runner)
        owner.start({'question':'Read','scope':'disk'});state=wait(owner)
        self.assertEqual(state['status'],'budget_exhausted');self.assertEqual(state['execution_state'],'unknown')
        runner.assert_awaited_once();self.assertFalse(state['cleanup_pending'])


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.owner=DiagnosisOwner(runner=limited)
        self.server=LocalServer(0,self.owner)
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.01})
        self.thread.start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.owner.close();self.thread.join()
    def request(self, method='GET', path='/', body=None, headers=None):
        h={'Host':self.server.authority,'X-LLA-Token':self.server.token}
        if body is not None:h['Content-Type']='application/json';body=json.dumps(body)
        h.update(headers or {})
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        try:
            connection.request(method,path,body,headers=h)
            r=connection.getresponse();return r.status,dict(r.getheaders()),r.read()
        finally:connection.close()
    def test_page_has_local_assets_no_html_injection_and_no_cache(self):
        status,headers,body=self.request()
        self.assertEqual(status,200);self.assertNotIn(b'__CONFIG__',body)
        self.assertIn(b'nonce=',body);self.assertIn("frame-ancestors 'none'",headers['Content-Security-Policy'])
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertIn(b'textContent',body);self.assertNotIn(b'innerHTML',body)
        self.assertNotIn(b'https://',body)
    def test_host_dns_rebinding_and_cross_origin_rejected(self):
        for headers in ({'Host':'evil.example'}, {'Origin':'https://evil.example'}, {'Sec-Fetch-Site':'cross-site'}):
            self.assertEqual(self.request(headers=headers)[0],403)
    def test_api_and_report_require_launch_token(self):
        self.assertEqual(self.request(path='/api/state',headers={'X-LLA-Token':''})[0],403)
        self.assertEqual(self.request('POST','/api/diagnose',{'question':'Read','scope':'disk'},headers={'X-LLA-Token':''})[0],403)
    def test_unknown_and_traversal_paths_cannot_read_files(self):
        for path in ('/../../etc/passwd','/api/report/../../etc/passwd','/?token=bad','http://evil.example/api/state'):
            self.assertEqual(self.request(path=path)[0],404)
    def test_input_cap_and_invalid_json(self):
        self.assertEqual(self.request('POST','/api/diagnose',{'question':'x'*4100,'scope':'disk'})[0],413)
        self.assertEqual(self.request('POST','/api/diagnose',{'question':'Read','scope':'actions'})[0],400)
    def test_http_session_and_report_download_no_path_parameter(self):
        status,_,body=self.request('POST','/api/diagnose',{'question':'Đọc ổ đĩa','scope':'disk'})
        self.assertEqual(status,202);job=json.loads(body)['id'];wait(self.owner)
        status,_,body=self.request(path='/api/state');self.assertEqual(status,200)
        self.assertFalse(json.loads(body)['cleanup_pending'])
        status,headers,body=self.request(path='/api/report/'+job)
        self.assertEqual(status,200);self.assertIn('attachment;',headers['Content-Disposition'])
        self.assertIn(b'Full canonical ledger',body)


class SDKIntegrationTests(unittest.TestCase):
    def test_web_uses_existing_agent_model_worker_and_sdk_stdio_fixture(self):
        from agent.read_only import ReadOnlySession
        from agent.mcp_client import StdioConfig,StdioMCPClient
        import sys
        root=Path(__file__).resolve().parents[1]
        sessions=[]
        async def fixture_runner(question,backend,scope,**kwargs):
            session=ReadOnlySession(scope='service',backend='mock');sessions.append(session)
            binding=session.client.bindings['service_status']
            binding.client=StdioMCPClient(StdioConfig(command=sys.executable,
                args=('-B',str(root/'tests/service_status_stdio_fixture.py')),
                allowed_tools=frozenset({'service_status'})))
            session.client.on_result=kwargs.get('on_result')
            report=await session.run(question)
            while session.cleanup_pending:await session.finish_cleanup()
            return session.coordinator.report,{'service_status':binding._result}
        owner=DiagnosisOwner(backend='mock',runner=fixture_runner)
        job=owner.start({'question':'Nginx có đang chạy không?','scope':'service'})
        state=wait(owner)
        self.assertEqual(state['status'],'concluded',state)
        self.assertEqual(state['tool_calls'],1);self.assertEqual(state['llm_turns'],2)
        self.assertTrue(state['citations']);self.assertTrue(set(state['citations']) <= {e['id'] for e in state['evidence']})
        # Existing fixture simulates systemctl behind the real collector; not a Linux run.
        self.assertEqual({e['source'] for e in state['evidence']},{'collector.service_status.systemctl.v1'})
        self.assertTrue(all(e['text'] for e in state['evidence']))
        self.assertIn('Full canonical ledger',owner.artifact(job))
        self.assertFalse(sessions[0].cleanup_pending)
        self.assertIsNone(sessions[0].client._owner)
        self.assertFalse(sessions[0].adapter.cleanup_pending)
        self.assertIsNone(sessions[0].coordinator._operation)
        self.assertFalse(sessions[0].bridge.has_pending_task)
        owner.close()


class ModelPreflightTests(unittest.TestCase):
    def metadata(self, mutate=None):
        from agent.model_profile import MODEL_DIGEST
        rows={'/api/tags':{'models':[{'name':MODEL,'digest':MODEL_DIGEST}]},
              '/api/show':{'capabilities':['completion','tools']}}
        if mutate:mutate(rows)
        class Response:
            def __init__(self,data):self.data=json.dumps(data).encode()
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def read(self,limit):return self.data[:limit]
        class Opener:
            calls=[]
            def open(self,request,timeout):
                self.calls.append(request.full_url)
                return Response(rows['/'+request.full_url.split('/',3)[3]])
        return Opener()
    def test_preflight_is_metadata_only_and_checks_exact_digest(self):
        from agent.model_profile import check
        opener=self.metadata()
        with patch('agent.model_profile.available_ram',return_value=2*1024**3),patch('agent.model_profile.build_opener',return_value=opener):
            result=check()
        self.assertEqual(result['inference_attempts'],0);self.assertEqual(result['mcp_subprocesses'],0)
        self.assertEqual([x.rsplit('/',1)[1] for x in opener.calls],['tags','show'])
    def test_unknown_digest_and_tools_unsupported_fail_without_fallback(self):
        from agent.model_profile import check,PreflightError
        for mutate,code in ((lambda r:r['/api/tags']['models'][0].update(digest='different'),'MODEL_DIGEST_MISMATCH'),
                            (lambda r:r['/api/show'].update(capabilities=['completion']),'TOOLS_UNSUPPORTED')):
            with patch('agent.model_profile.available_ram',return_value=2*1024**3),patch('agent.model_profile.build_opener',return_value=self.metadata(mutate)):
                with self.assertRaises(PreflightError) as error:check()
                self.assertEqual(error.exception.code,code)
    def test_ram_gate_precedes_any_http_request(self):
        from agent.model_profile import check,PreflightError
        with patch('agent.model_profile.available_ram',return_value=1024),patch('agent.model_profile.build_opener') as opener:
            with self.assertRaises(PreflightError):check()
        opener.assert_not_called()

if __name__=='__main__':unittest.main()
