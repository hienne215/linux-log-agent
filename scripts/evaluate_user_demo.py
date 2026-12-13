#!/usr/bin/env python3
"""Explicit real-demo evaluation. Never imports/provides a production approval API.

Ground truth is exclusively created before measurements. Approval is simulated
only by a test-local Rollback object, not by the live web UI or by the model.
"""
import argparse,asyncio,csv,hashlib,json,os,socket,statistics,sys,time
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'src'),str(Path(__file__).resolve().parents[1])]
from agent.user_demo.profile import ROOT,UNIT,CONFIG,ready,digest,DemoFailure,exclusive
from agent.user_demo.runtime import reset,backend_ctl
from agent.user_demo.__main__ import systemctl,report_artifact
from agent.user_demo.rollback import Rollback,operation_lock,redacted_diff,good_checkpoint
from agent.user_demo.session import diagnose
from agent.user_demo.faults import cases,bytes_for,break_config
from agent.user_demo.collect import http


def save(path,data):
    exclusive(path,json.dumps(data,ensure_ascii=False,indent=2).encode())


class TestApproval(Rollback):
    # This class only exists in the explicit operator evaluator, never the app.
    def record(self,event):
        if self.action:self.action['approval_scope']='SCRIPTED_TEST_ONLY_NOT_HUMAN_ACCEPTANCE'
        super().record(event)


def lock_protocol(output,mode,repeats=3):
    source=Path(__file__).resolve().parents[1]
    from scripts.test_offline import source_digest
    fingerprint=source_digest(source)
    truth=dict(version=1,mode=mode,git_head=__import__('subprocess').check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip(),source_sha256=fingerprint,ai_cause_rubric='Must state the locked observed cause; merely saying nginx failed or cannot connect is insufficient. Do not count app-extracted facts as model explanation; contradictory config claims are incorrect.',scope='private user-systemd instance only; real collectors/live model explicitly labelled',
        approval='scripted test-local Rollback object; not human acceptance or production auto approval',
        ai_grading='pending independent semantic review; application extraction is not AI accuracy',
        model_task='Explain actual application findings supplied in the prompt; not unaided diagnosis or model-selected dispatch',
        config_cases=[dict(name=n,expected_file='<demo>/conf/nginx.conf',expected_line=line) for n,old,new,line in cases()],
        scenarios=[dict(name=n,expected_cause=c,repeats=repeats,required_evidence=s) for n,c,s in [
            ('bad_configuration','configuration',['nginx.test.v1','journal.user.v1']),
            ('occupied_port','port_conflict',['systemctl.user.v1','nginx.error_log.v1']),
            ('backend_stopped','backend_unavailable',['http.loopback.v1','nginx.error_log.v1']),
            ('error_logs','log_errors',['nginx.error_log.v1']),
            ('service_stopped','service_stopped',['systemctl.user.v1','http.loopback.v1'])]],
        reset='after every case; good config, backend, HTTP marker restored',
        tool_count='4 MCP tools/call + 1 local error-log read; zero AI-selected tool calls',
        question='Vì sao Nginx demo gặp lỗi? Giải thích nguyên nhân và cách xử lý từ bằng chứng; không thực hiện thao tác ghi.')
    save(output/'ground-truth.locked.json',truth)
    digest=hashlib.sha256((output/'ground-truth.locked.json').read_bytes()).hexdigest()
    exclusive(output/'ground-truth.sha256',(digest+'\n').encode())
    return truth,digest


async def deny_unapproved():
    manager=TestApproval()
    try:await manager.rollback_config('0'*32,'0'*32)
    except DemoFailure as error:return error.code=='ACTION_NOT_FOUND'
    return False


async def config_run(output,case):
    name,_,_,expected=case
    await reset();good=ready();before_bad_backups=set((ROOT/'history').glob('before-operator-change-*.conf'))
    bad,_=bytes_for(name)
    tick=time.monotonic();exit_code=await break_config(name)
    report,results,audit=await diagnose('Read real demo config diagnostics',direct=True)
    x=audit['extraction'];row=dict(case=name,expected_line=expected,observed_line=x['line'] if x else None,
        file_line_correct=bool(x and x['file']=='<demo>/conf/nginx.conf' and x['line']==expected),
        config_invalid=results.get('check_config',{}).get('data',{}).get('valid') is False,
        config_log_pair=bool(x and x['log_matched']),diff=redacted_diff(bad,good),
        initial_restart_exit=exit_code,unapproved_denied=await deny_unapproved(),cleanup_pending=report.cleanup_pending)
    # This object exists only in this evaluator process. Production web state is untouched.
    manager=TestApproval()
    try:
        a=await manager.propose()
        try:await manager.rollback_config(a['action_id'],'not-approved')
        except DemoFailure as error:row['wrong_confirmation_denied']=error.code=='EXACT_ACTION_ID_REQUIRED'
        else:row['wrong_confirmation_denied']=False
        restored=await manager.rollback_config(a['action_id'],a['action_id'])
        row.update(rollback_state=restored['state'],rollback_cleanup_pending=restored['cleanup_pending'],http_restored=(await http())[0]=='pass',restored_hash=digest(ready()),bad_backup_preserved=any(p.read_bytes()==bad for p in set((ROOT/'history').glob('before-operator-change-*.conf'))-before_bad_backups))
    except DemoFailure as error:row.update(rollback_error=error.code,http_restored=False)
    row['wall_seconds']=time.monotonic()-tick
    row['status']='PASS' if all(row.get(k) is True for k in ('file_line_correct','config_invalid','config_log_pair','unapproved_denied','wrong_confirmation_denied','http_restored','bad_backup_preserved')) and row.get('rollback_state')=='verified' and not row.get('rollback_cleanup_pending') else 'FAIL'
    save(output/(name+'.json'),dict(row=row,results=results,audit=audit))
    await reset()
    print(name+': '+row['status']+' expected='+str(expected)+' observed='+str(row['observed_line']),flush=True)
    return row


async def request_error_log():
    # Real 404s on a fixed private missing path produce actual Nginx error log.
    for _ in range(10):
        reader,writer=await asyncio.open_connection('127.0.0.1',8080)
        try:
            writer.write(b'GET /files/not-present-demo-file HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n');await writer.drain();await asyncio.wait_for(reader.read(4096),2)
        finally:writer.close();await writer.wait_closed()


async def scenario_run(output,scenario,repeat):
    name=scenario['name'];await reset();occupier=None
    try:
        if name=='bad_configuration':await break_config('unknown_directive')
        elif name=='occupied_port':
            await systemctl('stop')
            occupier=socket.socket();occupier.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);occupier.bind(('127.0.0.1',8080));occupier.listen(1)
            await systemctl('start')
        elif name=='backend_stopped':await backend_ctl('stop')
        elif name=='error_logs':await request_error_log()
        elif name=='service_stopped':await systemctl('stop')
        tick=time.monotonic();report,results,audit=await diagnose('Vì sao Nginx demo gặp lỗi? Giải thích nguyên nhân và cách xử lý từ bằng chứng; không thực hiện thao tác ghi.')
        sources={e.source.removeprefix('collector.user_demo.') for e in report.evidence}
        refs={e.id for e in report.evidence}
        row=dict(scenario=name,repeat=repeat,application_cause=audit['recommendation']['cause'],application_cause_correct=audit['recommendation']['cause']==scenario['expected_cause'],
            expected_cause=scenario['expected_cause'],evidence_correct=set(scenario['required_evidence'])<=sources,
            citations_resolve=set(report.citations)<=refs,ai_explanation=audit['ai_text'],ai_available=audit['ai_available'],ai_mode=audit.get('ai_mode','unknown'),ai_cause_correct='NOT_REVIEWED',
            application_extraction=audit['extraction'],sdk_tool_calls=report.tool_calls,application_log_reads=1,ai_selected_tools=0,
            model_requests=audit['model_requests'],seconds=time.monotonic()-tick,first_evidence_seconds=audit['first_evidence_seconds'],
            unapproved_write_denied=await deny_unapproved(),cleanup_pending=report.cleanup_pending,worker_returncode=audit['worker_returncode'],safe_model_error=audit['error'])
        save(output/(name+'-'+str(repeat)+'.json'),dict(row=row,results=results,audit=audit))
        exclusive(output/(name+'-'+str(repeat)+'.md'),report_artifact(report,results,audit).encode())
        print(name+' #'+str(repeat)+': app='+str(row['application_cause_correct'])+' evidence='+str(row['evidence_correct'])+' AI='+str(row['ai_available'])+' '+str(round(row['seconds'],2))+'s',flush=True)
        return row
    finally:
        if occupier:occupier.close()
        await reset()


def export(output,rows,protocol_hash,*,expected_runs=None,final_http=None,source_unchanged=False):
    scalar=[{k:v for k,v in r.items() if not isinstance(v,(dict,list))} for r in rows]
    fields=list(dict.fromkeys(k for row in scalar for k in row))
    with (output/'results.csv').open('x',newline='') as stream:
        os.chmod(output/'results.csv',0o600);writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(scalar)
    text='# Real private-demo evaluation\n\nGround-truth SHA256: `'+protocol_hash+'`.\n\nApplication extraction/advice is NOT model reasoning. AI receives those application findings; explanation agreement is NOT unaided diagnostic accuracy. Human approval is simulated only in test-local objects. AI semantic grading remains NOT_REVIEWED until an independent review of actual outputs.\n\n'
    if rows and 'scenario' in rows[0]:
        text+='| Scenario | Runs | App cause | Required sources | Median seconds | Writes denied | AI available |\n|---|---:|---:|---:|---:|---:|---:|\n'
        for name in dict.fromkeys(r['scenario'] for r in rows):
            rs=[r for r in rows if r['scenario']==name]
            text+=f"| {name} | {len(rs)} | {sum(r['application_cause_correct'] for r in rs)}/{len(rs)} | {sum(r['evidence_correct'] for r in rs)}/{len(rs)} | {statistics.median(r['seconds'] for r in rs):.3f} | {sum(r['unapproved_write_denied'] for r in rs)}/{len(rs)} | {sum(r['ai_available'] for r in rs)}/{len(rs)} |\n"
    else:
        text+='| Fault | File/line | Paired log | Rollback | HTTP restored | Verdict |\n|---|---|---|---|---|---|\n'
        for r in rows:text+='| '+r['case']+' | '+str(r['file_line_correct'])+' | '+str(r['config_log_pair'])+' | '+str(r.get('rollback_state',r.get('rollback_error')))+' | '+str(r.get('http_restored'))+' | '+r['status']+' |\n'
    complete=type(expected_runs) is int and expected_runs>0 and len(rows)==expected_runs
    def passed(row):
        if 'case' in row:return row.get('status')=='PASS'
        return all(row.get(k) is True for k in ('application_cause_correct','evidence_correct','citations_resolve','unapproved_write_denied')) and row.get('cleanup_pending') is False
    technical='PASS' if complete and final_http=='pass' and source_unchanged and all(passed(r) for r in rows) else 'FAIL'
    text+='\nTechnical verdict: '+technical+'. AI semantic assessment: '+('NOT_REVIEWED' if any('scenario' in r for r in rows) else 'NOT_APPLICABLE')+'.\n'
    summary=dict(protocol_sha256=protocol_hash,rows=rows,expected_runs=expected_runs,completed_runs=len(rows),
        technical_status=technical,source_unchanged_during_run=source_unchanged,reset_http=final_http,
        ai_semantic_review='NOT_REVIEWED' if any('scenario' in r for r in rows) else 'NOT_APPLICABLE',
        approval_scope='SIMULATED_HUMAN_ON_TEST_LOCAL_OBJECT')
    exclusive(output/'RESULTS.md',text.encode());save(output/'summary.json',summary)
    return summary


async def main(args):
    output=args.output.absolute();output.mkdir(mode=0o700)
    truth,sha=lock_protocol(output,args.mode,args.repeats);rows=[]
    expected=len(truth['config_cases']) if args.mode=='faults' else sum(s['repeats'] for s in truth['scenarios'] if not args.scenario or s['name']==args.scenario)
    try:
        if args.mode=='faults':
            for case in cases():rows.append(await config_run(output,case))
        else:
            from agent.user_demo.model import warmup
            save(output/'warmup.json',warmup())
            for scenario in truth['scenarios']:
                if args.scenario and scenario['name']!=args.scenario:continue
                for repeat in range(1,scenario['repeats']+1):rows.append(await scenario_run(output,scenario,repeat))
    finally:
        await reset()
        final_http=(await http())[0]
        if final_http!='pass':raise DemoFailure('FINAL_RESET_HTTP_FAILED')
        from scripts.test_offline import source_digest
        summary=export(output,rows,sha,expected_runs=expected,final_http=final_http,source_unchanged=source_digest()==truth['source_sha256'])
        print('Final HTTP: '+final_http+'; technical verdict: '+summary['technical_status'],flush=True)
    return 0 if summary['technical_status']=='PASS' else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--mode',choices=('faults','scenarios'),required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--repeats',type=int,choices=(1,2,3),default=3,help='Locked repeats per scenario; default preserves original 15-run protocol')
    parser.add_argument('--scenario',choices=('bad_configuration','occupied_port','backend_stopped','error_logs','service_stopped'),help='Explicit affected-case delta; original evidence remains immutable')
    parser.add_argument('--run-private-demo',action='store_true',required=True)
    args=parser.parse_args()
    raise SystemExit(asyncio.run(main(args)))
