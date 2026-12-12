"""Presentation only. No real actions, inference, roles or services are used."""
from contextlib import redirect_stdout,redirect_stderr
import io,json,unittest
from unittest.mock import AsyncMock,patch
from control_plane.command import human_result,main
from control_plane.review import PendingReview
from test_review import record

class PresentationTests(unittest.TestCase):
    def test_default_prompt_is_short_and_verbose_keeps_metadata(self):
        import time
        r=record();view=PendingReview(r,request_started=time.monotonic())
        text=view.display();detail=view.display(verbose=True)
        self.assertIn('nginx.service',text);self.assertIn(view.environment_id,text)
        self.assertIn('Chưa khởi động lại',text)
        for field in ['Action ID:',view.trace_id,*view.evidence_ids,'Trạng thái backend:']:
            self.assertNotIn(field,text)
        self.assertIn('Action ID:',detail);self.assertIn(view.evidence_ids[0],detail)
        self.assertLess(len(text),len(detail))
        self.assertIn('BƯỚC 2/2',view.display(execution=True))
        self.assertNotIn('chưa',view.display(execution=True).splitlines()[0].casefold())
    def test_approval_does_not_claim_execution(self):
        text=human_result('status',dict(state='approved',executed=None))
        self.assertIn('đã duyệt',text);self.assertIn('mục 4',text)
        self.assertNotIn('thành công',text);self.assertNotIn('null',text)
    def test_unknown_failed_and_pending_are_distinct_from_success(self):
        self.assertNotIn('thành công',human_result('execution-status',dict(outcome='execution_unknown',executed=None,cleanup_pending=True)))
        self.assertIn('đang chờ',human_result('execute',dict(outcome='execution_unknown',executed=None,cleanup_pending=True)))
        self.assertIn('báo lỗi',human_result('execution-status',dict(outcome='failed',executed=None,cleanup_pending=False)))
        success=dict(outcome='succeeded',executed=True,job_result='done',cleanup_pending=False)
        self.assertIn('thành công',human_result('execution-status',success))
    def test_partial_verification_does_not_become_verified_repair(self):
        text=human_result('verify',dict(check_result='unknown',repair_verified=False,report='reports/fixture.md',evidence_ids=['private-canary']))
        self.assertIn('chưa đủ bằng chứng',text);self.assertIn('báo cáo',text)
        self.assertNotIn('private-canary',text);self.assertNotIn('reports/',text)
    def test_machine_output_stays_json_and_human_mode_changes_only_output(self):
        result=dict(action_id='a'*32,state='approved',executed=None)
        for human in (False,True):
            with patch('control_plane.command.operator',AsyncMock(return_value=result)) as op,redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(['review','a'*32]+(['--human'] if human else [])),0)
            op.assert_awaited_once_with('review','a'*32)
            if human:self.assertNotIn('{',out.getvalue());self.assertIn('đã duyệt',out.getvalue())
            else:self.assertEqual(json.loads(out.getvalue()),result)
    def test_human_mode_cannot_create_an_auto_approval_or_other_operation(self):
        with patch('control_plane.command.operator') as op,redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):main(['open-session','--human'])
        op.assert_not_called()
    def test_menu_summary_hides_json_but_technical_view_retains_exact_result(self):
        from control_plane.demo import DemoMenu
        result=dict(outcome='succeeded',executed=True,job_result='done',job_path='/org/freedesktop/systemd1/job/123',cleanup_pending=False)
        menu=DemoMenu(lambda *a,**kw:result);menu.action='a'*32
        with redirect_stdout(io.StringIO()) as out:menu.choose('4')
        self.assertIn('thành công',out.getvalue());self.assertNotIn('job_path',out.getvalue())
        with redirect_stdout(io.StringIO()) as out:menu.choose('8')
        self.assertEqual(json.loads(out.getvalue())['execution'],result)

if __name__=='__main__':unittest.main()
