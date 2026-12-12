"""Operator/test-only faults for the private demo. Never imported by model tools."""
from .profile import ROOT,template,DemoFailure


def cases():
    good=template();lines=good.decode().splitlines()
    def line(needle):return next(i+1 for i,s in enumerate(lines) if needle in s)
    return [
        ('missing_semicolon',b'worker_processes 1;',b'worker_processes 1',2),
        ('unknown_directive',b'worker_connections 64;',b'worker_connectionz 64;',4),
        ('invalid_port',b'127.0.0.1:8080;',b'127.0.0.1:99999;',line('listen ')),
        ('missing_file',b'http {',('include '+str(ROOT/'conf/not-present.conf')+';\nhttp {').encode(),5),
        ('missing_brace',b'    }\n}\n',b'    }\n',len(lines)),
        ('duplicate_listen',b'listen 127.0.0.1:8080;',b'listen 127.0.0.1:8080; listen 127.0.0.1:8080;',line('listen ')),
        ('invalid_log_level',b'error.log notice;',b'error.log invalid_level;',2),
        ('invalid_worker_count',b'worker_connections 64;',b'worker_connections -1;',4),
        ('invalid_processes',b'worker_processes 1;',b'worker_processes wrong;',1),
    ]


def bytes_for(name):
    for key,old,new,expected in cases():
        if key==name:
            good=template()
            if good.count(old)!=1:raise DemoFailure('FAULT_TEMPLATE_CHANGED')
            return good.replace(old,new,1),expected
    raise DemoFailure('UNKNOWN_DEMO_FAULT')


async def break_config(name='invalid_processes'):
    from .__main__ import replace_config,systemctl
    data,_=bytes_for(name);replace_config(data)
    return await systemctl('restart')  # Exactly one operator restart, no retry.
