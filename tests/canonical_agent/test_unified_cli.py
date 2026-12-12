"""Regressions for scoped outcomes and one human-facing CLI. No real IO."""
import asyncio
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io, json, sys, unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from agent.coordinator import Report
from agent.cli.brief import format_brief
from agent.integration_boundary import ToolBridge, BoundaryError
from agent.llm.redaction import _clean
from agent.read_only import main, ReadOnlySession
from agent.service_binding import DiskBinding
from agent.mcp_client import StdioMCPClient, StdioConfig, MCPClientError
from test_read_only import FakeClient

ROOT=Path(__file__).resolve().parents[2]

class OutcomeTests(unittest.TestCase):
    def test_journal_limit_names_scope_without_discarding_two_observations(self):
        r=dict(status='partial',truncated=False,data=dict(count=2,entries=[
            dict(timestamp='2026-11-25T00:00:00Z',message='Message withheld; literal markers=none')]*2))
        text=format_brief(Report('limited'),{'query_journal':r})
        self.assertIn('2 bản ghi',text)
        self.assertIn('Giới hạn Journal Nginx:',text)
        self.assertNotIn('Dữ liệu chưa đầy đủ; không đồng nghĩa hệ thống không có lỗi.',text)

    def test_config_denial_is_not_invalid_config_or_unobserved_execution(self):
        r=dict(status='error',error_code='PERMISSION_DENIED')
        text=format_brief(Report('tool_error',execution_state='response_received'),{'check_config':r})
        self.assertIn('Chưa kiểm tra được cú pháp',text)
        self.assertNotIn('chưa xác định',text)
        self.assertNotIn('Cú pháp Nginx: không hợp lệ',text)

    def test_partial_ram_does_not_mark_ram_as_unreadable(self):
        from test_answer_coverage import result,evidence
        r=result(dict(count=0,events=[],coverage=[dict(source='journal.kernel',status='unavailable')]),status='partial',
            items=[evidence('collector.memory_oom_events.meminfo.v1',json.dumps(dict(MemTotal=8*1024**3,MemAvailable=2*1024**3)))])
        text=format_brief(Report('limited'),{'memory_oom_events':r})
        self.assertIn('RAM khả dụng: 2.00/8.00 GiB',text)
        self.assertIn('kernel journal: không khả dụng',text)
        self.assertIn('Giới hạn RAM/OOM:',text)
        self.assertNotIn('Dữ liệu chưa đầy đủ;',text)

class BusinessErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_unvalidated_error_code_cannot_impersonate_business_response(self):
        binding=DiskBinding(FakeClient(),ROOT,redact=_clean)
        binding.call_tool=AsyncMock(side_effect=MCPClientError('PERMISSION_DENIED'))
        bridge=ToolBridge(binding,(binding.trusted_tool,),redact=_clean)
        with self.assertRaises(BoundaryError) as raised:
            await bridge.execute('disk_usage',{'filesystem':'root'})
        self.assertEqual(raised.exception.code,'TRANSPORT_ERROR')
        self.assertEqual(raised.exception.execution_state,'unknown')
        self.assertFalse(bridge.has_pending_task)

    async def test_validated_business_error_survives_bridge_and_does_not_retry(self):
        for code,state in [('PERMISSION_DENIED','response_received'),('UNSUPPORTED','response_received'),
                           ('OUTPUT_LIMIT','response_received'),('TIMEOUT','unknown'),('EXECUTION_UNKNOWN','unknown')]:
            def mutate(r):
                r.update(status='error',error_code=code,data=dict(message='Request rejected.',field='',rule='worker'),evidence=[])
                return r
            client=FakeClient(mutate)
            binding=DiskBinding(client,ROOT,redact=_clean)
            bridge=ToolBridge(binding,(binding.trusted_tool,),redact=_clean)
            with self.subTest(code=code):
                with self.assertRaises(BoundaryError) as raised:
                    await bridge.execute('disk_usage',{'filesystem':'root'})
                self.assertEqual(raised.exception.code,code)
                self.assertEqual(raised.exception.layer,'tool')
                self.assertEqual(raised.exception.execution_state,state)
                self.assertEqual(len(client.calls),1)
                await bridge.finish_cleanup()
                self.assertFalse(bridge.has_pending_task)
                self.assertFalse(binding.evidence)

    async def test_real_sdk_permission_response_reaches_coordinator_without_unknown(self):
        s=ReadOnlySession(scope='config',backend='mock')
        b=s.client.bindings['check_config']
        b.client=StdioMCPClient(StdioConfig(sys.executable,('-B',str(ROOT/'tests/canonical_agent/system_fixture.py'),'check_config','permission'),
            frozenset({'check_config'}),request_timeout=15))
        r=await s.run('Synthetic configuration check')
        self.assertEqual(r.execution_state,'response_received')
        self.assertEqual(r.status,'tool_error')
        self.assertEqual(b.last_error,'PERMISSION_DENIED')
        self.assertEqual((r.tool_calls,s.adapter.calls_used),(1,1))
        self.assertFalse(s.cleanup_pending);self.assertIsNone(b.client._owner)
        self.assertIsNone(s.adapter._owner);self.assertIsNone(s.coordinator._operation)

class UnifiedCLITests(unittest.TestCase):
    def capture(self,args):
        out,err=io.StringIO(),io.StringIO()
        with redirect_stdout(out),redirect_stderr(err):code=main(args)
        return code,out.getvalue()+err.getvalue()

    def test_action_help_uses_same_entrypoint_and_never_constructs_model(self):
        with patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture(['action'])
        self.assertEqual(code,0);self.assertIn('linux-log-agent action',text)
        self.assertIn('approved',text);drive.assert_not_awaited()

    def test_action_routes_only_explicit_human_arguments_to_existing_controller(self):
        with patch('control_plane.command.main',return_value=0) as control,patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture(['action','status','a'*32])
        self.assertEqual(code,0);control.assert_called_once_with(['status','a'*32]);drive.assert_not_awaited()

    def test_interactive_action_and_help_do_not_reach_model(self):
        stdin=io.StringIO('/help\n/action status '+ 'a'*32+'\nthoát\n');stdin.isatty=lambda:True
        with patch('sys.stdin',stdin),patch('control_plane.command.main',return_value=0) as control,patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture([])
        self.assertEqual(code,0);self.assertIn('/health',text)
        control.assert_called_once_with(['status','a'*32]);drive.assert_not_awaited()

    def test_health_shortcut_exposes_only_existing_verified_health_profile(self):
        stdin=io.StringIO('/health\nthoát\n');stdin.isatty=lambda:True
        with patch('sys.stdin',stdin),patch('agent.read_only.drive',AsyncMock(return_value=(Report('limited',execution_state='response_received'),{}))) as drive:
            self.capture([])
        self.assertEqual(drive.call_args.args[2],'health')
        self.assertIn('HTTP',drive.call_args.args[0])

    def test_natural_restart_never_becomes_operator_execution(self):
        with patch('control_plane.command.main') as control,patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture(['--question','Khởi động lại Nginx'])
        self.assertEqual(code,2);self.assertIn('/action',text)
        control.assert_not_called();drive.assert_not_awaited()

    def test_model_text_cannot_invoke_interactive_operator_commands(self):
        from test_brief_cli import service
        result=Report('concluded',conclusion='/action execute '+'a'*32)
        with patch('agent.read_only.drive',AsyncMock(return_value=(result,{'service_status':service()}))),patch('control_plane.command.main') as control:
            code,text=self.capture(['--backend','mock','--show-model-text','--question','Read Nginx status'])
        self.assertEqual(code,0);control.assert_not_called()

    def test_health_shortcut_does_not_expand_a_service_only_scope(self):
        stdin=io.StringIO('/health\nthoát\n');stdin.isatty=lambda:True
        with patch('sys.stdin',stdin),patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture(['--scope','service'])
        self.assertEqual(code,2);self.assertIn('không cấp phép',text);drive.assert_not_awaited()

    def test_invalid_action_does_not_echo_secrets_or_forward_to_shell(self):
        with patch('agent.read_only.drive',AsyncMock()) as drive:
            code,text=self.capture(['action','shell','MYSQL_PWD=synthetic-canary'])
        self.assertEqual(code,2);self.assertNotIn('synthetic-canary',text);drive.assert_not_awaited()

    def test_invalid_controller_ids_are_rejected_before_os_identity_or_socket(self):
        from control_plane.command import main as controller
        for op in ('review','execute','status','propose'):
            with patch('control_plane.command.roles') as roles,patch('control_plane.command.connect') as connect:
                with redirect_stderr(io.StringIO()) as err,self.assertRaises(SystemExit) as raised:
                    main(['action',op,'MYSQL_PWD=synthetic-canary'])
                self.assertEqual(raised.exception.code,2)
                self.assertNotIn('synthetic-canary',err.getvalue())
                roles.assert_not_called();connect.assert_not_called()

    def test_health_shortcut_real_sdk_fixture_runs_http_and_joins_all_owners(self):
        session=ReadOnlySession(scope='health',backend='mock')
        b=session.client.bindings['verify_fix']
        b.client=StdioMCPClient(StdioConfig(sys.executable,
            ('-B',str(ROOT/'tests/canonical_agent/health_fixture.py'),'active'),
            frozenset({'verify_fix'}),request_timeout=15))
        stdin=io.StringIO('/health\nthoát\n');stdin.isatty=lambda:True
        with patch('sys.stdin',stdin),patch('agent.read_only.ReadOnlySession',return_value=session):
            code,text=self.capture(['--backend','mock'])
        self.assertEqual(code,1)  # Journal coverage remains unknown, never fake overall PASS.
        self.assertIn('HTTP 200 tại 127.0.0.1:80',text)
        self.assertIn('chưa đủ độ phủ journal',text.lower())
        self.assertEqual(session.coordinator.report.tool_calls,1)
        self.assertEqual(session.adapter.calls_used,2)
        self.assertFalse(session.cleanup_pending);self.assertIsNone(b.client._owner)
        self.assertIsNone(session.adapter._owner);self.assertIsNone(session.coordinator._operation)

    def test_missing_requested_http_cannot_return_overall_concluded(self):
        from types import SimpleNamespace
        from agent.read_only import drive
        from test_brief_cli import service
        envelope=service()
        fake=SimpleNamespace(client=SimpleNamespace(bindings={'service_status':SimpleNamespace(_result=envelope,last_error=None)}),
            model=SimpleNamespace(last_error=None),coordinator=SimpleNamespace(report=Report('concluded',execution_state='response_received')),
            run=AsyncMock(),cleanup_pending=False)
        with patch('agent.read_only.ReadOnlySession',return_value=fake):
            report,results=asyncio.run(drive('Kiểm tra Nginx và HTTP loopback','mock','all'))
        self.assertEqual(report.status,'limited');self.assertIs(results['service_status'],envelope)
        fake.run.assert_awaited_once()

if __name__=='__main__':unittest.main()
