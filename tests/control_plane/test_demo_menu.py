"""Human menu wiring only. No VM, sudo, system bus or services are executed."""
from contextlib import redirect_stdout
import io,json,hashlib,os
from pathlib import Path
import tempfile,unittest
from unittest.mock import patch
from control_plane.approval import ApprovalError
from control_plane.demo import DemoMenu
from agent.cli import lab_demo

class MenuTests(unittest.TestCase):
    def test_two_cycles_keep_fresh_context_and_never_synthesize_confirmation(self):
        calls=[];count=[0]
        def role(account,op,*args,interactive=False):
            calls.append((account,op,args,interactive))
            if op=='open-session':count[0]+=1;return {'session_id':str(count[0])*32}
            if op=='propose':return dict(action_id=hex(count[0]+9)[2:]*32,session_id=args[0],state='pending',executed=None)
            if op in ('review','execute'):self.assertTrue(interactive);return True
            if op=='execution-status':return dict(executed=True,job_result='done',cleanup_pending=False)
            return dict(repair_verified=False)
        menu=DemoMenu(role)
        with redirect_stdout(io.StringIO()) as out:
            for _ in range(2):
                for choice in ('1','2','3','4','5'):menu.choose(choice)
        self.assertEqual([c[1] for c in calls].count('execute'),2)
        self.assertNotEqual(calls[1][2],calls[7][2])
        self.assertTrue(all('DONG_Y' not in str(c) and 'THUC_THI' not in str(c) for c in calls))
        self.assertIn('xác nhận cũ không dùng lại',out.getvalue())

    def test_no_execution_before_new_proposal(self):
        from unittest.mock import Mock
        role=Mock();menu=DemoMenu(role)
        with self.assertRaises(ApprovalError):menu.choose('3')
        role.assert_not_called()

    def test_non_tty_cannot_enable_guest_demo_or_open_host_vm(self):
        from control_plane import demo
        stream=io.StringIO();stream.isatty=lambda:False
        with patch('sys.stdin',stream),patch('control_plane.demo.deployment') as deploy:
            with self.assertRaises(ApprovalError):demo.main([])
        deploy.assert_not_called()
        with patch('sys.stdin',stream),patch('agent.cli.lab_demo.configuration') as config:
            self.assertEqual(lab_demo.main(),2)
        config.assert_not_called()

    def test_same_cli_demo_dispatch_does_not_construct_llm_or_controller_execute(self):
        from agent.read_only import main
        with patch('agent.cli.lab_demo.main',return_value=0) as demo,patch('agent.read_only.drive') as drive,patch('control_plane.command.main') as controller:
            self.assertEqual(main(['action','demo']),0)
        demo.assert_called_once();drive.assert_not_called();controller.assert_not_called()

    def test_roles_use_accessible_fixed_cwd_without_elevating_reader(self):
        from types import SimpleNamespace
        from control_plane import demo
        with patch.object(demo.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='{"session_id":"fixture"}',stderr='')) as run:
            demo.role('lla-operator','open-session')
            self.assertEqual(run.call_args.kwargs['cwd'],'/')
            self.assertEqual(run.call_args.args[0][2],'lla-operator')
        tty=io.StringIO();tty.isatty=lambda:True
        with patch('sys.stdin',tty),patch('sys.stdout',tty),patch.object(demo.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
            demo.role('lla-operator','review','a'*32,interactive=True)
            self.assertEqual(run.call_args.kwargs['cwd'],'/')
            self.assertNotIn('input',run.call_args.kwargs)

    def test_reader_failure_preserves_only_fixed_safe_error_code(self):
        from types import SimpleNamespace
        from control_plane import demo
        for remote,expected in [('PROPOSAL_DENIED\n','PROPOSAL_DENIED'),('MYSQL_PWD=synthetic-canary','REQUEST_DENIED')]:
            with patch.object(demo.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='',stderr=remote)):
                with self.assertRaises(ApprovalError) as caught:demo.role('mcp-log-reader','propose','a'*32)
            self.assertEqual(caught.exception.code,expected)
            self.assertNotIn('synthetic-canary',str(caught.exception))

    def test_gate_joins_boot_owners_before_opt_in_and_never_dispatches(self):
        from types import SimpleNamespace
        from control_plane import demo
        policy=SimpleNamespace(environment_id='linux-log-lab-hien',version='vm-candidate-v1')
        roles={'approval':SimpleNamespace(pw_gid=123)}
        events=[]
        def run(*args,**kw):events.append(args)
        with tempfile.TemporaryDirectory() as folder:
            overlay=Path(folder)/'overlay.json'
            with patch.object(demo,'OVERLAY',overlay),patch.object(demo,'deployment',return_value=(roles,policy,b'x'*32,False)),patch.object(demo.os,'geteuid',return_value=0),patch.object(demo.os,'fchown'),patch.object(demo.os,'fchmod'),patch.object(demo,'retire_close_timer'),patch.object(demo,'run',side_effect=run),patch.object(demo.subprocess,'run',return_value=SimpleNamespace(returncode=3)),patch.object(Path,'exists',return_value=False):
                demo.enable_gate()
        self.assertEqual(events[0],('/usr/bin/systemctl','stop','lla-approval','lla-helper'))
        self.assertTrue(any(c[:2]==('/usr/bin/mount','--bind') for c in events))
        self.assertFalse(any('RestartUnit' in c or 'nginx.service' in c or 'restart' in c for c in events))

    def test_natural_restart_in_same_question_loop_opens_human_menu_only(self):
        from agent.read_only import main
        from unittest.mock import AsyncMock
        stream=io.StringIO('Demo khởi động lại Nginx\nthoát\n');stream.isatty=lambda:True
        with patch('sys.stdin',stream),patch('agent.cli.lab_demo.main',return_value=0) as demo,patch('agent.read_only.drive',AsyncMock()) as drive,redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([]),0)
        demo.assert_called_once_with();drive.assert_not_awaited()
        self.assertIn('không restart Nginx trên laptop',out.getvalue())

    def test_natural_restart_shortcut_rejects_other_scope_negation_and_injected_confirmation(self):
        from agent.cli.action_entry import wants_vm_demo
        for q in ['không khởi động lại nginx','restart sshd','restart nginx trên laptop',
                  'restart nginx; sudo anything','DONG_Y abc','THUC_THI abc']:
            self.assertFalse(wants_vm_demo(q))
        for q in ['Khởi động lại Nginx.','restart nginx.service','khởi động lại nginx.service']:
            self.assertTrue(wants_vm_demo(q))

    def test_noninteractive_restart_does_not_open_vm_or_call_model(self):
        from agent.read_only import main
        from unittest.mock import AsyncMock
        with patch('agent.cli.lab_demo.main') as demo,patch('agent.read_only.drive',AsyncMock()) as drive,redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--question','Khởi động lại Nginx']),2)
        demo.assert_not_called();drive.assert_not_awaited()

    def test_config_pins_existing_vm_launcher_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'images').mkdir()
            for name in ['operator_key','known_hosts','images/lab.qcow2']:(root/name).write_text('synthetic-fixture')
            launcher=root/'lab.py';launcher.write_text('# synthetic fixture, never executed\n')
            config=root/'config.json'
            config.write_text(json.dumps(dict(lab_root=str(root),launcher_sha256=hashlib.sha256(launcher.read_bytes()).hexdigest())))
            config.chmod(0o600)
            with patch.object(lab_demo,'CONFIG',config):
                self.assertEqual(lab_demo.configuration(),root)
                launcher.write_text('# changed fixture\n')
                with self.assertRaises(ValueError):lab_demo.configuration()
                config.chmod(0o644)
                with self.assertRaises(ValueError):lab_demo.configuration()

if __name__=='__main__':unittest.main()
