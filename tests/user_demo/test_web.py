import http.client,json,threading,unittest,re
from unittest.mock import patch
from agent.user_demo.web import Server,Workspace

class WebTests(unittest.TestCase):
    def setUp(self):
        self.owner=Workspace();self.server=Server(0,self.owner)
        self.thread=threading.Thread(target=self.server.serve_forever);self.thread.start()
        self.addCleanup(self.close)
    def close(self):self.server.shutdown();self.server.server_close();self.thread.join();self.owner.close()
    def request(self,path='/',body=None,headers=None):
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        h={'Host':self.server.authority};h.update(headers or {})
        if body is not None:h.update({'Content-Type':'application/json'})
        c.request('GET' if body is None else 'POST',path,body=None if body is None else json.dumps(body),headers=h)
        r=c.getresponse();data=r.read();c.close();return r.status,data,r.getheaders()
    def auth(self):return {'X-LLA-Token':self.server.token,'Origin':self.server.origin}
    def test_page_security_and_escaped_rendering(self):
        code,body,headers=self.request();self.assertEqual(code,200)
        page=body.decode();self.assertIn('textContent',page);self.assertNotIn('innerHTML',page)
        self.assertIn('Content-Security-Policy',dict(headers));self.assertNotIn('__NONCE__',page)
        self.assertIn('rollback_config',page)
    def test_missing_token_and_cross_origin_denied(self):
        self.assertEqual(self.request('/api/state')[0],403)
        self.assertEqual(self.request('/api/diagnose',{},dict(self.auth(),Origin='http://evil.invalid'))[0],403)
        self.assertEqual(self.request('/api/diagnose',{}, {'X-LLA-Token':self.server.token})[0],403)
    def test_changes_are_read_only_app_context_and_owner_is_closed(self):
        from unittest.mock import Mock
        monitor=Mock();monitor.snapshot.return_value=dict(status='watching',actor=None,events=[],diagnosis_link=None)
        self.owner.changes=monitor
        code,body,_=self.request('/api/state',headers=self.auth())
        self.assertEqual(code,200);value=json.loads(body)
        self.assertIsNone(value['config_changes']['actor'])
        self.assertEqual(value['config_changes']['events'],[])
        self.assertEqual(self.request('/api/watch',{},self.auth())[0],404)
        self.assertEqual(self.request('/api/restore',dict(action_id='a'*32,confirmation='wrong'),self.auth())[0],403)
        self.owner.close();monitor.close.assert_called_once()
        self.owner.changes=None
    def test_approval_not_available_to_diagnosis_or_unknown_routes(self):
        for path in ('/api/approve','/api/execute','/api/restart','/api/restore/../restore'):
            self.assertEqual(self.request(path,{},self.auth())[0],404)
        self.assertEqual(self.request('/api/restore',dict(action_id='a'*32,confirmation='a'*32),self.auth())[0],403)
    def test_typed_id_checked_not_boolean_or_model_text(self):
        self.owner.rollback.action=dict(action_id='a'*32,state='proposed');self.owner.rollback.deadline=10**20
        for value in (True,'approved','b'*32):
            self.assertIn(self.request('/api/restore',dict(action_id='a'*32,confirmation=value),self.auth())[0],(400,403))
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/restore',dict(action_id='a'*32,confirmation='a'*32),self.auth())[0],202)
            self.owner.worker.join();work.assert_called_once()
    def test_reject_unknown_model_control_fields(self):
        self.assertEqual(self.request('/api/diagnose',dict(question='diagnose',direct=False,approved=True),self.auth())[0],400)
    def test_model_explanation_kept_separate_from_limited_outcome(self):
        from agent.user_demo.__main__ import report_artifact
        from agent.coordinator import Report
        report=Report('limited',conclusion='Data coverage limited')
        text=report_artifact(report,{},dict(model_requests=2,ai_text='nginx.conf:7 <script>unsafe</script>',selected=[]))
        self.assertIn('Status: limited',text);self.assertIn('Không đủ bằng chứng',text);self.assertIn('Diễn giải AI',text)
        self.assertNotIn('<script>',text);self.assertIn('&lt;script&gt;',text)
        self.assertEqual(report.status,'limited');self.assertEqual(report.conclusion,'Data coverage limited')

    def test_limited_report_retains_the_same_ai_text_as_the_web(self):
        from agent.user_demo.__main__ import report_artifact
        from agent.coordinator import Report
        explanation='Nginx trả HTTP 502 vì backend không kết nối được.'
        report=Report('limited',conclusion=explanation)
        artifact=report_artifact(report,{},dict(model_requests=1,ai_text=explanation,selected=[]))
        self.assertIn('## Diễn giải AI',artifact)
        self.assertIn('HTTP 502 vì backend',artifact)
        self.assertIn('Status: limited',artifact)
        self.assertEqual(report.status,'limited')

    def test_warmup_failure_keeps_evidence_path_without_mock_fallback(self):
        self.owner.model_error='MODEL_DIGEST_MISMATCH'
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/diagnose',dict(question='diagnose',direct=False),self.auth())[0],202)
            self.owner.worker.join();work.assert_called_once()

    def test_pending_cleanup_blocks_another_job(self):
        self.owner.state.update(phase='done',cleanup_pending=True)
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/diagnose',dict(question='read',direct=True),self.auth())[0],409)
            work.assert_not_called()

    def test_fresh_diagnosis_clears_stale_advice(self):
        self.owner.state['recommendation']={'summary':'old failure'}
        with patch.object(self.owner,'_work'):
            self.owner.start('diagnose',dict(question='read',direct=True));self.owner.worker.join()
        self.assertIsNone(self.owner.snapshot()['recommendation'])

    def test_diagnosis_preserves_pending_model_cleanup(self):
        from agent.coordinator import Report
        from unittest.mock import AsyncMock
        audit=dict(selected=[],cleanup_pending=True,ai_text='',recommendation=None)
        with patch('agent.user_demo.web.diagnose',new=AsyncMock(return_value=(Report('limited',cleanup_pending=True),{},audit))),patch('agent.user_demo.__main__.report_artifact',return_value='safe'),patch('agent.cli.report_store.save_report',return_value='reports/test.md'):
            self.owner._work('diagnose',dict(question='read',direct=True))
        self.assertTrue(self.owner.snapshot()['cleanup_pending'])

    def test_restore_download_uses_new_postcheck_report(self):
        from unittest.mock import AsyncMock
        self.owner.report='previous diagnosis'
        result=dict(state='verified',report='reports/postcheck.md',cleanup_pending=False)
        with patch.object(self.owner.rollback,'rollback_config',new=AsyncMock(return_value=result)),patch('agent.cli.report_store.read_report',return_value='fresh verification') as read:
            self.owner._work('restore',dict(action_id='a'*32,confirmation='a'*32))
        read.assert_called_once();self.assertEqual(self.owner.report,'fresh verification')

    def test_restore_refreshes_summary_without_reusing_old_ai_or_error(self):
        from unittest.mock import AsyncMock
        self.owner.state.update(timeline=[],extraction={'line':4},ai_requested=True,recommendation={'cause':'configuration'})
        from test_verification import sample
        after=dict(check_config=dict(status='ok',data=dict(valid=True),evidence=[]),service_status=dict(status='ok',data=dict(active_state='active'),evidence=[]),verify_fix=sample())
        result=dict(state='verified',report='reports/postcheck.md',after=after,cleanup_pending=False)
        with patch.object(self.owner.rollback,'rollback_config',new=AsyncMock(return_value=result)),patch('agent.cli.report_store.read_report',return_value='fresh verification'):
            self.owner._work('restore',dict(action_id='a'*32,confirmation='a'*32))
        snapshot=self.owner.snapshot()
        self.assertEqual(snapshot['recommendation']['cause'],'healthy');self.assertIsNone(snapshot['extraction'])
        self.assertFalse(snapshot['ai_requested']);self.assertEqual(len(snapshot['timeline']),3)
        self.assertTrue(all(t['stage']=='after_restore' for t in snapshot['timeline']))

    def test_unreadable_postcheck_never_downloads_previous_diagnosis(self):
        from unittest.mock import AsyncMock
        from agent.cli.report_store import StoreError
        self.owner.report='old diagnosis';self.owner.state['report']='reports/old.md'
        result=dict(state='verified',report='reports/postcheck.md',cleanup_pending=False)
        with patch.object(self.owner.rollback,'rollback_config',new=AsyncMock(return_value=result)),patch('agent.cli.report_store.read_report',side_effect=StoreError('REPORT_READ_FAILED')):
            self.owner._work('restore',dict(action_id='a'*32,confirmation='a'*32))
        self.assertIsNone(self.owner.report);self.assertIsNone(self.owner.snapshot()['report'])
        self.assertEqual(self.owner.snapshot()['phase'],'error')

    def test_reject_route_consumes_proposal_without_execution(self):
        self.owner.rollback.action=dict(action_id='a'*32,state='proposed');self.owner.rollback.deadline=10**20
        with patch('agent.user_demo.web.operation_lock'),patch.object(self.owner.rollback,'record'),patch.object(self.owner.rollback,'rollback_config') as execute:
            code,_,_=self.request('/api/reject',dict(action_id='a'*32),self.auth())
            self.assertEqual(code,202);self.owner.worker.join()
            self.assertEqual(self.owner.rollback.snapshot()['state'],'rejected');execute.assert_not_called()
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/diagnose',dict(question='read',direct=True),self.auth())[0],202)
            self.owner.worker.join();work.assert_called_once()

    def test_comparison_routes_keep_guards_and_never_dispatch_collectors(self):
        from test_conversation import add
        add(self.owner,'a',1);add(self.owner,'b',2)
        body=dict(question='So sánh với lần trước',target='demo',explain=False)
        self.assertEqual(self.request('/api/conversation')[0],403)
        self.assertEqual(self.request('/api/compare',body)[0],403)
        self.assertEqual(self.request('/api/compare',dict(body,approved=True),self.auth())[0],400)
        with patch('agent.user_demo.web.diagnose') as dispatch,patch.object(self.owner.rollback,'rollback_config') as write:
            self.assertEqual(self.request('/api/compare',body,self.auth())[0],202)
            self.owner.worker.join(3);self.assertFalse(self.owner.worker.is_alive())
        dispatch.assert_not_called();write.assert_not_called()
        self.assertEqual(self.owner.snapshot()['comparison']['before'],'a'*32)
        self.assertFalse(self.owner.snapshot()['cleanup_pending'])
        code,raw,_=self.request('/api/conversation/report/demo/'+('a'*32),headers=self.auth())
        self.assertEqual(code,200);self.assertIn(b'immutable fixture report a',raw)
        self.assertEqual(self.request('/api/conversation/report/demo/../private',headers=self.auth())[0],404)

    def test_comparison_insufficient_history_has_safe_error_not_generic_failure(self):
        body=dict(question='So sánh với lần trước',target='demo',explain=False)
        self.assertEqual(self.request('/api/compare',body,self.auth())[0],202)
        self.owner.worker.join(3)
        self.assertEqual(self.owner.snapshot()['error'],'INSUFFICIENT_HISTORY')
        self.assertFalse(self.owner.snapshot()['cleanup_pending'])
