"""Day 1 tests: private profile, real nginx -t and fail-closed binding/lifecycle."""
import asyncio,json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock
from agent.user_demo.profile import template,allowed,exclusive,private_read,ready,DemoFailure,sandbox,UNIT,digest
from agent.user_demo.collect import run,stamp,SOURCE
from agent.user_demo.binding import Router
from agent.mcp_client import ToolResult,MCPClientError


class ProfileTests(unittest.TestCase):
    def test_template_paths_and_loopback(self):
        root=Path('/tmp/owned-demo');value=template(root)
        self.assertIn(b'127.0.0.1:8080',value);self.assertNotIn(b'/etc/nginx',value)
        self.assertEqual(allowed(value,root),value.decode())
    def test_syntax_faults_not_special_cased(self):
        good=template(Path('/tmp/owned-demo'))
        for bad in (good.replace(b'worker_processes 1;',b'worker_processes wrong;'),
                    good.replace(b'worker_connections 64;',b'worker_connections wrong;'),
                    good.replace(b'server_name localhost;',b'unknown_directive value;'),good[:-2]):
            with self.subTest(digest=digest(bad)):allowed(bad,Path('/tmp/owned-demo'))
    def test_scope_denies_external_access_commands_and_ports(self):
        for text in (b'include /etc/nginx/nginx.conf;',b'load_module module.so;',
            b'listen 0.0.0.0:8080;',b'listen 127.0.0.1:80;',b'error_log /tmp/other;',
            b'proxy_pass http://127.0.0.1:80;',b'access_log /tmp/access;',b'root /home/user;'):
            with self.subTest(text=text),self.assertRaises(DemoFailure):allowed(text)
    def test_no_overwrite_no_symlink_and_private_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'file';exclusive(p,b'one');self.assertEqual(private_read(p),b'one')
            self.assertEqual(p.stat().st_mode&0o777,0o600)
            with self.assertRaises(FileExistsError):exclusive(p,b'two')
            alias=Path(folder)/'alias';alias.symlink_to(p)
            with self.assertRaises(OSError):private_read(alias)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_nginx_rejects_errors_in_multiple_real_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);os.chmod(root,0o700)
            for n in ('conf','logs','run','history'):(root/n).mkdir(mode=0o700)
            path=root/'conf/nginx.conf';good=template(root);exclusive(path,good)
            code,_,stderr=await run(sandbox(test=True,root=root));self.assertEqual(code,0,stderr)
            for old,new in [(b'worker_processes 1;',b'worker_processes wrong;'),
                    (b'worker_connections 64;',b'worker_connections wrong;'),
                    (b'server_name localhost;',b'unknown_directive value;'),(b'}\n',b'\n')]:
                with self.subTest(new=new):
                    bad=good.replace(old,new,1);allowed(bad,root);path.write_bytes(bad)
                    code,_,stderr=await run(sandbox(test=True,root=root));self.assertNotEqual(code,0)
                    self.assertIn(b'nginx.conf:',stderr)
    async def test_timeout_and_cancellation_join_owned_child(self):
        with self.assertRaises(DemoFailure):await run((sys.executable,'-B','-c','import time;time.sleep(30)'),seconds=.03)
        task=asyncio.create_task(run((sys.executable,'-B','-c','import time;time.sleep(30)')))
        await asyncio.sleep(.03);task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        others=[t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
        self.assertEqual(others,[])


class BindingTests(unittest.IsolatedAsyncioTestCase):
    async def result(self,mutation=None):
        router=Router();b=router.bindings['check_config']
        async def answer(name,request):
            import mock_mcp_server as c
            at=stamp();message='nginx: [emerg] unknown directive in <demo>/conf/nginx.conf:12'
            e=dict(evidence_id='ev-test',source=SOURCE+'nginx.test.v1',observed_at=at,unit=UNIT,
                excerpt='config_sha256='+'a'*64+'; exit=1\n'+message,redacted=True,truncated=False)
            data=dict(profile='nginx',unit=UNIT,valid=False,issues=[dict(code='NGINX_TEST_FAILED',severity='error',message=message)],message=message)
            r=c.make_response(name,request['trace_id'],request['logical_tool_call_id'],request['attempt_id'],data,request['session_id'],evidence=[e]);r['started_at']=at
            if mutation:mutation(r)
            return ToolResult(({'type':'text','text':json.dumps(r)},),r,False)
        router.sdk.call_tool=AsyncMock(side_effect=answer)
        return router,b
    async def test_canonical_ids_negative_syntax_and_one_dispatch(self):
        router,b=await self.result();result=await b.call_tool({})
        self.assertFalse(result.structured_content['data']['valid']);self.assertEqual(result.structured_content['status'],'ok')
        request=router.sdk.call_tool.call_args.args[1]
        self.assertEqual(request['unit'],UNIT);self.assertEqual(request['profile'],'nginx')
        for key in ('session_id','trace_id','logical_tool_call_id','attempt_id'):self.assertEqual(len(request[key]),32)
        with self.assertRaises(MCPClientError):await b.call_tool({})
        self.assertEqual(router.sdk.call_tool.await_count,1)
    async def test_wrong_unit_path_write_denied_before_dispatch(self):
        router,b=await self.result()
        for args in ({'unit':'nginx.service','profile':'nginx'},{'unit':UNIT,'profile':'nginx','path':'/etc/nginx'}):
            with self.assertRaises(MCPClientError):await b.call_tool(args)
        with self.assertRaises(MCPClientError):await router.call_tool('restart_service',{})
        with self.assertRaises(MCPClientError):await router.call_tool('rollback_config',{})
        router.sdk.call_tool.assert_not_called()
    async def test_correlation_source_content_and_evidence_forgery(self):
        mutations=[lambda r:r.update(trace_id='wrong'),lambda r:r['evidence'][0].update(source='synthetic'),
            lambda r:r['evidence'][0].update(excerpt='forged'),lambda r:r['data'].update(valid=True)]
        for mutate in mutations:
            router,b=await self.result(mutate)
            with self.subTest(mutation=mutate),self.assertRaises(MCPClientError):await b.call_tool({})
    async def test_missing_args_reproduction_fixed_by_application_owned_metadata(self):
        from agent.llm.ollama import OllamaAdapter
        from agent.llm.interface import Message,ToolDefinition
        from unittest.mock import Mock
        router,b=await self.result();tool=b.trusted_tool;http=Mock()
        http.post.return_value=json.dumps(dict(model='qwen3:4b-instruct-2507-q4_K_M',done=True,done_reason='stop',
            message=dict(role='assistant',content='',tool_calls=[dict(function=dict(name='check_config',arguments={}))]))).encode()
        response=OllamaAdapter(transport=http).complete((Message('user','Read demo config'),),
            (ToolDefinition(tool.name,tool.description,tool.parameters),),require_tool=True)
        self.assertEqual(response.tool_calls[0].arguments,{})
        await b.call_tool(response.tool_calls[0].arguments)
        self.assertEqual(router.sdk.call_tool.call_args.args[1]['unit'],UNIT)
    async def test_discovery_mismatch_no_silent_reconnect(self):
        from agent.mcp_client import ToolPage
        router=Router();router.sdk.connect=AsyncMock();router.sdk.list_tools=AsyncMock(return_value=ToolPage(()));router.sdk.disconnect=AsyncMock()
        with self.assertRaises(MCPClientError):await router.connect()
        with self.assertRaises(MCPClientError):await router.connect()
        self.assertEqual(router.sdk.connect.await_count,1)


class LoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_reads_all_evidence_before_one_ai_explanation(self):
        from agent.user_demo.session import Session
        from agent.coordinator import Observation,Evidence
        from agent.llm.interface import Completion,Usage
        s=Session();self.assertEqual(s.adapter.max_calls,1)
        s.adapter.complete=AsyncMock()
        for name in ('service_status','check_config','query_journal','verify_fix'):
            self.assertEqual((await s.model.choose('Read config and logs',())).tool,name)
        s.adapter.complete.assert_not_awaited()
        self.assertEqual([r['origin'] for r in s.model.selected],['application']*4)
        seen=(Observation((Evidence('ev-config',SOURCE+'nginx.test.v1',json.dumps(dict(excerpt='real line',unit=UNIT,observed_at=stamp()))),)),)
        s.adapter.complete=AsyncMock(return_value=Completion('text',json.dumps(dict(conclusion='Observed config error',citations=['ev-config'])),(),Usage(None,None,None,None,None),0,s.adapter.config.model,'stop',False))
        d=await s.model.choose('Read config and logs',seen)
        self.assertTrue(d.conclusion);self.assertEqual(s.adapter.complete.call_args.args[1],())
        self.assertEqual(s.adapter.complete.await_count,1)
    async def test_no_model_tool_batch_can_dispatch(self):
        from agent.user_demo.session import DemoAdapter
        from agent.user_demo.model import config
        from agent.llm.interface import Message,ToolDefinition
        a=DemoAdapter(config(),max_calls=1)
        with self.assertRaisesRegex(ValueError,'EXPLANATION_ONLY'):
            await a.complete((Message('user','diagnose'),),(ToolDefinition('check_config','read',{}),))
        self.assertEqual(a.calls_used,0)
    async def test_invalid_explanation_does_not_retry_or_erase_reads(self):
        from agent.user_demo.session import Session
        from agent.coordinator import Observation,Evidence
        from agent.llm.async_adapter import AsyncLLMError
        s=Session();s.adapter.complete=AsyncMock(side_effect=AsyncLLMError('MALFORMED_RESPONSE'))
        for _ in range(4):await s.model.choose('diagnose',())
        o=(Observation((Evidence('ev-config',SOURCE+'nginx.test.v1',json.dumps(dict(excerpt='real error'))),)),)
        with self.assertRaises(AsyncLLMError):await s.model.choose('diagnose',o)
        self.assertEqual(len(s.model.selected),4);s.adapter.complete.assert_awaited_once()

class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_model_prose_is_not_presented_as_valid_explanation(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report,Decision
        from unittest.mock import patch
        results=dict(check_config=dict(status='ok',data=dict(valid=True),evidence=[dict(evidence_id='cfg',source=SOURCE+'nginx.test.v1',excerpt='syntax is ok')]))
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(Report('limited'),results))),patch('agent.user_demo.advice.read_error_log',return_value=dict(evidence=[],data=dict(count=0))),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(return_value=Decision(conclusion='Kiểm tra cấu hình Ng',citations=('cfg',)))) as choose:
            report,actual,audit=await diagnose('Explain')
        choose.assert_awaited_once();self.assertFalse(audit['ai_available'])
        self.assertEqual(audit['error'],'EXPLANATION_INCOMPLETE');self.assertEqual(audit['ai_text'],'')
    async def test_contradictory_ai_is_not_rewritten_retried_or_kept_as_success(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report,Decision
        from unittest.mock import patch
        results=dict(check_config=dict(status='ok',data=dict(valid=True),evidence=[dict(evidence_id='cfg',source=SOURCE+'nginx.test.v1',excerpt='syntax is ok')]))
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(Report('limited'),results))),patch('agent.user_demo.advice.read_error_log',return_value=dict(evidence=[],data=dict(count=0))),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(return_value=Decision(conclusion='Có lỗi cấu hình.',citations=()))) as choose:
            report,actual,audit=await diagnose('Explain actual evidence')
        choose.assert_awaited_once();self.assertEqual(actual,results)
        self.assertFalse(audit['ai_available']);self.assertEqual(audit['error'],'EXPLANATION_CONTRADICTION')
        self.assertEqual(audit['ai_text'],'');self.assertNotIn('Có lỗi cấu hình.',report.conclusion)
    async def test_progress_does_not_dispatch_or_change_origin(self):
        from agent.user_demo.session import diagnose
        from agent.coordinator import Report
        from unittest.mock import patch,Mock
        callback=Mock()
        async def run(session,question,**kwargs):
            session.model.selected=[dict(tool='check_config',origin='ai')]
            kwargs['on_result']('check_config',dict(status='ok'))
            kwargs['on_result']('service_status',dict(status='ok'))
            return Report('limited'),{}
        with patch('agent.user_demo.session.run_session',new=run):await diagnose('test',on_result=callback,direct=True)
        self.assertEqual([c.args[2] for c in callback.call_args_list],['application','application','application'])

class JournalTests(unittest.IsolatedAsyncioTestCase):
    async def test_current_invocation_filtered_before_output_cap(self):
        from agent.user_demo.collect import journal
        from unittest.mock import patch
        at='2026-12-11T00:00:00.000000Z';micros='1796947200000000'
        row=dict(_SYSTEMD_USER_UNIT=UNIT,_SYSTEMD_INVOCATION_ID='a'*32,MESSAGE='real nginx error nginx.conf:7',__REALTIME_TIMESTAMP=micros,__CURSOR='real-cursor',PRIORITY='3')
        with patch('agent.user_demo.collect.run',new=AsyncMock(side_effect=[(0,b'a'*32+b'\n',b''),(0,json.dumps(row).encode(),b'')])) as read:
            data,evidence=await journal(dict(since='2026-12-10T00:00:00Z',until='2026-12-12T00:00:00Z'))
            self.assertIn('_SYSTEMD_INVOCATION_ID='+'a'*32,read.call_args_list[1].args[0])
            self.assertEqual(data['count'],1);self.assertIn('real-cursor',evidence[0]['excerpt'])

class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_explanation_request_has_short_policy_no_tools(self):
        from agent.user_demo.session import DemoAdapter
        from agent.user_demo.model import config
        from agent.llm.interface import Message,Completion,Usage
        from unittest.mock import patch
        a=DemoAdapter(config(),max_calls=1)
        response=Completion('text',json.dumps(dict(conclusion='explanation',citations=['ev-existing'])),(),Usage(None,None,None,None,None),0,a.config.model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
            await a.complete((Message('system','old verbose instructions'),Message('user','diagnose')))
            self.assertIn('25 words',complete.call_args.args[0][0].content)
            self.assertEqual(complete.call_args.args[1],())
            self.assertEqual(len(a.timings),1)

if __name__=='__main__':unittest.main()
