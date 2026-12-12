"""Open the existing private VM action UI; never send approval or restart input."""
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time

CONFIG=Path.home()/'.config/linux-log-agent/lab.json'


def configuration():
    fd=os.open(CONFIG,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (info.st_uid!=os.geteuid() or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>2048):raise ValueError()
        value=json.loads(os.read(fd,2049))
    finally:os.close(fd)
    if type(value) is not dict or set(value)!={'lab_root','launcher_sha256'}:raise ValueError()
    root=Path(value['lab_root'])
    if not root.is_absolute() or root.resolve()!=root or root.stat().st_uid!=os.geteuid():raise ValueError()
    launcher=root/'lab.py'
    if hashlib.sha256(launcher.read_bytes()).hexdigest()!=value['launcher_sha256']:raise ValueError()
    for name in ('operator_key','known_hosts','images/lab.qcow2'):
        p=root/name
        if p.is_symlink() or not p.is_file() or p.stat().st_uid!=os.geteuid():raise ValueError()
    return root


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('Demo hành động cần terminal tương tác trực tiếp.',file=sys.stderr);return 2
    try:root=configuration()
    except (OSError,ValueError,TypeError):
        print('VM demo chưa được cấu hình/xác minh cho tài khoản này.',file=sys.stderr);return 2
    ssh=['ssh','-F','/dev/null','-i',str(root/'operator_key'),'-o','IdentitiesOnly=yes',
         '-o','BatchMode=yes','-o','ConnectTimeout=3','-o','StrictHostKeyChecking=yes',
         '-o','HostKeyAlias=linux-log-lab-hien','-o','UserKnownHostsFile='+str(root/'known_hosts'),
         '-p','22222','lab-admin@127.0.0.1']
    owner=None
    folder=Path(tempfile.mkdtemp(prefix='lla-demo-session-'))
    try:
        if not (root/'monitor.sock').exists():
            print('Đang bật VM demo đã có; không cài lại môi trường.',flush=True)
            with (folder/'vm-owner.log').open('w') as log:
                owner=subprocess.Popen([sys.executable,'-B',str(root/'lab.py'),'start'],
                    stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
        deadline=time.monotonic()+240
        while True:
            if owner is not None and owner.poll() is not None:raise RuntimeError('VM_START_FAILED')
            probe=subprocess.run(ssh+['true'],stdin=subprocess.DEVNULL,capture_output=True,timeout=8)
            if probe.returncode==0:break
            if time.monotonic()>=deadline:raise RuntimeError('VM_NOT_READY')
            time.sleep(2)
        print('VM linux-log-lab-hien. Hai xác nhận do bạn tự nhập; không restart laptop.',flush=True)
        # Fixed command, real TTY. Never pass input=, pipe a confirmation or use
        # model/question text in the remote command or process configuration.
        return subprocess.run(ssh+['-tt','sudo -n /opt/linux-log-agent/runtime/bin/python -I -B -m control_plane.demo']).returncode
    except (OSError,RuntimeError,subprocess.SubprocessError,KeyboardInterrupt):
        print('Phiên demo đã dừng; không tự gửi lại hành động. Log VM: '+str(folder),file=sys.stderr)
        return 1
    finally:
        if owner is not None and owner.poll() is None:
            print('Đang đóng VM do phiên này mở; chờ cleanup.',flush=True)
            owner.send_signal(signal.SIGINT)  # Its existing owner joins QEMU.
            while owner.poll() is None:
                try:owner.wait(timeout=5)
                except (subprocess.TimeoutExpired,KeyboardInterrupt):pass
