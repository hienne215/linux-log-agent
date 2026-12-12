"""Existing VM log tools: no new source/approval, no real HTTP or service writes."""
import asyncio,io,json,unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch,Mock,AsyncMock
from agent.cli import log_demo

class LogDemoTests(unittest.TestCase):
    def test_exactly_one_fixed_request_no_credentials_or_service_command(self):
        response=Mock(status=403);connection=Mock();connection.getresponse.return_value=response
        with patch.object(log_demo.http.client,'HTTPConnection',return_value=connection) as create:
            self.assertEqual(log_demo.request_once(),403)
        create.assert_called_once_with('127.0.0.1',80,timeout=5)
        connection.request.assert_called_once_with('GET','/lla-demo-empty/',headers={'Host':'localhost','Connection':'close'})
        response.close.assert_called_once();connection.close.assert_called_once()
    def test_host_or_wrong_identity_does_not_send_http(self):
        with patch('sys.argv',['log-demo']),patch('agent.diagnostics.read_gateway.enabled',return_value=False),patch.object(log_demo,'request_once') as request,redirect_stdout(io.StringIO()):
            self.assertEqual(log_demo.main(),2)
        request.assert_not_called()
    def test_unexpected_http_status_does_not_retry_or_dispatch_tools(self):
        for status in (200,404,500):
            with patch('sys.argv',['log-demo']),patch('agent.diagnostics.read_gateway.enabled',return_value=True),patch.object(log_demo,'request_once',return_value=status) as request,patch.object(log_demo,'read_logs') as reads,redirect_stdout(io.StringIO()):
                self.assertEqual(log_demo.main(),1)
            request.assert_called_once();reads.assert_not_called()
    def test_menu_logs_do_not_need_action_and_never_open_approval(self):
        from control_plane.demo import DemoMenu
        role=Mock();menu=DemoMenu(role)
        with patch('control_plane.demo.read_log_demo',return_value=True) as logs:menu.choose('7')
        logs.assert_called_once();role.assert_not_called();self.assertIsNone(menu.action)
    def test_guest_child_drops_groups_and_retains_owner(self):
        from control_plane import demo
        child=Mock();child.__enter__=Mock(return_value=child);child.__exit__=Mock(return_value=False)
        child.wait.return_value=0
        with patch('control_plane.runtime.roles',return_value={'reader':SimpleNamespace(pw_uid=1999,pw_gid=2999)}),patch.object(demo.subprocess,'Popen',return_value=child) as spawn:
            self.assertTrue(demo.read_log_demo())
        self.assertEqual(spawn.call_args.kwargs['user'],1999)
        self.assertEqual(spawn.call_args.kwargs['extra_groups'],[])
        self.assertEqual(spawn.call_args.kwargs['cwd'],'/')
        self.assertEqual(spawn.call_args.args[0][-1],'agent.cli.log_demo')
        child.wait.assert_called_once()
    def test_cancelled_parent_waits_for_child_instead_of_detaching(self):
        from control_plane import demo
        child=Mock();child.__enter__=Mock(return_value=child);child.__exit__=Mock(return_value=False)
        child.wait.side_effect=[KeyboardInterrupt(),0];child.poll.side_effect=[None,0]
        with patch('control_plane.runtime.roles',return_value={'reader':SimpleNamespace(pw_uid=1999,pw_gid=2999)}),patch.object(demo.subprocess,'Popen',return_value=child):
            with self.assertRaises(KeyboardInterrupt):demo.read_log_demo()
        child.send_signal.assert_called_once_with(demo.signal.SIGINT)
        self.assertEqual(child.wait.call_count,2)

class ReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_existing_tools_one_call_each_and_cleanup_pending_is_joined(self):
        from agent.mcp_client import MCPClientError
        class Router:
            def __init__(self):
                self.bindings={t:SimpleNamespace(client=SimpleNamespace(_owner=object()),_result={'tool':t}) for t in ('query_journal','search_log')}
                self.calls=[];self.closed=0
            async def connect(self):pass
            async def call_tool(self,t,a):self.calls.append((t,a))
            async def disconnect(self):
                self.closed+=1
                if self.closed==1:raise MCPClientError('CLEANUP_PENDING')
                for b in self.bindings.values():b.client._owner=None
        r=Router();results=await log_demo.read_logs(r)
        self.assertEqual([t for t,a in r.calls],['query_journal','search_log']);self.assertEqual(r.closed,2)
        self.assertEqual(r.calls[0][1]['priority'],7)
        self.assertEqual(r.calls[1][1]['source_id'],'nginx_error')
        self.assertEqual(set(results),{'query_journal','search_log'})
    async def test_failure_and_cancellation_join_without_retry(self):
        for error in (RuntimeError(),asyncio.CancelledError()):
            r=SimpleNamespace(bindings={'search_log':SimpleNamespace(client=SimpleNamespace(_owner=None))},connect=AsyncMock(),call_tool=AsyncMock(side_effect=error),disconnect=AsyncMock())
            with self.assertRaises(type(error)):await log_demo.read_logs(r)
            r.call_tool.assert_awaited_once();r.disconnect.assert_awaited_once()

if __name__=='__main__':unittest.main()
