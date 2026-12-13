"""Supported application launcher: web by default, legacy terminal explicitly.

Opening the application never grants approval or repairs/starts its target.
"""
import argparse
import sys


def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0]=='cli':
        from agent.read_only import main as terminal
        return terminal(argv[1:])
    p=argparse.ArgumentParser(prog='linux-log-agent',allow_abbrev=False,description=__doc__,
        epilog='Terminal cũ: linux-log-agent cli [các tùy chọn CLI].')
    p.add_argument('command',choices=['start','prepare','preflight','reset','cleanup','break-config'],nargs='?',default='start')
    p.add_argument('--fault',default='invalid_processes')
    a=p.parse_args(argv)
    from agent.user_demo.profile import DemoFailure
    try:
        if a.command=='start':
            from agent.user_demo.runtime import preflight,check_web_port
            # Fail closed on another UI listener; never kill a process by port.
            check_web_port()
            # Opening diagnostics must not silently repair a stopped/broken target.
            preflight(require_good=False)
            from agent.user_demo.web import main as web_main
            return web_main(8766)
        if a.command=='break-config':
            import asyncio
            from agent.user_demo.rollback import operation_lock
            from agent.user_demo.__main__ import deployment
            from agent.user_demo.faults import break_config
            deployment()
            with operation_lock():code=asyncio.run(break_config(a.fault))
            print('Đã thay cấu hình demo; một restart exit='+str(code)+'. Mở web để đọc bằng chứng và duyệt khôi phục.');return 0
        if a.command=='cleanup':
            import asyncio
            from agent.user_demo.runtime import stop_web,reset
            stop_web()
            from agent.user_demo.rollback import operation_lock
            with operation_lock():asyncio.run(reset())
            print('Đã đóng web sở hữu bởi demo; HTTP/config/backend demo đã về trạng thái tốt. Lịch sử giữ nguyên.');return 0
        from agent.user_demo.__main__ import main as commands
        args=[a.command]
        if a.command=='reset':args.append('--confirm-reset')
        return commands(args)
    except DemoFailure as error:
        print(error.code+' — không tự thử lại.',file=sys.stderr);return 1


if __name__=='__main__':raise SystemExit(main())
