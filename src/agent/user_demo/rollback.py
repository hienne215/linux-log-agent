"""Application-owned rollback, separate from the LLM/MCP read-only registry.

The browser is a human interface, not a security boundary against the same UID.
No public function accepts a config path, file content, model approval or URL.
"""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime,timezone,timedelta
import difflib
import fcntl
import json
import os
import re
import time
import stat
from uuid import uuid4
from .profile import ROOT,CONFIG,DemoFailure,ready,allowed,private_read,exclusive,digest,sandbox
from .collect import run,safe,stamp

TTL=120


@contextmanager
def operation_lock():
    ready()
    path=ROOT/'run/operator.lock'
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o777!=0o600 or info.st_nlink!=1:
            raise DemoFailure('UNSAFE_LOCK')
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise DemoFailure('DEMO_BUSY') from None
        yield
    finally:os.close(fd)


def good_checkpoint():
    """Trust only application-owned private checkpoints, not caller paths/metadata."""
    ready();items=[]
    for path in (ROOT/'history').glob('checkpoint-*.json'):
        if not re.fullmatch('checkpoint-[a-f0-9]{32}\\.json',path.name):continue
        try:
            record=json.loads(private_read(path));name=record['copy']
            if not re.fullmatch('validated-good-[a-f0-9]{32}\\.conf',name):continue
            value=private_read(ROOT/'history'/name);allowed(value)
            if (record['version']!=1 or record['unit']!='lla-nginx-demo.service'
                    or record['config_sha256']!=digest(value)
                    or not any('status=200; instance_marker=true' in x['excerpt'] for x in record['http'])
                    or not any('exit=0\n' in x['excerpt'] for x in record['nginx_test'])):continue
            at=datetime.fromisoformat(record['at'].replace('Z','+00:00'))
            if at.tzinfo is None or at.utcoffset()!=timedelta(0):continue
            items.append((at,value,record))
        except (OSError,ValueError,KeyError,TypeError,DemoFailure):continue
    if not items:raise DemoFailure('NO_VALIDATED_GOOD_CONFIG')
    _,value,record=max(items,key=lambda row:row[0]);return value,record


async def validate_candidate(data):
    """nginx -t on good bytes without first replacing the live bad config."""
    allowed(data);folder=ROOT/'run'/('candidate-'+uuid4().hex);folder.mkdir(mode=0o700)
    path=folder/'nginx.conf'
    try:
        exclusive(path,data)
        argv=list(sandbox(test=True));index=argv.index(str(ROOT/'conf'));argv[index]=str(folder)
        code,_,_=await run(tuple(argv))
        if code:raise DemoFailure('RESTORE_NGINX_TEST_FAILED')
    finally:
        if path.exists():path.unlink()
        folder.rmdir()


def redacted_diff(bad,good):
    # Redact before diff so neither removed nor added lines leak secrets.
    left=safe_config(bad).splitlines(True);right=safe_config(good).splitlines(True)
    text=''.join(difflib.unified_diff(left,right,fromfile='current/nginx.conf',tofile='validated-good/nginx.conf'))
    return text[:16000]+('\n[diff clipped]' if len(text)>16000 else '')


def safe_config(value):
    from agent.llm.redaction import _plain,_is_secret_key
    from agent.incident_report import _ANSI,_CONTROL
    text=value.decode('utf-8').replace(str(ROOT),'<demo>');lines=[]
    for line in text.splitlines(True):
        match=re.match(r'\s*(?:set|add_header|proxy_set_header)\s+\$?([\w-]+)\b',line)
        if match and _is_secret_key(match[1]):
            import shlex
            try:shlex.split(line,comments=True)
            except ValueError:raise DemoFailure('DIFF_REDACTION_UNCERTAIN') from None
            if not line.rstrip().endswith(';'):raise DemoFailure('DIFF_REDACTION_UNCERTAIN')
            lines.append('# [REDACTED sensitive directive]\n')
        else:lines.append(line)
    # Nginx braces are grammar, not embedded JSON. Use the existing free-text
    # credential filter only for this known config format; Adapter remains strict.
    return _CONTROL.sub('',_ANSI.sub('',_plain(''.join(lines).replace('http://127.0.0.1:8081;', 'LLA_FIXED_UPSTREAM;')))).replace('LLA_FIXED_UPSTREAM;', 'http://127.0.0.1:8081;')


class Rollback:
    def __init__(self,*,persistent=False):
        self.action=None;self.deadline=0;self.store=None
        if persistent:
            from .state_store import StateStore
            self.store=StateStore('rollback')
            saved=self.store.load()
            if saved and saved.get('action') is not None:
                a=saved['action']
                if (type(a) is not dict or a.get('tool')!='rollback_config' or a.get('unit')!='lla-nginx-demo.service'
                        or not re.fullmatch('[a-f0-9]{32}',str(a.get('action_id','')))
                        or a.get('state') not in ('proposed','expired','rejected','rejected_changed','executing',
                            'execution_unknown','verified','verification_incomplete','restart_failed')
                        or type(a.get('cleanup_pending')) is not bool
                        or a.get('executed') is not None and type(a['executed']) is not bool
                        or type(a.get('expires_at')) is not str
                        or any(not re.fullmatch('[a-f0-9]{64}',str(a.get(k,''))) for k in ('bad_sha256','good_sha256'))):
                    raise DemoFailure('SAVED_STATE_INVALID')
                try:datetime.fromisoformat(a['expires_at'].replace('Z','+00:00'))
                except ValueError:raise DemoFailure('SAVED_STATE_INVALID') from None
                self.action=deepcopy(a);self.action['recovered']=True
                if a['state']=='proposed':self.action.update(state='expired',cleanup_pending=False)
                elif a['state'] in ('executing','execution_unknown') or a.get('cleanup_pending'):
                    self.action.update(state='execution_unknown',cleanup_pending=True,executed=a.get('executed'))
    def snapshot(self):
        if self.action and self.action['state']=='proposed' and time.monotonic()>=self.deadline:
            self.action['state']='expired'
        return deepcopy(self.action)
    def record(self,event):
        exclusive(ROOT/'history'/('rollback-'+uuid4().hex+'.json'),json.dumps(dict(event=event,at=stamp(),action=self.action),ensure_ascii=False).encode())
        directory=os.open(ROOT/'history',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(directory)
        finally:os.close(directory)
        if self.store:self.store.save(dict(action=self.action,event=event))
    async def propose(self):
        from .__main__ import deployment
        from .session import diagnose
        with operation_lock():
            deployment()
            if self.snapshot() and self.action['state'] in ('proposed','executing','execution_unknown'):
                raise DemoFailure('ACTION_ALREADY_PENDING')
            bad=ready();good,checkpoint=good_checkpoint()
            if digest(bad)==digest(good):raise DemoFailure('ALREADY_GOOD')
            report,results,audit=await diagnose('Operator evidence before rollback',direct=True)
            if report.cleanup_pending or audit['cleanup_pending']:raise DemoFailure('CLEANUP_PENDING')
            if digest(ready())!=digest(bad):raise DemoFailure('CONFIG_CHANGED')
            config=results.get('check_config',{})
            if config.get('status')!='ok' or (config.get('data') or {}).get('valid') is not False:
                raise DemoFailure('NO_CONFIRMED_CONFIG_FAILURE')
            self.action=dict(action_id=uuid4().hex,tool='rollback_config',state='proposed',unit='lla-nginx-demo.service',
                bad_sha256=digest(bad),good_sha256=digest(good),checkpoint_at=checkpoint['at'],
                expires_at=(datetime.now(timezone.utc)+timedelta(seconds=TTL)).isoformat().replace('+00:00','Z'),
                diff=redacted_diff(bad,good),before=results,executed=False,cleanup_pending=False,
                risk='Chỉ instance demo cổng 8080; có thể gián đoạn HTTP. Không bảo đảm sửa mọi nguyên nhân.')
            self.deadline=time.monotonic()+TTL;self.record('proposed');return self.snapshot()
    async def rollback_config(self,action_id,confirmation):
        """Human web route calls this; no model tool exposes this entry point."""
        from .__main__ import deployment,replace_config,systemctl,wait_http
        from .session import diagnose
        with operation_lock():
            deployment();a=self.snapshot()
            if not a or a['action_id']!=action_id:raise DemoFailure('ACTION_NOT_FOUND')
            if a['state']=='expired':raise DemoFailure('APPROVAL_EXPIRED')
            if a['state']!='proposed':raise DemoFailure('ACTION_ALREADY_CONSUMED')
            if type(confirmation) is not str or confirmation!=a['action_id']:raise DemoFailure('EXACT_ACTION_ID_REQUIRED')
            good,_=good_checkpoint()
            if digest(ready())!=a['bad_sha256'] or digest(good)!=a['good_sha256']:
                self.action['state']='rejected_changed';self.record('hash_mismatch');raise DemoFailure('CONFIG_CHANGED')
            await validate_candidate(good)
            # Validation may take time. Approval/hash must still hold afterwards.
            if time.monotonic()>=self.deadline:raise DemoFailure('APPROVAL_EXPIRED')
            if digest(ready())!=a['bad_sha256'] or digest(good_checkpoint()[0])!=a['good_sha256']:
                self.action['state']='rejected_changed';self.record('hash_mismatch');raise DemoFailure('CONFIG_CHANGED')
            self.action.update(state='executing',executed=None,cleanup_pending=True)
            self.record('human_confirmed_consumed')  # Durable before side effects; no retry.
            try:
                # replace_config fsyncs a private bad backup BEFORE atomic replacement.
                replace_config(good);self.action.update(restored_sha256=digest(good),configuration_restored=True,executed=True);self.record('config_restored')
                self.action['restart_dispatches']=1;self.action['restart_may_have_run']=True
                code=await systemctl('restart')
                self.action['restart_exit_code']=code;self.action['restart_succeeded']=code==0
                if code:raise DemoFailure('RESTART_FAILED')
                await wait_http()
                report,results,audit=await diagnose('Post rollback read-only verification',direct=True)
                from agent.session_report import render_session_report
                from agent.cli.report_store import save_report
                artifact='# USER DEMO — post rollback, no AI\n\n'+render_session_report(report,results,'DIRECT CHECK + REAL LINUX MCP')
                path=save_report('rollback-'+self.action['action_id']+'.md',artifact,parent_path=ROOT)
                from .verification import recovery_passed
                passed=recovery_passed(results)
                self.action.update(state='verified' if passed and not (report.cleanup_pending or audit['cleanup_pending']) else 'verification_incomplete',
                    executed=True,after=results,cleanup_pending=report.cleanup_pending or audit['cleanup_pending'],
                    verification_scope='Config syntax + user service + marked HTTP loopback only; not general repair proof.',report=str(path))
                self.record('verification');return self.snapshot()
            except BaseException as error:
                known_failure=isinstance(error,DemoFailure) and error.code=='RESTART_FAILED'
                self.action.update(state='restart_failed' if known_failure else 'execution_unknown',executed=True if self.action.get('configuration_restored') else None,
                    error=error.code if isinstance(error,DemoFailure) else 'ROLLBACK_INTERRUPTED',
                    cleanup_pending=not isinstance(error,DemoFailure) or error.code=='CLEANUP_PENDING')
                self.record('execution_unknown')
                raise
    def reject(self,action_id):
        a=self.snapshot()
        if not a or a['action_id']!=action_id or a['state']!='proposed':raise DemoFailure('ACTION_NOT_FOUND')
        self.action['state']='rejected';self.record('human_rejected');return self.snapshot()
