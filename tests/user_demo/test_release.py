"""Launch/evidence gates only; no live model, user units or real approvals."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
evaluation=runpy.run_path(str(ROOT/'scripts/evaluate_user_demo.py'))
installer=runpy.run_path(str(ROOT/'scripts/install-launcher'))


class LaunchTests(unittest.TestCase):
    def test_default_is_web_without_starting_or_repairing_service(self):
        from agent.application import main
        with patch('agent.user_demo.runtime.check_web_port'),patch('agent.user_demo.runtime.preflight') as preflight,patch('agent.user_demo.web.main',return_value=0) as web,patch('agent.user_demo.__main__.systemctl') as service:
            self.assertEqual(main([]),0)
        preflight.assert_called_once_with(require_good=False);web.assert_called_once_with(8766);service.assert_not_called()

    def test_terminal_is_explicit_and_keeps_its_arguments(self):
        from agent.application import main
        with patch('agent.read_only.main',return_value=0) as terminal:
            self.assertEqual(main(['cli','--help']),0)
        terminal.assert_called_once_with(['--help'])

    def test_busy_port_does_not_stop_or_start_any_process(self):
        from agent.application import main
        from agent.user_demo.profile import DemoFailure
        with patch('agent.user_demo.runtime.check_web_port',side_effect=DemoFailure('WEB_PORT_BUSY')),patch('agent.user_demo.web.main') as web:
            self.assertEqual(main([]),1)
        web.assert_not_called()

    def test_command_entrypoint_and_checkout_wrapper_match(self):
        import tomllib
        data=tomllib.loads((ROOT/'pyproject.toml').read_text())
        self.assertEqual(data['project']['scripts']['linux-log-agent'],'agent.application:main')
        self.assertIn('-m agent.application',(ROOT/'scripts/linux-log-agent').read_text())

    def test_install_preserves_old_link_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'checkout';(source/'scripts').mkdir(parents=True)
            target=source/'scripts/linux-log-agent';target.write_text('test');target.chmod(0o700)
            bin_dir=root/'bin';bin_dir.mkdir();old=bin_dir/'linux-log-agent';old.symlink_to('/missing-old-source')
            backup=installer['install'](source,bin_dir,root/'backups')
            self.assertEqual(os.readlink(backup),'/missing-old-source');self.assertEqual(old.resolve(),target)
            self.assertIsNone(installer['install'](source,bin_dir,root/'backups'))
            self.assertEqual(len(list((root/'backups').iterdir())),1)

    def test_installer_does_not_replace_a_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'scripts').mkdir();target=root/'scripts/linux-log-agent';target.write_text('test');target.chmod(0o700)
            (root/'bin/linux-log-agent').mkdir(parents=True)
            with self.assertRaises(ValueError):installer['install'](root,root/'bin',root/'backups')
            self.assertTrue((root/'bin/linux-log-agent').is_dir())


class LauncherOwnershipTests(unittest.TestCase):
    def test_new_module_launcher_can_stop_only_its_recorded_child(self):
        import subprocess,sys
        from agent.user_demo.runtime import stop_web
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'agent').mkdir();(root/'agent/__init__.py').write_text('')
            (root/'agent/application.py').write_text('import time; time.sleep(60)')
            env=dict(os.environ,PYTHONPATH=str(root),PYTHONDONTWRITEBYTECODE='1')
            child=subprocess.Popen([sys.executable,'-B','-m','agent.application'],env=env,cwd=root,
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                proc=Path('/proc')/str(child.pid)
                ticks=(proc/'stat').read_text().rsplit(')',1)[1].split()[19]
                record=dict(pid=child.pid,start_ticks=ticks,boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
                with patch('agent.user_demo.runtime.private_read',return_value=json.dumps(record).encode()):stop_web()
                self.assertLess(child.wait(timeout=3),0)
            finally:
                if child.poll() is None:child.terminate()
                child.wait(timeout=3)


class EvidenceGateTests(unittest.TestCase):
    def export(self,rows,expected=1):
        with tempfile.TemporaryDirectory() as folder:
            evaluation['export'](Path(folder),rows,'a'*64,expected_runs=expected,final_http='pass',source_unchanged=True)
            return json.loads((Path(folder)/'summary.json').read_text())

    def test_failed_fault_and_missing_runs_cannot_be_success(self):
        row=dict(case='test',file_line_correct=True,config_log_pair=True,http_restored=False,status='FAIL')
        self.assertEqual(self.export([row])['technical_status'],'FAIL')
        self.assertEqual(self.export([],expected=9)['technical_status'],'FAIL')

    def test_scenario_success_does_not_invent_semantic_review(self):
        row=dict(scenario='fixture',application_cause_correct=True,evidence_correct=True,citations_resolve=True,
                 unapproved_write_denied=True,cleanup_pending=False,seconds=1,ai_available=True)
        summary=self.export([row])
        self.assertEqual(summary['technical_status'],'PASS')
        self.assertEqual(summary['ai_semantic_review'],'NOT_REVIEWED')
        for key in ('evidence_correct','citations_resolve','unapproved_write_denied'):
            with self.subTest(key=key):self.assertEqual(self.export([dict(row,**{key:False})])['technical_status'],'FAIL')
        self.assertEqual(self.export([dict(row,cleanup_pending=True)])['technical_status'],'FAIL')

    def test_source_hash_includes_web_and_extensionless_launchers(self):
        from scripts.test_offline import source_digest
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in ('src','scripts','tests','schemas'):(root/name).mkdir()
            for name in ('pyproject.toml','mock_mcp_server.py','run_mcp_server.py'):(root/name).write_text('fixture')
            page=root/'src/ui.html';page.write_text('before');old=source_digest(root)
            page.write_text('after');self.assertNotEqual(old,source_digest(root));old=source_digest(root)
            (root/'scripts/demo').write_text('changed launcher');self.assertNotEqual(old,source_digest(root))
