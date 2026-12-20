"""Read-only conversation over real, validated observation history.

Selection/comparison is application-owned. Optional model prose has no executor,
no approval access and one request. Full ledgers remain in their original reports.
"""
from copy import deepcopy
from datetime import datetime
from dataclasses import replace
import json
import re

from agent.llm.redaction import _clean
from agent.web import WebError

ID = re.compile(r'[a-f0-9]{32}\Z')
def validate_request(body):
    if (type(body) is not dict or not {'question', 'target', 'explain'} <= set(body)
            or set(body)-{'question', 'target', 'explain', 'after'}
            or body['target'] not in ('demo', 'system') or type(body['explain']) is not bool
            or type(body['question']) is not str or not 0 < len(body['question'].encode()) <= 2048
            or ('after' in body and (type(body['after']) is not str or not ID.fullmatch(body['after'])))):
        raise WebError('INVALID_REQUEST')
    from agent.read_only import write_requested
    if write_requested(body['question']): raise WebError('READ_ONLY_ONLY', 403)
    return dict(body, question=_clean(body['question']))


def timestamp(value):
    if type(value) is not str or not value.endswith('Z'): raise WebError('INVALID_HISTORY')
    try: return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError: raise WebError('INVALID_HISTORY') from None


MAX_PROJECTION_BYTES = 2000


def project_comparison(result):
    """Keep typed facts once per tool; original evidence metadata once per ID.

    This is a bounded LLM projection. The complete comparison and immutable
    reports are not shortened. No citation is synthesized or renamed.
    """
    from agent.coordinator import Evidence, Observation
    observations=[]; sides=[]
    for side in ('before','after'):
        evidence={}; facts=[]
        for row in result['rows']:
            observed=row[side]; refs=[]
            for item in observed['evidence'][:8]:
                ref=item['evidence_id']
                if ref not in evidence and len(evidence)>=16:continue
                refs.append(ref)
                metadata={k:v for k,v in item.items() if k not in ('evidence_id','source')}
                evidence[ref]=Evidence(ref,item['source'],_clean(json.dumps(metadata,ensure_ascii=False,separators=(',',':'),allow_nan=False)))
            facts.append(dict(tool=row['tool'],values=observed['values'],status=observed['status'],
                              truncated=observed['truncated'],evidence_refs=refs))
        note=_clean(json.dumps(dict(side=side,at=result[side+'_at'],facts=facts),
                               ensure_ascii=False,separators=(',',':'),allow_nan=False))
        observations.append(Observation(tuple(evidence.values()),any(r['limited'] for r in result['rows']),note))
        sides.append(set(evidence))
    wire=json.dumps([dict(evidence=[dict(id=e.id,source=e.source,text=e.text) for e in o.evidence],
                         limited=o.limited,note=o.note) for o in observations],ensure_ascii=False,separators=(',',':'))
    return tuple(observations),sides,len(wire.encode())


def explanation_rows(result, question):
    """Select relevant typed rows for short prose; never shorten the full table."""
    q=question.casefold()
    focus=('verify_fix' if re.search(r'http|website',q) else
           'query_journal' if re.search(r'journal|nhật ký|nhat ky|\blog\b',q) else
           'check_config' if re.search(r'cấu hình|cau hinh|config',q) else
           'service_status' if re.search(r'trạng thái|trang thai|dịch vụ|dich vu|đang chạy|dang chay|service|status',q) else None)
    priority={tool:i for i,tool in enumerate(('check_config','service_status','verify_fix','query_journal'))}
    return sorted(result['rows'],key=lambda row:(0 if row['tool']==focus else 1,
        not row['changed'],priority.get(row['tool'],10),row['tool']))


class Conversation:
    def __init__(self, demo, system): self.demo, self.system = demo, system

    def records(self, target=None):
        rows=[]
        for context, owner in (('demo', self.demo), ('system', self.system)):
            if target is not None and context != target: continue
            if not hasattr(owner, 'history_list'): continue  # UI fixture owner.
            for record in owner.history_list():
                # Retain VM receipts elsewhere; this chat never silently retargets one.
                if context == 'system' and record['target'] != 'laptop này': continue
                row=deepcopy(record); row['context']=context
                row['object_label']='Nginx thử nghiệm :8080' if context=='demo' else 'Laptop · '+row['scope']
                timestamp(row['at']); rows.append(row)
        return sorted(rows,key=lambda r:(timestamp(r['at']),r['id']),reverse=True)

    def report(self, target, identity):
        if target not in ('demo','system') or type(identity) is not str or not ID.fullmatch(identity):
            raise WebError('INVALID_REQUEST')
        owner=self.demo if target=='demo' else self.system
        with owner.lock:
            if identity not in {r['id'] for r in self.records(target)}: raise WebError('NOT_FOUND',404)
            return owner.history.get(identity)[1]

    def compare(self, target, after=None):
        if target not in ('demo','system') or after is not None and (type(after) is not str or not ID.fullmatch(after)):
            raise WebError('INVALID_REQUEST')
        owner=self.demo if target=='demo' else self.system
        with owner.lock:
            rows=self.records(target)
            current=next((r for r in rows if after is None or r['id']==after),None)
            if current is None: raise WebError('INSUFFICIENT_HISTORY')
            compatible=[r for r in rows if r['target']==current['target'] and r['scope']==current['scope']
                        and timestamp(r['at']) < timestamp(current['at'])]
            if not compatible: raise WebError('INSUFFICIENT_HISTORY')
            previous=compatible[0]
            try: value=owner.history.compare(previous['id'],current['id'])
            except ValueError as error:
                code=str(error)
                raise WebError(code if code in ('NO_COMMON_TOOLS','REUSED_EVIDENCE','TIME_ORDER','TARGET_MISMATCH') else 'INVALID_HISTORY') from None
        value.update(context=target,object_label=current['object_label'],
                     before_at=previous['at'],after_at=current['at'],
                     evidence_scope='historical observations; no new collector call')
        return value

    async def run(self, body, *, ai_unavailable=None, on_result=None, on_cleanup=None):
        body=validate_request(body)
        result=self.compare(body['target'],body.get('after'))
        result.update(question=body['question'],ai_available=False,ai_text='',model_requests=0,
                      citations=[],cleanup_pending=False,ai_error=None,ai_reason=None,model_timings=[])
        if on_result: on_result(deepcopy(result))
        if not body['explain'] or ai_unavailable:
            result['ai_error']=ai_unavailable
            return result
        # Project typed application comparison plus original evidence metadata only.
        from agent.llm.async_adapter import AsyncLLMError
        from agent.llm.interface import AdapterError, ToolDefinition
        from agent.llm.decision_source import AsyncDecisionSource
        from .model import config
        from .session import DemoAdapter, _join_explanation
        rows=explanation_rows(result,body['question'])[:1]
        observations,sides,wire_bytes=project_comparison(dict(result,rows=rows))
        result.update(projection_bytes=wire_bytes,projection_tools=[row['tool'] for row in rows],
            projection_omitted_tools=[row['tool'] for row in result['rows'] if row not in rows])
        if not all(sides):
            result['ai_error']='INSUFFICIENT_EVIDENCE';return result
        if wire_bytes>MAX_PROJECTION_BYTES:
            result['ai_error']='INPUT_LIMIT';return result
        adapter=DemoAdapter(replace(config(),conclusion_max_chars=120),seconds=14,max_calls=1,purpose='comparison')
        source=AsyncDecisionSource(adapter,(ToolDefinition('service_status','Not dispatched during comparison',
            {'type':'object','properties':{},'additionalProperties':False}),),
            read_only=frozenset({'service_status'}),conclude_on_last_request=True)
        try:
            decision=await source.choose(body['question'][:400],tuple(observations))
            if decision.tool:raise AsyncLLMError('FINAL_TOOL_DENIED')
            if any(not (set(decision.citations)&refs) for refs in sides):
                raise AsyncLLMError('COMPARISON_CITATIONS')
            # These are narrow rejection checks, not semantic verification.
            if re.search(r'[\u3400-\u9fff]',decision.conclusion):
                raise AsyncLLMError('EXPLANATION_LANGUAGE')
            sentences=[part.strip().casefold() for part in re.split(r'[.!?]+',decision.conclusion) if len(part.strip())>=8]
            if len(sentences)!=len(set(sentences)):
                raise AsyncLLMError('EXPLANATION_REPETITION')
            # Provider output must already be complete JSON (done_reason=stop).
            # Absence of a final period alone does not make Vietnamese incomplete.
            ending=decision.conclusion.rstrip().rstrip('\"”\' .!?,:;…').casefold()
            if re.search(r'(?:\b(?:vì|do|nếu|nhưng|và|đang|để|với|thì|because|and|or)|có thể)$',ending):
                raise AsyncLLMError('EXPLANATION_INCOMPLETE')
            result.update(ai_available=True,ai_text=decision.conclusion,citations=list(decision.citations))
        except (AsyncLLMError,AdapterError) as error:
            result['ai_error']=error.code
            reason=getattr(error,'reason',None) or source.last_reason
            if reason in {'CONCLUSION_JSON','CONCLUSION_SHAPE','UNKNOWN_CITATION','DUPLICATE_CITATION'}:
                result['ai_reason']=reason
        finally:
            await _join_explanation(source,on_cleanup)
            result.update(model_requests=adapter.calls_used,cleanup_pending=adapter.cleanup_pending,
                          worker_returncode=adapter.last_returncode,model_timings=getattr(adapter,'timings',[]))
        return result
