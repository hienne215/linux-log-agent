"""One-origin integration: existing owners and real SDK fixtures, no Linux/LLM."""
import asyncio
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, PropertyMock, patch

from agent.coordinator import Report
from agent.incidents import IncidentArchive
from agent.user_demo.web import Server, Workspace
from agent.user_demo.system_tools import SystemTools
from agent.web import DiagnosisOwner, QUICK_CHECKS


async def limited(*args, **kwargs):
    return Report('limited'), {}


class UnifiedToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.demo = Workspace()
        self.check = AsyncMock(side_effect=limited)
        self.model = AsyncMock(side_effect=limited)
        self.diagnostics = DiagnosisOwner(backend='mock', runner=self.model,
            check_runner=self.check, archive=IncidentArchive(Path(self.tmp.name)/'archive'))
        self.tools = SystemTools(self.demo, diagnostics=self.diagnostics)
        self.server = Server(0, self.demo, tools=self.tools)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        auth = dict(Host=self.server.authority, Origin=self.server.origin,
                    **{'X-LLA-Token': self.server.token})
        auth.update(headers or {})
        raw = None if body is None else json.dumps(body)
        if raw is not None: auth['Content-Type'] = 'application/json'
        conn.request('GET' if body is None else 'POST', path, raw, auth)
        response = conn.getresponse(); data = response.read(); conn.close()
        return response.status, data, dict(response.getheaders())

    def wait(self):
        self.diagnostics.thread.join(20)
        self.assertFalse(self.diagnostics.thread.is_alive())
        return self.diagnostics.snapshot()

    def body(self, **kwargs):
        return dict(question='Đọc trạng thái', scope='service', mode='check', target='local', **kwargs)

    def test_catalog_exactly_eleven_reads_and_vm_proposal_boundary(self):
        code, data, _ = self.request('/api/system/catalog')
        self.assertEqual(code, 200); catalog = json.loads(data)
        from agent.read_only import SCOPES
        self.assertEqual({c['tool'] for c in catalog['checks']}, set(SCOPES['all']))
        self.assertEqual(len(catalog['checks']), 11)
        self.assertEqual(catalog['action']['tool'], 'restart_service')
        self.assertFalse(catalog['action']['web_execute'])
        self.assertTrue(catalog['action']['human_terminal'])
        self.check.assert_not_awaited(); self.model.assert_not_awaited()

    def test_each_direct_button_delegates_once_to_existing_check_runner(self):
        for scope, label, question in QUICK_CHECKS:
            with self.subTest(scope=scope):
                body = dict(question=question, scope=scope, mode='check', target='local')
                self.assertEqual(self.request('/api/system/diagnose', body)[0], 202)
                state = self.wait(); self.assertFalse(state['cleanup_pending'])
                self.assertEqual(self.check.await_args.args, (question, 'mock', scope))
                self.assertEqual(state['llm_turns'], 0)
        self.assertEqual(self.check.await_count, 11); self.model.assert_not_awaited()

    def test_chat_delegates_to_existing_agent_not_direct_check(self):
        body = self.body(); body['mode'] = 'chat'
        self.assertEqual(self.request('/api/system/diagnose', body)[0], 202)
        self.wait(); self.model.assert_awaited_once(); self.check.assert_not_awaited()

    def test_system_routes_keep_host_origin_token_and_csp_guards(self):
        for path in ('/api/system/state', '/api/system/catalog', '/api/vm/state'):
            for headers in ({'Host':'evil.invalid'}, {'Origin':'http://evil.invalid'},
                            {'X-LLA-Token':''}, {'Sec-Fetch-Site':'cross-site'}):
                with self.subTest(path=path, headers=list(headers)):
                    self.assertEqual(self.request(path, headers=headers)[0], 403)
        self.assertEqual(self.request('/api/system/diagnose', self.body(), {'Origin':''})[0], 403)
        code, data, headers = self.request('/')
        self.assertEqual(code,200); self.assertNotIn(b'TEST GIAO DI',data)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertNotIn(b'127.0.0.1:8765',data)
        self.assertIn(b'id="system-panel"',data)

    def test_write_model_args_unknown_scope_and_target_fail_before_dispatch(self):
        variants = [dict(self.body(),question='restart nginx'),
            dict(self.body(),scope='actions'),dict(self.body(),target='untrusted-host'),
            dict(self.body(),approved=True),dict(self.body(),endpoint='http://evil.invalid'),
            dict(self.body(),model='custom'),dict(self.body(),mode='shell')]
        for body in variants:
            self.assertIn(self.request('/api/system/diagnose',body)[0],(400,403))
        self.check.assert_not_awaited(); self.model.assert_not_awaited()

    def test_no_approval_execute_restart_or_shell_endpoint(self):
        for prefix in ('/api/system/', '/api/vm/'):
            for operation in ('approve','execute','restart','shell','grant'):
                self.assertEqual(self.request(prefix+operation, {'approved':True})[0],404)
        self.assertEqual(self.request('/api/system/diagnose?scope=actions',self.body())[0],404)

    def test_demo_pending_cleanup_blocks_system_and_vm_operations(self):
        self.demo.state.update(phase='done',cleanup_pending=True)
        self.assertEqual(self.request('/api/system/diagnose',self.body())[0],409)
        with patch.object(self.tools.actions,'open_terminal') as open_vm:
            self.assertEqual(self.request('/api/vm/open',{})[0],409)
            open_vm.assert_not_called()
        self.assertTrue(json.loads(self.request('/api/system/state')[1])['other_busy'])
        self.check.assert_not_awaited()

    def test_system_pending_cleanup_blocks_demo_before_worker_creation(self):
        self.diagnostics.state.update(phase='error',cleanup_pending=True)
        with patch.object(self.demo,'start') as start:
            self.assertEqual(self.request('/api/diagnose',dict(question='read',direct=True))[0],409)
            self.assertEqual(self.request('/api/propose',{})[0],409)
            start.assert_not_called()
        self.assertTrue(json.loads(self.request('/api/state')[1])['other_busy'])

    def test_vm_terminal_blocks_diagnostics_and_demo(self):
        with patch.object(type(self.tools.actions),'terminal_open',new_callable=PropertyMock,return_value=True):
            self.assertEqual(self.request('/api/system/diagnose',self.body())[0],409)
            self.assertEqual(self.request('/api/diagnose',dict(question='read',direct=True))[0],409)
        self.check.assert_not_awaited()

    def test_vm_reading_state_does_not_open_or_configure_vm(self):
        with patch.object(self.tools.actions,'configure') as configure,patch.object(self.tools.actions,'open_terminal') as open_vm:
            self.assertEqual(self.request('/api/vm/state')[0],200)
            configure.assert_not_called(); open_vm.assert_not_called()
        self.assertEqual(self.request('/api/vm/open',dict(approved=True))[0],404)

    def test_vm_only_explicit_terminal_and_validated_receipt_operations(self):
        with patch.object(self.tools.actions,'open_terminal') as open_vm:
            self.assertEqual(self.request('/api/vm/open',{})[0],202);open_vm.assert_called_once_with()
        for operation in ('refresh','verify'):
            self.assertEqual(self.request('/api/vm/'+operation,dict(action_id='../../etc/passwd'))[0],400)
            self.assertEqual(self.request('/api/vm/'+operation,dict(action_id='a'*32,approved=True))[0],400)
        self.assertEqual(self.request('/api/vm/verify',dict(action_id='a'*32))[0],400)

    def test_invalid_ids_and_paths_never_read_arbitrary_files(self):
        for path in ('/api/system/report/../../etc/passwd','/api/system/incidents/../../etc/passwd',
                     '/api/system/state?token=x','/api/vm/state?x=1'):
            self.assertIn(self.request(path)[0],(400,404))
        self.assertEqual(self.request('/api/system/cancel',{'id':True})[0],400)

    def test_records_use_existing_validated_history_and_exclusive_archive(self):
        self.assertEqual(self.request('/api/system/history')[0],200)
        self.assertEqual(json.loads(self.request('/api/system/incidents')[1]),[])
        self.assertEqual(self.request('/api/system/incidents',dict(snapshot='a'*32,notes='x'))[0],400)
        with patch.object(self.diagnostics,'compare',return_value=dict(rows=[],repair_verified=False)) as compare:
            body=dict(before='a'*32,after='b'*32)
            self.assertEqual(self.request('/api/system/compare',body)[0],200);compare.assert_called_once_with(body)
        with patch.object(self.diagnostics,'save_incident',return_value=dict(id='c'*32)) as save:
            body=dict(snapshot='a'*32,notes='operator note')
            self.assertEqual(self.request('/api/system/incidents',body)[0],201);save.assert_called_once_with(body)

    def test_unknown_partial_timeout_and_secret_redaction_are_not_upgraded(self):
        self.diagnostics.state.update(id='a'*32,phase='done',status='limited',
            execution_state='execution_unknown',cleanup_pending=False,text='insufficient evidence')
        state=json.loads(self.request('/api/system/state')[1])
        self.assertEqual(state['status'],'limited');self.assertEqual(state['execution_state'],'execution_unknown')
        self.diagnostics.state.update(phase='error',error='TIMEOUT',cleanup_pending=True)
        state=json.loads(self.request('/api/system/state')[1]);self.assertTrue(state['cleanup_pending'])
        self.assertEqual(self.request('/api/system/diagnose',self.body())[0],409)
        self.diagnostics.state.update(phase='idle',cleanup_pending=False)
        self.assertEqual(self.request('/api/system/diagnose',dict(self.body(),question='Read MYSQL_PWD=private-test-canary'))[0],202)
        state=self.wait();self.assertNotIn('private-test-canary',json.dumps(state))
        self.assertNotIn('private-test-canary',str(self.check.await_args))

    def test_http_sdk_fixture_then_report_evidence_and_cleanup(self):
        from agent.read_only import ReadOnlySession
        from agent.mcp_client import StdioConfig, StdioMCPClient
        root=Path(__file__).resolve().parents[2]; sessions=[]
        async def sdk_runner(question,backend,scope,**kwargs):
            session=ReadOnlySession(scope='service',backend='mock');sessions.append(session)
            binding=session.client.bindings['service_status']
            binding.client=StdioMCPClient(StdioConfig(command=sys.executable,
                args=('-B',str(root/'tests/service_status_stdio_fixture.py')),
                allowed_tools=frozenset({'service_status'})))
            session.client.on_result=kwargs.get('on_result')
            await session.run(question)
            while session.cleanup_pending:await session.finish_cleanup()
            return session.coordinator.report, {'service_status':binding._result}
        self.diagnostics.runner=sdk_runner
        code,data,_=self.request('/api/system/diagnose',dict(self.body(),mode='chat'))
        self.assertEqual(code,202);identity=json.loads(data)['id'];state=self.wait()
        self.assertEqual(state['status'],'concluded',state);self.assertEqual(state['tool_calls'],1)
        self.assertTrue(state['citations']);self.assertTrue(set(state['citations'])<={e['id'] for e in state['evidence']})
        code,data,headers=self.request('/api/system/report/'+identity)
        self.assertEqual(code,200);self.assertIn(b'Full canonical ledger',data)
        self.assertIn('attachment',headers['Content-Disposition'])
        session=sessions[0];self.assertIsNone(session.client._owner);self.assertFalse(session.cleanup_pending)
        self.assertFalse(session.adapter.cleanup_pending);self.assertFalse(session.bridge.has_pending_task)

    def test_server_close_joins_all_three_existing_owners(self):
        with patch.object(self.demo,'close') as demo,patch.object(self.diagnostics,'close') as diagnostics,patch.object(self.tools.actions,'close') as actions:
            self.server.server_close();self.server.server_close()
            demo.assert_called_once();diagnostics.assert_called_once();actions.assert_called_once()
