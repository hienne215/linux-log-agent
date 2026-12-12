"""Loopback UI: diagnostics, private incidents and the human-only VM action flow."""
import asyncio
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.resources import files
import json
import os
import secrets
import threading
import time
from urllib.parse import urlsplit

from agent.cli.__main__ import SafeParser
from agent.coordinator import Report
from agent.llm.redaction import _clean
from agent.model_profile import MODEL
from agent.read_only import SCOPES, drive, format_brief, natural_health_profile, write_requested
from agent.session_report import render_session_report
from agent.checks import CHECKS, run_check
from agent.incidents import SnapshotHistory, IncidentArchive
from agent.cli.report_store import StoreError
from agent.web_actions import ActionWorkspace, ActionError

QUICK_CHECKS = (
    ('service', 'Nginx', 'Nginx có đang chạy không? Có tự restart lần nào không?'),
    ('health', 'Nginx + HTTP', 'Kiểm tra Nginx và HTTP loopback, nói rõ kết quả từng phần.'),
    ('disk', 'Ổ đĩa', 'Ổ đĩa gốc còn bao nhiêu dung lượng và inode?'),
    ('ports', 'Cổng mạng', 'Có socket TCP nào đang lắng nghe ở cổng 80 không?'),
    ('failed', 'Dịch vụ lỗi', 'Liệt kê các unit đang failed, nói rõ giới hạn dữ liệu.'),
    ('journal', 'Journal Nginx', 'Đọc journal Nginx trong 24 giờ gần đây, priority tối đa 7.'),
    ('search', 'Tìm lỗi log', 'Tìm chuỗi error trong nginx_error của 24 giờ gần đây.'),
    ('oom', 'RAM / OOM', 'Máy còn bao nhiêu RAM khả dụng? Có OOM gần đây không?'),
    ('auth', 'Đăng nhập lỗi', 'Có bao nhiêu sự kiện xác thực thất bại trong 15 phút gần đây?'),
    ('anomaly', 'Bất thường', 'So sánh tần suất lỗi Nginx giữa hai cửa sổ 15 phút.'),
    ('config', 'Cấu hình', 'Kiểm tra cú pháp cấu hình Nginx, nói rõ nếu thiếu quyền.'),
)
WEB_SCOPES = frozenset({'all', *(row[0] for row in QUICK_CHECKS)})
CHECKS_TOOLS = frozenset(value[0] for value in CHECKS.values())
LABEL = 'LIVE OLLAMA + REAL LINUX MCP'
LIMIT = 4096


class WebError(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status
        super().__init__(code)


def evidence_preview(evidence):
    """Bounded redacted display copy; original validated ledger stays in report."""
    text = _clean(evidence.text)
    return dict(id=evidence.id, source=evidence.source, text=text[:2048],
                preview_truncated=len(text)>2048)


class DiagnosisOwner:
    """One non-daemon worker owns the event loop until full session cleanup ends.

    Cancel is sent once to the diagnosis task. Polling stays responsive while
    existing Agent cleanup owners are joined. No second job during cleanup.
    Closing the server joins this worker; it never abandons an active session.
    """
    def __init__(self, *, backend='ollama', runner=drive, check_runner=run_check, archive=None, store=None):
        if backend not in ('ollama', 'mock'): raise ValueError('INVALID_BACKEND')
        self.backend, self.runner, self.check_runner = backend, runner, check_runner
        self.history = SnapshotHistory()
        self.archive = IncidentArchive() if archive is None else archive
        self.lock = threading.RLock()
        self.thread = self.loop = self.task = None
        self.cancel_requested = False
        self.closing = False
        self.state = {'phase': 'idle', 'cleanup_pending': False}
        self.report_text = None
        self.lab = None
        self.store = store
        if store is not None:
            saved = store.load()
            if saved:
                import re
                records = saved.get('history')
                state, report_name = saved.get('state'), saved.get('report')
                if (type(state) is not dict or state.get('phase') not in ('idle','running','cancelling','done','cancelled','error')
                        or type(records) is not list or len(records)>10):raise WebError('SAVED_STATE_INVALID')
                for pair in records:
                    if type(pair) is not list or len(pair)!=2:raise WebError('SAVED_STATE_INVALID')
                    record, name = pair
                    if (type(record) is not dict or not re.fullmatch('[a-f0-9]{32}',str(record.get('id','')))
                            or type(record.get('facts')) is not dict or type(record.get('tools')) is not list
                            or not set(record['tools'])<=set(CHECKS_TOOLS)
                            or name!='system-'+record['id']+'.md'
                            or record['id'] in self.history.records):raise WebError('SAVED_STATE_INVALID')
                    from agent.cli.report_store import read_report
                    self.history.records[record['id']] = (record,read_report(name,parent_path=store.root))
                self.state = state
                if report_name is not None:
                    from agent.cli.report_store import read_report
                    if report_name!='system-'+str(state.get('id'))+'.md':raise WebError('SAVED_STATE_INVALID')
                    self.report_text=read_report(report_name,parent_path=store.root)
                self.state['recovered_history'] = True
                if state.get('phase') in ('running','cancelling'):
                    self.state.update(phase='error',error='SESSION_INTERRUPTED',cleanup_pending=True,
                        report_available=False,text='Phiên cũ bị gián đoạn; chưa xác nhận cleanup. Không tự gửi lại.')
                    self.report_text = None

    def _persist(self):
        if self.store is not None:
            from agent.cli.report_store import save_report,read_report
            # The renderer already validates/redacts Markdown. Keep that immutable
            # artifact separate; do not feed escaped Markdown back through a JSON
            # credential parser. Snapshot metadata still passes StateStore's filter.
            def publish(identity,text):
                name='system-'+identity+'.md'
                if (self.store.root/'reports'/name).exists():
                    if read_report(name,parent_path=self.store.root)!=text:raise WebError('SAVED_STATE_INVALID')
                else:save_report(name,text,parent_path=self.store.root)
                return name
            records=[[record,publish(record['id'],text)] for record,text in self.history.records.values()]
            report=publish(self.state['id'],self.report_text) if self.report_text is not None else None
            self.store.save(dict(state=self.state,report=report,history=records))

    def _join_lab(self):
        while self.lab is not None:
            try:
                self.lab.close()
                self.lab = None
            except (Exception, KeyboardInterrupt):
                with self.lock:
                    self.state.update(phase="cancelling", text="Đang chờ VM cleanup; chưa nhận yêu cầu mới.", cleanup_pending=True)
                time.sleep(.1)

    def start(self, body):
        if (type(body) is not dict or not {'question','scope'} <= set(body)
                or set(body) - {'question','scope','mode','target'}):
            raise WebError('INVALID_REQUEST')
        question, scope = body['question'], body['scope']
        mode, target = body.get('mode','chat'), body.get('target','local')
        if type(scope) is not str or mode not in ('chat','check') or target not in ('local','vm') or (mode=='check' and scope not in {r[0] for r in QUICK_CHECKS}):
            raise WebError('INVALID_REQUEST')
        if (type(question) is not str or not question.strip() or len(question.encode('utf-8')) > 2048
                or '\n' in question or '\r' in question or type(scope) is not str or scope not in WEB_SCOPES):
            raise WebError('INVALID_REQUEST')
        try: question = _clean(question.strip())
        except Exception: raise WebError('DATA_POLICY') from None
        if write_requested(question): raise WebError('READ_ONLY_ONLY', 403)
        if scope == 'all' and natural_health_profile(question): scope = 'health'
        with self.lock:
            if (self.closing or (self.state.get('phase') == 'error' and self.state.get('cleanup_pending'))
                    or (self.thread is not None and self.thread.is_alive())):
                raise WebError('BUSY', 409)
            if self.thread is not None: self.thread.join()
            self.cancel_requested = False
            job_id = secrets.token_hex(16)
            self.report_text = None
            self.state = {'id': job_id, 'phase': 'running', 'question': question, 'scope': scope,
                          'text': 'Đang kiểm tra…', 'cleanup_pending': True,
                          'mode': mode, 'target_id': target,
                          'model': 'Không gọi AI' if mode=='check' else MODEL if self.backend == 'ollama' else 'MOCK — kịch bản cố định',
                          'backend': self.backend, 'target': 'laptop này' if target=='local' else 'linux-log-lab-hien (VM)', 'tools': [], 'evidence': []}
            try:self._persist()  # Persist intent before dispatch; no automatic recovery/replay.
            except Exception:
                self.state.update(phase='error',error='STATE_SAVE_FAILED',cleanup_pending=False)
                raise WebError('STATE_SAVE_FAILED',503) from None
            self.thread = threading.Thread(target=self._work, args=(question, scope, mode, target), name='lla-web-diagnosis', daemon=False)
            self.thread.start()
            return job_id

    def _work(self, question, scope, mode, target):
        started = time.monotonic()
        joined = False
        lab = None
        entered = False
        async def run():
            with self.lock:
                self.loop = asyncio.get_running_loop()
                self.task = asyncio.current_task()
                if self.cancel_requested: self.loop.call_soon(self.task.cancel)
            def progress(name, result):
                text = format_brief(Report('observing'), {name: result}, question=question)
                with self.lock:
                    self.state['text'] = _clean(text)[:12000]
                    if name not in self.state['tools']: self.state['tools'].append(name)
            try:
                runner = self.check_runner if mode=='check' else self.runner
                options = {'on_result': progress}
                if target=='vm': options['target']='vm'
                return await runner(question, self.backend, scope, **options)
            finally:
                with self.lock: self.loop = self.task = None
        try:
            if target=='vm':
                from agent.cli.lab_read import LabReadSession
                lab = LabReadSession()
                self.lab = lab
                with self.lock: self.state['text']='Đang mở VM và kiểm tra reader…'
                lab.open()
            entered = True
            report, results = asyncio.run(run())
            if lab is not None: self._join_lab()
            joined = not report.cleanup_pending
            text = _clean(format_brief(report, results, question=question))
            if report.status == 'data_policy' and not results:
                text = 'AI chưa tạo được lời gọi công cụ hoặc phản hồi hợp lệ. Đã dừng; không tự thử lại.\n'
            # Report renderer validates the full safe ledger, correlations and cap.
            artifact = render_session_report(report, results, 'DIRECT CHECK + REAL LINUX MCP' if mode=='check' else LABEL if self.backend == 'ollama' else
                'MOCK LLM — scripted, không hiểu câu hỏi + REAL LINUX MCP')
            artifact = 'Máy được kiểm tra: '+('laptop này' if target=='local' else 'linux-log-lab-hien (VM)')+'\n\n'+artifact
            if report.cleanup_pending: raise WebError('CLEANUP_PENDING', 503)
            with self.lock:
                cancelled = report.status == 'cancelled'
                if self.cancel_requested and not cancelled:
                    text += '\nYêu cầu hủy đến sau khi đã nhận kết quả; không hoàn tác lần đọc.\n'
                self.report_text = artifact
                self.state.update(phase='cancelled' if cancelled else 'done', status='cancelled' if cancelled else report.status,
                    text=text[:12000], conclusion=_clean(report.conclusion)[:2048],
                    evidence=[evidence_preview(e) for e in report.evidence],
                    citations=list(report.citations), tools=list(results), tool_calls=report.tool_calls,
                    llm_turns=report.llm_turns, execution_state=report.execution_state,
                    cleanup_pending=False, report_available=True, trace=list(report.state_trace),
                    elapsed_seconds=round(time.monotonic()-started,2))
                self.history.add(self.state,results,artifact)
        except BaseException as error:
            # No prompts, raw exceptions, model reasoning or stderr in HTTP output.
            if lab is not None:
                self._join_lab()
                if not entered: joined = True
            code = error.code if isinstance(error, WebError) else 'SESSION_FAILED'
            with self.lock:
                self.state.update(phase='error', error=code, text='Chưa có kết quả an toàn. Không tự thử lại.',
                                  cleanup_pending=not joined, report_available=False)
        finally:
            with self.lock:
                self.task = self.loop = None
                self.state['elapsed_seconds'] = round(time.monotonic() - started, 2)
                try:self._persist()
                except Exception:
                    self.state.update(phase='error',error='STATE_SAVE_FAILED',report_available=False)

    def snapshot(self, job_id=None):
        with self.lock:
            if job_id is not None and job_id != self.state.get('id'): raise WebError('NOT_FOUND', 404)
            return deepcopy(self.state)

    def cancel(self, job_id):
        with self.lock:
            self.snapshot(job_id)
            if self.state['phase'] not in ('running', 'cancelling'): return
            if not self.cancel_requested:
                self.cancel_requested = True
                self.state.update(phase='cancelling', text='Đang hủy yêu cầu và chờ đóng kết nối an toàn…')
                if self.loop is not None and self.task is not None:
                    self.loop.call_soon_threadsafe(self.task.cancel)

    def artifact(self, job_id):
        with self.lock:
            self.snapshot(job_id)
            if self.report_text is None: raise WebError('REPORT_UNAVAILABLE', 409)
            return self.report_text

    def history_list(self):
        with self.lock: return self.history.list()

    def compare(self, body):
        if type(body) is not dict or set(body)!={'before','after'}:raise WebError('INVALID_REQUEST')
        with self.lock: return self.history.compare(body['before'],body['after'])

    def save_incident(self, body):
        if type(body) is not dict or set(body)!={'snapshot','notes'}:raise WebError('INVALID_REQUEST')
        with self.lock:
            record,artifact=self.history.get(body['snapshot'])
            return self.archive.save(record,artifact,body['notes'])

    def close(self):
        with self.lock:
            self.closing = True
            job_id = self.state.get('id')
            if job_id is not None: self.cancel(job_id)
            worker = self.thread
        if worker is not None: worker.join()  # Cleanup budget belongs to existing Agent owners.


class LocalServer(HTTPServer):
    allow_reuse_address = True  # Reuse TIME_WAIT sockets, never an active listener.
    def __init__(self, port, owner, actions=None):
        self.owner, self.token = owner, secrets.token_hex(32)
        self.actions = ActionWorkspace() if actions is None else actions
        super().__init__(('127.0.0.1', port), Handler)
        self.authority = '127.0.0.1:' + str(self.server_port)
        self.origin = 'http://' + self.authority
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(3)
        return sock, address


class Handler(BaseHTTPRequestHandler):
    # No arbitrary filesystem/URL, uploads, HTTP approval/execute, or request logs.
    def log_message(self, *args): pass
    def _reply(self, status, body, content_type='application/json; charset=utf-8', *, download=False):
        if not isinstance(body, bytes): body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'nonce-"+self.server.token+"'; style-src 'nonce-"+self.server.token+"'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if download: self.send_header('Content-Disposition', 'attachment; filename="linux-log-agent-report.md"')
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass  # Worker retains cleanup ownership.
    def _guard(self, api=False):
        if self.headers.get_all('Host', []) != [self.server.authority]: raise WebError('HOST_DENIED', 403)
        origin = self.headers.get('Origin')
        if origin is not None and origin != self.server.origin: raise WebError('ORIGIN_DENIED', 403)
        if self.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin'):
            raise WebError('ORIGIN_DENIED', 403)
        if api and not secrets.compare_digest(self.headers.get('X-LLA-Token', '').encode('utf-8'), self.server.token.encode('ascii')):
            raise WebError('TOKEN_REQUIRED', 403)
    def do_GET(self):
        try:
            path = urlsplit(self.path)
            if path.scheme or path.netloc or path.query or path.fragment: raise WebError('NOT_FOUND', 404)
            self._guard(api=path.path.startswith('/api/'))
            if path.path == '/':
                page = files('agent').joinpath('web_ui.html').read_text().replace('__NONCE__', self.server.token)
                config = {'token': self.server.token, 'checks': QUICK_CHECKS, 'model': MODEL,
                          'backend': self.server.owner.backend, 'actions': True}
                page = page.replace('__CONFIG__', json.dumps(config, ensure_ascii=False).replace('<', '\\u003c'))
                self._reply(200, page.encode(), 'text/html; charset=utf-8')
            elif path.path == '/api/state': self._reply(200, self.server.owner.snapshot())
            elif path.path == '/api/history': self._reply(200, self.server.owner.history_list())
            elif path.path == '/api/incidents': self._reply(200, self.server.owner.archive.list())
            elif path.path.startswith('/api/incidents/'):
                self._reply(200,self.server.owner.archive.read(path.path.removeprefix('/api/incidents/')).encode(),
                            'text/markdown; charset=utf-8',download=True)
            elif path.path == '/api/actions/state': self._reply(200,self.server.actions.snapshot())
            elif path.path == '/api/actions/report':
                self._reply(200,self.server.actions.report().encode(),'text/markdown; charset=utf-8',download=True)
            elif path.path.startswith('/api/report/'):
                content = self.server.owner.artifact(path.path.removeprefix('/api/report/'))
                self._reply(200, content.encode(), 'text/markdown; charset=utf-8', download=True)
            else: raise WebError('NOT_FOUND', 404)
        except WebError as e: self._reply(e.status, {'error': e.code})
        except (ValueError, StoreError, ActionError): self._reply(400, {'error': 'WORKFLOW_FAILED'})
    def do_POST(self):
        try:
            self._guard(api=True)
            if self.headers.get('Content-Type') != 'application/json' or self.headers.get('Transfer-Encoding'):
                raise WebError('INVALID_REQUEST')
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= LIMIT:
                raise WebError('INPUT_LIMIT', 413)
            raw = self.rfile.read(int(lengths[0]))
            try:
                from agent.llm.async_adapter import _decode
                body = _decode(raw)
            except Exception: raise WebError('INVALID_REQUEST') from None
            if self.path == '/api/diagnose':
                if self.server.actions.terminal_open or self.server.actions.busy: raise WebError('ACTION_BUSY',409)
                job_id = self.server.owner.start(body)
                self._reply(202, {'id': job_id})
            elif self.path == '/api/cancel' and type(body) is dict and set(body) == {'id'} and type(body['id']) is str:
                self.server.owner.cancel(body['id']); self._reply(200, {'accepted': True})
            elif self.path == '/api/compare': self._reply(200,self.server.owner.compare(body))
            elif self.path == '/api/incidents': self._reply(201,self.server.owner.save_incident(body))
            elif self.path == '/api/actions/open' and body=={}:
                current=self.server.owner.snapshot()
                if current.get('phase') in ('running','cancelling'):raise WebError('BUSY',409)
                self.server.actions.open_terminal();self._reply(202,{'accepted':True})
            elif self.path in ('/api/actions/refresh','/api/actions/verify') and type(body) is dict and set(body)=={'action_id'}:
                if self.server.owner.snapshot().get('phase') in ('running','cancelling'):raise WebError('BUSY',409)
                self.server.actions.start(self.path.rsplit('/',1)[1],body['action_id']);self._reply(202,{'accepted':True})
            else: raise WebError('NOT_FOUND', 404)
        except WebError as e: self._reply(e.status, {'error': e.code})
        except ActionError as e: self._reply(400, {'error': e.code})
        except (ValueError, StoreError): self._reply(400, {'error': 'WORKFLOW_FAILED'})
        except (TimeoutError, OSError): self.close_connection = True


def main(argv=None):
    parser = SafeParser(description='Giao diện chẩn đoán, hồ sơ sự cố và luồng xác nhận hành động VM.', allow_abbrev=False)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--backend', choices=('ollama', 'mock'), default='ollama')
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535: parser.error('INVALID_PORT')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        print('Không chạy giao diện bằng root.'); return 2
    owner = DiagnosisOwner(backend=args.backend)
    try: server = LocalServer(args.port, owner)
    except OSError:
        print('Cổng đang bận hoặc không mở được; không dừng chương trình khác.'); return 2
    print('Linux Log Agent — '+('Qwen2.5 1.5B + Linux MCP · hành động VM có xác nhận' if args.backend == 'ollama' else 'MOCK LLM + REAL LINUX MCP'), flush=True)
    print('Mở '+server.origin+' — Ctrl+C để đóng và chờ cleanup.', flush=True)
    try: server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        print('Đang đóng phiên kiểm tra an toàn…', flush=True)
        owner.close()
        if server.actions.terminal_open: print('Đóng menu VM bằng 0 để hoàn tất cleanup; web không tự xác nhận hoặc kill owner.',flush=True)
        server.actions.close()
    return 0

if __name__ == '__main__': raise SystemExit(main())
