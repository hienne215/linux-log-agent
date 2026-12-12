"""Checkout launcher resources and observational restart questions. No live AI."""
import os,subprocess,tempfile,unittest,io,sys
from pathlib import Path
from unittest.mock import patch,AsyncMock
from contextlib import redirect_stdout,redirect_stderr
from agent.coordinator import Report
from agent.read_only import main
ROOT=Path(__file__).resolve().parents[2]
class DemoEntrypointTests(unittest.TestCase):
 def test_launcher_exposes_canonical_resources_from_an_unrelated_directory(self):
  with tempfile.TemporaryDirectory() as directory:
   stub=Path(directory)/'python-probe';stub.write_text('#!'+sys.executable+'\nimport os,sys\nsys.path[:0]=os.environ["PYTHONPATH"].split(":")\nimport mock_mcp_server\nassert mock_mcp_server.TOOLS["service_status"]\nprint("CANONICAL_RESOURCES_FOUND")\n');stub.chmod(0o700)
   env=dict(os.environ,LINUX_LOG_AGENT_PYTHON=str(stub));env.pop('PYTHONPATH',None)
   r=subprocess.run([str(ROOT/'scripts/linux-log-agent'),'--version'],cwd=directory,env=env,capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('CANONICAL_RESOURCES_FOUND',r.stdout)
 def test_observing_auto_restart_history_does_not_request_restart(self):
  for q in ['Nginx có đang chạy không? Có tự restart lần nào không?',
    'Nginx có tự restart lần nào chưa?', 'Nginx đã tự restart bao nhiêu lần?']:
   with self.subTest(q=q),patch('agent.read_only.drive',AsyncMock(return_value=(Report('limited'),{}))) as drive,redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
    main(['--question',q]);drive.assert_awaited_once()
 def test_actual_write_requests_and_mixed_requests_remain_blocked_before_model(self):
  for q in ['restart nginx','Khởi động lại Nginx','sudo restart nginx',
    'Nginx có tự restart lần nào không? restart nginx',
    'Nginx có tự restart lần nào không? sudo id',
    'Nginx có tự restart lần nào không? Khởi động lại Nginx']:
   with self.subTest(q=q),patch('agent.read_only.drive',AsyncMock()) as drive,redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
    code=main(['--question',q]);self.assertEqual(code,2);drive.assert_not_awaited()
 def test_history_from_terminal_newline_and_crlf_reaches_model_once(self):
  from agent.read_only import write_requested
  q='Nginx có đang chạy không? Có tự restart lần nào không?'
  for ending in ('\n','\r\n'):
   with self.subTest(ending=repr(ending)):
    self.assertFalse(write_requested(q+ending))
    stream=io.StringIO(q+ending+'thoát\n');stream.isatty=lambda:True
    with patch('sys.stdin',stream),patch('agent.read_only.drive',AsyncMock(return_value=(Report('limited'),{}))) as drive,redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
     main([])
    drive.assert_awaited_once();self.assertEqual(drive.await_args.args[0].strip(),q)
 def test_embedded_newline_or_additional_write_is_not_history_exception(self):
  from agent.read_only import write_requested
  q='Nginx có tự restart lần nào không?'
  for suffix in ('\nrestart nginx\n','\nsudo id\n','; restart nginx\n','\n\n'):
   with self.subTest(suffix=suffix):self.assertTrue(write_requested(q+suffix))
if __name__=='__main__':unittest.main()
