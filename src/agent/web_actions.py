"""Web action workspace: open trusted TTY; read validated VM receipts.

No HTTP approval/execute/grant endpoint, no confirmation bytes and no model input.
Human-only terminal keeps the existing VM controller's two fresh confirmations.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
from types import SimpleNamespace

from agent.cli.lab_demo import configuration
from agent.cli.lab_read import ssh
from agent.llm.async_adapter import _decode
from agent.llm.redaction import _clean
from agent.runtime import runtime_root
from src.mcp_server.process_cleanup import finish_process
from src.mcp_server.service_status import read_bounded, CollectionFailure

ID = re.compile(r'[0-9a-f]{32}\Z')
ENVIRONMENT = 'linux-log-lab-hien'
PYTHON = '/opt/linux-log-agent/runtime/bin/python'
SAFE = {'CALLER_DENIED','CONFIRMATION_REQUIRED','EXPIRED','EXECUTION_DISABLED','EXECUTION_UNKNOWN',
        'STATE_FINAL','REQUEST_DENIED','PROPOSAL_DENIED','INVALID_RESPONSE','TIMEOUT',
        'DISCONNECTED','CLEANUP_PENDING','INVALID_BASELINE','INVALID_VERIFICATION','UNKNOWN_ACTION'}


class ActionError(Exception):
    def __init__(self, code): self.code=code;super().__init__(code)


def identifier(value):
    if type(value) is not str or ID.fullmatch(value) is None:raise ActionError('INVALID_ACTION_ID')
    return value


def remote_command(root, operation, action_id, *, session_id=None):
    identifier(action_id)
    if operation not in ('status','execution-status','verify'):raise ActionError('OPERATION_DENIED')
    account='mcp-log-reader' if operation=='verify' else 'lla-operator'
    argv=['sudo','-n','/usr/sbin/runuser','-u',account,'--','/usr/bin/env','-C','/',PYTHON,
          '-I','-B','-m','control_plane.command',operation,action_id]
    if operation=='verify': argv += ['--session',identifier(session_id)]
    # Only fixed application tokens and validated opaque IDs cross SSH's command string.
    return (*ssh(root), shlex.join(argv))


async def exchange(argv):
    """Bounded read/verification subprocess with the existing cleanup owner."""
    spawn=asyncio.create_task(asyncio.create_subprocess_exec(*argv,stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,cwd='/',
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'}))
    process=None;readers=[]
    try:
        try:
            async with asyncio.timeout(35):
                process=await asyncio.shield(spawn)
                readers=[asyncio.create_task(read_bounded(process.stdout,65536)),
                         asyncio.create_task(read_bounded(process.stderr,4096))]
                out,err,code=await asyncio.gather(*readers,process.wait())
            if code:
                error=err.decode('ascii',errors='ignore').strip()
                raise ActionError(error if error in SAFE else 'VM_REQUEST_FAILED')
            result=_decode(out)
            if _clean(json.dumps(result,ensure_ascii=False))!=json.dumps(result,ensure_ascii=False):
                raise ActionError('DATA_POLICY')
            return result
        except TimeoutError:raise ActionError('TIMEOUT') from None
        except CollectionFailure:raise ActionError('OUTPUT_LIMIT') from None
    finally:await finish_process(spawn,process,readers)


def approval(value, action_id):
    if (type(value) is not dict or set(value)!={'action_id','state','executed','meaning'}
            or value['action_id']!=action_id or value['state'] not in ('pending','approved','denied','expired')
            or value['executed'] is not None):raise ActionError('INVALID_RESPONSE')
    return {k:value[k] for k in ('action_id','state','executed')}


def execution(value, action_id):
    try:
        from control_plane.command import validate_attempt
        if value['action_id']!=action_id or value['environment_id']!=ENVIRONMENT:raise ValueError()
        for key in ('session_id','trace_id'):identifier(value[key])
        view=SimpleNamespace(**{k:value[k] for k in ('action_id','session_id','trace_id','environment_id')})
        validate_attempt(value,view)
        return deepcopy(value)
    except Exception:raise ActionError('INVALID_RESPONSE') from None


def verification(value, attempt):
    try:
        if set(value)!={'action_id','session_id','trace_id','job_outcome','executed','verification_status',
            'check_result','repair_verified','cleanup_pending','report','evidence_ids','baseline_evidence_refs'}:raise ValueError()
        if (any(value[k]!=attempt[k] for k in ('action_id','session_id','trace_id','executed'))
                or value['job_outcome']!=attempt['outcome'] or value['verification_status'] not in ('ok','partial','error')
                or value['check_result'] not in ('pass','fail','unknown') or value['repair_verified'] is not False
                or value['cleanup_pending'] is not False
                or not re.fullmatch(r'reports/verification-[0-9a-f]{32}\.md',value['report'])):raise ValueError()
        for key in ('evidence_ids','baseline_evidence_refs'):
            refs=value[key]
            if (type(refs) is not list or len(refs)>64 or len(set(refs))!=len(refs)
                    or any(type(ref) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',ref) for ref in refs)):raise ValueError()
        if set(value['evidence_ids']) & set(value['baseline_evidence_refs']):raise ValueError()
        # The controller's summary is not a full canonical ledger or proof of repair.
        return deepcopy(value)
    except Exception:raise ActionError('INVALID_RESPONSE') from None


class ActionWorkspace:
    def __init__(self, *, launch=subprocess.Popen, request=exchange, configure=configuration):
        self.launch,self.request,self.configure=launch,request,configure
        self.lock=threading.RLock();self.terminal=None;self.worker=None;self.closed=False
        self.verified=set();self.state={'phase':'idle','environment':ENVIRONMENT,'approval':None,
            'execution':None,'verification':None,'error':None,'cleanup_pending':False}
    @property
    def busy(self):return self.worker is not None and self.worker.is_alive()
    @property
    def terminal_open(self):return self.terminal is not None and self.terminal.poll() is None
    def open_terminal(self):
        with self.lock:
            if self.closed or self.busy or self.terminal_open:raise ActionError('ACTION_BUSY')
            try:
                self.configure()  # Pinned owner/source/SSH/VM, no boot or mutation.
                if not Path('/usr/bin/ptyxis').is_file():raise ActionError('TERMINAL_UNAVAILABLE')
                if self.terminal is not None:self.terminal.wait()
                root=runtime_root()
                env={k:v for k,v in os.environ.items() if k in {'HOME','USER','LOGNAME','LANG','LC_ALL',
                    'DISPLAY','WAYLAND_DISPLAY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','SHELL'}}
                env.update(PATH='/usr/bin:/bin',PYTHONPATH=str(root/'src')+':'+str(root),PYTHONDONTWRITEBYTECODE='1')
                argv=['/usr/bin/ptyxis','--standalone','--title=Linux Log Agent — VM action',
                      '--',sys.executable,'-B','-m','agent.read_only','action','demo']
                self.terminal=self.launch(argv,cwd=str(root),env=env,stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                self.state.update(phase='human_terminal',error=None)
            except ActionError:raise
            except (OSError,ValueError):raise ActionError('VM_NOT_CONFIGURED') from None
    def start(self, operation, action_id):
        identifier(action_id)
        if operation not in ('refresh','verify'):raise ActionError('OPERATION_DENIED')
        with self.lock:
            if self.closed or self.busy:raise ActionError('ACTION_BUSY')
            attempt=self.state['execution']
            if operation=='verify':
                if (attempt is None or attempt['action_id']!=action_id or attempt['outcome'] not in ('succeeded','failed')
                        or attempt['cleanup_pending'] or self.state['approval']['state']!='approved'):
                    raise ActionError('RESULT_REQUIRED')
                if action_id in self.verified:raise ActionError('VERIFICATION_ALREADY_REQUESTED')
                self.verified.add(action_id)  # No resend even if response is lost.
            if operation=='refresh' and (attempt is None or attempt['action_id']!=action_id):
                self.state.update(approval=None,execution=None,verification=None)
            self.state.update(phase='reading',requested_action_id=action_id,error=None,cleanup_pending=True)
            self.worker=threading.Thread(target=self._work,args=(operation,action_id,deepcopy(attempt)),
                                         name='lla-vm-action-receipt',daemon=False)
            self.worker.start()
    def _work(self, operation, action_id, attempt):
        async def run():
            root=self.configure()
            if not (root/'monitor.sock').exists():raise ActionError('VM_OFF')
            if operation=='refresh':
                a=approval(await self.request(remote_command(root,'status',action_id)),action_id)
                e=execution(await self.request(remote_command(root,'execution-status',action_id)),action_id)
                return a,e,None
            value=await self.request(remote_command(root,'verify',action_id,session_id=attempt['session_id']))
            return None,None,verification(value,attempt)
        try:
            a,e,v=asyncio.run(run())
            with self.lock:
                if operation=='refresh':
                    old=self.state.get('execution');self.state.update(approval=a,execution=e)
                    if old is None or old['action_id']!=e['action_id']:self.state['verification']=None
                else:self.state['verification']=v
                from agent.incidents import now
                self.state.update(phase='observed',observed_at=now(),cleanup_pending=False)
        except BaseException as err:
            with self.lock:self.state.update(phase='error',error=err.code if isinstance(err,ActionError) else 'VM_REQUEST_FAILED',cleanup_pending=False)
    def snapshot(self):
        with self.lock:
            value=deepcopy(self.state);value['terminal_open']=self.terminal_open
            value['busy']=self.busy
            # Closing a terminal says nothing about the systemd job result.
            return value
    def report(self):
        state=self.snapshot()
        if state['execution'] is None:raise ActionError('RESULT_REQUIRED')
        return '# VM action observation — nginx.service\n\n'+(
            'Environment: linux-log-lab-hien; not the laptop.\n\n'
            'Approval, execution and verification are separate. No verified-repair claim.\n'
            'Source: fixed SSH host + role-checked controller. Verification below is a summary; '
            'full canonical verification report remains at the reader report path.\n\n```json\n')+json.dumps(
                {k:state[k] for k in ('environment','approval','execution','verification','error')},ensure_ascii=False,indent=2)+'\n```\n'
    def close(self):
        with self.lock:self.closed=True;worker=self.worker;terminal=self.terminal
        if worker is not None:worker.join()
        if terminal is not None:
            # Never kill the human/SSH/VM owner in the middle of a privileged job.
            while terminal.poll() is None:
                try:terminal.wait(timeout=1)
                except (subprocess.TimeoutExpired,KeyboardInterrupt):pass
            terminal.wait()
