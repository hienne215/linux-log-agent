"""Explicit VM read target. Local AI, pinned SSH stdio, unprivileged collectors.

No arbitrary host, command, URL, model, approval or restart can enter this path.
The host retains a VM owner only when this session started it. Existing owners
are not stopped. MCP lifetime is still owned by StdioMCPClient, not this class.
"""
from pathlib import Path
import signal,subprocess,sys,tempfile,time
from agent.cli.lab_demo import configuration
from agent.mcp_client import StdioConfig

TOOLS=frozenset(('service_status','disk_usage','list_failed_units','listening_ports',
    'query_journal','search_log','detect_anomaly','verify_fix','memory_oom_events','failed_logins','check_config'))
VM_LABEL='linux-log-lab-hien (VM, không phải laptop)'


def ssh(root):
    return ('/usr/bin/ssh','-F','/dev/null','-T','-i',str(root/'operator_key'),
        '-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','ConnectTimeout=3',
        '-o','StrictHostKeyChecking=yes','-o','HostKeyAlias=linux-log-lab-hien',
        '-o','UserKnownHostsFile='+str(root/'known_hosts'),'-o','ClearAllForwardings=yes',
        '-p','22222','lab-admin@127.0.0.1')


def stdio(tool):
    if tool not in TOOLS:raise ValueError('READ_ONLY_TOOL_REQUIRED')
    root=configuration()
    # Every token is an application constant except the enumerated tool name.
    # Business arguments travel as canonical JSON over SDK stdio, never a shell.
    remote=('sudo -n /usr/sbin/runuser -u mcp-log-reader -- /usr/bin/env -C / '
        '/opt/linux-log-agent/runtime/bin/python -I -B -m agent.cli.lab_server '+tool)
    command,*args=ssh(root)
    return StdioConfig(command,tuple(args)+(remote,),frozenset({tool}),request_timeout=15)


class LabReadSession:
    def __init__(self):self.root=None;self.owner=None;self.folder=None

    def open(self):
        if self.root is not None:return
        root=configuration()
        self.folder=Path(tempfile.mkdtemp(prefix='lla-read-session-'))
        try:
            if not (root/'monitor.sock').exists():
                print('Đang mở VM kiểm tra chỉ đọc; AI vẫn chạy trên laptop.',flush=True)
                with (self.folder/'owner.log').open('w') as log:
                    self.owner=subprocess.Popen([sys.executable,'-B',str(root/'lab.py'),'start'],
                        stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
            deadline=time.monotonic()+240
            while True:
                if self.owner is not None and self.owner.poll() is not None:raise RuntimeError('VM_UNAVAILABLE')
                probe=subprocess.run((*ssh(root),'true'),stdin=subprocess.DEVNULL,capture_output=True,timeout=8)
                if probe.returncode==0:break
                if time.monotonic()>=deadline:raise RuntimeError('VM_UNAVAILABLE')
                time.sleep(2)
            # Pin the guest identity and installed reader gate without starting
            # a collector or giving the Agent the operator/helper identity.
            check=('sudo -n /usr/sbin/runuser -u mcp-log-reader -- /usr/bin/env -C / '
                '/opt/linux-log-agent/runtime/bin/python -I -B -m agent.cli.lab_server --preflight')
            result=subprocess.run((*ssh(root),check),stdin=subprocess.DEVNULL,capture_output=True,timeout=15)
            if result.returncode!=0 or result.stdout.strip()!=b'VM_READER_READY':raise RuntimeError('VM_READER_UNAVAILABLE')
            self.root=root
        except BaseException:
            self.close();raise

    def close(self):
        owner=self.owner
        self.root=None
        if owner is not None:
            if owner.poll() is None:
                owner.send_signal(signal.SIGINT)
                while owner.poll() is None:
                    try:owner.wait(timeout=5)
                    except (subprocess.TimeoutExpired,KeyboardInterrupt):pass
            self.owner=None
