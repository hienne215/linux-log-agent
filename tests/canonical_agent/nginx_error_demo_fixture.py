"""Synthetic error-log IO through real canonical server and SDK. No Linux writes."""
import asyncio,sys
from datetime import timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
if len(sys.argv)>1 and sys.argv[1]=='worker':
    from agent import diagnostic_worker as worker
    from agent.diagnostics import system_diagnostics as source,read_gateway
    from agent.diagnostics.journal_policy import window,parse_stamp
    read_gateway.enabled=lambda:False
    fault=sys.argv[2]
    def lines(paths):
        assert paths==('/var/log/nginx/error.log.1','/var/log/nginx/error.log')
        if fault=='permission':raise source.SourceError('PERMISSION_DENIED')
        if fault=='oversized':raise source.SourceError('OUTPUT_LIMIT')
        at=parse_stamp(window()['until'])-timedelta(seconds=2)
        return [at.astimezone(source.local_zone()).strftime('%Y/%m/%d %H:%M:%S')+
            ' [error] 123#123: *1 directory index of "/var/www/html/lla-demo-empty/" is forbidden, client: 192.0.2.77, request: "GET /private-canary?token=fixture-canary HTTP/1.1", host: "fixture-canary"']
    source.fixed_lines=lines
    sys.argv=[sys.argv[0],'search_log'];raise SystemExit(worker.main())
from src.mcp_server.server import ServerScaffold
fault=sys.argv[1] if len(sys.argv)>1 else 'normal'
asyncio.run(ServerScaffold(backends={'search_log':(sys.executable,'-I',str(Path(__file__).resolve()),'worker',fault)}).serve())
