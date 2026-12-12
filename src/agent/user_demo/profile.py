"""Fixed user-instance deployment and private files. No model-owned paths/argv."""
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

UNIT = 'lla-nginx-demo.service'
PORT = 8080
ROOT = Path.home()/'.local/state/linux-log-agent/user-demo'
CONFIG = ROOT/'conf/nginx.conf'
UNIT_FILE = Path.home()/'.config/systemd/user'/UNIT
MAX_CONFIG = 16384


class DemoFailure(Exception):
    def __init__(self, code): self.code=code;super().__init__(code)


def digest(data): return hashlib.sha256(data).hexdigest()


def private_read(path, cap=MAX_CONFIG):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>cap):
            raise DemoFailure('UNSAFE_FILE')
        out=os.read(fd,cap+1)
        if len(out)>cap:raise DemoFailure('OUTPUT_LIMIT')
        return out
    finally:os.close(fd)


def exclusive(path, data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb',closefd=False) as stream:
            stream.write(data);stream.flush();os.fsync(fd)
    finally:os.close(fd)


def ready(root=ROOT):
    # No symlink parent can redirect the fixed application store.
    for path in (root,*root.parents):
        info=path.lstat()
        if not stat.S_ISDIR(info.st_mode):raise DemoFailure('UNSAFE_DIRECTORY')
    for path in (root,*(root/name for name in ('conf','logs','run','history'))):
        info=path.lstat()
        if info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700:
            raise DemoFailure('UNSAFE_DIRECTORY')
    return private_read(root/'conf/nginx.conf')


def template(root=ROOT):
    return (f'''worker_processes 1;
error_log {root}/logs/error.log notice;
pid {root}/run/nginx.pid;
events {{ worker_connections 64; }}
http {{
    access_log off;
    client_body_temp_path {root}/run/client;
    proxy_temp_path {root}/run/proxy;
    fastcgi_temp_path {root}/run/fastcgi;
    uwsgi_temp_path {root}/run/uwsgi;
    scgi_temp_path {root}/run/scgi;
    server {{
        listen 127.0.0.1:8080;
        server_name localhost;
        add_header X-LLA-Instance lla-nginx-demo always;
        location / {{ proxy_pass http://127.0.0.1:8081; }}
        location /files/ {{ root {root}/conf; }}
    }}
}}
''').encode()


def allowed(data, root=ROOT):
    """Safety admission, not a syntax validator. nginx -t decides syntax.

    Deliberately not a general Nginx configuration editor: external files,
    dynamic code, outbound proxying and non-loopback listeners are forbidden.
    Ordinary syntax mistakes are not classified using a known demo fault.
    """
    text=data.decode('utf-8')
    if len(data)>MAX_CONFIG or '\x00' in text:raise DemoFailure('CONFIG_LIMIT')
    # Quoted strings/comments are kept separate from directive positions.
    tokens=re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|#[^\n]*|[{};]|[^\s{};]+',text)
    start=True;directive=[]
    paths={'pid':str(root/'run/nginx.pid'),'error_log':str(root/'logs/error.log'),
        **{k+'_temp_path':str(root/'run'/v) for k,v in
           [('client_body','client'),('proxy','proxy'),('fastcgi','fastcgi'),('uwsgi','uwsgi'),('scgi','scgi')]}}
    for token in tokens+[';']:
        if token.startswith('#'):continue
        if token in (';','{','}'):
            if directive:
                name=directive[0];args=directive[1:]
                forbidden=('load_module','user','alias','ssl_certificate','ssl_certificate_key',
                    'fastcgi_pass','uwsgi_pass','scgi_pass','memcached_pass','resolver','perl','env')
                if name in forbidden or 'lua' in name:raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='listen' and args!=['127.0.0.1:8080']:
                    # An invalid numeric port is safe to diagnose; valid alternate
                    # listeners are forbidden. nginx -t (isolated network) rejects it.
                    if len(args)!=1 or not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,8}',args[0]) or 0<int(args[0].split(':')[-1])<=65535:raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='proxy_pass' and args!=['http://127.0.0.1:8081']:raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='root' and args!=[str(root/'conf')]:raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='include':
                    if len(args)!=1:raise DemoFailure('CONFIG_SCOPE_DENIED')
                    candidate=Path(args[0])
                    if candidate.parent!=root/'conf' or not re.fullmatch(r'[a-zA-Z0-9_-]+\.conf',candidate.name) or candidate.exists() or candidate.is_symlink():raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='auth_basic_user_file' and args!=[str(root/'conf/missing-users')]:raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name in paths and (not args or args[0].strip('"\'')!=paths[name]):
                    raise DemoFailure('CONFIG_SCOPE_DENIED')
                if name=='access_log' and args!=['off']:raise DemoFailure('CONFIG_SCOPE_DENIED')
                # Arbitrary file paths in other directives are not admitted.
                if any(('/' in a and a.strip('"\'') not in {*paths.values(),str(root/'conf'),str(root/'conf/missing-users'),'http://127.0.0.1:8081'} and a not in ('/','/files/') and not (name=='include' and a in args)) for a in args):
                    raise DemoFailure('CONFIG_SCOPE_DENIED')
            directive=[]
        else:directive.append(token)
    return text


def sandbox(*, test=False, root=ROOT):
    # No network namespace: the explicitly loopback-bound service must be reachable.
    # PID namespace + hidden home/run + read-only host prevent config side effects
    # outside the private logs/run mounts. Same UID is still not a security boundary.
    args=['/usr/bin/bwrap','--unshare-pid','--new-session','--die-with-parent',
        '--ro-bind','/','/','--tmpfs','/home','--tmpfs','/run','--tmpfs','/tmp',
        '--proc','/proc','--dev','/dev']
    if test:args.insert(1,'--unshare-net')
    for path in reversed(root.parents):
        if str(path) not in ('/','/home'):args+=['--dir',str(path)]
    args+=['--dir',str(root),'--ro-bind',str(root/'conf'),str(root/'conf'),
           '--bind',str(root/'logs'),str(root/'logs'),'--bind',str(root/'run'),str(root/'run'),
           '--chdir',str(root),'--','/usr/sbin/nginx','-p',str(root)+'/',
           '-c',str(root/'conf/nginx.conf')]
    return tuple(args+(['-t','-e','stderr'] if test else ['-g','daemon off;','-e','stderr']))


def serve():
    try:
        if os.geteuid()==0:raise DemoFailure('ROOT_DENIED')
        if sys.argv[1:] not in ([],['--test']):raise DemoFailure('INVALID_OPERATION')
        allowed(ready())
        if sys.argv[1:]==['--test']:
            # Relay actual bounded/redacted nginx -t stderr from the stable
            # service parent. A fast PID-namespace child may exit before journal
            # credentials are attributed. Do not manufacture or retry a check.
            import asyncio
            from .collect import config
            data,_=asyncio.run(config())
            print(data['message'],file=sys.stderr,flush=True)
            return 0 if data['valid'] else 1
        os.execve('/usr/bin/bwrap',sandbox(test=sys.argv[1:]==['--test']),{'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
    except Exception:
        print('USER_DEMO_START_DENIED',file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(serve())
