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

    def test_warmup_failure_keeps_evidence_path_without_mock_fallback(self):
        self.owner.model_error='MODEL_DIGEST_MISMATCH'
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/diagnose',dict(question='diagnose',direct=False),self.auth())[0],202)
            self.owner.worker.join();work.assert_called_once()
        with patch.object(self.owner,'_work') as work:
            self.assertEqual(self.request('/api/diagnose',dict(question='read',direct=True),self.auth())[0],202)
            self.owner.worker.join();work.assert_called_once()
