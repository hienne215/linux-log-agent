"""Fixed VM reader stdio entrypoint, with no action or arbitrary launch mode."""
import os,pwd,socket,sys
from agent.cli.lab_read import TOOLS


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    # Check the real reader and root-owned, VM-only gateway configuration before
    # loading collectors. A source path or an SSH label is not authorization.
    try:
        from agent.diagnostics.read_gateway import enabled
        if (os.geteuid()==0 or os.geteuid()!=pwd.getpwnam('mcp-log-reader').pw_uid
                or socket.gethostname()!='linux-log-lab-hien' or not enabled()):raise ValueError()
        if args==['--preflight']:
            print('VM_READER_READY');return 0
        if len(args)!=1 or args[0] not in TOOLS:raise ValueError()
        tool=args[0]
    except Exception:
        print('VM_READER_DENIED',file=sys.stderr);return 2
    if tool in ('service_status','disk_usage'):
        import run_mcp_server as entry
        sys.argv=['run_mcp_server','--linux-'+tool.replace('_','-')]
    else:
        from agent import diagnostic_server as entry
        sys.argv=['diagnostic_server','--tool',tool]
    entry.main();return 0


if __name__=='__main__':raise SystemExit(main())
