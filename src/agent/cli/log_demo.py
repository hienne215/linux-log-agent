"""One explicit lab HTTP request, then existing read-only journal/error tools.

No model, new MCP tool, arbitrary path, approval or service change. VM reader
only; raw log text never leaves the existing validated collector boundary.
"""
import asyncio
import http.client
import sys


def request_once():
    connection=http.client.HTTPConnection('127.0.0.1',80,timeout=5)
    try:
        connection.request('GET','/lla-demo-empty/',headers={'Host':'localhost','Connection':'close'})
        response=connection.getresponse()
        try:return response.status
        finally:response.close()
    finally:connection.close()


async def read_logs(router=None):
    from agent.read_only import CanonicalRouter
    from agent.mcp_client import MCPClientError
    router=router if router is not None else CanonicalRouter('logs')
    results={};cancelled=False
    try:
        await router.connect()
        for tool,arguments in [('query_journal',dict(unit='nginx.service',priority=7,lookback_minutes=15)),
                               ('search_log',dict(source_id='nginx_error',query='lla-demo-empty',lookback_minutes=15))]:
            await router.call_tool(tool,arguments)
            results[tool]=router.bindings[tool]._result
    finally:
        while True:
            try:await router.disconnect()
            except asyncio.CancelledError:cancelled=True
            except MCPClientError as error:
                if error.code!='CLEANUP_PENDING':raise
            if all(b.client._owner is None for b in router.bindings.values()):break
        if cancelled:raise asyncio.CancelledError()
    return results


def main():
    from agent.diagnostics import read_gateway
    from agent.cli.brief import format_brief
    from agent.coordinator import Report
    try:
        if len(sys.argv)!=1 or not read_gateway.enabled():
            print('Demo log chỉ chạy bằng reader trong VM được cấu hình.');return 2
        print('VM linux-log-lab-hien — gửi 1 HTTP request demo; không restart, không gọi AI.',flush=True)
        # Synchronous HTTP is outside the event loop, bounded by a socket timeout.
        status=request_once()
        print('HTTP quan sát được: '+str(status)+'.',flush=True)
        if status!=403:
            print('Chưa có HTTP 403 dự kiến; không gửi lại hoặc tự thay cấu hình.');return 1
        results=asyncio.run(read_logs())
        print(format_brief(Report('limited',execution_state='response_received'),results,
                           question='Chi tiết nguồn và thời điểm các bản ghi log'),end='')
        print('Cleanup đọc log: hoàn tất.')
        print('Log do request demo thật tạo ra; HTTP 403 này không chứng minh Nginx ngừng chạy.')
        return 0 if results['search_log']['data']['count']>0 else 1
    except KeyboardInterrupt:
        print('Đã hủy đọc log; không tự gửi lại request.');return 130
    except Exception:
        print('Chưa hoàn tất demo log; không tự retry hoặc in nội dung lỗi thô.');return 1


if __name__=='__main__':raise SystemExit(main())
