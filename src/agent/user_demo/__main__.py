"""Operator-only preparation commands and read-only diagnosis of the user lab."""
import argparse,asyncio,json,os,socket,sys,time
from pathlib import Path
from uuid import uuid4
from agent.cli.report_store import save_report
from agent.session_report import render_session_report
from agent.incident_report import _ANSI,_CONTROL
from agent.llm.redaction import _clean
from .profile import ROOT,CONFIG,UNIT,UNIT_FILE,DemoFailure,ready,allowed,template,exclusive,private_read,digest
from .collect import run,config,service,http,stamp
from .session import diagnose

QUESTION='Vì sao Nginx demo không chạy? Hãy đọc kết quả kiểm tra cấu hình và log thật của instance, dẫn dòng lỗi cùng mã bằng chứng. Không sửa hoặc restart.'


def unit_text():
    source=Path(__file__).resolve().parents[3]
    return (source/'deploy/user-demo/lla-nginx-demo.service').read_text().replace('__PYTHON__',sys.executable).replace('__SOURCE__',str(source)).encode()


def deployment():
    ready();saved=json.loads(private_read(ROOT/'deployment.json'))
    if saved.get('unit_sha256')!=digest(private_read(UNIT_FILE)):raise DemoFailure('UNIT_CHANGED')
    from .runtime import BACKEND_FILE
    if saved.get('backend_sha256') or BACKEND_FILE.exists():
        if saved.get('backend_sha256')!=digest(private_read(BACKEND_FILE)):raise DemoFailure('BACKEND_UNIT_CHANGED')
    return saved


async def systemctl(operation):
    if operation not in ('start','stop','restart','reset-failed','daemon-reload'):raise DemoFailure('OPERATION_DENIED')
    argv=('/usr/bin/systemctl','--user','--no-pager','--no-ask-password',operation)
    code,out,err=await run(argv+(() if operation=='daemon-reload' else (UNIT,)),seconds=12)
    return code


def preserve(data,kind):
    name=kind+'-'+uuid4().hex+'.conf';exclusive(ROOT/'history'/name,data)
    fd=os.open(ROOT/'history',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
    return name


def replace_config(data):
    # Only this operator preparation command writes in day 1. Not an MCP tool.
    old=ready();preserve(old,'before-operator-change')
    path=CONFIG.with_name('pending-'+uuid4().hex);exclusive(path,data)
    os.replace(path,CONFIG)
    fd=os.open(CONFIG.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)


async def checkpoint():
    before=digest(ready());c,ce=await config();s,se=await service();h,he=await http()
    if (not c['valid'] or s['active_state']!='active' or s['sub_state']!='running' or h!='pass'
            or digest(ready())!=before):raise DemoFailure('GOOD_CHECKPOINT_FAILED')
    copy=preserve(ready(),'validated-good')
    record=dict(version=1,at=stamp(),unit=UNIT,config_sha256=before,copy=copy,
        nginx_test=ce,http=he,service=se,scope='user-demo-only; same UID; not independent authentication')
    exclusive(ROOT/'history'/('checkpoint-'+uuid4().hex+'.json'),json.dumps(record,ensure_ascii=False).encode())
    return record


async def wait_http():
    # Bounded read-only startup observations; never resend start/restart.
    until=asyncio.get_running_loop().time()+5
    while True:
        state,_=await http()
        if state=='pass':return
        if asyncio.get_running_loop().time()>=until:raise DemoFailure('HTTP_NOT_READY')
        await asyncio.sleep(.1)


async def setup():
    if os.geteuid()==0:raise DemoFailure('ROOT_DENIED')
    if ROOT.exists() or ROOT.is_symlink() or UNIT_FILE.exists() or UNIT_FILE.is_symlink():raise DemoFailure('EXISTING_DEPLOYMENT')
    for path in (*ROOT.parents,*UNIT_FILE.parents):
        if path.is_symlink():raise DemoFailure('UNSAFE_DIRECTORY')
    with socket.socket() as probe:probe.bind(('127.0.0.1',8080))
    ROOT.mkdir(mode=0o700,parents=True)
    for name in ('conf','logs','run','history'):(ROOT/name).mkdir(mode=0o700)
    exclusive(CONFIG,template())
    UNIT_FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    unit=unit_text();exclusive(UNIT_FILE,unit)
    exclusive(ROOT/'deployment.json',json.dumps(dict(version=1,unit=UNIT,unit_sha256=digest(unit))).encode())
    if await systemctl('daemon-reload') or await systemctl('start'):raise DemoFailure('USER_SERVICE_START_FAILED')
    await wait_http()
    record=await checkpoint()
    print('SETUP PASS — '+UNIT+'; HTTP 200 tại 127.0.0.1:8080; bản tốt đã lưu.')
    print('Cấu hình riêng:',CONFIG);print('Checkpoint:',record['config_sha256'])


def text_summary(report,results,audit):
    lines=['USER DEMO — '+UNIT+' · 127.0.0.1:8080 · không phải Nginx hệ thống']
    origins={x['tool']:x['origin'] for x in audit.get('selected',[])}
    for name,r in results.items():
        origin='AI chọn' if origins.get(name)=='ai' else 'ứng dụng thêm'
        lines.append('\n'+name+' — '+r['status']+' · '+origin)
        if r['status']=='error':lines.append('  '+r['error_code']);continue
        d=r['data']
        if name=='service_status':lines.append('  '+d['load_state']+'/'+d['active_state']+'/'+d['sub_state'])
        elif name=='check_config':lines.append('  nginx -t: '+('PASS' if d['valid'] else 'FAIL')+'\n  '+d['message'])
        elif name=='query_journal':
            lines.append('  '+str(d['count'])+' dòng journal user nhìn thấy; không cam kết đủ lịch sử.')
            lines.extend('  '+x['timestamp']+' '+x['message'] for x in d['entries'][-8:])
        else:lines.extend('  '+c['check_type']+': '+c['result']+' — '+c['summary'] for c in d['checks'])
        lines.extend('  Evidence: '+e['evidence_id']+' | '+e['source'] for e in r['evidence'][-8:])
    if audit.get('ai_text'):
        lines+=['\nNhận định AI — chưa xác minh ngữ nghĩa:',_CONTROL.sub('',_ANSI.sub('',_clean(audit['ai_text'])))]
    lines+=['\nStatus: '+report.status+'; AI requests: '+str(audit['model_requests'])+'; tool calls: '+str(report.tool_calls),
        'Cleanup pending: '+str(report.cleanup_pending)]
    if audit.get('error'):lines.append('Safe model error: '+audit['error']+' / '+str(audit.get('reason')))
    if audit['model_requests'] and audit.get('extraction') and audit['extraction'].get('log_matched') and not audit['paired_citations']:
        lines.append('Chưa đủ: kết luận chưa dẫn cả evidence nginx -t và journal user; không coi là chẩn đoán đầy đủ.')
    return '\n'.join(lines)


def report_artifact(report,results,audit):
    label='DIRECT CHECK + REAL LINUX MCP' if audit['model_requests']==0 else 'LIVE OLLAMA + REAL LINUX MCP'
    artifact='# USER DEMO — '+UNIT+' at 127.0.0.1:8080\n\n'+render_session_report(report,results,label)
    if audit.get('ai_text') and (report.status!='concluded' or audit['ai_text']!=report.conclusion):
        # Preserve Coordinator's conservative limited outcome. Show the separate
        # validated model conclusion as untrusted text, not as verified repair.
        import html
        from agent.incident_report import _MARKDOWN
        safe=_CONTROL.sub('',_ANSI.sub('',_clean(audit['ai_text'])))
        safe=_MARKDOWN.sub(r'\\\1',html.escape(safe,quote=True))
        artifact+='\n## Diễn giải AI — chưa xác minh ngữ nghĩa\n\n> '+safe.replace('\n','\n> ')+'\n'
    if audit.get('ai_mode')=='explain_application_findings':
        artifact+='\nAI chỉ diễn giải nhận định dựa trên bằng chứng của ứng dụng; đây không phải chẩn đoán độc lập hoặc xác minh ngữ nghĩa.\n'
    if audit.get('extraction'):
        x=audit['extraction']
        artifact+='\n## Ứng dụng trích xuất (không phải AI)\n\n'
        artifact+='File cố định: `<demo>/conf/nginx.conf`; dòng '+str(x['line'])+'.\n'
        artifact+='Evidence cấu hình: '+', '.join(x['config_evidence_ids'])+'\n\nEvidence log khớp: '+(', '.join(x['log_evidence_ids']) or 'chưa đủ')+'\n'
    rows=audit.get('selected') or [dict(tool=n,origin='application') for n in results]
    artifact+='\n## Tool ownership\n\n| Tool | Chọn bởi |\n|---|---|\n'
    for row in rows:
        artifact+='| '+row['tool']+' | '+('AI chọn' if row['origin']=='ai' else 'ứng dụng thêm')+' |\n'
    if audit.get('recommendation'):
        import html,json
        artifact+='\n## Ứng dụng đề xuất — không phải AI, chưa thực thi\n\n'+html.escape(audit['recommendation']['summary'])+'\n\n'+html.escape(audit['recommendation']['suggestion'])+'\n'
        artifact+='\n## Error log riêng — ứng dụng đọc trực tiếp, không phải MCP tools/call\n\n<pre>'+html.escape(json.dumps(audit.get('local_log'),ensure_ascii=False,indent=2))+'</pre>\n'
        if not audit.get('ai_available'):artifact+='\nKhông có giải thích AI hợp lệ; phần bằng chứng/đề xuất vẫn do ứng dụng cung cấp.\n'
    if audit.get('unused_ai_proposals'):
        artifact+='\nNative batch có đề xuất thêm đã được kiểm tra rồi bỏ; ứng dụng không replay queue đó.\n'
    if len(artifact.encode('utf-8'))>70000:raise DemoFailure('OUTPUT_LIMIT')
    return artifact


async def execute(args):
    if args.command=='warmup':
        from .model import warmup
        print(json.dumps(warmup(),ensure_ascii=False));return 0
    if args.command in ('prepare','setup'):
        from .runtime import prepare
        await prepare();print('DEMO READY — chỉ hai user units riêng; HTTP 8080/backend 8081.');return 0
    if args.command=='preflight':
        from .runtime import preflight
        print(json.dumps(preflight(),ensure_ascii=False));return 0
    if args.command=='cleanup':
        from .runtime import backend_ctl
        if await systemctl('stop') or await backend_ctl('stop'):raise DemoFailure('STOP_FAILED')
        print('Đã dừng hai user units demo; cấu hình/lịch sử vẫn giữ nguyên.');return 0
    deployment()
    if args.command in ('start','stop','restart'):
        code=await systemctl(args.command);print('USER SERVICE '+args.command+' exit='+str(code)+'; không tự gửi lại.');return 0 if code==0 else 1
    if args.command=='reset':
        if not args.confirm_reset:raise DemoFailure('CONFIRM_RESET_REQUIRED')
        from .runtime import reset
        await reset();print('RESET PASS — bản tốt và backend demo đã hoạt động.');return 0
    if args.command=='break-config':
        if not args.confirm_break:raise DemoFailure('CONFIRM_BREAK_REQUIRED')
        data=ready();changed=data.replace(b'worker_connections 64;',b'worker_connections not_a_number;',1)
        if changed==data:raise DemoFailure('SAMPLE_LINE_NOT_FOUND_EDIT_MANUALLY')
        replace_config(changed);code=await systemctl('restart')
        print('Đã sửa config demo và gửi đúng một restart; exit='+str(code)+'. Hãy chẩn đoán bằng dữ liệu thật.');return 0 if code else 1
    if args.command=='checkpoint':
        allowed(ready())
        if await systemctl('restart'):raise DemoFailure('CHECKPOINT_RESTART_FAILED')
        await wait_http()
        result=await checkpoint();print('CHECKPOINT PASS '+result['config_sha256']);return 0
    if args.command=='evaluate':
        raise DemoFailure('LEGACY_SELECTION_EVALUATION_RETIRED_USE_COMPARISON_SCRIPT')
    if args.command=='diagnose':
        report,results,audit=await diagnose(args.question,direct=args.direct)
        print(text_summary(report,results,audit))
        artifact=report_artifact(report,results,audit)
        name='diagnosis-'+uuid4().hex+'.md';path=save_report(name,artifact,parent_path=ROOT)
        print('Report:',ROOT/path)
        return 0 if report.status in ('concluded','limited') and results else 1
    raise DemoFailure('INVALID_COMMAND')


def main(argv=None):
    p=argparse.ArgumentParser(description='Nginx user-demo riêng trên 127.0.0.1:8080; không sudo, không Nginx hệ thống.',allow_abbrev=False)
    sub=p.add_subparsers(dest='command',required=True)
    for name in ('setup','prepare','preflight','cleanup','start','stop','restart','checkpoint','evaluate','warmup'):sub.add_parser(name)
    b=sub.add_parser('break-config');b.add_argument('--confirm-break',action='store_true')
    b=sub.add_parser('reset');b.add_argument('--confirm-reset',action='store_true')
    d=sub.add_parser('diagnose');d.add_argument('--question',default=QUESTION);d.add_argument('--direct',action='store_true')
    w=sub.add_parser('web');w.add_argument('--port',type=int,default=8766)
    args=p.parse_args(argv)
    try:
        if args.command=='web':
            from .web import main as web_main
            return web_main(args.port)
        from .rollback import operation_lock
        if args.command in ('setup','prepare'):return asyncio.run(execute(args))
        with operation_lock():return asyncio.run(execute(args))
    except KeyboardInterrupt:print('Đã hủy; không tự gửi lại thao tác.',file=sys.stderr);return 130
    except Exception as e:
        code=e.code if isinstance(e,DemoFailure) else 'USER_DEMO_FAILED'
        print(code+' — không tự thử lại; kiểm tra instance demo trước khi tiếp tục.',file=sys.stderr);return 1

if __name__=='__main__':raise SystemExit(main())
