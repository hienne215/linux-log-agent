"""Grounded optional prose: actual measurements are not model achievements."""
import json
import unittest
from agent.user_demo.session import explanation_contradicts, project
from agent.coordinator import Evidence, Observation


class ExplanationTests(unittest.TestCase):
    def results(self, active='inactive', http='fail', valid=True):
        return dict(check_config=dict(status='ok',data=dict(valid=valid)),
            service_status=dict(status='ok',data=dict(active_state=active)),
            verify_fix=dict(status='ok',data=dict(checks=[dict(check_type='http_health',result=http)])))

    def test_known_live_hallucinations_and_plain_state_contradictions(self):
        cases=[('Nginx gặp lỗi do tệp web yêu cầu không tồn tại trong cấu hình.',self.results(active='active',http='pass')),
            ('Nginx gặp lỗi do không tìm thấy file cấu hình không tồn tại.',self.results(active='active',http='pass')),
            ('Tệp cấu hình bị thiếu.',self.results()),
            ('Cấu hình bị sai.',self.results()),
            ('File cấu hình không được cài đặt.',self.results()),
            ('Nginx dừng do cấu hình không đúng.',self.results()),
            ('Nginx đang chạy.',self.results()),
            ('Website hoạt động bình thường.',self.results()),
            ('Nginx không chạy.',self.results(active='active',http='pass'))]
        for text,result in cases:
            with self.subTest(text=text):self.assertTrue(explanation_contradicts(text,result))

    def test_checks_negation_and_hypotheses_do_not_become_observed_failure(self):
        for text in ('Cấu hình hợp lệ; kiểm tra lý do dịch vụ dừng.',
                     'Không có lỗi trong cấu hình.',
                     'Chưa biết nguyên nhân; nên kiểm tra cấu hình và log.',
                     'Không thể kết luận website hoạt động bình thường.'):
            with self.subTest(text=text):self.assertFalse(explanation_contradicts(text,self.results()))
        self.assertFalse(explanation_contradicts('Nginx đang chạy.',{}))
        self.assertFalse(explanation_contradicts('Lỗi cấu hình.',self.results(valid=False)))

    def test_application_findings_are_explicit_not_hidden_ground_truth(self):
        observed=(Observation((Evidence('actual-id','collector.user_demo.nginx.test.v1',json.dumps(dict(excerpt='actual diagnostics'))),)),)
        findings=dict(origin='application',summary='Actual application finding',suggestion='A safe next check')
        projected=project(observed,findings=findings)
        self.assertIn('Application recommendation (not AI inference)',projected[0].note)
        self.assertIn('Actual application finding',projected[0].note)
        self.assertEqual(projected[0].evidence[0].id,'actual-id')
        self.assertEqual(observed[0].note,'')
        self.assertNotIn('expected_cause',projected[0].note)

class ExplanationBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_evidence_never_invokes_model_or_reports_local_text_as_ai(self):
        from unittest.mock import AsyncMock, patch
        from agent.coordinator import Report, Decision
        from agent.user_demo.session import diagnose
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(Report('insufficient_evidence'),{}))),patch('agent.user_demo.advice.read_error_log',return_value=dict(evidence=[],data=dict(count=0))),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(return_value=Decision(conclusion='Không đủ bằng chứng.',citations=()))) as choose:
            report,_,audit=await diagnose('Explain')
        choose.assert_not_awaited()
        self.assertFalse(audit['ai_available']);self.assertEqual(audit['model_requests'],0)
        self.assertEqual(audit['error'],'INSUFFICIENT_EVIDENCE')

    async def test_located_config_failure_requires_both_real_sources(self):
        from unittest.mock import AsyncMock, patch
        from agent.coordinator import Report, Decision
        from agent.user_demo.session import diagnose
        diagnostic='unknown directive in <demo>/conf/nginx.conf:7'
        results={name:dict(status='ok',data=dict(valid=False) if name=='check_config' else {},evidence=[dict(evidence_id=ref,source='collector.user_demo.'+source,excerpt=diagnostic)]) for name,ref,source in (('check_config','cfg','nginx.test.v1'),('query_journal','log','journal.user.v1'))}
        with patch('agent.user_demo.session.run_session',new=AsyncMock(return_value=(Report('limited'),results))),patch('agent.user_demo.advice.read_error_log',return_value=dict(evidence=[],data=dict(count=0))),patch('agent.user_demo.session.with_context',return_value=None),patch('agent.user_demo.session.AsyncDecisionSource.choose',new=AsyncMock(return_value=Decision(conclusion='Có lỗi cú pháp; kiểm tra dòng báo lỗi.',citations=('cfg',)))) as choose:
            report,_,audit=await diagnose('Explain')
        choose.assert_awaited_once();self.assertFalse(audit['ai_available'])
        self.assertEqual(audit['error'],'EXPLANATION_CITATIONS');self.assertEqual(audit['ai_text'],'')


class EvaluationAttributionTests(unittest.TestCase):
    def test_protocol_marks_assistance_without_changing_locked_expected_causes(self):
        import importlib.util
        import tempfile
        from pathlib import Path
        repo=Path(__file__).resolve().parents[2]
        spec=importlib.util.spec_from_file_location('demo_evaluation',repo/'scripts/evaluate_user_demo.py')
        evaluation=importlib.util.module_from_spec(spec);spec.loader.exec_module(evaluation)
        with tempfile.TemporaryDirectory() as folder:
            truth,digest=evaluation.lock_protocol(Path(folder),'scenarios',2)
            self.assertIn('not unaided diagnosis',truth['model_task'])
            self.assertEqual([x['expected_cause'] for x in truth['scenarios']],
                ['configuration','port_conflict','backend_unavailable','log_errors','service_stopped'])
            self.assertEqual(sum(x['repeats'] for x in truth['scenarios']),10)
            self.assertEqual(len(digest),64)


class LogFindingTests(unittest.TestCase):
    def test_requested_web_resource_is_not_claimed_missing_config(self):
        from agent.user_demo.advice import recommend
        results=dict(check_config=dict(status='ok',data=dict(valid=True)),
            service_status=dict(data=dict(active_state='active')),verify_fix=dict(data=dict(overall_result='pass')))
        line='[error] open() "<demo>/www/files/missing" failed (2: No such file or directory), request: "GET /files/missing HTTP/1.1"'
        log=dict(evidence=[dict(evidence_id=str(i),excerpt=line) for i in range(3)])
        finding=recommend(results,log)
        self.assertEqual(finding['cause'],'log_errors')
        self.assertIn('tệp web',finding['summary'])
        self.assertNotIn('tệp cấu hình',finding['summary'])
        log['evidence'][0]['excerpt']='[error] missing file with no request context'
        log['evidence']=log['evidence'][:1]*3
        self.assertNotIn('tệp web',recommend(results,log)['summary'])


if __name__=='__main__':unittest.main()
