"""Real observations of one user service, one config and one loopback endpoint."""
import asyncio
from datetime import datetime,timezone
import json
import os
import re
import secrets
from .profile import ROOT,UNIT,DemoFailure,ready,allowed,sandbox,digest
from agent.llm.redaction import _clean
from agent.diagnostics.journal_policy import parse_stamp
from src.mcp_server.service_status import read_bounded
from src.mcp_server.process_cleanup import finish_process

TOOLS=('service_status','check_config','query_journal','verify_fix')
SOURCE='collector.user_demo.'


def stamp():return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


async def run(argv, *, seconds=6):
    env={k:v for k,v in os.environ.items() if k in ('XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS')}
    env.update(PATH='/usr/bin:/bin',LC_ALL='C',HOME=str(__import__('pathlib').Path.home()))
    spawn=asyncio.create_task(asyncio.create_subprocess_exec(*argv,stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env,cwd='/'))
    process=None;tasks=[]
    try:
        try:
            async with asyncio.timeout(seconds):
                process=await asyncio.shield(spawn)
                tasks=[asyncio.create_task(read_bounded(process.stdout,32768)),asyncio.create_task(read_bounded(process.stderr,8192))]
                out,err,code=await asyncio.gather(*tasks,process.wait())
                return code,out,err
        except TimeoutError:raise DemoFailure('TIMEOUT') from None
    finally:await finish_process(spawn,process,tasks)


def safe(text):
    text=text.replace(str(ROOT),'<demo>')
    text=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',text)
    text=re.sub(r'[\x00-\x08\x0b-\x1f\x7f]','',text)
    value=_clean(text)
    if len(value.encode())>2048:raise DemoFailure('OUTPUT_LIMIT')
    return value


def ev(kind,text,at=None):
    return dict(evidence_id='ud-'+secrets.token_hex(12),source=SOURCE+kind,
        observed_at=at or stamp(),unit=UNIT,excerpt=safe(text),redacted=True,truncated=False)


async def service():
    from src.mcp_server.service_status import parse
    code,out,err=await run(('/usr/bin/systemctl','--user','--no-pager','--no-ask-password','show',
        '--property=Id,LoadState,ActiveState,SubState,ExecMainCode,ExecMainStatus,NRestarts','--',UNIT))
    if code:raise DemoFailure('UNSUPPORTED')
    v=parse(out,UNIT)
    if v['LoadState']=='not-found':raise DemoFailure('NOT_FOUND')
    data=dict(unit=UNIT,active_state=v['ActiveState'],sub_state=v['SubState'],load_state=v['LoadState'],description='[REDACTED]')
    return data,[ev('systemctl.user.v1',json.dumps({**data,'exec_main_code':v.get('ExecMainCode'),
        'exec_main_status':v.get('ExecMainStatus'),'restart_count':v.get('NRestarts')},ensure_ascii=False))]


async def config():
    content=ready();allowed(content)
    before=digest(content)
    code,out,err=await run(sandbox(test=True))
    if digest(ready())!=before:raise DemoFailure('CONFIG_CHANGED')
    text=safe(err.decode('utf-8',errors='strict').strip())
    if not text:text='nginx -t returned exit '+str(code)+' without diagnostic text.'
    # A nonzero exit is not necessarily a syntax error (sandbox/runtime/permission).
    lower=text.lower()
    if code and any(s in lower for s in ('permission denied','operation not permitted','read-only file system','bwrap:')):
        raise DemoFailure('PERMISSION_DENIED')
    evidence=ev('nginx.test.v1','config_sha256='+before+'; exit='+str(code)+'\n'+text)
    data=dict(profile='nginx',unit=UNIT,valid=code==0,
        issues=[] if code==0 else [dict(code='NGINX_TEST_FAILED',severity='error',message=text)],message=text)
    return data,[evidence]


async def journal(arguments):
    # Read the actual user-unit journal. Capture real entry time, source and cursor.
    meta_code,meta_out,_=await run(('/usr/bin/systemctl','--user','show','--property=InvocationID','--value',UNIT))
    invocation=meta_out.decode('ascii').strip() if meta_code==0 else ''
    current=bool(re.fullmatch('[a-f0-9]{32}',invocation) and invocation!='0'*32)
    # Filter at source BEFORE bounded stdout, not after fetching many old runs.
    code,out,err=await run(('/usr/bin/journalctl','--user','--no-pager','-q','-o','json',
        '--output-fields=__REALTIME_TIMESTAMP,__CURSOR,_SYSTEMD_USER_UNIT,_SYSTEMD_INVOCATION_ID,MESSAGE,PRIORITY','--user-unit='+UNIT,'--since='+arguments['since'],'--until='+arguments['until'],'-n','50',
        *(('_SYSTEMD_INVOCATION_ID='+invocation,) if current else ())))
    if code:raise DemoFailure('PERMISSION_DENIED')
    entries=[];evidence=[]
    rows=[json.loads(raw) for raw in out.splitlines()]
    if not current:
        # Stopped units can clear InvocationID. Use only the latest ACTUALLY
        # observed invocation in the unit-scoped window, never invent an ID.
        eligible=[r for r in rows if r.get('_SYSTEMD_USER_UNIT')==UNIT and re.fullmatch('[a-f0-9]{32}',str(r.get('_SYSTEMD_INVOCATION_ID','')))]
        invocation=eligible[-1]['_SYSTEMD_INVOCATION_ID'] if eligible else None
    for row in rows:
        if row.get('_SYSTEMD_USER_UNIT')!=UNIT or not invocation or row.get('_SYSTEMD_INVOCATION_ID')!=invocation:continue
        message=row.get('MESSAGE');micros=row.get('__REALTIME_TIMESTAMP');cursor=row.get('__CURSOR')
        if not isinstance(message,str) or not isinstance(micros,str) or not micros.isdecimal():raise DemoFailure('MALFORMED_RESULT')
        at=datetime.fromtimestamp(int(micros)/1000000,timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')
        if not parse_stamp(arguments['since'])<=parse_stamp(at)<=parse_stamp(arguments['until']):continue
        message=safe(message)
        priority=int(row.get('PRIORITY','6'))
        if not 0<=priority<=7:raise DemoFailure('MALFORMED_RESULT')
        entries.append(dict(timestamp=at,priority=priority,message=message))
        # Cursor is source provenance, not an instruction or an invented line number.
        excerpt='invocation='+invocation+'; journal_cursor='+str(cursor)+'\n'+message
        evidence.append(ev('journal.user.v1',excerpt,at))
    return dict(entries=entries,count=len(entries),limit=50),evidence


async def http():
    writer=None
    try:
        async with asyncio.timeout(3):
            reader,writer=await asyncio.open_connection('127.0.0.1',8080,limit=4096)
            writer.write(b'HEAD / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n');await writer.drain()
            head=await reader.readuntil(b'\r\n\r\n')
            if len(head)>4096:raise ValueError()
            text=head.decode('ascii');status=int(text.split(' ',2)[1])
            marker=any(line.lower()=='x-lla-instance: lla-nginx-demo' for line in text.split('\r\n'))
            item=ev('http.loopback.v1','HEAD http://127.0.0.1:8080/; status='+str(status)+'; instance_marker='+str(marker).lower())
            return ('pass' if 200<=status<300 and marker else 'fail'),[item]
    except (TimeoutError,OSError,ValueError,UnicodeError,asyncio.IncompleteReadError,asyncio.LimitOverrunError):
        return 'unknown',[ev('http.loopback.v1','No valid HTTP response observed from fixed 127.0.0.1:8080; not a success.')]
    finally:
        if writer is not None:
            writer.close()
            async def close():
                try:await writer.wait_closed()
                except OSError:pass
            task=asyncio.create_task(close());cancelled=False
            while True:
                try:await asyncio.shield(task);break
                except asyncio.CancelledError:
                    if task.cancelled():raise
                    cancelled=True
            if cancelled:raise asyncio.CancelledError()


async def verify(arguments):
    async with asyncio.TaskGroup() as group:
        s=group.create_task(service());h=group.create_task(http())
    data,se=s.result();health,he=h.result()
    active='pass' if data['active_state']=='active' and data['sub_state']=='running' else 'fail'
    checks=[dict(check_type='service_active',result=active,summary='Fresh user-systemd state: '+data['active_state']+'/'+data['sub_state'],evidence_refs=[e['evidence_id'] for e in se]),
        dict(check_type='http_health',result=health,summary=he[0]['excerpt'],evidence_refs=[e['evidence_id'] for e in he])]
    aggregate='fail' if 'fail' in (active,health) else 'unknown' if health=='unknown' else 'pass'
    return dict(action_id=arguments.get('action_id'),unit=UNIT,overall_result=aggregate,checks=checks,
        baseline_evidence_refs=list(arguments.get('baseline_evidence_refs') or []),verified_at=stamp()),se+he


async def collect(tool,arguments):
    import mock_mcp_server as contracts
    if tool not in TOOLS or not contracts.TOOLS[tool][3].is_valid(arguments):
        return contracts.safe_error(tool,{},rule='validation')
    if arguments.get('unit')!=UNIT or (tool=='check_config' and arguments.get('profile')!='nginx'):
        return contracts.safe_error(tool,{},'POLICY_DENIED',rule='user_demo_scope')
    started=stamp();tick=asyncio.get_running_loop().time()
    try:
        ready()
        if tool=='service_status':data,evidence=await service()
        elif tool=='check_config':data,evidence=await config()
        elif tool=='query_journal':data,evidence=await journal(arguments)
        else:data,evidence=await verify(arguments)
        response=contracts.make_response(tool,arguments['trace_id'],arguments['logical_tool_call_id'],arguments['attempt_id'],
            data,arguments['session_id'],status='partial' if tool=='query_journal' else 'ok',evidence=evidence)
    except Exception as error:
        code=getattr(error,'code','EXECUTION_UNKNOWN')
        if code in ('CONFIG_SCOPE_DENIED','ROOT_DENIED'):code='POLICY_DENIED'
        if code not in ('PERMISSION_DENIED','TIMEOUT','OUTPUT_LIMIT','NOT_FOUND','UNSUPPORTED','POLICY_DENIED'):
            code='EXECUTION_UNKNOWN'
        response=contracts.safe_error(tool,arguments,code,rule='user_demo_collector')
    response.update(started_at=started,completed_at=stamp(),duration_ms=int((asyncio.get_running_loop().time()-tick)*1000))
    contracts.TOOLS[tool][4].validate(response)
    return response
