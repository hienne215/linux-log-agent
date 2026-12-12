"""UI screenshots only: no LLM, MCP, systemd or real approval.

Run explicitly with a new output directory. Every page carries a fixture banner.
Production handlers/security are reused; every action write is denied here.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import signal
import threading
import time

from agent.user_demo.web import Server, Handler
from agent.web import WebError


def states():
    at=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    def result(tool,data,status='ok',code=None):
        r=dict(tool=tool,status=status,data=data,evidence=[],completed_at=at)
        if code:r['error_code']=code
        return r
    def evidence(name,text):
        return dict(evidence_id='ev-ui-'+name,source='fixture.ui.'+name,observed_at=at,
                    unit='lla-nginx-demo.service',excerpt=text,redacted=True,truncated=False)
    good={
        'service_status':result('service_status',dict(active_state='active',sub_state='running',load_state='loaded')),
        'check_config':result('check_config',dict(valid=True,message='nginx: syntax is ok; test is successful')),
        'query_journal':result('query_journal',dict(count=2,entries=[]),'partial'),
        'verify_fix':result('verify_fix',dict(overall_result='pass',checks=[dict(check_type='service_active',result='pass',summary='active/running'),dict(check_type='http_health',result='pass',summary='status=200; instance_marker=true')]))}
    good['service_status']['evidence']=[evidence('systemctl.user.v1','active/running')]
    good['check_config']['evidence']=[evidence('nginx.test.v1','nginx: syntax is ok; test is successful')]
    good['query_journal']['evidence']=[evidence('journal.user.v1','Example bounded journal entry')]
    good['verify_fix']['evidence']=[evidence('http.loopback.v1','status=200; instance_marker=true')]
    log=result('read_demo_error_log',dict(count=0),'partial')
    base=dict(phase='done',operation='diagnose',target='lla-nginx-demo.service',model='qwen2.5:1.5b',cleanup_pending=False,status='limited',ai_requested=True,results=good,report='reports/ui-test.md',action=None)
    def timeline(rs,local):return [dict(kind='question',text='Kiểm tra Nginx demo.')]+[dict(kind='tool',tool=k,result=v,origin='application') for k,v in rs.items()]+[dict(kind='tool',tool='read_demo_error_log',result=local,origin='application')]
    base['timeline']=timeline(good,log)
    base['audit']=dict(ai_available=True,ai_text='Trong dữ liệu kiểm tra, Nginx đang chạy và HTTP trả 200.',model_requests=1,sdk_tool_calls=4,application_local_reads=1,total_seconds=12.4,local_log=log)
    base['recommendation']=dict(cause='healthy',summary='Nginx demo đang chạy; cấu hình hợp lệ và HTTP phản hồi tốt.',suggestion='Chưa cần khôi phục. Kết quả chỉ áp dụng cho instance demo.')
    bad=deepcopy(base);r=bad['results']
    r['service_status']['data'].update(active_state='failed',sub_state='failed')
    diagnostic='nginx: [emerg] unknown directive "worker_connectionz" in <demo>/conf/nginx.conf:4'
    r['check_config']['data']=dict(valid=False,message=diagnostic)
    r['check_config']['evidence']=[evidence('nginx.test.v1',diagnostic)]
    r['query_journal']['evidence']=[evidence('journal.user.v1',diagnostic)]
    r['verify_fix']['data']=dict(overall_result='unknown',checks=[dict(check_type='service_active',result='fail',summary='failed'),dict(check_type='http_health',result='unknown',summary='Không kết nối được HTTP demo.')])
    bad['recommendation']=dict(cause='configuration',summary='Cấu hình Nginx có lỗi, không qua kiểm tra cú pháp.',suggestion='Xem file, dòng và diff trước khi bạn quyết định khôi phục.')
    bad['extraction']=dict(file='<demo>/conf/nginx.conf',line=4,diagnostic=diagnostic,line_preview='events { worker_connectionz 64; }',log_matched=True,config_evidence_ids=['ev-ui-nginx.test.v1'],log_evidence_ids=['ev-ui-journal.user.v1'])
    bad['timeline']=timeline(r,log);bad['audit']['ai_text']='Nginx không nhận directive worker_connectionz; hãy đối chiếu với worker_connections.'
    action=dict(action_id='a'*32,state='proposed',expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat().replace('+00:00','Z'),bad_sha256='b'*64,good_sha256='c'*64,
                diff='--- current/nginx.conf\n+++ validated-good/nginx.conf\n@@ -4 +4 @@\n-events { worker_connectionz 64; }\n+events { worker_connections 64; }',before=deepcopy(r),executed=False,cleanup_pending=False)
    diff=deepcopy(bad);diff['operation']='propose';diff['action']=deepcopy(action)
    running=deepcopy(bad);running.update(phase='running',audit=None,status=None,cleanup_pending=True)
    approved=deepcopy(base);approved['operation']='restore';approved['ai_requested']=False
    approved['action']=dict(deepcopy(action),state='verified',after=deepcopy(good),configuration_restored=True,executed=True)
    insufficient=deepcopy(base)
    insufficient['results']['query_journal']=result('query_journal',None,'error','PERMISSION_DENIED')
    insufficient['results']['verify_fix']=result('verify_fix',dict(overall_result='unknown',checks=[dict(check_type='http_health',result='unknown',summary='Chưa có dữ liệu HTTP hợp lệ.')]))
    insufficient['timeline']=timeline(insufficient['results'],log)
    insufficient['recommendation']=dict(cause='insufficient',summary='Chưa đủ bằng chứng để xác định nguyên nhân.',suggestion='Journal bị từ chối quyền; HTTP chưa có kết quả. Chưa khôi phục cấu hình.')
    insufficient['audit'].update(ai_available=False,ai_text='',error='TIMEOUT')
    expired=deepcopy(diff);expired['action'].update(state='expired',expires_at='2020-01-01T00:00:00Z')
    # UI-only variant confirms the two origin labels without claiming real AI selection.
    base['timeline'][1]['origin']='ai'
    return dict(normal=base,error=bad,running_ai=running,diff=diff,approved=approved,insufficient=insufficient,expired=expired)


class PreviewOwner:
    def __init__(self,value,events):self.value=deepcopy(value);self.report='# UI FIXTURE — not a Linux report\n';self.events=events;self.until=0
    def snapshot(self):
        state=deepcopy(self.value)
        if time.monotonic()<self.until:state.update(phase='running',operation='diagnose',cleanup_pending=True)
        return state
    def start(self,kind,body):
        if kind!='diagnose':raise WebError('UI_PREVIEW_NO_WRITES',403)
        if time.monotonic()<self.until:raise WebError('BUSY',409)
        self.events.append(dict(kind=kind,body=body));self.until=time.monotonic()+2
    def close(self):pass


def page_handler(page,label):
    class PreviewHandler(Handler):
        def do_GET(self):
            if self.path!='/':return super().do_GET()
            try:
                self._guard(api=False)
                html=Path(page).read_text().replace('__NONCE__',self.server.token)
                banner='<aside class="fixture-label">TEST GIAO DIỆN · '+label+' · KHÔNG phải kết quả Linux hoặc duyệt thật</aside>'
                html=html.replace('</style>', '.fixture-label{background:#fff0c2;color:#5f4200;border-bottom:2px solid #ce9a21;padding:10px 22px;font:600 16px system-ui;text-align:center}</style>',1)
                html=html.replace('<body>','<body>'+banner,1)
                self._reply(200,html.encode(),'text/html; charset=utf-8')
            except WebError as e:self._reply(e.status,dict(error=e.code))
    return PreviewHandler


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--page',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();args.output.mkdir(mode=0o700)
    fixture=states();(args.output/'states.json').write_text(json.dumps(fixture,ensure_ascii=False,indent=2))
    servers=[];threads=[];events=[];urls={}
    for name,state in fixture.items():
        server=Server(0,PreviewOwner(state,events));server.RequestHandlerClass=page_handler(args.page,name)
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.1});thread.start()
        servers.append(server);threads.append(thread);urls[name]=server.origin
    (args.output/'urls.json').write_text(json.dumps(urls,indent=2));print(json.dumps(urls),flush=True)
    stopped=threading.Event();signal.signal(signal.SIGTERM,lambda *_:stopped.set())
    try:stopped.wait()
    except KeyboardInterrupt:pass
    finally:
        for server in servers:server.shutdown();server.server_close()
        for thread in threads:thread.join()
        (args.output/'requests.json').write_text(json.dumps(events,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
