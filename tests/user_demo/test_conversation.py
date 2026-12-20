"""Chat history is a projection of prior observations, never a collector/approval."""
import asyncio
from copy import deepcopy
from pathlib import Path
import os
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent.incidents import SnapshotHistory
from agent.user_demo.conversation import Conversation, validate_request
from agent.web import WebError


def owner():
    history=SnapshotHistory()
    return SimpleNamespace(history=history,history_list=history.list,lock=threading.RLock())


def add(target, identity, minute, *, scope='user_demo', active='active', status='ok', refs=True, machine=None):
    result=dict(status=status,truncated=False,error_code=None,
        data=dict(unit='nginx.service',load_state='loaded',active_state=active,sub_state='running'),
        evidence=[dict(evidence_id='ev-'+identity,source='fixture.service_status',
            observed_at=f'2026-12-20T10:{minute:02}:00Z',unit='nginx.service',redacted=True,truncated=False)] if refs else [])
    state=dict(id=identity*32,scope=scope,status='concluded',cleanup_pending=False,question='Read nginx',
               target=machine or ('lla-nginx-demo.service:8080' if scope=='user_demo' else 'laptop này'))
    target.history.add(state,{'service_status':result},'# immutable fixture report '+identity)
    target.history.records[state['id']][0]['at']=f'2026-12-20T10:{minute:02}:00Z'
    return state['id']


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.demo,self.system=owner(),owner();self.chat=Conversation(self.demo,self.system)
        self.a=add(self.demo,'a',1);self.b=add(self.demo,'b',2,active='failed')
    def body(self,**kw):return dict(question='So sánh với lần trước',target='demo',explain=False,**kw)
    def test_default_and_explicit_selection_use_immediate_same_scope_predecessor(self):
        add(self.system,'c',3,scope='service')
        c=add(self.demo,'d',4)
        latest=self.chat.compare('demo');self.assertEqual((latest['before'],latest['after']),(self.b,c))
        older=self.chat.compare('demo',self.b);self.assertEqual((older['before'],older['after']),(self.a,self.b))
        self.assertFalse(older['repair_verified']);self.assertEqual(older['rows'][0]['before']['evidence'][0]['evidence_id'],'ev-a')
        older['rows'][0]['before']['evidence'].clear();self.assertTrue(self.demo.history.get(self.a)[0]['facts']['service_status']['evidence'])
    def test_different_scope_or_vm_not_a_predecessor(self):
        add(self.system,'c',1,scope='disk');add(self.system,'d',2,scope='service')
        add(self.system,'e',3,scope='service',machine='linux-log-lab-hien')
        self.assertEqual(len(self.chat.records('system')),2)
        with self.assertRaisesRegex(WebError,'INSUFFICIENT_HISTORY'):self.chat.compare('system')
    def test_missing_or_unknown_history_fails_closed(self):
        for after in (self.a,'f'*32):
            with self.assertRaisesRegex(WebError,'INSUFFICIENT_HISTORY'):self.chat.compare('demo',after)
        with self.assertRaisesRegex(WebError,'INVALID_REQUEST'):self.chat.compare('vm')
    def test_reused_evidence_is_rejected(self):
        self.demo.history.get(self.b)[0]['facts']['service_status']['evidence'][0]['evidence_id']='ev-a'
        with self.assertRaisesRegex(WebError,'REUSED_EVIDENCE'):self.chat.compare('demo')
    def test_partial_and_unknown_remain_limited(self):
        observed=self.demo.history.get(self.b)[0]['facts']['service_status'];observed.update(status='partial',truncated=True)
        self.assertTrue(self.chat.compare('demo')['rows'][0]['limited'])
        self.assertFalse(self.chat.compare('demo')['repair_verified'])
    def test_download_is_existing_report_only(self):
        self.assertEqual(self.chat.report('demo',self.a),'# immutable fixture report a')
        for target,identity in [('system',self.a),('demo','../secret'),('vm',self.a)]:
            with self.assertRaises(WebError):self.chat.report(target,identity)
    def test_requests_reject_privilege_controls_and_redact_question(self):
        for body in [dict(self.body(),target='vm'),dict(self.body(),explain='yes'),dict(self.body(),approved=True),
                     dict(self.body(),question='restart nginx'),dict(self.body(),after='../secret')]:
            with self.assertRaises(WebError):validate_request(body)
        self.assertNotIn('canary-chat',validate_request(dict(self.body(),question='MYSQL_PWD=canary-chat'))['question'])
    def test_direct_comparison_never_creates_model_or_new_evidence(self):
        with patch('agent.user_demo.session.DemoAdapter') as model:
            value=asyncio.run(self.chat.run(self.body()))
        model.assert_not_called();self.assertEqual(value['model_requests'],0);self.assertEqual(len(self.demo.history.list()),2)
    def test_unavailable_model_keeps_deterministic_comparison(self):
        with patch('agent.user_demo.session.DemoAdapter') as model:
            value=asyncio.run(self.chat.run(dict(self.body(),explain=True),ai_unavailable='MODEL_DIGEST_MISMATCH'))
        model.assert_not_called();self.assertEqual(value['ai_error'],'MODEL_DIGEST_MISMATCH');self.assertTrue(value['rows'])
    def test_no_evidence_does_not_call_ai(self):
        self.demo.history.get(self.a)[0]['facts']['service_status']['evidence']=[]
        with patch('agent.user_demo.session.DemoAdapter') as model:
            value=asyncio.run(self.chat.run(dict(self.body(),explain=True)))
        model.assert_not_called();self.assertEqual(value['ai_error'],'INSUFFICIENT_EVIDENCE')
    def adapter(self, *, citations=('ev-a','ev-b'), error=None, pending=False):
        from agent.user_demo.model import config
        from agent.llm.async_adapter import AsyncLLMError
        class Adapter:
            def __init__(self,*a,**kw):
                self.config=config();self.max_calls=kw['max_calls'];self.calls_used=0
                self.cleanup_pending=False;self.last_returncode=0;self.finishes=0;self.request=None
            async def complete(self,*a,**kw):
                import json
                self.calls_used+=1;self.request=(a,kw)
                if error:raise error
                return SimpleNamespace(kind='text',text=json.dumps(dict(conclusion='Hai quan sát có thay đổi.',citations=list(citations))))
            async def finish_cleanup(self):
                self.finishes+=1
                if pending and self.finishes==1:
                    self.cleanup_pending=True;raise AsyncLLMError('CLEANUP_PENDING')
                self.cleanup_pending=False
        instance=Adapter(max_calls=1)
        return instance
    def test_optional_ai_has_one_final_request_no_tools_and_both_citations(self):
        model=self.adapter(pending=True);events=[];cleanup=[]
        with patch('agent.user_demo.session.DemoAdapter',return_value=model):
            value=asyncio.run(self.chat.run(dict(self.body(),explain=True),on_result=events.append,on_cleanup=cleanup.append))
        self.assertEqual(events[0]['model_requests'],0);self.assertTrue(events[0]['rows'])
        self.assertTrue(value['ai_available']);self.assertEqual(value['citations'],['ev-a','ev-b'])
        self.assertEqual(model.calls_used,1);self.assertEqual(model.finishes,2);self.assertEqual(cleanup,[True,False])
        self.assertEqual(model.request[0][1],());self.assertFalse(value['cleanup_pending'])
    def test_missing_or_forged_citations_are_not_shown(self):
        for refs in [('ev-a',),('made-up',)]:
            with self.subTest(refs=refs):
                model=self.adapter(citations=refs)
                with patch('agent.user_demo.session.DemoAdapter',return_value=model):
                    value=asyncio.run(self.chat.run(dict(self.body(),explain=True)))
                self.assertFalse(value['ai_available']);self.assertEqual(value['ai_text'],'');self.assertEqual(model.calls_used,1)
                self.assertEqual(model.finishes,1)
    def test_timeout_and_cancellation_join_same_owner_without_retry(self):
        from agent.llm.async_adapter import AsyncLLMError
        for error in [AsyncLLMError('DEADLINE_EXCEEDED'),asyncio.CancelledError()]:
            model=self.adapter(error=error)
            with patch('agent.user_demo.session.DemoAdapter',return_value=model):
                if isinstance(error,asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):asyncio.run(self.chat.run(dict(self.body(),explain=True)))
                else:
                    value=asyncio.run(self.chat.run(dict(self.body(),explain=True)))
                    self.assertEqual(value['ai_error'],'DEADLINE_EXCEEDED');self.assertTrue(value['rows'])
            self.assertEqual(model.calls_used,1);self.assertEqual(model.finishes,1)


class DemoHistoryPersistenceTests(unittest.TestCase):
    def test_retained_history_reload_reset_no_replay_and_no_duplicate(self):
        from agent.user_demo.web import Workspace
        from agent.user_demo.profile import exclusive
        from agent.user_demo.state_store import retire_after_operator_reset
        from agent.cli.report_store import save_report
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);os.chmod(root,0o700)
            for name in ('run','history','conf','logs'):(root/name).mkdir(mode=0o700)
            exclusive(root/'conf/nginx.conf',b'private fixture config')
            patches=[patch(module+'.ROOT',root) for module in
                     ('agent.user_demo.web','agent.user_demo.state_store','agent.user_demo.rollback')]
            for p in patches:p.start()
            try:
                workspace=Workspace(persistent=True)
                artifact='# fixture historical report'
                report=save_report('web-'+('c'*32)+'.md',artifact,parent_path=root)
                fixture=owner();add(fixture,'a',1)
                # Reconstruct the validated ledger passed to remember, not a new observation.
                evidence=fixture.history.get('a'*32)[0]['facts']['service_status']['evidence']
                result=dict(status='ok',truncated=False,error_code=None,data=dict(unit='nginx.service',active_state='active'),evidence=evidence)
                workspace.state.update(phase='done',operation='diagnose',observation_id='a'*32,report=str(report),results={'service_status':result})
                workspace.report=artifact;workspace.remember();workspace.remember();workspace.persist()
                with patch('agent.user_demo.web.diagnose') as dispatch:
                    reopened=Workspace(persistent=True)
                dispatch.assert_not_called();self.assertEqual(len(reopened.history_list()),1)
                self.assertEqual(reopened.history.get('a'*32)[1],artifact);self.assertIsNone(reopened.worker)
                retire_after_operator_reset();reset=Workspace(persistent=True)
                self.assertEqual(len(reset.history_list()),1);self.assertEqual(reset.state['phase'],'idle')
            finally:
                for p in reversed(patches):p.stop()


class ComparisonWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_comparison_wire_uses_comparison_policy_not_diagnostic_rewrite(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        from agent.user_demo.session import DemoAdapter,DEMO_POLICY
        demo,system=owner(),owner();add(demo,'a',1);add(demo,'b',2,active='failed')
        response=Completion('text',json.dumps(dict(conclusion='Trạng thái đã thay đổi giữa hai lần quan sát.',citations=['ev-a','ev-b'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
            value=await Conversation(demo,system).run(dict(question='So sánh với lần trước',target='demo',explain=True))
        self.assertTrue(value['ai_available']);messages=complete.call_args.args[0]
        self.assertNotEqual(messages[0].content,DEMO_POLICY)
        self.assertIn('before',messages[0].content);self.assertIn('after',messages[0].content)
        self.assertEqual(complete.call_args.args[1],());self.assertFalse(complete.call_args.kwargs['require_tool'])
        self.assertIsInstance(json.loads(messages[-1].content),list)

    def comparison(self):
        demo,system=owner(),owner();add(demo,'a',1);add(demo,'b',2,active='failed')
        return Conversation(demo,system),dict(question='So sánh với lần trước',target='demo',explain=True)

    def test_only_application_owned_purposes_are_accepted(self):
        from agent.user_demo.session import DemoAdapter
        from agent.user_demo.model import config
        from agent.llm.async_adapter import AsyncLLMError
        for purpose in ('restart','approve',True,None,{}):
            with self.subTest(purpose=purpose),self.assertRaises(AsyncLLMError):DemoAdapter(config(),purpose=purpose)
        with self.assertRaises(WebError):validate_request(dict(question='compare',target='demo',explain=True,purpose='comparison'))

    def test_compact_projection_preserves_both_sides_provenance_without_duplicate_facts(self):
        import json
        from agent.user_demo.conversation import project_comparison
        chat,_=self.comparison();result=chat.compare('demo');original=deepcopy(result)
        observations,sides,size=project_comparison(result)
        self.assertEqual(result,original);self.assertEqual(sides,[{'ev-a'},{'ev-b'}]);self.assertLess(size,5000)
        for side,observation,ref in zip(('before','after'),observations,('ev-a','ev-b')):
            note=json.loads(observation.note);self.assertEqual(note['side'],side);self.assertEqual(len(note['facts']),1)
            self.assertEqual(note['facts'][0]['evidence_refs'],[ref])
            evidence=observation.evidence[0];self.assertEqual(evidence.id,ref);self.assertEqual(evidence.source,'fixture.service_status')
            metadata=json.loads(evidence.text);self.assertTrue(metadata['redacted']);self.assertFalse(metadata['truncated'])
            self.assertNotIn('values',metadata);self.assertEqual(metadata['unit'],'nginx.service')

    async def test_oversized_projection_keeps_table_and_skips_model(self):
        chat,body=self.comparison();row=chat.demo.history.get('b'*32)[0]['facts']['service_status']
        row['values']['unit']='x'*6000
        with patch('agent.user_demo.session.DemoAdapter') as model:result=await chat.run(body)
        model.assert_not_called();self.assertEqual(result['ai_error'],'INPUT_LIMIT');self.assertTrue(result['rows'])
        self.assertFalse(result['ai_available']);self.assertFalse(result['cleanup_pending'])

    async def test_invalid_output_keeps_only_safe_reason_no_prose_or_retry(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        chat,body=self.comparison()
        response=Completion('text',json.dumps(dict(conclusion='fixture explanation',citations=['made-up'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
            result=await chat.run(body)
        self.assertEqual(complete.await_count,1);self.assertEqual(result['ai_reason'],'UNKNOWN_CITATION')
        self.assertEqual(result['ai_text'],'');self.assertTrue(result['rows']);self.assertFalse(result['cleanup_pending'])
        self.assertNotIn('fixture explanation',json.dumps(result))

    async def test_incomplete_explanation_is_hidden_without_retry(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        chat,body=self.comparison()
        response=Completion('text',json.dumps(dict(conclusion='Trạng thái có thể',citations=['ev-a','ev-b'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
            result=await chat.run(body)
        self.assertEqual(complete.await_count,1);self.assertEqual(result['ai_error'],'EXPLANATION_INCOMPLETE')
        self.assertEqual(result['ai_text'],'');self.assertTrue(result['rows'])

    def test_explanation_scope_is_explicit_and_full_table_unchanged(self):
        import json
        from agent.user_demo.conversation import explanation_rows,project_comparison,MAX_PROJECTION_BYTES
        chat,_=self.comparison();result=chat.compare('demo')
        base=deepcopy(result['rows'][0]);base['tool']='check_config';base['changed']=False
        for side in ('before','after'):base[side]['values']={'valid':True}
        result['rows'].append(base)
        verify=deepcopy(base);verify['tool']='verify_fix';verify['changed']=True
        for side in ('before','after'):verify[side]['values']={'overall_result':'unknown'}
        result['rows'].append(verify);original=deepcopy(result)
        ordered=explanation_rows(result,'So sánh HTTP với lần trước')
        self.assertEqual(ordered[0]['tool'],'verify_fix')
        selected=ordered
        obs,refs,size=project_comparison(dict(result,rows=selected))
        while size>MAX_PROJECTION_BYTES and len(selected)>1:
            selected=selected[:-1];obs,refs,size=project_comparison(dict(result,rows=selected))
        self.assertLessEqual(size,MAX_PROJECTION_BYTES);self.assertEqual(result,original)
        self.assertTrue(all(refs));self.assertEqual(json.loads(obs[0].note)['facts'][0]['tool'],'verify_fix')

    async def test_complete_vietnamese_without_period_is_not_rejected(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        chat,body=self.comparison()
        response=Completion('text',json.dumps(dict(conclusion='Trạng thái thay đổi giữa hai lần quan sát',citations=['ev-a','ev-b'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
            result=await chat.run(body)
        self.assertTrue(result['ai_available']);self.assertEqual(complete.await_count,1)
        self.assertEqual(result['projection_tools'],['service_status'])
        self.assertEqual(complete.call_args.args[0][1].content,body['question'])

    def test_explicit_service_question_prioritizes_service_not_config(self):
        from agent.user_demo.conversation import explanation_rows
        chat,_=self.comparison();result=chat.compare('demo')
        config=deepcopy(result['rows'][0]);config.update(tool='check_config',changed=True);result['rows'].append(config)
        self.assertEqual(explanation_rows(result,'So sánh trạng thái dịch vụ với lần trước')[0]['tool'],'service_status')

    async def test_wrong_language_and_repeated_text_are_hidden_not_counted_as_success(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        for text,code in [('服务配置文件无效。','EXPLANATION_LANGUAGE'),
                          ('Cấu hình có lỗi. Cấu hình có lỗi.','EXPLANATION_REPETITION')]:
            with self.subTest(code=code):
                chat,body=self.comparison()
                response=Completion('text',json.dumps(dict(conclusion=text,citations=['ev-a','ev-b'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
                with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)) as complete:
                    result=await chat.run(body)
                self.assertFalse(result['ai_available']);self.assertEqual(result['ai_text'],'');self.assertEqual(result['ai_error'],code)
                self.assertEqual(complete.await_count,1);self.assertTrue(result['rows']);self.assertFalse(result['cleanup_pending'])

    async def test_comparison_limit_is_shorter_and_diagnosis_default_is_unchanged(self):
        import json
        from unittest.mock import AsyncMock
        from agent.llm.interface import Completion,Usage
        from agent.user_demo.model import config
        from agent.user_demo.session import DemoAdapter
        chat,body=self.comparison();response=Completion('text',json.dumps(dict(conclusion='x'*121,citations=['ev-a','ev-b'])),(),Usage(10,10,.1,.2,100),.2,config().model,'stop')
        with patch('agent.integration_demo.backends._LiveAdapter.complete',new=AsyncMock(return_value=response)):
            result=await chat.run(body)
        self.assertFalse(result['ai_available']);self.assertEqual(result['ai_error'],'INVALID_CONCLUSION')
        self.assertEqual(DemoAdapter(config()).config.conclusion_max_chars,180)
