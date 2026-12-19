"""Owned demo lifecycle: two unprivileged user units; never system Nginx."""
import asyncio,json,os,signal,socket,sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler,HTTPServer
from .profile import ROOT,UNIT,UNIT_FILE,DemoFailure,private_read,exclusive,digest,template
from .collect import run
BACKEND='lla-nginx-demo-backend.service'
BACKEND_FILE=UNIT_FILE.with_name(BACKEND)


def backend():
    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):self.do_GET()
        def do_GET(self):
            body=b'Linux Log Agent private demo backend\n'
            self.send_response(200);self.send_header('X-LLA-Backend','lla-nginx-demo');self.send_header('Content-Type','text/plain');self.send_header('Content-Length',str(len(body)));self.end_headers()
            if self.command!='HEAD':self.wfile.write(body)
        def log_message(self,*args):pass
    if os.geteuid()==0:raise DemoFailure('ROOT_DENIED')
    server=HTTPServer(('127.0.0.1',8081),Handler)
    try:server.serve_forever()
    finally:server.server_close()


def backend_unit():
    source=Path(__file__).resolve().parents[3]
    # systemd ExecStart syntax; paths with whitespace/quotes are rejected rather
    # than interpreted as additional argv or unit directives.
    if any(c.isspace() or c in '\\"\n\r' for c in str(source)+sys.executable):raise DemoFailure('UNSUPPORTED_INSTALL_PATH')
    return f'''[Unit]
Description=Linux Log Agent private demo backend
[Service]
Type=simple
Environment=PYTHONPATH={source}/src:{source}
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart={sys.executable} -B -m agent.user_demo.runtime backend
Restart=no
KillMode=control-group
TimeoutStopSec=5
NoNewPrivileges=true
UMask=0077
MemoryMax=96M
TasksMax=16
'''.encode()


def check_web_port(port=8766):
    """Match HTTPServer's TIME_WAIT reuse; never share an active listener."""
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        try:probe.bind(('127.0.0.1',port))
        except OSError:raise DemoFailure('WEB_PORT_BUSY') from None


async def backend_ctl(operation):
    if operation not in ('start','stop','restart'):raise DemoFailure('OPERATION_DENIED')
    return (await run(('/usr/bin/systemctl','--user','--no-pager','--no-ask-password',operation,BACKEND),seconds=12))[0]


async def backend_ready():
    """Read-only readiness, not a second start or an ownership claim by port."""
    until=asyncio.get_running_loop().time()+3
    while True:
        code,out,_=await run(('/usr/bin/systemctl','--user','show','--property=ActiveState,SubState,MainPID',BACKEND))
        values=dict(line.split('=',1) for line in out.decode('ascii').splitlines() if '=' in line)
        pid=values.get('MainPID','0')
        if code or not pid.isdecimal() or values.get('ActiveState')=='failed':raise DemoFailure('BACKEND_NOT_OWNED_READY')
        writer=None
        try:
            proc=Path('/proc')/pid
            argv=(proc/'cmdline').read_bytes().split(b'\0')
            if proc.stat().st_uid!=os.geteuid():raise DemoFailure('BACKEND_OWNER_MISMATCH')
            # Type=simple reports active before exec/import has completed. Poll
            # this same owned PID; do not dispatch another start.
            if b'agent.user_demo.runtime' not in argv or b'backend' not in argv:raise BlockingIOError('backend exec pending')
            async with asyncio.timeout(.5):
                reader,writer=await asyncio.open_connection('127.0.0.1',8081,limit=4096)
                writer.write(b'HEAD / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n');await writer.drain()
                head=await reader.readuntil(b'\r\n\r\n')
            if b'X-LLA-Backend: lla-nginx-demo\r\n' in head:return
        except (OSError,TimeoutError,asyncio.IncompleteReadError,asyncio.LimitOverrunError):pass
        finally:
            if writer:writer.close();await writer.wait_closed()
        if asyncio.get_running_loop().time()>=until:raise DemoFailure('BACKEND_NOT_READY')
        await asyncio.sleep(.1)


def install_units():
    """Explicit operator-owned rebind, with immutable private backups first."""
    from .__main__ import unit_text,preserve
    if BACKEND_FILE.exists():
        record=json.loads(private_read(ROOT/'deployment.json'))
        if record.get('backend_sha256')!=digest(private_read(BACKEND_FILE)):raise DemoFailure('BACKEND_UNIT_CHANGED')
    for target,value in ((UNIT_FILE,unit_text()),(BACKEND_FILE,backend_unit())):
        if target.exists():
            old=private_read(target)
            if old==value:continue
            preserve(old,'before-unit-rebind')
            pending=ROOT/'run'/('unit-'+__import__('uuid').uuid4().hex)
            exclusive(pending,value);os.replace(pending,target)
        else:exclusive(target,value)
    value=dict(version=1,unit=UNIT,unit_sha256=digest(private_read(UNIT_FILE)),backend_sha256=digest(private_read(BACKEND_FILE)))
    path=ROOT/'deployment.json'
    if path.exists():preserve(private_read(path),'before-deployment-rebind')
    temp=ROOT/'run'/('deployment-'+__import__('uuid').uuid4().hex)
    exclusive(temp,json.dumps(value).encode());os.replace(temp,path)


async def reset():
    from .__main__ import systemctl,replace_config,wait_http,checkpoint
    if await systemctl('stop'):raise DemoFailure('STOP_FAILED')
    if await backend_ctl('stop'):raise DemoFailure('BACKEND_STOP_FAILED')
    replace_config(template());await systemctl('reset-failed')
    if await backend_ctl('start'):raise DemoFailure('BACKEND_START_FAILED')
    await backend_ready()
    if await systemctl('start'):raise DemoFailure('DEMO_START_FAILED')
    await wait_http();await checkpoint()
    path=ROOT/'logs/error.log'
    info=path.stat()
    target=ROOT/'run/log-window.json';pending=ROOT/'run'/('window-'+__import__('uuid').uuid4().hex)
    exclusive(pending,json.dumps(dict(inode=info.st_ino,offset=info.st_size)).encode());os.replace(pending,target)
    from .state_store import retire_after_operator_reset
    retire_after_operator_reset()


async def prepare():
    from .__main__ import deployment,systemctl,setup
    if not ROOT.exists():
        # Setup's old standalone template requires backend before its HTTP gate.
        ROOT.mkdir(mode=0o700,parents=True)
        for name in ('conf','logs','run','history'):(ROOT/name).mkdir(mode=0o700)
        from .profile import CONFIG
        exclusive(CONFIG,template());UNIT_FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    else:deployment()
    install_units()
    if await systemctl('daemon-reload'):raise DemoFailure('DAEMON_RELOAD_FAILED')
    await reset()


def preflight(*,require_good=True):
    from importlib.metadata import version
    from .__main__ import deployment
    from .model import config,PROFILES,_request
    from .profile import ready
    from .collect import service,http
    if sys.version_info[:2]!=(3,12) or version('mcp')!='2.3.0':raise DemoFailure('PINNED_RUNTIME_REQUIRED')
    deployment()
    from .__main__ import unit_text
    if digest(private_read(UNIT_FILE))!=digest(unit_text()) or digest(private_read(BACKEND_FILE))!=digest(backend_unit()):
        raise DemoFailure('CHECKOUT_NOT_PREPARED')
    for path in ('/usr/bin/systemctl','/usr/bin/journalctl','/usr/sbin/nginx','/usr/bin/bwrap'):
        if not os.access(path,os.X_OK):raise DemoFailure('MISSING_EXECUTABLE')
    # Existing faults/history aren't silently reset by startup.
    from .rollback import good_checkpoint
    try:good,_=good_checkpoint()
    except DemoFailure as error:
        if require_good or error.code!='NO_VALIDATED_GOOD_CONFIG':raise
        good=None
    matches=good is not None and digest(ready())==digest(good)
    if require_good and not matches:raise DemoFailure('CONFIG_NOT_GOOD_USE_RESET_EXPLICITLY')
    c=config()
    try:
        tag=next((m for m in _request('/api/tags').get('models',[]) if m.get('name')==c.model),None)
        model_ready=bool(tag and tag.get('digest')==PROFILES[c.model])
    except Exception:model_ready=False
    return dict(python=sys.version.split()[0],mcp=version('mcp'),model_ready=model_ready,model=c.model,target=UNIT,http='127.0.0.1:8080',backend='127.0.0.1:8081',web='127.0.0.1:8766',checkpoint_available=good is not None,configuration_matches_checkpoint=matches)


if __name__=='__main__':
    if sys.argv[1:]==['backend']:backend()
    else:raise SystemExit(2)


def web_identity():
    """Linux PID + starttime + boot identity prevents stale PID reuse."""
    raw=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()
    return dict(pid=os.getpid(),start_ticks=raw[19],boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),source=str(Path(__file__).resolve().parents[3]))


def stop_web():
    path=ROOT/'run/web-owner.json'
    try:record=json.loads(private_read(path))
    except FileNotFoundError:return
    pid=record.get('pid')
    if type(pid) is not int or pid<=1 or pid==os.getpid():raise DemoFailure('WEB_OWNER_INVALID')
    proc=Path('/proc')/str(pid)
    try:
        ticks=(proc/'stat').read_text().rsplit(')',1)[1].split()[19]
        argv=(proc/'cmdline').read_bytes().split(b'\0')
        module_entry=any(argv[i]==b'-m' and argv[i+1]==b'agent.application' for i in range(len(argv)-1))
        known_entry=module_entry or any(b'user_demo' in v or v.endswith(b'/scripts/demo') for v in argv)
        if (ticks!=record['start_ticks'] or record['boot_id']!=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                or (proc.stat().st_uid!=os.geteuid()) or not known_entry):
            raise DemoFailure('WEB_OWNER_MISMATCH')
    except FileNotFoundError:return
    os.kill(pid,signal.SIGTERM)
    import time
    until=time.monotonic()+25
    while proc.exists() and time.monotonic()<until:
        try:
            stat_text=(proc/'stat').read_text().rsplit(')',1)[1].split()
            if stat_text[0]=='Z':return
        except FileNotFoundError:return
        time.sleep(.1)
    if proc.exists():raise DemoFailure('WEB_CLEANUP_PENDING')
