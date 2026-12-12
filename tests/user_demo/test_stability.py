"""Offline regression: extraction is never counted as model reasoning."""
import json,unittest
from dataclasses import asdict
from unittest.mock import Mock,patch
from agent.user_demo.extraction import extract
from agent.user_demo.model import config,warmup
from agent.llm.interface import Message,Completion,Usage,AdapterError
from agent.llm.ollama import OllamaAdapter,OllamaConfig
from agent.llm.async_adapter import _completion,AsyncLLMError

class ExtractionTests(unittest.TestCase):
    def sample(self):
        text='nginx: [emerg] arbitrary diagnostic in <demo>/conf/nginx.conf:17'
        return dict(check_config=dict(status='ok',data=dict(valid=False,message=text),evidence=[dict(evidence_id='cfg',source='collector.user_demo.nginx.test.v1',excerpt='config_sha256='+'a'*64+'; exit=1\n'+text)]),
            query_journal=dict(evidence=[dict(evidence_id='log',source='collector.user_demo.journal.user.v1',excerpt='nginx: [emerg] arbitrary diagnostic in <demo>/conf/nginx.conf:17')]))
    def test_arbitrary_diagnostic_extracts_location_and_real_pair(self):
        x=extract(self.sample());self.assertEqual((x['file'],x['line']),('<demo>/conf/nginx.conf',17))
        self.assertEqual(x['config_evidence_ids'],['cfg']);self.assertEqual(x['log_evidence_ids'],['log']);self.assertEqual(x['origin'],'application')
    def test_missing_or_different_log_not_fabricated(self):
        s=self.sample();s['query_journal']['evidence'][0]['excerpt']='older config:16'
        self.assertFalse(extract(s)['log_matched']);self.assertEqual(extract(s)['log_evidence_ids'],[])
    def test_same_location_different_error_not_matching_log(self):
        s=self.sample();s['query_journal']['evidence'][0]['excerpt']='nginx: [emerg] DIFFERENT ERROR in <demo>/conf/nginx.conf:17'
        self.assertFalse(extract(s)['log_matched'])
    def test_no_location_success_error_or_mismatched_config_no_extraction(self):
        s=self.sample();s['check_config']['data']['valid']=True;self.assertIsNone(extract(s))
        s=self.sample();s['check_config']['status']='error';self.assertIsNone(extract(s))
        s=self.sample();s['check_config']['data']['message']='nginx error without file';self.assertIsNone(extract(s))
        s=self.sample();s['check_config']['evidence'][0]['excerpt']='forged';self.assertIsNone(extract(s))

class TelemetryTests(unittest.TestCase):
    def response(self,c):
        return dict(model=c.model,done=True,done_reason='stop',message=dict(role='assistant',content='safe answer'),eval_count=3,
                    prompt_eval_count=30,total_duration=1000000000,eval_duration=500000000,load_duration=100000000,prompt_eval_duration=200000000)
    def test_wire_opt_in_and_metrics_no_legacy_default_change(self):
        for c in (OllamaConfig(),config('qwen3.5:0.8b')):
            transport=Mock();transport.post.return_value=json.dumps(self.response(c)).encode()
            result=OllamaAdapter(c,transport=transport).complete((Message('user','diagnose'),))
            body=json.loads(transport.post.call_args.args[1]);self.assertEqual(result.usage.load_seconds,.1);self.assertEqual(result.usage.prompt_seconds,.2)
            if c.think is None:self.assertNotIn('think',body);self.assertNotIn('keep_alive',body)
            else:self.assertIs(body['think'],False);self.assertEqual(body['keep_alive'],'15m')
            packet=json.dumps(dict(ok=True,completion=asdict(result))).encode();self.assertEqual(_completion(packet,(),c).usage,result.usage)
    def test_untrusted_metrics_invalid_ipc_rejected(self):
        c=config();completion=Completion('text','safe',(),Usage(1,1,1,1,1,float('nan'),0),1,c.model,'stop')
        with self.assertRaises(AsyncLLMError):_completion(json.dumps(dict(ok=True,completion=asdict(completion))).encode(),(),c)
        for value in (True,1,'false'):
            with self.assertRaises(AdapterError):OllamaConfig(think=value)
    def test_warmup_has_no_prompt_no_tools_no_generation(self):
        c=config();responses=[{'models':[{'name':c.model,'digest':__import__('agent.user_demo.model',fromlist=['PROFILES']).PROFILES[c.model]}]},
                             {'done':True,'load_duration':12,'message':{'content':''}}]
        with patch('agent.user_demo.model.available_ram',return_value=2*1024**3),patch('agent.user_demo.model._request',side_effect=responses) as request:
            result=warmup();payload=request.call_args.args[1]
            self.assertEqual(payload['messages'],[]);self.assertNotIn('tools',payload);self.assertEqual(result['generated_tokens'],0)

class ExplanationLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_explanation_rejected_not_truncated_or_retried(self):
        from agent.user_demo.session import DemoAdapter
        from unittest.mock import AsyncMock
        a=DemoAdapter(config(),max_calls=1)
        r=Completion('text',json.dumps(dict(conclusion='x'*181,citations=['ev'])),(),Usage(1,1,1,1,1),1,a.config.model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=r)) as complete:
            with self.assertRaises(AsyncLLMError):await a.complete((Message('user','explain'),))
            complete.assert_awaited_once();self.assertEqual(len(a.timings),1)

class ConfigContextTests(unittest.TestCase):
    def test_only_same_checked_hash_is_used_and_secret_line_is_redacted(self):
        from agent.user_demo.extraction import with_context
        from agent.user_demo.profile import digest
        sample=ExtractionTests().sample()
        content=b'worker_processes 1;\n'+b'\n'*15+b'set $api_key "synthetic-canary-do-not-display";\n'
        e=sample['check_config']['evidence'][0];e['excerpt']='config_sha256='+digest(content)+'; exit=1\n'+sample['check_config']['data']['message']
        with patch('agent.user_demo.profile.ready',return_value=content):
            x=with_context(sample)
        self.assertEqual(x['context_status'],'HASH_MATCHED');self.assertNotIn('synthetic-canary',json.dumps(x))
        with patch('agent.user_demo.profile.ready',return_value=content+b'# edited'):
            x=with_context(sample)
        self.assertEqual(x['context_status'],'CONFIG_CHANGED');self.assertNotIn('line_preview',x)

class ProjectionTests(unittest.TestCase):
    def test_obvious_contradictions_or_claimed_writes_are_rejected(self):
        from agent.user_demo.session import explanation_contradicts
        results=dict(check_config=dict(status='ok',data=dict(valid=True)),
                     service_status=dict(status='ok',data=dict(active_state='active')))
        for text in ('Nginx có lỗi cấu hình.','File cấu hình không hợp lệ.',
                     'Điều này có thể do lỗi trong cấu hình hoặc sự cố liên quan đến file cấu hình.',
                     'Nginx syntax error.','File không tồn tại trong cấu hình.',
                     'Lỗi open() và kết thúc dịch vụ.','Đã khôi phục thành công.',
                     'Sau khi sửa lỗi, Nginx hoạt động trở lại.'):
            with self.subTest(text=text):self.assertTrue(explanation_contradicts(text,results))
        for text in ('Không có lỗi cấu hình.','Không phải lỗi cú pháp.',
                     'Nginx is active; no syntax error.','Thiếu tệp web được yêu cầu; kiểm tra URL.'):
            with self.subTest(text=text):self.assertFalse(explanation_contradicts(text,results))
        results['check_config']['data']['valid']=False
        self.assertFalse(explanation_contradicts('Có lỗi cấu hình.',results))

    def test_measured_fields_are_extracted_not_guessed_causes(self):
        from agent.user_demo.session import project
        from agent.coordinator import Evidence,Observation
        values=[('cfg','nginx.test.v1','config_sha256='+('a'*64)+'; exit=0\nsyntax is ok'),
                ('service','systemctl.user.v1',json.dumps(dict(active_state='inactive',sub_state='dead',load_state='loaded'))),
                ('http','http.loopback.v1','HEAD http://127.0.0.1:8080/; status=200; instance_marker=true')]
        obs=(Observation(tuple(Evidence(i,'collector.user_demo.'+src,json.dumps(dict(excerpt=text))) for i,src,text in values)),)
        p=project(obs)[0]
        self.assertIn('not AI inference',p.note);self.assertIn('syntax_valid=true',p.note)
        self.assertIn('active_state=inactive',p.note);self.assertIn('http_status=200',p.note)
        self.assertNotIn('cause=',p.note);self.assertEqual([e.id for e in p.evidence],['cfg','service','http'])
        self.assertEqual(project((Observation(()),))[0].note,'')

    def observations(self, *, config_error=True, matching_log=True):
        from agent.coordinator import Evidence,Observation
        diagnostic='duplicate listen in <demo>/conf/nginx.conf:13'
        values=[('cfg','nginx.test.v1',diagnostic if config_error else 'syntax is ok'),
                ('log','nginx.error_log.v1','[emerg] '+(diagnostic if matching_log else 'old unrelated failure')),
                ('service','systemctl.user.v1','actual service state'),
                ('http','http.loopback.v1','actual HTTP observation')]
        return (Observation(tuple(Evidence(i,'collector.user_demo.'+source,json.dumps(dict(excerpt=text)))
                                  for i,source,text in values)),)

    def test_config_explanation_needs_only_actual_config_and_matching_log(self):
        from agent.user_demo.session import project
        observations=self.observations()
        projected=project(observations)
        self.assertEqual([e.id for e in projected[0].evidence],['cfg','log'])
        self.assertEqual(len(observations[0].evidence),4)  # Full ledger unchanged.

    def test_config_projection_never_pairs_an_unrelated_error(self):
        from agent.user_demo.session import project
        projected=project(self.observations(matching_log=False))
        self.assertEqual([e.id for e in projected[0].evidence],['cfg'])

    def test_non_config_failure_retains_log_service_and_http_for_explanation(self):
        from agent.user_demo.session import project
        projected=project(self.observations(config_error=False))
        self.assertEqual([e.id for e in projected[0].evidence],['cfg','log','service','http'])

    def test_nginx_braces_are_known_grammar_not_malformed_embedded_json(self):
        from agent.user_demo.session import project
        from agent.coordinator import Evidence,Observation
        from agent.llm.redaction import _clean
        o=(Observation((Evidence('cfg','collector.user_demo.nginx.test.v1',json.dumps(dict(excerpt='diagnostic <demo>/conf/nginx.conf:4'))),)),)
        projected=project(o,dict(line_preview='events { worker_connections wrong; }'))
        encoded=json.dumps([dict(note=x.note) for x in projected])
        safe=_clean(encoded);self.assertIn('worker_connections wrong;',safe)
        self.assertNotIn('events {',safe)
