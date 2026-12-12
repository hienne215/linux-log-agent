"""Explicit targets and fixed launch boundaries. No VM or Linux mutation."""
import asyncio,io,json,unittest
from contextlib import redirect_stdout,redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch
from agent.cli import lab_read,lab_server
from agent.read_only import CanonicalRouter,main
from agent.coordinator import Report

class TargetTests(unittest.TestCase):
 def test_transport_is_pinned_and_read_only(self):
  with patch.object(lab_read,'configuration',return_value=Path('/tmp/fixed-lab')):
   for tool in lab_read.TOOLS:
    c=lab_read.stdio(tool)
    self.assertEqual(c.command,'/usr/bin/ssh');self.assertEqual(c.allowed_tools,frozenset({tool}))
    self.assertIn('lab-admin@127.0.0.1',c.args);self.assertIn('StrictHostKeyChecking=yes',c.args)
    self.assertTrue(c.args[-1].endswith('agent.cli.lab_server '+tool))
    self.assertIn('runuser -u mcp-log-reader',c.args[-1]);self.assertNotIn('restart',c.args[-1])
   for bad in ['restart_service','sshd.service','x;id','--help','/tmp/tool']:
    with self.assertRaises(ValueError):lab_read.stdio(bad)
 def test_default_router_stays_local_and_vm_exposes_same_business_schemas(self):
  local=CanonicalRouter('all')
  with patch.object(lab_read,'configuration',return_value=Path('/tmp/fixed-lab')):
   vm=CanonicalRouter('all',target='vm')
  self.assertEqual(len(local.tools),11)
  self.assertEqual([(t.name,t.parameters) for t in local.tools],[(t.name,t.parameters) for t in vm.tools])
  self.assertTrue(all(b.client.config.command=='/usr/bin/ssh' for b in vm.bindings.values()))
  with self.assertRaises(ValueError):CanonicalRouter('all',target='vm',action_session='a'*32)
 def test_cli_switch_is_explicit_and_does_not_resend_a_previous_question(self):
  stream=io.StringIO('/vm\nNginx có đang chạy không?\n/local\nthoát\n');stream.isatty=lambda:True
  fake=Mock();result=Report('limited')
  with patch('sys.stdin',stream),patch.object(lab_read,'LabReadSession',return_value=fake),patch(
      'agent.read_only.drive',AsyncMock(return_value=(result,{}))) as drive,redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()):
   code=main([])
  self.assertEqual(code,1);self.assertEqual(drive.await_count,1)
  self.assertEqual(drive.await_args.kwargs,{'target':'vm'})
  self.assertIn('VM, không phải laptop',out.getvalue());self.assertIn('laptop này',out.getvalue())
  fake.open.assert_called_once();self.assertGreaterEqual(fake.close.call_count,2)
 def test_vm_failure_cannot_silently_fall_back_to_local(self):
  fake=Mock();fake.open.side_effect=RuntimeError('private-canary')
  with patch.object(lab_read,'LabReadSession',return_value=fake),patch('agent.read_only.drive',AsyncMock()) as drive,redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()) as err:
   code=main(['--target','vm','--question','Nginx?'])
  self.assertEqual(code,2);drive.assert_not_awaited();fake.close.assert_called_once()
  self.assertNotIn('private-canary',out.getvalue()+err.getvalue())
 def test_close_only_joins_owned_vm_and_retains_owner_across_interrupt(self):
  owner=Mock();owner.poll.side_effect=[None,None,None,0];owner.wait.side_effect=[KeyboardInterrupt,None]
  s=lab_read.LabReadSession();s.owner=owner;s.root=Path('/tmp/fixed')
  s.close();owner.send_signal.assert_called_once();self.assertIsNone(s.owner)
  with patch.object(lab_read.subprocess,'run') as run:s.close();run.assert_not_called()
 def test_server_denies_root_wrong_identity_and_write_tools_before_import(self):
  for uid,args in [(0,['service_status']),(999,['restart_service']),(999,['service_status;id'])]:
   with patch.object(lab_server.os,'geteuid',return_value=uid),patch.object(
       lab_server.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=999)),patch.object(
       lab_server.socket,'gethostname',return_value='linux-log-lab-hien'),patch(
       'agent.diagnostics.read_gateway.enabled',return_value=True),redirect_stderr(io.StringIO()):
    self.assertEqual(lab_server.main(args),2)
 def test_server_preflight_requires_real_reader_and_gateway(self):
  for ready in (False,True):
   with patch.object(lab_server.os,'geteuid',return_value=999),patch.object(
       lab_server.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=999)),patch.object(
       lab_server.socket,'gethostname',return_value='linux-log-lab-hien'),patch(
       'agent.diagnostics.read_gateway.enabled',return_value=ready),redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()):
    code=lab_server.main(['--preflight'])
   self.assertEqual(code,0 if ready else 2)
   if ready:self.assertEqual(out.getvalue().strip(),'VM_READER_READY')

if __name__=='__main__':unittest.main()
