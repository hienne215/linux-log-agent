"""Display coverage for all tools. Synthetic unit data and SDK fixture IO only."""
import asyncio
from contextlib import redirect_stdout,redirect_stderr
from copy import deepcopy
from datetime import timedelta
import io,json,sys,unittest
from pathlib import Path
from unittest.mock import patch

from agent.cli.brief import format_brief
from agent.coordinator import Report
from agent.diagnostics.journal_policy import window,parse_stamp,stamp,project_message
from agent.diagnostics.journal_anomaly import evaluate
from agent.llm.redaction import _clean
from agent.mcp_client import StdioMCPClient,StdioConfig
from agent.read_only import ReadOnlySession,main
from agent.session_report import render_session_report

ROOT=Path(__file__).resolve().parents[2]
CANARY='fixture-private-canary'
AT='2026-11-25T00:00:00Z'


def evidence(source,excerpt='',ref='ev-ui-test'):
    return dict(evidence_id=ref,source=source,excerpt=excerpt,observed_at=AT,redacted=True,truncated=False)


def result(data,*,status='ok',items=()):
    return dict(status=status,data=data,evidence=list(items),truncated=False)


def service():
    return result(dict(unit='nginx.service',load_state='loaded',active_state='active',sub_state='running'),
        items=[evidence('collector.service_status.systemctl.v1',
            'unit=nginx.service; load=loaded; active=active; sub=running; exec_main_code=1; exec_main_status=7; restart_count=4')])


def log_data():
    return dict(count=1,entries=[dict(timestamp=AT,priority=3,
        message=project_message('error address already in use MYSQL_PWD='+CANARY))])


def health(code=200,outcome='pass'):
    item=evidence('collector.verify_fix.loopback_http.v1',
        f'Loopback HEAD / returned HTTP {code}; fixed 127.0.0.1:80; no redirect followed; no body retained')
    return result(dict(checks=[dict(check_type='http_health',result=outcome,
        evidence_refs=[item['evidence_id']],summary=item['excerpt'])]),status='partial',items=[item])


class AllAnswerTests(unittest.TestCase):
    def render(self,name,r,question='',state='concluded'):
        before=deepcopy(r)
        text=format_brief(Report(state),{name:r},question=question)
        self.assertEqual(r,before,'display must not mutate evidence/ledger')
        self.assertNotIn(CANARY,text);self.assertNotIn('\x1b',text)
        self.assertLessEqual(len(text.splitlines()),16)
        return text

    def test_every_tool_has_a_safe_useful_answer(self):
        cases={
            'service_status':(service(),'Nginx đang chạy'),
            'disk_usage':(result(dict(used_percent=25,available_bytes=8*1024**3)), '8.00 GiB'),
            'list_failed_units':(result(dict(count=1,failed_units=[dict(unit='nginx.service',description=CANARY)])), 'nginx.service'),
            'listening_ports':(result(dict(count=1,ports=[dict(protocol='tcp',port=80,address='127.0.0.1')])), 'TCP 80'),
            'query_journal':(result(log_data(),status='partial'),'address already in use'),
            'search_log':(result(dict(count=1,matches=log_data()['entries'],query=CANARY),status='partial'),'address already in use'),
            'detect_anomaly':(result(dict(insufficient_signals=['journal_errors'],anomalies=[]),status='partial'),'Chưa đủ dữ liệu nền'),
            'verify_fix':(health(),'HTTP 200'),
            'memory_oom_events':(result(dict(count=0,events=[],coverage=[]),status='partial',items=[evidence('collector.memory_oom_events.meminfo.v1',json.dumps(dict(MemTotal=8*1024**3,MemAvailable=2*1024**3)))]),'2.00/8.00 GiB'),
            'failed_logins':(result(dict(count=0,events=[],coverage=[]),status='partial'),'0 sự kiện'),
            'check_config':(result(dict(valid=False,issues=[dict(severity='error',message=CANARY)])),'không hợp lệ'),
            'restart_service':(result(dict(action_id='a'*32,proposal_status='approved',executed=None),status='approval_required'),'Thực thi chưa xác định'),
        }
        self.assertEqual(len(cases),12)
        for name,(r,expected) in cases.items():
            with self.subTest(tool=name):self.assertIn(expected,self.render(name,r))

    def test_simple_service_stays_short_but_requested_fields_are_preserved(self):
        self.assertEqual(self.render('service_status',service(),'Nginx có đang chạy không?'),'Nginx đang chạy.\n')
        text=self.render('service_status',service(),'Chi tiết trạng thái, mã thoát, số lần restart, nguồn, thời điểm và evidence')
        for value in ('load=loaded','gần nhất: 7.','systemd ghi nhận: 4.','2026-11-25','ev-ui-test','systemd (service_status)'):
            self.assertIn(value,text)

    def test_disk_inode_details_and_absent_total_are_not_invented(self):
        r=result(dict(used_percent=25,available_bytes=8*1024**3),items=[evidence('collector.disk_usage.statvfs.v1',
            'inodes_total=100 inodes_free=40 inodes_available=30')])
        text=self.render('disk_usage',r,'Tổng dung lượng và inode còn bao nhiêu?')
        self.assertIn('30 / 100',text);self.assertIn('60.0%',text)
        self.assertIn('không cung cấp tổng dung lượng',text)
        r['evidence']=[]
        self.assertIn('Chưa có số liệu inode',self.render('disk_usage',r,'inode còn bao nhiêu?'))

    def test_failed_units_and_port_lists_disclose_omission(self):
        units=[dict(unit=f'test{i}.service',description=CANARY) for i in range(20)]
        text=self.render('list_failed_units',result(dict(count=20,failed_units=units)),'Liệt kê chi tiết unit failed')
        self.assertIn('6/20',text);self.assertIn('test5.service',text)
        ports=[dict(protocol='tcp',port=80+i,address='[REDACTED]',process=CANARY) for i in range(20)]
        text=self.render('listening_ports',result(dict(count=20,ports=ports)),'Ai đang giữ port? Cho biết địa chỉ bind')
        self.assertIn('5/20',text);self.assertIn('địa chỉ đã ẩn',text)
        self.assertIn('không cung cấp tiến trình sở hữu',text)
        self.assertNotIn('192.0.2.',text)

    def test_logs_report_safe_clues_without_echoing_private_raw_messages(self):
        text=self.render('query_journal',result(log_data(),status='partial'),'Vì sao Nginx lỗi? Xem journal chi tiết')
        self.assertIn('address already in use',text);self.assertIn('Nội dung log gốc được giữ kín',text)
        self.assertIn('chưa đủ xác nhận nguyên nhân',text)
        self.assertNotIn('nguyên nhân chắc chắn',text)
        bad=log_data();bad['entries'][0]['message']='MYSQL_PWD='+CANARY
        self.assertIn('chưa có dữ liệu hợp lệ',self.render('query_journal',result(bad),'Xem log'))

    def test_arbitrary_literal_search_is_not_reinterpreted_as_a_preselected_error(self):
        r=result(dict(count=1,matches=[dict(timestamp=AT,message=project_message('upstream timed out'))],
            query='upstream timed out',source_id='nginx_error'),status='partial')
        text=self.render('search_log',r,'Tìm upstream timed out')
        self.assertIn('1 bản ghi phù hợp',text);self.assertIn('chưa có nhãn lỗi cụ thể',text)
        self.assertNotIn('address already in use',text)

    def test_zero_visible_logs_and_permission_denied_are_not_healthy_results(self):
        r=result(dict(count=0,entries=[]),status='partial')
        text=self.render('query_journal',r,'Xem journal')
        self.assertIn('Giới hạn Journal Nginx:',text)
        self.assertIn('chưa xác nhận đủ lịch sử/quyền',text)
        self.assertNotIn('không có lỗi',text)
        r=dict(status='error',error_code='PERMISSION_DENIED',message=CANARY)
        text=self.render('query_journal',r,'Vì sao lỗi? Xem journal')
        self.assertIn('không đủ quyền',text);self.assertNotIn('0 bản ghi',text)

    def test_oom_and_authentication_preserve_source_coverage_and_privacy(self):
        r=result(dict(count=1,events=[dict(timestamp=AT,process='process-'+'a'*24,message=CANARY)],
            coverage=[dict(source='journal.kernel',status='permission_denied')]),status='partial',
            items=[evidence('collector.memory_oom_events.meminfo.v1',json.dumps(dict(MemTotal=8*1024**3,MemAvailable=2*1024**3)))])
        text=self.render('memory_oom_events',r,'Chi tiết RAM và tiến trình OOM')
        self.assertIn('tiến trình đã ẩn danh',text);self.assertIn('kernel journal: không đủ quyền',text)
        r=result(dict(count=2,events=[dict(service='sshd',user=CANARY,source_ip='192.0.2.23'),dict(service='sudo',user=CANARY)],
            coverage=[dict(source='auth.log',status='permission_denied')]),status='partial')
        text=self.render('failed_logins',r,'Ai đăng nhập thất bại, IP và nguồn nào?')
        self.assertIn('SSH 1',text);self.assertIn('sudo 1',text);self.assertIn('Danh tính và IP gốc đã được ẩn',text)
        self.assertIn('auth.log: không đủ quyền',text);self.assertNotIn('192.0.2.23',text)

    def test_invalid_config_is_distinct_from_missing_permission(self):
        r=result(dict(valid=False,issues=[dict(severity='error',message=CANARY)],message=CANARY))
        text=self.render('check_config',r,'Vì sao cấu hình Nginx lỗi?')
        self.assertIn('1 lỗi',text);self.assertIn('đường dẫn cấu hình gốc được giữ kín',text)
        r=dict(status='error',error_code='PERMISSION_DENIED')
        text=self.render('check_config',r,'Kiểm tra cấu hình')
        self.assertIn('không đủ quyền',text);self.assertNotIn('Cú pháp Nginx: không hợp lệ',text)

    def test_anomaly_shows_observed_window_counts_without_inventing_confidence(self):
        a=window(30);a.update(unit='nginx.service',signals=['journal_errors'],max_findings=1)
        start,end=parse_stamp(a['since']),parse_stamp(a['until']);mid=start+(end-start)/2
        entries=[dict(timestamp=stamp(base+timedelta(seconds=i+1)),priority=3,message='error '+CANARY)
                 for n,base in [(2,start),(5,mid)] for i in range(n)]
        data,items=evaluate(a,entries)
        text=self.render('detect_anomaly',result(data,status='partial',items=items),'So sánh tần suất lỗi chi tiết')
        self.assertIn('trước 2, sau 5',text);self.assertIn('chưa hiệu chuẩn',text)
        self.assertNotIn('100%',text);self.assertNotIn('đã sửa',text)

    def test_http_status_redirect_refusal_and_timeout_keep_distinct_meanings(self):
        for code,outcome in [(200,'pass'),(500,'fail'),(302,'unknown')]:
            with self.subTest(code=code):
                text=self.render('verify_fix',health(code,outcome),'Website hoạt động tốt không?')
                self.assertIn('HTTP '+str(code),text)
                if outcome!='pass':self.assertNotIn('đạt phép kiểm tra',text)
        for summary,expected in [('Loopback HTTP connection refused; no HTTP response received.','Kết nối bị từ chối'),
                                 ('Loopback HTTP response unavailable, malformed or timed out; no body retained.','timeout')]:
            r=result(dict(checks=[dict(check_type='http_health',result='unknown',evidence_refs=[],summary=summary)]),status='partial')
            text=self.render('verify_fix',r,'HTTP thế nào?')
            self.assertIn(expected,text);self.assertNotIn('HTTP 200',text)

    def test_mismatching_http_state_fails_closed_before_printing_pass(self):
        text=self.render('verify_fix',health(500,'pass'),'Kiểm tra HTTP')
        self.assertIn('chưa có dữ liệu hợp lệ',text);self.assertNotIn('đạt phép kiểm tra',text)

    def test_multi_part_missing_checks_are_explicit_and_do_not_dispatch_any_tool(self):
        text=format_brief(Report('concluded'),{'service_status':service()},question='Nginx, HTTP Internet, dung lượng, RAM và cấu hình thế nào?')
        for value in ('Chưa có kết quả HTTP','Chưa kiểm tra truy cập từ Internet','Ổ đĩa /','RAM/OOM','Cấu hình Nginx'):
            self.assertIn(value,text)
        text=format_brief(Report('observing'),{'service_status':service()},question='Kiểm tra HTTP và RAM')
        self.assertNotIn('Chưa có kết quả HTTP',text,'do not claim a check missing while collection is still in progress')

    def test_source_time_and_evidence_are_opt_in_and_synthetic_is_not_relabelled_linux(self):
        r=service();r['evidence'][0]['source']='synthetic:service'
        text=self.render('service_status',r,'Nguồn, thời điểm và evidence?')
        self.assertIn('synthetic/fixture',text);self.assertNotIn('systemd (service_status)',text)
        self.assertIn('ev-ui-test',text);self.assertIn('2026-11-25 00:00:00 UTC',text)
        self.assertNotIn('ev-ui-test',self.render('service_status',r,'Nginx chạy không?'))

    def test_full_output_budget_preserves_each_tool_summary_and_critical_warnings(self):
        results={'service_status':service(),'verify_fix':health(),
            'query_journal':result(log_data(),status='partial'),
            'disk_usage':result(dict(used_percent=25,available_bytes=8*1024**3)),
            'failed_logins':result(dict(count=0,events=[],coverage=[]),status='partial')}
        text=format_brief(Report('cancelled',cleanup_pending=True,execution_state='unknown'),results,
            question='Chi tiết, nguồn, thời điểm và evidence; tại sao website lỗi?')
        for value in ('Nginx đang chạy','HTTP loopback','Journal Nginx','Ổ đĩa /','sự kiện xác thực',
                      'Kết quả lần gọi chưa xác định','Chưa đóng hết tài nguyên','Còn chi tiết đã lược'):
            self.assertIn(value,text)
        self.assertLessEqual(len(text.splitlines()),16)

    def test_untrusted_model_prose_and_question_are_never_echoed_as_facts(self):
        text=format_brief(Report('concluded','MYSQL_PWD='+CANARY+'; đã restart và sửa lỗi'),
            {'service_status':service()},question='Nguồn\x1b[31m MYSQL_PWD='+CANARY)
        self.assertNotIn(CANARY,text);self.assertNotIn('\x1b',text);self.assertNotIn('đã restart',text)

    def test_cli_multi_tool_progress_is_not_repeated_and_final_missing_checks_remain(self):
        results={'service_status':service(),'query_journal':result(log_data(),status='partial')}
        out,err=io.StringIO(),io.StringIO();out.isatty=lambda:True
        async def drive(*args,on_result=None,**kwargs):
            for name,r in results.items():on_result(name,r)
            return Report('limited'),results
        with patch('agent.read_only.drive',side_effect=drive) as call,redirect_stdout(out),redirect_stderr(err):
            code=main(['--backend','mock','--question','Vì sao website lỗi? Xem journal và mã thoát'])
        self.assertEqual(code,1);self.assertEqual(out.getvalue().count('Nginx đang chạy.'),1)
        self.assertEqual(out.getvalue().count('Mã thoát lần kết thúc gần nhất: 7.'),1)
        self.assertIn('Chưa có kết quả HTTP',out.getvalue());call.assert_called_once()


class SDKAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_tool_mock_http_and_real_sdk_results_are_useful_and_report_stays_complete(self):
        s=ReadOnlySession(scope='diagnostics',backend='mock');self.addAsyncCleanup(s.finish_cleanup)
        for name,b in s.client.bindings.items():
            path=ROOT/'tests/service_status_stdio_fixture.py' if name=='service_status' else (
                ROOT/'tests/canonical_agent/fixture.py' if name=='disk_usage' else ROOT/'tests/canonical_agent/diagnostic_fixture.py')
            b.client=StdioMCPClient(StdioConfig(sys.executable,('-B',str(path)),frozenset({name})))
        report=await s.run('Synthetic four-tool inspection')
        results={n:b._result for n,b in s.client.bindings.items() if b._result is not None}
        before=deepcopy(results);text=format_brief(report,results,question='Nginx, dung lượng, unit failed và port 80')
        for value in ('Nginx đang chạy','GiB','synthetic.service','TCP 80'):
            self.assertIn(value,text)
        self.assertEqual(report.status,'concluded');self.assertEqual(s.adapter.calls_used,2)
        self.assertEqual(report.tool_calls,4);self.assertFalse(s.cleanup_pending)
        self.assertIsNone(s.client._owner);self.assertIsNone(s.adapter._owner)
        self.assertIsNone(s.coordinator._operation);self.assertEqual(results,before)
        full=render_session_report(report,results,'MOCK LLM — scripted, không hiểu câu hỏi + REAL LINUX MCP')
        self.assertIn('Full canonical ledger',full)
        for e in report.evidence:self.assertIn(e.id,full)
        self.assertNotIn('fixture-canary',full);self.assertNotIn('192.0.2.55',text)


if __name__=='__main__':unittest.main()
