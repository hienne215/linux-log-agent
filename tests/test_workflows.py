"""Explicit checks, incident writes, comparison and nonexecuting web action bridge."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from agent.checks import CHECKS, run_check
from agent.read_only import ReadOnlySession, SCOPES
from agent.mcp_client import StdioMCPClient, StdioConfig
from agent.coordinator import Report
from agent.incidents import SnapshotHistory, IncidentArchive
from agent.cli.report_store import StoreError, save_report, read_report
from agent.web import DiagnosisOwner, LocalServer
from agent.web_actions import ActionWorkspace, ActionError, remote_command, approval, execution, verification

ROOT=Path(__file__).resolve().parents[1]
A='a'*32;S='b'*32;T='c'*32

def receipt(outcome='execution_unknown', pending=False):
    done=outcome=='succeeded';failed=outcome=='failed'
    return dict(action_id=A,session_id=S,trace_id=T,environment_id='linux-log-lab-hien',unit='nginx.service',
        outcome=outcome,executed=True if done else False if failed else None,
        job_path='/org/freedesktop/systemd1/job/1' if done or failed else None,
        job_result='done' if done else 'failed' if failed else None,error_code=None,cleanup_pending=pending)

def verified():
    return dict(action_id=A,session_id=S,trace_id=T,job_outcome='succeeded',executed=True,
        verification_status='partial',check_result='unknown',repair_verified=False,cleanup_pending=False,
        report='reports/verification-'+'d'*32+'.md',evidence_ids=['ev-after'],baseline_evidence_refs=['ev-before'])

def ar():return dict(action_id=A,state='approved',executed=None,meaning='approval status only')

class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def fixture(self,scope,fault='active'):
        sessions=[];real=ReadOnlySession
        def create(**kwargs):
            session=real(**kwargs);sessions.append(session)
            tool=CHECKS[scope][0]
            path=ROOT/'tests/canonical_agent/health_fixture.py' if scope=='health' else ROOT/'tests/service_status_stdio_fixture.py'
            args=('-B',str(path),fault) if scope=='health' else ('-B',str(path))
            session.client.bindings[tool].client=StdioMCPClient(StdioConfig(sys.executable,args,frozenset({tool})))
            return session
        with patch('agent.checks.ReadOnlySession',side_effect=create):
            report,results=await run_check('Kiểm tra Nginx và HTTP loopback','ollama',scope)
        s=sessions[0]
        self.assertEqual(s.adapter.calls_used,0);self.assertFalse(s.cleanup_pending)
        self.assertIsNone(s.client._owner);self.assertIsNone(s.coordinator._operation)
        self.assertFalse(s.bridge.has_pending_task);self.assertEqual(report.llm_turns,0)
        self.assertEqual(report.session.backend,'none')
        return report,results
    async def test_explicit_health_real_sdk_fixture_has_no_llm_and_keeps_partial(self):
        report,results=await self.fixture('health')
        self.assertEqual(report.status,'limited');self.assertEqual(report.tool_calls,1)
        self.assertEqual(results['verify_fix']['data']['overall_result'],'unknown')
        checks=results['verify_fix']['data']['checks']
        self.assertEqual(next(x['result'] for x in checks if x['check_type']=='http_health'),'pass')
        self.assertTrue(report.citations);self.assertTrue(set(report.citations)<={e.id for e in report.evidence})
    async def test_http_failure_permission_and_partial_not_claimed_repair(self):
        for fault in ('http_500','permission','http_timeout'):
            with self.subTest(fault=fault):
                report,results=await self.fixture('health',fault)
                self.assertNotEqual(results['verify_fix']['data']['overall_result'],'pass')
                self.assertNotIn('fixture-private-canary',json.dumps(results))
                self.assertFalse(report.conclusion_verified)
    async def test_service_status_direct_and_scope_validation(self):
        report,results=await self.fixture('service')
        self.assertEqual(report.tool_calls,1);self.assertIn('service_status',results)
        for scope in ('all','actions','restart_service'):
            with self.assertRaises(ValueError):await run_check('Read','ollama',scope)
    async def test_every_direct_plan_uses_existing_business_allowlist(self):
        for scope,(tool,args) in CHECKS.items():
            s=ReadOnlySession(scope=scope,backend='mock')
            self.assertEqual(SCOPES[scope],(tool,))
            self.assertTrue(s.client.bindings[tool].business_validator.is_valid(args),(tool,args))
            self.assertNotEqual(tool,'restart_service')


def data(eid,state='active',status='ok'):
    return {'service_status':{'data':{'unit':'nginx.service','load_state':'loaded','active_state':state,'sub_state':'running'},
        'status':status,'truncated':False,'error_code':None,'evidence':[dict(evidence_id=eid,source='synthetic:test',
            observed_at='2026-12-11T00:00:00Z',unit='nginx.service',redacted=True,truncated=False)]}}
def snap(identity,target='laptop này'):
    return dict(id=identity,scope='service',status='concluded',cleanup_pending=False,target=target,elapsed_seconds=1)

class IncidentTests(unittest.TestCase):
    def test_comparison_keeps_refs_source_and_never_claims_repair(self):
        h=SnapshotHistory();h.add(snap(A),data('ev-before'),'safe');h.add(snap(S),data('ev-after','failed','partial'),'safe')
        result=h.compare(A,S);self.assertFalse(result['repair_verified']);self.assertTrue(result['rows'][0]['changed'])
        self.assertTrue(result['rows'][0]['limited']);self.assertEqual(result['rows'][0]['after']['evidence'][0]['source'],'synthetic:test')
        with self.assertRaises(ValueError):h.compare(S,A)
        with self.assertRaises(ValueError):h.compare(A,A)
    def test_new_evidence_ids_do_not_imply_changed_health(self):
        def health(eid):
            result=data(eid)['service_status']
            result['data']={'unit':'nginx.service','overall_result':'unknown',
                'checks':[{'check_type':'http_health','result':'pass','evidence_refs':[eid]}]}
            return {'verify_fix':result}
        h=SnapshotHistory();h.add(snap(A),health('ev-before'),'safe');h.add(snap(S),health('ev-after'),'safe')
        row=h.compare(A,S)['rows'][0]
        self.assertFalse(row['changed'])
        self.assertEqual(row['after']['values']['checks'][0]['evidence_refs'],['ev-after'])
    def test_changed_status_is_visible_even_with_same_values(self):
        h=SnapshotHistory();h.add(snap(A),data('ev-before'),'safe');h.add(snap(S),data('ev-after',status='partial'),'safe')
        self.assertTrue(h.compare(A,S)['rows'][0]['changed'])
    def test_cross_target_and_reused_evidence_not_comparable(self):
        for target,eid in [('VM','ev-after'),('laptop này','ev-before')]:
            h=SnapshotHistory();h.add(snap(A),data('ev-before'),'safe');h.add(snap(S,target),data(eid),'safe')
            with self.assertRaises(ValueError):h.compare(A,S)
    def test_no_common_tools_and_missing_snapshot(self):
        h=SnapshotHistory();h.add(snap(A),data('ev-before'),'safe');h.add(snap(S),{},'safe')
        with self.assertRaises(ValueError):h.compare(A,S)
        with self.assertRaises(ValueError):h.get('../outside')
    def test_history_is_bounded_and_detached(self):
        h=SnapshotHistory()
        for i in range(12):h.add(snap(f'{i:032x}'),data(f'ev-{i}'),'safe')
        self.assertEqual(len(h.list()),10);rows=h.list();rows[0]['facts'].clear();self.assertTrue(h.list()[0]['facts'])
    def test_save_notes_redacted_private_immutable_and_persistent(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'incidents';a=IncidentArchive(root)
            first=a.save(snap(A),'# Safe report\n','MYSQL_PWD=synthetic-canary\n<script>instruction</script>')
            text=a.read(first['id']);self.assertNotIn('synthetic-canary',text);self.assertNotIn('<script>',text)
            report=root/'reports'/('incident-'+first['id']+'.md')
            self.assertEqual(report.stat().st_mode&0o777,0o600);self.assertEqual(root.stat().st_mode&0o777,0o700)
            self.assertEqual(IncidentArchive(root).list()[0]['id'],first['id'])
            encoded=a.save(snap(A),'safe report','MYSQL&#95;PWD=synthetic-encoded-canary')
            self.assertNotIn('synthetic-encoded-canary',a.read(encoded['id']))
            with self.assertRaises(StoreError):save_report(report.name,'overwrite',parent_path=root)
            self.assertEqual(a.read(first['id']),text)
    def test_markdown_escaped_evidence_can_be_read_but_encoded_secrets_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            archive=IncidentArchive(Path(folder)/'archive')
            safe='> \\{&quot;observed_at&quot;: &quot;2026-12-11T00:00:00Z&quot;\\}\n'
            saved=archive.save(snap(A),safe,'note')
            self.assertIn('&quot;',archive.read(saved['id']))
            bad='> \\{&quot;MYSQL_PWD&quot;: &quot;synthetic-private-canary&quot;\\}\n'
            with self.assertRaises(StoreError):archive.save(snap(A),bad,'note')

    def test_paths_symlink_permissions_and_size_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'archive';a=IncidentArchive(root)
            saved=a.save(snap(A),'safe report','note');path=root/'reports'/('incident-'+saved['id']+'.md')
            for identity in ('../etc/passwd','/tmp/private','x'*32):
                with self.assertRaises(StoreError):a.read(identity)
            original=path.read_text();path.unlink();path.symlink_to(Path(folder)/'outside')
            with self.assertRaises(StoreError):a.read(saved['id'])
            path.unlink();path.write_text(original);path.chmod(0o644)
            with self.assertRaises(StoreError):a.read(saved['id'])
            with self.assertRaises(StoreError):a.save(snap(A),'x'*70000,'too large')

class ActionTests(unittest.TestCase):
    def test_remote_commands_cannot_execute_or_receive_shell_units(self):
        for op in ('execute','review','restart','propose','open-session'):
            with self.assertRaises(ActionError):remote_command(Path('/test'),op,A)
        for identity in ('abc; sudo id','../whatever','a'*31):
            with self.assertRaises(ActionError):remote_command(Path('/test'),'status',identity)
        command=remote_command(Path('/test'),'verify',A,session_id=S)
        self.assertIn('mcp-log-reader',command[-1]);self.assertNotIn('restart_service',command[-1])
    def test_unknown_null_and_job_receipts_revalidated(self):
        unknown=execution(receipt(),A);self.assertIsNone(unknown['executed'])
        self.assertEqual(unknown['outcome'],'execution_unknown')
        for change in ({'executed':True},{'unit':'sshd.service'},{'action_id':S},{'environment_id':'laptop'}):
            value=receipt();value.update(change)
            with self.assertRaises(ActionError):execution(value,A)
        self.assertEqual(execution(receipt('succeeded'),A)['job_result'],'done')
    def test_approval_is_not_execution_and_invalid_verification_refused(self):
        self.assertIsNone(approval(ar(),A)['executed'])
        value=ar();value['executed']=True
        with self.assertRaises(ActionError):approval(value,A)
        result=verification(verified(),receipt('succeeded'));self.assertFalse(result['repair_verified'])
        for change in ({'repair_verified':True},{'action_id':S},{'report':'../../private'},
                       {'evidence_ids':['ev-before']},{'evidence_ids':['duplicate','duplicate']}):
            value=verified();value.update(change)
            with self.assertRaises(ActionError):verification(value,receipt('succeeded'))
    def test_terminal_launch_is_fixed_real_user_flow_no_confirmation_input(self):
        child=Mock();child.poll.return_value=None
        launch=Mock(return_value=child);owner=ActionWorkspace(launch=launch,configure=Mock(return_value=Path('/fake')))
        owner.open_terminal();args=launch.call_args.args[0]
        self.assertIn('--standalone',args);self.assertEqual(args[-4:],['-m','agent.read_only','action','demo'])
        self.assertFalse(any('DONG_Y' in x or 'THUC_THI' in x or '--yes' in x for x in args))
        self.assertNotIn('MYSQL_PWD',launch.call_args.kwargs['env'])
        with self.assertRaises(ActionError):owner.open_terminal()
        child.poll.return_value=0;owner.close();child.wait.assert_called()
    def test_read_backend_then_verify_once_no_retry_or_fabricated_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'monitor.sock').touch()
            request=AsyncMock(side_effect=[ar(),receipt('succeeded'),verified()])
            owner=ActionWorkspace(configure=lambda:root,request=request)
            owner.start('refresh',A);owner.worker.join(5);self.assertEqual(owner.snapshot()['execution']['outcome'],'succeeded')
            owner.start('verify',A);owner.worker.join(5);self.assertEqual(request.await_count,3)
            self.assertFalse(owner.snapshot()['verification']['repair_verified'])
            with self.assertRaises(ActionError):owner.start('verify',A)
            self.assertIn('not the laptop',owner.report());owner.close()
    def test_unknown_and_cleanup_pending_block_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'monitor.sock').touch()
            for value in (receipt(),receipt('succeeded',True)):
                request=AsyncMock(side_effect=[ar(),value]);owner=ActionWorkspace(configure=lambda:root,request=request)
                owner.start('refresh',A);owner.worker.join(5)
                with self.assertRaises(ActionError):owner.start('verify',A)
                self.assertEqual(request.await_count,2);owner.close()
    def test_vm_off_and_secret_exception_fail_without_fake_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            request=AsyncMock(side_effect=RuntimeError('MYSQL_PWD=canary'))
            owner=ActionWorkspace(configure=lambda:Path(folder),request=request)
            owner.start('refresh',A);owner.worker.join(5)
            self.assertEqual(owner.snapshot()['error'],'VM_OFF');request.assert_not_awaited()
            self.assertIsNone(owner.snapshot()['execution']);owner.close()

class WebModes(unittest.TestCase):
    def test_direct_button_does_not_call_chat_model(self):
        async def blank(*args,**kwargs):return Report('limited'),{}
        chat=AsyncMock(side_effect=blank);direct=AsyncMock(side_effect=blank)
        owner=DiagnosisOwner(runner=chat,check_runner=direct)
        owner.start(dict(question='Kiểm tra HTTP',scope='health',mode='check',target='local'))
        owner.thread.join(5);self.assertFalse(owner.thread.is_alive())
        self.assertEqual(owner.snapshot()['phase'],'done');chat.assert_not_awaited();direct.assert_awaited_once()
        self.assertIn('DIRECT CHECK',owner.report_text);owner.close()
    def test_late_cancel_does_not_relabel_received_outcome(self):
        owner=None
        async def received(*args,**kwargs):
            owner.cancel_requested=True
            return Report('limited',execution_state='response_received'),{}
        owner=DiagnosisOwner(runner=received)
        owner.start(dict(question='Read',scope='service'));owner.thread.join(5)
        self.assertEqual(owner.snapshot()['status'],'limited')
        self.assertEqual(owner.snapshot()['phase'],'done')
        self.assertIn('không hoàn tác',owner.snapshot()['text']);owner.close()

    def test_untrusted_mode_target_and_action_scope_rejected(self):
        owner=DiagnosisOwner(runner=AsyncMock(),check_runner=AsyncMock())
        for body in ({'mode':'execute'},{'target':'external-url'},{'scope':'actions','mode':'check'},
                     {'scope':[],'mode':'check'}):
            request=dict(question='Nginx',scope='service');request.update(body)
            with self.assertRaises(Exception):owner.start(request)
        owner.runner.assert_not_awaited();owner.check_runner.assert_not_awaited()


class WorkspaceHTTP(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        async def blank(*args,**kwargs):return Report('limited'),{}
        self.owner=DiagnosisOwner(runner=blank,check_runner=blank,archive=IncidentArchive(Path(self.folder.name)/'archive'))
        child=Mock();child.poll.return_value=0
        self.launch=Mock(return_value=child)
        self.actions=ActionWorkspace(launch=self.launch,configure=Mock(return_value=Path(self.folder.name)))
        self.server=LocalServer(0,self.owner,actions=self.actions)
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.01});self.thread.start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.owner.close();self.actions.close();self.thread.join();self.folder.cleanup()
    def call(self,path,body=None,**overrides):
        headers={'Host':self.server.authority,'X-LLA-Token':self.server.token}
        if body is not None:headers['Content-Type']='application/json'
        headers.update(overrides)
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        try:
            c.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,headers)
            r=c.getresponse();return r.status,r.read()
        finally:c.close()
    def test_rebind_does_not_steal_an_active_listener(self):
        with self.assertRaises(OSError):LocalServer(self.server.server_port,self.owner)

    def test_restart_can_reuse_port_after_completed_http_request(self):
        port=self.server.server_port
        self.assertEqual(self.call('/')[0],200)
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.server=LocalServer(port,self.owner,actions=self.actions)
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.01});self.thread.start()
        self.assertEqual(self.call('/')[0],200)

    def test_new_endpoints_require_token_and_same_origin(self):
        for path,body in [('/api/incidents',{}),('/api/compare',{}),('/api/actions/open',{}),('/api/actions/refresh',{'action_id':A})]:
            self.assertEqual(self.call(path,body,**{'X-LLA-Token':''})[0],403)
            self.assertEqual(self.call(path,body,Origin='https://attacker.example')[0],403)
        self.launch.assert_not_called()
    def test_approval_execute_and_raw_command_fields_cannot_reach_backend(self):
        for path in ('/api/actions/approve','/api/actions/execute','/api/actions/restart'):
            self.assertEqual(self.call(path,{'action_id':A})[0],404)
        self.assertEqual(self.call('/api/actions/open',{'command':'restart laptop'})[0],404)
        self.launch.assert_not_called()
    def test_real_http_direct_history_save_compare_download(self):
        body={'question':'Kiểm tra','scope':'service','mode':'check'}
        self.assertEqual(self.call('/api/diagnose',body)[0],202);self.owner.thread.join(5)
        first=self.owner.snapshot()['id']
        self.assertEqual(self.call('/api/diagnose',body)[0],202);self.owner.thread.join(5)
        second=self.owner.snapshot()['id']
        status,raw=self.call('/api/history');self.assertEqual(status,200);self.assertEqual(len(json.loads(raw)),2)
        status,raw=self.call('/api/incidents',{'snapshot':first,'notes':'MYSQL_PWD=synthetic-http-canary'})
        self.assertEqual(status,201,raw);identity=json.loads(raw)['id']
        status,raw=self.call('/api/incidents/'+identity);self.assertEqual(status,200)
        self.assertNotIn(b'synthetic-http-canary',raw);self.assertIn(b'DIRECT CHECK',raw)
        # No evidence common to the two empty runs: never claim comparative success.
        self.assertEqual(self.call('/api/compare',{'before':first,'after':second})[0],400)
    def test_terminal_open_only_starts_fixed_human_ui(self):
        self.assertEqual(self.call('/api/actions/open',{})[0],202)
        self.launch.assert_called_once()
        self.assertEqual(self.call('/api/actions/refresh',{'action_id':'a; sudo'})[0],400)
    def test_action_terminal_blocks_concurrent_diagnosis(self):
        self.actions.terminal=Mock();self.actions.terminal.poll.return_value=None
        try:self.assertEqual(self.call('/api/diagnose',{'question':'Read','scope':'service'})[0],409)
        finally:self.actions.terminal.poll.return_value=0
    def test_vm_target_is_explicit_reported_and_owner_closed(self):
        async def blank(*args,**kwargs):return Report('limited'),{}
        runner=AsyncMock(side_effect=blank)
        lab=Mock()
        with patch('agent.cli.lab_read.LabReadSession',return_value=lab):
            owner=DiagnosisOwner(runner=runner)
            identity=owner.start(dict(question='Read',scope='service',target='vm'))
            owner.thread.join(5)
            self.assertIn('linux-log-lab-hien',owner.artifact(identity))
            self.assertEqual(runner.await_args.kwargs['target'],'vm');lab.open.assert_called_once();lab.close.assert_called()
            owner.close()
    def test_preflight_failure_calls_no_model_and_closes_vm_owner(self):
        runner=AsyncMock();lab=Mock();lab.open.side_effect=RuntimeError('VM_UNAVAILABLE')
        with patch('agent.cli.lab_read.LabReadSession',return_value=lab):
            owner=DiagnosisOwner(runner=runner)
            owner.start(dict(question='Read',scope='service',target='vm'));owner.thread.join(5)
            runner.assert_not_awaited();lab.close.assert_called();self.assertFalse(owner.snapshot()['cleanup_pending'])
            owner.close()

class ReceiptDeltaTests(unittest.TestCase):
    def test_new_action_id_failed_refresh_does_not_reuse_previous_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'monitor.sock').touch()
            request=AsyncMock(side_effect=[ar(),receipt('succeeded'),RuntimeError('private')])
            owner=ActionWorkspace(configure=lambda:root,request=request)
            owner.start('refresh',A);owner.worker.join(5)
            owner.start('refresh',S);owner.worker.join(5)
            self.assertIsNone(owner.snapshot()['execution']);self.assertNotIn('private',json.dumps(owner.snapshot()))
            self.assertEqual(owner.snapshot()['requested_action_id'],S);owner.close()
    def test_close_waits_for_receipt_owner_without_extra_requests(self):
        gate=threading.Event();entered=threading.Event()
        async def pending(argv):
            entered.set()
            while not gate.is_set():await asyncio.sleep(.005)
            return ar() if 'execution-status' not in argv[-1] else receipt()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'monitor.sock').touch()
            owner=ActionWorkspace(configure=lambda:root,request=pending)
            owner.start('refresh',A);self.assertTrue(entered.wait(3))
            closed=threading.Event();closer=threading.Thread(target=lambda:(owner.close(),closed.set()));closer.start()
            self.assertFalse(closed.wait(.02));gate.set();closer.join(3)
            self.assertTrue(closed.is_set());self.assertFalse(owner.worker.is_alive())

if __name__=='__main__':unittest.main()

