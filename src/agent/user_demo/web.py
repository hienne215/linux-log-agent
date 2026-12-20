"""Loopback user-demo UI. Human confirmation is never an LLM tool."""
import asyncio
from copy import deepcopy
from importlib.resources import files
import json
import os
from pathlib import PurePosixPath
import threading
from urllib.parse import urlsplit
from agent.web import Handler as GuardedHandler,LocalServer,WebError
from agent.cli.report_store import StoreError
from agent.web_actions import ActionError
from .system_tools import SystemTools
from .profile import DemoFailure,UNIT,ROOT
from .rollback import Rollback,operation_lock
from .session import diagnose
from agent.incidents import SnapshotHistory
from uuid import uuid4


class Workspace:
    def __init__(self,*,persistent=False):
        self.persistent=persistent;self.store=None;self.history=SnapshotHistory();self.history_paths={};self.conversation=None
        self.lock=threading.RLock();self.worker=None;self.rollback=Rollback(persistent=persistent);self.closing=False;self.model_error=None
        self.state=dict(phase='idle',timeline=[],target=UNIT,cleanup_pending=False);self.report=None;self.changes=None
        if persistent:
            from .state_store import StateStore
            self.store=StateStore('demo');saved=self.store.load()
            if saved:
                if (type(saved.get('state')) is not dict or saved['state'].get('phase') not in ('idle','running','done','error')):
                    raise DemoFailure('SAVED_STATE_INVALID')
                self.state=saved['state'];self.state.update(recovered_history=True)
                import re
                from agent.cli.report_store import read_report
                entries=saved.get('history',[])
                if type(entries) is not list or len(entries)>10:raise DemoFailure('SAVED_STATE_INVALID')
                for pair in entries:
                    if type(pair) is not list or len(pair)!=2:raise DemoFailure('SAVED_STATE_INVALID')
                    record,name=pair
                    if (type(record) is not dict or not re.fullmatch('[a-f0-9]{32}',str(record.get('id','')))
                            or record['id'] in self.history.records or type(record.get('facts')) is not dict
                            or record.get('target')!='lla-nginx-demo.service:8080'
                            or record.get('scope')!='user_demo' or type(name) is not str
                            or not re.fullmatch(r'(?:web|rollback)-[a-f0-9]{32}\.md',name)):
                        raise DemoFailure('SAVED_STATE_INVALID')
                    self.history.records[record['id']]=(record,read_report(name,parent_path=ROOT))
                    self.history_paths[record['id']]=name
                report=saved.get('report')
                if report:
                    from agent.cli.report_store import read_report
                    path=PurePosixPath(report)
                    if path.parent!=PurePosixPath('reports'):raise DemoFailure('SAVED_STATE_INVALID')
                    self.report=read_report(path.name,parent_path=ROOT)
                if self.state.get('phase')=='running':
                    self.state.update(phase='error',error='SESSION_INTERRUPTED',cleanup_pending=True)
            action=self.rollback.snapshot()
            if action and action.get('cleanup_pending'):
                self.state.update(phase='error',error='RECOVERY_REQUIRED',cleanup_pending=True)
    def persist(self):
        if self.store:self.store.save(dict(state=self.state,report=self.state.get('report'),
            history=[[record,self.history_paths[record['id']]] for record,_ in self.history.records.values()]))
    def history_list(self):
        with self.lock:return self.history.list()
    def remember(self):
        if self.state.get('cleanup_pending') or not self.report or not self.state.get('results'):return
        identity=self.state.get('observation_id')
        if not identity:return
        if identity in self.history.records:return
        record=dict(id=identity,scope='user_demo',target='lla-nginx-demo.service:8080',
            status=self.state.get('status') or 'limited',cleanup_pending=False,
            question=self.state.get('question','Hậu kiểm sau khôi phục'),
            summary=(self.state.get('recommendation') or {}).get('summary',''),
            mode='direct' if not self.state.get('ai_requested') else 'explanation')
        self.history.add(record,self.state['results'],self.report)
        self.history_paths[identity]=PurePosixPath(self.state['report']).name
        self.history_paths={key:value for key,value in self.history_paths.items() if key in self.history.records}
    def snapshot(self):
        with self.lock:
            value=dict(**deepcopy(self.state),action=self.rollback.snapshot())
            if self.changes:value['config_changes']=self.changes.snapshot(value.get('results'))
            return value
    def start(self,kind,body):
        with self.lock:
            if self.closing or self.state.get('cleanup_pending') or self.worker is not None and self.worker.is_alive():raise WebError('BUSY',409)
            if self.worker:self.worker.join()
            if kind=='diagnose':
                if type(body) is not dict or set(body)!={'question','direct'} or type(body['direct']) is not bool or type(body['question']) is not str or not 0<len(body['question'].encode())<=2048:
                    raise WebError('INVALID_REQUEST')
                # Model unavailability disables explanation, never direct evidence.
                from agent.llm.redaction import _clean
                body=dict(body,question=_clean(body['question']))
            elif kind=='compare':
                from .conversation import validate_request
                body=validate_request(body)
                if self.conversation is None:raise WebError('NOT_FOUND',404)
            elif kind=='propose':
                if body!={}:raise WebError('INVALID_REQUEST')
            elif kind=='reject':
                if type(body) is not dict or set(body)!={'action_id'} or type(body['action_id']) is not str or len(body['action_id'])!=32:
                    raise WebError('INVALID_REQUEST')
            elif kind=='restore':
                if type(body) is not dict or set(body)!={'action_id','confirmation'} or any(type(v) is not str or len(v)>64 for v in body.values()):raise WebError('INVALID_REQUEST')
                # Reject invalid confirmation synchronously, before creating work.
                a=self.rollback.snapshot()
                if not a or body['action_id']!=a['action_id'] or body['confirmation']!=a['action_id']:
                    raise WebError('EXACT_ACTION_ID_REQUIRED',403)
            else:raise WebError('NOT_FOUND',404)
            self.state.update(phase='running',operation=kind,error=None,cleanup_pending=True,stage=None)
            self.state.pop('recovered_history',None)
            if kind in ('diagnose','restore'):self.state.update(observation_id=uuid4().hex)
            if kind=='diagnose':
                self.state.update(question=body['question'],comparison=None,timeline=[dict(kind='question',text=body['question'])],results={},audit=None,extraction=None,recommendation=None,report=None,status=None,ai_requested=not body['direct'])
                self.report=None
            if kind=='compare':self.state.update(comparison=None,comparison_id=uuid4().hex)
            try:self.persist()  # Durable intent before starting a worker or write.
            except DemoFailure:
                self.state.update(phase='error',error='STATE_SAVE_FAILED',cleanup_pending=False)
                raise WebError('STATE_SAVE_FAILED',503) from None
            self.worker=threading.Thread(target=self._work,args=(kind,body),name='lla-user-demo-owner',daemon=False)
            self.worker.start()
    def _work(self,kind,body):
        cleanup_pending=False
        async def work():
            nonlocal cleanup_pending
            if kind=='diagnose':
                observed={}
                from .extraction import with_context
                def progress(name,result,origin):
                    observed[name]=result
                    with self.lock:
                        self.state['timeline'].append(dict(kind='tool',tool=name,origin=origin,result=result))
                        from .advice import recommend
                        canonical={k:v for k,v in observed.items() if k!='read_demo_error_log'}
                        self.state.update(results=deepcopy(canonical),extraction=with_context(canonical),recommendation=recommend(canonical,observed.get('read_demo_error_log')))
                def cleanup(pending):
                    with self.lock:self.state.update(stage='cleanup' if pending else None,cleanup_pending=pending)
                with operation_lock():
                    report,results,audit=await diagnose(body['question'],direct=body['direct'],on_result=progress,ai_unavailable=self.model_error,on_cleanup=cleanup)
                cleanup_pending=report.cleanup_pending or audit.get('cleanup_pending',False)
                from .__main__ import report_artifact
                from agent.cli.report_store import save_report
                from uuid import uuid4
                artifact=report_artifact(report,results,audit)
                if self.changes:
                    from .config_watch import report_context
                    artifact+=report_context(self.changes.snapshot(results))
                path=save_report('web-'+uuid4().hex+'.md',artifact,parent_path=ROOT)
                origins={x['tool']:x['origin'] for x in audit['selected']}
                timeline=[dict(kind='question',text=body['question'])]
                for name in [x['tool'] for x in audit['selected']] if audit['selected'] else results:
                    r=results.get(name) if name!='read_demo_error_log' else audit.get('local_log')
                    if r:timeline.append(dict(kind='tool',tool=name,origin=origins.get(name,'application'),result=r))
                timeline.append(dict(kind='conclusion',text=audit.get('ai_text') or report.conclusion,limitation='Journal chỉ phản ánh invocation/cửa sổ đọc được; chưa xác nhận toàn bộ lịch sử hoặc mọi nguyên nhân.' if report.status=='limited' else '',citations=list(report.citations),status=report.status))
                with self.lock:
                    self.report=artifact;self.state.update(timeline=timeline,results=results,audit=audit,extraction=audit.get('extraction'),recommendation=audit.get('recommendation'),report=str(path),status=report.status)
            elif kind=='compare':
                def progress(value):
                    with self.lock:self.state['comparison']=value
                def cleanup(pending):
                    nonlocal cleanup_pending
                    cleanup_pending=pending
                    with self.lock:self.state.update(stage='cleanup' if pending else None,cleanup_pending=pending)
                value=await self.conversation.run(body,ai_unavailable=self.model_error,on_result=progress,on_cleanup=cleanup)
                cleanup_pending=value['cleanup_pending']
                with self.lock:self.state['comparison']=value
            elif kind=='propose':await self.rollback.propose()
            elif kind=='reject':
                with operation_lock():self.rollback.reject(body['action_id'])
            else:
                with self.lock:self.report=None;self.state['report']=None
                result=await self.rollback.rollback_config(body['action_id'],body['confirmation'])
                cleanup_pending=result.get('cleanup_pending',False)
                if result.get('report'):
                    # Download the fresh postcheck, never the previous diagnosis.
                    from agent.cli.report_store import read_report
                    path=PurePosixPath(result['report'])
                    if path.parent!=PurePosixPath('reports'):raise DemoFailure('INVALID_REPORT_NAME')
                    artifact=read_report(path.name,parent_path=ROOT)
                    with self.lock:
                        self.report=artifact;self.state['report']=str(path)
                        if result.get('after'):
                            from .advice import recommend
                            from .extraction import with_context
                            self.state.update(results=result['after'],recommendation=recommend(result['after']),extraction=with_context(result['after']),ai_requested=False)
                            self.state['timeline'].extend(dict(kind='tool',tool=name,origin='application',stage='after_restore',result=value) for name,value in result['after'].items())
        try:
            asyncio.run(work())
            with self.lock:
                self.state.update(phase='done',cleanup_pending=bool(cleanup_pending or self.rollback.action and self.rollback.action.get('cleanup_pending')))
                if kind in ('diagnose','restore'):self.remember()
                self.persist()
        except BaseException as error:
            with self.lock:
                self.state.update(phase='error',error=error.code if isinstance(error,(DemoFailure,WebError)) else 'DEMO_OPERATION_FAILED',cleanup_pending=bool(cleanup_pending or isinstance(error,DemoFailure) and error.code=='CLEANUP_PENDING' or self.rollback.action and self.rollback.action.get('cleanup_pending')))
                try:self.persist()
                except DemoFailure:self.state.update(error='STATE_SAVE_FAILED')
    def close(self):
        with self.lock:self.closing=True;worker=self.worker
        try:
            if worker:worker.join()  # Bounded operations keep their owner; never detach.
        finally:
            if self.changes:self.changes.close()


class Handler(GuardedHandler):
    def do_GET(self):
        try:
            parsed=urlsplit(self.path)
            if parsed.query or parsed.fragment or parsed.scheme or parsed.netloc:raise WebError('NOT_FOUND',404)
            self._guard(api=parsed.path.startswith('/api/'))
            if self.path=='/':
                page=files('agent.user_demo').joinpath('ui.html').read_text().replace('__NONCE__',self.server.token)
                self._reply(200,page.encode(),'text/html; charset=utf-8')
            elif self.path=='/api/state':
                state=self.server.owner.snapshot();state['other_busy']=self.server.tools.busy
                self._reply(200,state)
            elif self.path=='/api/conversation':
                self._reply(200,self.server.owner.conversation.records())
            elif self.path.startswith('/api/conversation/report/'):
                parts=self.path.removeprefix('/api/conversation/report/').split('/')
                if len(parts)!=2:raise WebError('NOT_FOUND',404)
                artifact=self.server.owner.conversation.report(*parts)
                self._reply(200,artifact.encode(),'text/markdown; charset=utf-8',download=True)
            elif self.path.startswith(('/api/system/', '/api/vm/')):
                status,value,download=self.server.tools.get(self.path)
                self._reply(status,value.encode() if download else value,
                    'text/markdown; charset=utf-8' if download else 'application/json; charset=utf-8',download=download)
            elif self.path=='/api/report' and self.server.owner.report:
                self._reply(200,self.server.owner.report.encode(),'text/markdown; charset=utf-8',download=True)
            else:raise WebError('NOT_FOUND',404)
        except WebError as e:self._reply(e.status,dict(error=e.code))
        except ActionError as e:self._reply(400,dict(error=e.code))
        except (ValueError,StoreError):self._reply(400,dict(error='WORKFLOW_FAILED'))
    def do_POST(self):
        try:
            self._guard(api=True)
            if self.headers.get('Origin')!=self.server.origin:raise WebError('ORIGIN_REQUIRED',403)
            lengths=self.headers.get_all('Content-Length',[])
            if self.headers.get('Content-Type')!='application/json' or self.headers.get('Transfer-Encoding') or len(lengths)!=1 or not lengths[0].isdigit() or not 0<int(lengths[0])<=4096:
                raise WebError('INVALID_REQUEST')
            from agent.llm.async_adapter import _decode
            body=_decode(self.rfile.read(int(lengths[0])))
            if self.path.startswith(('/api/system/', '/api/vm/')):
                status,value=self.server.tools.post(self.path,body);self._reply(status,value);return
            routes={'/api/diagnose':'diagnose','/api/propose':'propose','/api/restore':'restore','/api/reject':'reject','/api/compare':'compare'}
            if self.path not in routes:raise WebError('NOT_FOUND',404)
            self.server.tools.require_idle()
            self.server.owner.start(routes[self.path],body);self._reply(202,dict(accepted=True))
        except WebError as e:self._reply(e.status,dict(error=e.code))
        except ActionError as e:self._reply(400,dict(error=e.code))
        except (ValueError,StoreError):self._reply(400,dict(error='WORKFLOW_FAILED'))
        except Exception:self._reply(400,dict(error='INVALID_REQUEST'))


class Server(LocalServer):
    def __init__(self,port,owner,*,tools=None):
        # Reuse existing loopback guards; action ownership remains in SystemTools.
        from http.server import HTTPServer
        import secrets
        self.owner=owner;self.tools=SystemTools(owner) if tools is None else tools
        from .conversation import Conversation
        owner.conversation=Conversation(owner,self.tools.diagnostics)
        self._owners_closed=False;self.token=secrets.token_hex(32)
        HTTPServer.__init__(self,('127.0.0.1',port),Handler)
        self.authority='127.0.0.1:'+str(self.server_port);self.origin='http://'+self.authority

    def server_close(self):
        super().server_close()
        if not self._owners_closed:
            self._owners_closed=True
            try:self.owner.close()
            finally:self.tools.close()


def main(port=8766):
    if os.geteuid()==0 or not 1024<=port<=65535:print('ROOT_OR_PORT_DENIED');return 2
    from .__main__ import deployment
    deployment();owner=Workspace(persistent=True)
    # Claim the single UI port before any model request, not after warmup.
    try:server=Server(port,owner)
    except OSError:print('PORT_BUSY — không dừng ứng dụng khác.');return 2
    from .runtime import web_identity
    from .profile import exclusive
    from uuid import uuid4
    pending=ROOT/'run'/('web-'+uuid4().hex)
    exclusive(pending,json.dumps(web_identity()).encode());os.replace(pending,ROOT/'run/web-owner.json')
    from .runtime import preflight
    try:owner.state['preflight']=preflight(require_good=False)
    except Exception as e:
        # Runtime/checkout safety failures block startup. Model absence is
        # represented by model_ready=False and never blocks core reads.
        server.server_close();(ROOT/'run/web-owner.json').unlink(missing_ok=True)
        print(getattr(e,'code','PREFLIGHT_FAILED'));return 2
    from .model import warmup,DEFAULT_MODEL
    owner.state['model']=DEFAULT_MODEL
    print('Đang nạp sẵn model; chưa gửi câu hỏi hoặc gọi công cụ…',flush=True)
    try:owner.state['warmup']=warmup()
    except DemoFailure as e:
        owner.model_error=e.code;owner.state['warmup_error']=e.code
    from .config_watch import ConfigWatch
    owner.changes=ConfigWatch();owner.changes.start()
    print('Nạp model: '+str(owner.state.get('warmup',owner.state.get('warmup_error'))),flush=True)
    print('Nginx user demo — '+server.origin+' · chỉ '+UNIT+' · Ctrl+C để đóng',flush=True)
    import signal
    old=signal.signal(signal.SIGTERM,lambda *_:threading.Thread(target=server.shutdown).start())
    try:server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:pass
    finally:server.server_close();signal.signal(signal.SIGTERM,old);(ROOT/'run/web-owner.json').unlink(missing_ok=True)
    return 0
