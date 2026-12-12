"""Concise UI regression. Synthetic data/SDK only; no Linux or live inference."""
from contextlib import redirect_stdout,redirect_stderr
from dataclasses import replace
import asyncio,io,json,sys,time,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
from agent.cli.brief import format_brief
from agent.coordinator import Report,Evidence
from agent.read_only import main,ReadOnlySession
from agent.mcp_client import StdioMCPClient,StdioConfig
from agent.session_report import render_session_report

ROOT=Path(__file__).resolve().parents[2]


def service():
    return dict(status='ok',truncated=False,evidence=[dict(excerpt='unit=nginx.service; load=loaded; active=active; sub=running',observed_at='2026-11-25T00:00:00Z')],data=dict(unit='nginx.service',load_state='loaded',active_state='active',sub_state='running'))


class BriefTests(unittest.TestCase):
    def test_default_answer_is_short_and_never_quotes_model_claim_or_debug_ids(self):
        r=Report('concluded','MYSQL_PWD=synthetic-private-canary; restart completed',
                 (Evidence('ev-private-test','collector.example','unused'),),('ev-private-test',),1,2)
        text=format_brief(r,{'service_status':service()})
        self.assertEqual(text,'Nginx đang chạy.\n')
        self.assertIn('Nginx đang chạy.',text)
        for hidden in ('ev-private-test','synthetic-private-canary','restart completed','Cleanup:','Trace ID:'):
            self.assertNotIn(hidden,text)
        self.assertEqual(r.citations,('ev-private-test',))

    def test_inactive_failed_and_nonrunning_active_are_not_reported_as_running(self):
        for state,sub in [('inactive','dead'),('failed','failed'),('active','exited')]:
            result=service();result['data'].update(active_state=state,sub_state=sub)
            text=format_brief(Report('concluded'),{'service_status':result})
            self.assertNotIn('Nginx đang chạy.',text)

    def test_permission_denied_does_not_echo_os_errors_or_imply_empty_success(self):
        result=dict(status='error',error_code='PERMISSION_DENIED',message='MYSQL_PWD=synthetic-private-canary')
        text=format_brief(Report('insufficient_evidence'),{'query_journal':result})
        self.assertIn('không đủ quyền',text);self.assertNotIn('synthetic-private-canary',text)
        self.assertNotIn('0 bản ghi',text)

    def test_unknown_cancelled_timeout_and_cleanup_remain_visible(self):
        for status in ('cancelled','tool_timeout','budget_exhausted','disconnected'):
            text=format_brief(Report(status,cleanup_pending=True,execution_state='unknown'),{'service_status':service()})
            self.assertIn('chưa xác định',text);self.assertIn('Chưa đóng hết tài nguyên',text)
            self.assertNotIn('Cleanup: hoàn tất',text)

    def test_partial_and_empty_event_counts_do_not_mean_no_errors(self):
        text=format_brief(Report('limited'),{'failed_logins':dict(status='partial',data=dict(count=0))})
        self.assertIn('0 sự kiện',text);self.assertIn('Giới hạn Đăng nhập thất bại:',text)
        self.assertIn('số 0 không chứng minh',text)
        self.assertNotIn('không có đăng nhập thất bại',text)

    def test_ports_are_bounded_and_addresses_are_not_printed(self):
        result=dict(status='ok',data=dict(count=200,ports=[dict(protocol='tcp',port=80+i,address='192.0.2.23') for i in range(200)]))
        text=format_brief(Report('concluded'),{'listening_ports':result})
        self.assertIn('200 socket',text);self.assertIn('TCP 84',text)
        self.assertNotIn('TCP 85',text);self.assertNotIn('192.0.2.23',text)

    def test_health_preserves_unknown_and_never_claims_repair(self):
        result=dict(status='partial',data=dict(checks=[dict(check_type='service_active',result='pass'),
            dict(check_type='http_health',result='pass'),dict(check_type='no_new_failures',result='unknown')]))
        text=format_brief(Report('limited'),{'verify_fix':result})
        self.assertIn('HTTP loopback: đạt phép kiểm tra',text)
        self.assertIn('Lỗi journal mới: chưa xác minh đầy đủ',text);self.assertNotIn('đã sửa',text)

    def test_proposal_keeps_action_id_and_unknown_not_executed(self):
        result=dict(status='approval_required',data=dict(action_id='a'*32,proposal_status='approved',executed=None))
        text=format_brief(Report('approval_required'),{'restart_service':result})
        self.assertIn('a'*32,text);self.assertIn('Thực thi chưa xác định',text)
        self.assertNotIn('Job hoàn tất',text);self.assertNotIn('Chưa thực hiện restart',text)

    def test_malformed_values_never_reach_terminal(self):
        for name,result in [('service_status',dict(status='ok',data=dict(unit='\x1b[31mMYSQL_PWD=synthetic-private-canary'))),
                            ('disk_usage',dict(status='ok',data=dict(used_percent='synthetic-private-canary',available_bytes=1)))]:
            text=format_brief(Report('limited'),{name:result})
            self.assertNotIn('synthetic-private-canary',text);self.assertNotIn('\x1b',text)

    def test_output_cap_keeps_unknown_and_cleanup_warnings(self):
        results={name:dict(status='error',error_code='UNSUPPORTED') for name in (
            'service_status','disk_usage','list_failed_units','listening_ports','query_journal',
            'search_log','detect_anomaly','verify_fix','memory_oom_events','failed_logins','check_config')}
        text=format_brief(Report('cancelled',cleanup_pending=True,execution_state='unknown'),results)
        self.assertLessEqual(len(text.splitlines()),16)
        self.assertIn('Kết quả lần gọi chưa xác định',text)
        self.assertIn('Chưa đóng hết tài nguyên',text)

    def test_cli_default_hides_debug_while_verbose_keeps_details(self):
        for flags,verbose in [([],False),(['--verbose'],True)]:
            out,err=io.StringIO(),io.StringIO()
            report=Report('concluded','Synthetic model conclusion',
                          (Evidence('ev-brief-test','synthetic:test','test'),),('ev-brief-test',),1,2)
            with patch('agent.read_only.drive',AsyncMock(return_value=(report,{'service_status':service()}))) as drive,redirect_stdout(out),redirect_stderr(err):
                self.assertEqual(main(['--backend','mock','--question','Synthetic question',*flags]),0)
            self.assertEqual('ev-brief-test' in out.getvalue(),verbose)
            self.assertEqual('Phạm vi:' in err.getvalue(),verbose)
            self.assertEqual(drive.call_args.kwargs.get('verbose',False),verbose)
            drive.assert_awaited_once()


    def test_terminal_prints_facts_before_summary_and_does_not_repeat_them(self):
        for state in ('concluded','budget_exhausted','cancelled','data_policy'):
            out,err=io.StringIO(),io.StringIO()
            out.isatty=lambda:True
            async def drive(*args,on_result=None,**kwargs):
                self.assertIsNotNone(on_result)
                on_result('service_status',service())
                self.assertEqual(out.getvalue(),'Nginx đang chạy.\n')
                await asyncio.sleep(0)
                return Report(state,cleanup_pending=state=='cancelled',execution_state='unknown' if state=='cancelled' else 'response_received'),{'service_status':service()}
            with patch('agent.read_only.drive',side_effect=drive) as run,redirect_stdout(out),redirect_stderr(err):
                code=main(['--backend','mock','--question','Synthetic question'])
            self.assertEqual(out.getvalue().count('Nginx đang chạy.'),1)
            self.assertEqual(code,0 if state=='concluded' else 130 if state=='cancelled' else 1)
            if state=='cancelled':
                self.assertIn('Chưa đóng hết tài nguyên',out.getvalue())
                self.assertIn('Kết quả lần gọi chưa xác định',out.getvalue())
            if state=='budget_exhausted':self.assertIn('Hết thời gian',out.getvalue())
            if state=='data_policy':self.assertIn('an toàn',out.getvalue())
            run.assert_called_once()

    def test_progress_is_disabled_for_pipe_verbose_and_unverified_model_text(self):
        for tty,flags in ((False,[]),(True,['--verbose']),(True,['--show-model-text'])):
            out,err=io.StringIO(),io.StringIO();out.isatty=lambda:tty
            report=Report('concluded')
            with patch('agent.read_only.drive',AsyncMock(return_value=(report,{}))) as run,redirect_stdout(out),redirect_stderr(err):
                self.assertEqual(main(['--backend','mock','--question','Synthetic question',*flags]),0)
            self.assertNotIn('on_result',run.call_args.kwargs)

    def test_router_never_publishes_a_result_that_fails_interpretation(self):
        from agent.read_only import CanonicalRouter
        from agent.mcp_client import MCPClientError
        from agent.integration_boundary import ToolMessage
        from unittest.mock import Mock
        router=CanonicalRouter('service');callback=Mock();router.on_result=callback
        with self.assertRaises(MCPClientError):
            router.interpret(ToolMessage('service_status','malformed',False))
        callback.assert_not_called()


    def test_requested_exit_status_is_shown_without_unrelated_details(self):
        result=service()
        result['evidence'][0].update(source='collector.service_status.systemctl.v1',
            excerpt=result['evidence'][0]['excerpt']+'; exec_main_code=1; exec_main_status=7; restart_count=4')
        question='Đọc trạng thái Nginx và cho biết mã thoát gần nhất nếu systemd có cung cấp.'
        text=format_brief(Report('concluded'),{'service_status':result},question=question)
        self.assertEqual(text,'Nginx đang chạy.\nMã thoát lần kết thúc gần nhất: 7.\n')
        for q in ('Nginx có đang chạy không?','Nginx co dang chay khong?'):
            self.assertEqual(format_brief(Report('concluded'),{'service_status':result},question=q),'Nginx đang chạy.\n')
        for q in ('Show the exit status','ma thoat gan nhat','Exec_Main_Status'):
            self.assertIn('gần nhất: 7.',format_brief(Report('concluded'),{'service_status':result},question=q))

    def test_exit_null_signal_and_zero_remain_distinct(self):
        for code,status,expected in [(None,None,'chưa có lần kết thúc'),(0,0,'chưa có lần kết thúc'),
                                     (1,0,'Mã thoát lần kết thúc gần nhất: 0.'),
                                     (2,9,'signal 9'),(3,11,'signal 11')]:
            result=service()
            result['evidence'][0].update(source='collector.service_status.systemctl.v1',
                excerpt=result['evidence'][0]['excerpt']+'; exec_main_code='+('null' if code is None else str(code))+
                '; exec_main_status='+('null' if status is None else str(status))+'; restart_count=null')
            text=format_brief(Report('concluded'),{'service_status':result},question='Mã thoát?')
            self.assertIn(expected,text)
            if code!=1:self.assertNotIn('Mã thoát lần kết thúc gần nhất: 0.',text)

    def test_missing_or_untrusted_details_never_become_zero_or_echo_raw_text(self):
        for source,excerpt in [('collector.service_status.systemctl.v1',service()['evidence'][0]['excerpt']),
                ('synthetic:forged','MYSQL_PWD=synthetic-private-canary'),
                ('collector.service_status.systemctl.v1','MYSQL_PWD=synthetic-private-canary')]:
            result=service();result['evidence'][0].update(source=source,excerpt=excerpt)
            text=format_brief(Report('concluded'),{'service_status':result},question='Cho biết mã thoát và số lần restart')
            self.assertIn('chưa có lần kết thúc',text);self.assertIn('chưa cung cấp',text)
            self.assertNotIn('synthetic-private-canary',text)
            self.assertNotIn('gần nhất: 0',text)

    def test_requested_restart_count_means_automatic_restarts_only(self):
        result=service();result['evidence'][0].update(source='collector.service_status.systemctl.v1',
            excerpt=result['evidence'][0]['excerpt']+'; exec_main_code=1; exec_main_status=0; restart_count=4')
        text=format_brief(Report('concluded'),{'service_status':result},question='Số lần restart?')
        self.assertIn('Số lần tự động restart do systemd ghi nhận: 4.',text)
        self.assertNotIn('Mã thoát',text)

    def test_requested_details_survive_terminal_progress_and_final_output(self):
        result=service();result['evidence'][0].update(source='collector.service_status.systemctl.v1',
            excerpt=result['evidence'][0]['excerpt']+'; exec_main_code=1; exec_main_status=0; restart_count=4')
        for tty in (False,True):
            out,err=io.StringIO(),io.StringIO();out.isatty=lambda:tty
            async def drive(*args,on_result=None,**kwargs):
                if on_result:on_result('service_status',result)
                return Report('concluded'),{'service_status':result}
            with patch('agent.read_only.drive',side_effect=drive) as run,redirect_stdout(out),redirect_stderr(err):
                self.assertEqual(main(['--backend','mock','--question','Đọc trạng thái và mã thoát gần nhất']),0)
            self.assertEqual(out.getvalue().count('Nginx đang chạy.'),1)
            self.assertEqual(out.getvalue().count('Mã thoát lần kết thúc gần nhất: 0.'),1)
            run.assert_called_once()


class SDKBriefTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_synthetic_result_is_brief_but_report_keeps_complete_ledger(self):
        s=ReadOnlySession(scope='service',backend='mock');self.addAsyncCleanup(s.finish_cleanup)
        b=s.client.bindings['service_status'];b.client=StdioMCPClient(StdioConfig(sys.executable,
            ('-B',str(ROOT/'tests/service_status_stdio_fixture.py')),frozenset({'service_status'})))
        report=await s.run('Synthetic status question')
        self.assertEqual(report.status,'concluded');self.assertFalse(report.cleanup_pending)
        results={'service_status':b._result}
        brief=format_brief(report,results);self.assertIn('Nginx đang chạy.',brief)
        full=render_session_report(report,results,'MOCK LLM — scripted, không hiểu câu hỏi + REAL LINUX MCP')
        for e in report.evidence:self.assertNotIn(e.id,brief);self.assertIn(e.id,full)
        self.assertIn(b._result['attempt_id'],full);self.assertIn('Full canonical ledger',full)
        self.assertFalse(s.cleanup_pending);self.assertIsNone(s.client._owner);self.assertFalse(s.model.cleanup_pending)
        self.assertEqual(s.adapter.calls_used,2)


    async def test_validated_fact_arrives_while_second_model_request_is_still_pending(self):
        s=ReadOnlySession(scope='service',backend='mock');self.addAsyncCleanup(s.finish_cleanup)
        b=s.client.bindings['service_status'];b.client=StdioMCPClient(StdioConfig(sys.executable,
            ('-B',str(ROOT/'tests/service_status_stdio_fixture.py')),frozenset({'service_status'})))
        published=asyncio.Event();summarizing=asyncio.Event();release=asyncio.Event()
        facts=[];ticks={}
        def observed(name,result):
            facts.append(format_brief(Report('observing'),{name:result}))
            ticks['fact']=time.monotonic();published.set()
        s.client.on_result=observed
        original=s.adapter._perform
        async def delayed(payload,abort):
            if s.adapter.calls_used==2:
                summarizing.set();await release.wait()
            return await original(payload,abort)
        s.adapter._perform=delayed
        task=asyncio.create_task(s.run('Synthetic service status'))
        try:
            await asyncio.wait_for(published.wait(),20)
            await asyncio.wait_for(summarizing.wait(),5)
            self.assertEqual(facts,['Nginx đang chạy.\n'])
            self.assertFalse(task.done())
            self.assertIsNotNone(s.client._owner)
            self.assertTrue(s.adapter.cleanup_pending)
            await asyncio.sleep(.15)  # Controlled mock delay; not a live speed benchmark.
        finally:
            release.set()
            report=await task
        ticks['done']=time.monotonic()
        self.assertGreaterEqual(ticks['done']-ticks['fact'],.15)
        self.assertEqual(report.status,'concluded');self.assertFalse(report.cleanup_pending)
        self.assertEqual(s.adapter.calls_used,2);self.assertEqual(report.tool_calls,1)
        self.assertIsNone(s.client._owner);self.assertFalse(s.adapter.cleanup_pending)
        self.assertIsNone(s.coordinator._operation)
        self.assertEqual(s.adapter.last_returncode,0)


if __name__=='__main__':unittest.main()
