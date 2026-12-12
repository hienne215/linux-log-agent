"""Natural user requests select a bounded profile, never fabricate a tool call."""
import io,unittest
from contextlib import redirect_stdout,redirect_stderr
from unittest.mock import AsyncMock,patch
from agent.coordinator import Report
from agent.read_only import main

class NaturalHealthTests(unittest.TestCase):
 def ask(self,q,**kw):
  with patch('agent.read_only.drive',AsyncMock(return_value=(Report('limited'),{}))) as drive,redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()):
   main(['--question',q,*kw.get('args',[])])
  return drive,out.getvalue()
 def test_explicit_local_http_check_narrows_existing_profile_preserving_question(self):
  q='Kiểm tra Nginx và HTTP trên máy có hoạt động không, nói rõ kết quả từng phần'
  drive,text=self.ask(q)
  self.assertEqual(drive.await_count,1)
  self.assertEqual(drive.await_args.args,(q,'ollama','health'))
  self.assertIn('HTTP loopback',text)
 def test_no_schema_or_permission_expansion_for_service_only_scope(self):
  drive,text=self.ask('Kiểm tra Nginx và HTTP trên máy',args=['--scope','service'])
  self.assertEqual(drive.await_args.args[2],'service')
 def test_other_questions_keep_full_model_selection(self):
  for q in ['Nginx có đang chạy không?','Nginx chạy thì website chắc chắn tốt đúng không?',
    'Kiểm tra nginx nhưng không kiểm tra HTTP','Không kiểm tra HTTP',
    'Kiểm tra Nginx, HTTP và dung lượng ổ đĩa','Kiểm tra HTTP của https://example.com',
    'Tại sao website ngoài Internet không truy cập được?']:
   with self.subTest(q=q):
    drive,_=self.ask(q);self.assertEqual(drive.await_args.args[2],'all')
 def test_default_laptop_restart_does_not_silently_open_vm_or_model(self):
  stream=io.StringIO('restart nginx\nthoát\n');stream.isatty=lambda:True
  with patch('sys.stdin',stream),patch('agent.cli.lab_demo.main') as demo,patch('agent.read_only.drive',AsyncMock()) as drive,redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()):
   code=main([])
  self.assertEqual(code,2);demo.assert_not_called();drive.assert_not_awaited()
  self.assertIn('laptop',out.getvalue().casefold());self.assertIn('chưa',out.getvalue())
 def test_explicit_vm_demo_is_human_only_and_not_a_target_switch_for_reads(self):
  stream=io.StringIO('Demo khởi động lại Nginx\nNginx có đang chạy không?\nthoát\n');stream.isatty=lambda:True
  with patch('sys.stdin',stream),patch('agent.cli.lab_demo.main',return_value=0) as demo,patch('agent.read_only.drive',AsyncMock(return_value=(Report('limited'),{}))) as drive,redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
   main([])
  demo.assert_called_once();self.assertEqual(drive.await_count,1);self.assertNotIn('target',drive.await_args.kwargs)

if __name__=='__main__':unittest.main()
