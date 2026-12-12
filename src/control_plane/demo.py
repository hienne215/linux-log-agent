"""Human-driven reusable lab session. VM root only, no AI or automatic restart.

Temporary write opt-in lasts for this terminal session (maximum two hours).
Each operation still uses the real role-checked controller and fresh human TTY.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

from .approval import ApprovalError
from .runtime import CONFIG,deployment

PY='/opt/linux-log-agent/runtime/bin/python'
OVERLAY=Path('/run/linux-log-agent/demo-write.json')
TIMER='lla-demo-close'
ID=re.compile('[0-9a-f]{32}')


def run(*argv,**kwargs):
    return subprocess.run(list(argv),check=True,timeout=kwargs.pop('timeout',90),**kwargs)


def close_gate():
    deployment()  # Recheck root-owned policy, exact VM, roles and key metadata.
    if os.geteuid()!=0:raise ApprovalError('CALLER_DENIED')
    for unit in ('lla-approval','lla-helper'):
        run('/usr/bin/systemctl','stop',unit,capture_output=True)
    if subprocess.run(['/usr/bin/mountpoint','-q',str(CONFIG)],capture_output=True).returncode==0:
        if (not OVERLAY.exists() or (CONFIG.stat().st_dev,CONFIG.stat().st_ino)!=(OVERLAY.stat().st_dev,OVERLAY.stat().st_ino)):
            raise ApprovalError('INVALID_DEPLOYMENT')
        run('/usr/bin/umount',str(CONFIG),capture_output=True)
    if deployment()[3]:raise ApprovalError('INVALID_DEPLOYMENT')
    if OVERLAY.exists():OVERLAY.unlink()  # This session owns this fixed overlay only.



def retire_close_timer():
    """Retire an old OFF-gate deadline while the caller holds demo-owner.lock.

    Never stop an active cleanup owner or disable the current session's timer.
    enable_gate checks the deployment is OFF before calling this helper.
    """
    if os.geteuid()!=0 or deployment()[3]:raise ApprovalError('INVALID_DEPLOYMENT')
    def state(prop,unit):
        result=subprocess.run(['/usr/bin/systemctl','show','--property='+prop,'--value',unit],
            capture_output=True,timeout=10)
        if result.returncode!=0:raise ApprovalError('BUSY')
        return result.stdout.strip()
    if state('ActiveState',TIMER+'.service') not in (b'inactive',b'failed'):
        raise ApprovalError('BUSY')
    load=state('LoadState',TIMER+'.timer')
    if load==b'loaded':
        run('/usr/bin/systemctl','stop',TIMER+'.timer',capture_output=True)
    elif load!=b'not-found':raise ApprovalError('BUSY')
    # A timer might have fired during the first observation. Leave that owner
    # alone, keep the gate OFF, and ask the user to wait rather than reopen it.
    if state('ActiveState',TIMER+'.service') not in (b'inactive',b'failed'):
        raise ApprovalError('BUSY')


def enable_gate():
    identities,policy,key,enabled=deployment()
    if os.geteuid()!=0 or enabled:raise ApprovalError('INVALID_DEPLOYMENT')
    # Boot may start the control services with the persistent write gate OFF.
    # Join these owners before starting a fresh opt-in generation; never reset
    # their databases or infer that an unknown operation has completed.
    run('/usr/bin/systemctl','stop','lla-approval','lla-helper',capture_output=True)
    for unit in ('lla-approval','lla-helper'):
        if subprocess.run(['/usr/bin/systemctl','is-active','--quiet',unit],capture_output=True).returncode==0:
            raise ApprovalError('BUSY')
    for name in ('proposal','control','helper'):
        if Path('/run/linux-log-agent',name,'service.sock').exists():raise ApprovalError('BUSY')
    retire_close_timer()
    if deployment()[3]:raise ApprovalError('INVALID_DEPLOYMENT')
    fd=os.open(OVERLAY,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
    try:
        os.fchown(fd,0,identities['approval'].pw_gid);os.fchmod(fd,0o640)
        os.write(fd,json.dumps(dict(environment_id=policy.environment_id,policy_version=policy.version,write_enabled=True)).encode())
        os.fsync(fd)
    finally:os.close(fd)
    timer_created=False
    try:
        run('/usr/bin/mount','--bind',str(OVERLAY),str(CONFIG),capture_output=True)
        run('/usr/bin/mount','-o','remount,bind,ro',str(CONFIG),capture_output=True)
        run('/usr/bin/systemd-run','--quiet','--unit='+TIMER,'--collect','--on-active=2h',
            PY,'-I','-B','-m','control_plane.demo','--close',capture_output=True)
        timer_created=True
        run('/usr/bin/systemctl','start','lla-approval','lla-read-gateway',capture_output=True)
    except BaseException:
        try:close_gate()
        finally:
            if timer_created:run('/usr/bin/systemctl','stop',TIMER+'.timer',capture_output=True)
        raise


def role(account,operation,*arguments,interactive=False):
    argv=['/usr/sbin/runuser','-u',account,'--',PY,'-I','-B','-m','control_plane.command',operation,*arguments]
    if interactive:
        argv.append('--human')
        if not sys.stdin.isatty() or not sys.stdout.isatty():raise ApprovalError('CONFIRMATION_REQUIRED')
        # No pipe/input/canned confirmation. The real user owns both prompts.
        result=subprocess.run(argv,cwd="/",timeout=75)
        return result.returncode==0
    result=subprocess.run(argv,cwd="/",stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=45)
    if result.returncode:
        # Reflect only known fixed controller codes, never arbitrary stderr.
        code=result.stderr.strip()
        allowed={'CALLER_DENIED','CONFIRMATION_REQUIRED','EXPIRED','EXECUTION_DISABLED',
                 'EXECUTION_UNKNOWN','REQUEST_DENIED','PROPOSAL_DENIED','INVALID_RESPONSE',
                 'TIMEOUT','DISCONNECTED','CLEANUP_PENDING','INVALID_BASELINE',
                 'INVALID_VERIFICATION','UNKNOWN_ACTION','ACTION_REQUEST_FAILED'}
        raise ApprovalError(code if code in allowed else 'REQUEST_DENIED')
    value=json.loads(result.stdout)
    if type(value) is not dict:raise ApprovalError('INVALID_RESPONSE')
    return value


def read_log_demo():
    """Drop to the existing reader; retain and join the child across Ctrl+C."""
    from .runtime import roles
    reader=roles()['reader']
    argv=[PY,'-I','-B','-m','agent.cli.log_demo']
    with subprocess.Popen(argv,cwd='/',stdin=subprocess.DEVNULL,user=reader.pw_uid,
            group=reader.pw_gid,extra_groups=[],env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'}) as child:
        interrupted=False
        while True:
            try:
                code=child.wait()
                if interrupted:raise KeyboardInterrupt()
                return code==0
            except KeyboardInterrupt:
                if child.poll() is not None:raise
                interrupted=True
                child.send_signal(signal.SIGINT)  # Child owns SDK cleanup; never kill/detach it.


class DemoMenu:
    def __init__(self,runner=role):
        self.role=runner;self.session=self.action=None;self.details={}

    def choose(self,choice):
        if choice=='1':
            session=self.role('lla-operator','open-session')['session_id']
            if type(session) is not str or ID.fullmatch(session) is None:raise ApprovalError('INVALID_RESPONSE')
            proposal=self.role('mcp-log-reader','propose',session)
            action=proposal['action_id']
            if (type(action) is not str or ID.fullmatch(action) is None or proposal['session_id']!=session
                    or proposal['state']!='pending' or proposal['executed'] is not None):raise ApprovalError('INVALID_RESPONSE')
            self.session,self.action=session,action
            self.details={'proposal':proposal}
            print('Đề xuất đã sẵn sàng. Chọn 2 để duyệt, rồi 3 để xác nhận thực thi trong 60 giây.')
            return
        if choice=='7':
            read_log_demo();return
        if choice=='8':
            print(json.dumps(self.details,ensure_ascii=False,indent=2));return
        if self.action is None:raise ApprovalError('CONFIRMATION_REQUIRED')
        from .command import human_result
        if choice=='2':
            self.role('lla-operator','review',self.action,interactive=True)
        elif choice=='3':
            self.role('lla-operator','execute',self.action,interactive=True)
        elif choice=='4':
            result=self.role('lla-operator','execution-status',self.action)
            self.details['execution']=result
            print(human_result('execution-status',result))
            if result.get('executed') is True and result.get('job_result')=='done' and result.get('cleanup_pending') is False:
                print('Có thể tạo đề xuất mới; xác nhận cũ không dùng lại.')
        elif choice=='5':
            result=self.role('mcp-log-reader','verify',self.action,'--session',self.session)
            self.details['verification']=result
            print(human_result('verify',result))
        elif choice=='6':
            result=self.role('lla-operator','status',self.action)
            self.details['approval']=result
            print(human_result('status',result))
        else:raise ApprovalError('INVALID_COMMAND')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--close',action='store_true');args=parser.parse_args(argv)
    if args.close:
        close_gate();return 0
    if os.geteuid()!=0 or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ApprovalError('CONFIRMATION_REQUIRED')
    deployment()
    fd=os.open('/run/linux-log-agent/demo-owner.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    info=os.fstat(fd)
    if info.st_uid!=0 or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600:
        os.close(fd);raise ApprovalError('INVALID_DEPLOYMENT')
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    active=False
    def interrupted(*_):raise KeyboardInterrupt()
    signal.signal(signal.SIGHUP,interrupted)
    try:
        print('CHỈ VM linux-log-lab-hien. Demo nhiều lượt; không đổi dịch vụ trên laptop.')
        print('Mỗi restart vẫn cần DONG_Y và THUC_THI riêng. AI không duyệt hoặc thực thi.')
        enable_gate();active=True
        menu=DemoMenu()
        while True:
            print('\n1 Đề xuất | 2 Duyệt | 3 Thực thi | 4 Kết quả | 5 Hậu kiểm | 6 Trạng thái | 7 Demo log | 8 Chi tiết | 0 Thoát')
            try:choice=input('Chọn: ').strip()
            except (EOFError,KeyboardInterrupt):break
            if choice=='0':break
            try:menu.choose(choice)
            except ApprovalError as error:
                messages={
                    'CONFIRMATION_REQUIRED':'Chưa có đề xuất để xác nhận. Chọn 1 tạo đề xuất trước.',
                    'PROPOSAL_DENIED':'Backend chưa chấp nhận đề xuất; không thực thi. Cần kiểm tra trạng thái/khóa của lần trước.',
                    'EXPIRED':'Đề xuất đã hết hạn. Không dùng lại xác nhận cũ.',
                    'CALLER_DENIED':'Tài khoản không được phép thực hiện bước này.',
                    'CLEANUP_PENDING':'Cleanup chưa hoàn tất. Không gửi lại thực thi.',
                    'ACTION_REQUEST_FAILED':'Chưa tạo được đề xuất hoặc lưu evidence; chưa thực thi. Cần kiểm tra runtime reader.',
                }
                print(messages.get(error.code,'Bước chưa hoàn tất; không tự thử lại hoặc coi là đã thực thi.'))
                safe={'CONFIRMATION_REQUIRED','PROPOSAL_DENIED','EXPIRED','CALLER_DENIED',
                      'CLEANUP_PENDING','ACTION_REQUEST_FAILED','REQUEST_DENIED','TIMEOUT',
                      'DISCONNECTED','EXECUTION_UNKNOWN','EXECUTION_DISABLED','INVALID_RESPONSE',
                      'INVALID_BASELINE','INVALID_VERIFICATION','UNKNOWN_ACTION','INVALID_COMMAND'}
                menu.details['last_error']=error.code if error.code in safe else 'REQUEST_DENIED'
            except (subprocess.SubprocessError,ValueError,KeyError):
                print('Bước chưa hoàn tất; không tự thử lại. Không có xác nhận thực thi mới.')
    finally:
        try:
            if active:
                close_gate()
                run('/usr/bin/systemctl','stop',TIMER+'.timer',capture_output=True)
                print('Đã đóng phiên demo; cấu hình ghi mặc định vẫn tắt. Lần sau mở demo, không cài lại.')
        finally:os.close(fd)
    return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except ApprovalError as error:
        code=error.code if error.code in {'BUSY','INVALID_DEPLOYMENT','CONFIRMATION_REQUIRED','CALLER_DENIED'} else 'REQUEST_DENIED'
        print('DEMO_STOPPED — '+code,file=sys.stderr)
        raise SystemExit(1)
    except (Exception,KeyboardInterrupt):
        print('DEMO_STOPPED — kiểm tra trạng thái trước khi thao tác tiếp.',file=sys.stderr)
        raise SystemExit(1)
