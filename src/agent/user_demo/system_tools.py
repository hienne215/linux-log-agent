"""Single-origin access to existing system diagnostics, records and VM UI.

No transport, collector, approval or restart implementation lives here. The
existing owners retain their cleanup/cancellation and authorization policies.
"""
from agent.checks import CHECKS
from agent.web import DiagnosisOwner, QUICK_CHECKS, WebError
from agent.web_actions import ActionWorkspace


def diagnosis_busy(owner):
    state = owner.snapshot()
    return state.get('phase') in ('running', 'cancelling') or bool(state.get('cleanup_pending'))


class SystemTools:
    def __init__(self, demo, *, diagnostics=None, actions=None):
        self.demo = demo
        if diagnostics is None:
            from .state_store import StateStore
            diagnostics = DiagnosisOwner(store=StateStore('system') if getattr(demo,'persistent',False) else None)
        self.diagnostics = diagnostics
        self.actions = ActionWorkspace() if actions is None else actions

    @property
    def busy(self):
        return (diagnosis_busy(self.diagnostics) or self.actions.busy
                or self.actions.terminal_open or bool(self.actions.snapshot().get('cleanup_pending')))

    def require_idle(self):
        if self.busy:
            raise WebError('BUSY', 409)

    def require_demo_idle(self):
        if diagnosis_busy(self.demo):
            raise WebError('DEMO_BUSY', 409)

    def get(self, path):
        if path == '/api/system/catalog':
            return 200, dict(checks=[dict(scope=scope, label=label, question=question,
                tool=CHECKS[scope][0]) for scope, label, question in QUICK_CHECKS],
                action=dict(tool='restart_service', environment='linux-log-lab-hien',
                    human_terminal=True, web_execute=False)), False
        if path == '/api/system/state':
            value = self.diagnostics.snapshot()
            value['other_busy'] = (diagnosis_busy(self.demo) or self.actions.busy
                or self.actions.terminal_open or bool(self.actions.snapshot().get('cleanup_pending')))
            return 200, value, False
        if path == '/api/system/history':
            return 200, self.diagnostics.history_list(), False
        if path == '/api/system/incidents':
            return 200, self.diagnostics.archive.list(), False
        if path.startswith('/api/system/incidents/'):
            return 200, self.diagnostics.archive.read(path.removeprefix('/api/system/incidents/')), True
        if path.startswith('/api/system/report/'):
            return 200, self.diagnostics.artifact(path.removeprefix('/api/system/report/')), True
        if path == '/api/vm/state':
            value = self.actions.snapshot()
            value['other_busy'] = diagnosis_busy(self.demo) or diagnosis_busy(self.diagnostics)
            return 200, value, False
        if path == '/api/vm/report':
            return 200, self.actions.report(), True
        raise WebError('NOT_FOUND', 404)

    def post(self, path, body):
        if path == '/api/system/diagnose':
            self.require_demo_idle()
            if self.actions.terminal_open or self.actions.busy or self.actions.snapshot().get('cleanup_pending'):
                raise WebError('ACTION_BUSY', 409)
            return 202, dict(id=self.diagnostics.start(body))
        if path == '/api/system/cancel':
            if type(body) is not dict or set(body) != {'id'} or type(body['id']) is not str:
                raise WebError('INVALID_REQUEST')
            self.diagnostics.cancel(body['id'])
            return 200, dict(accepted=True)
        if path == '/api/system/compare':
            return 200, self.diagnostics.compare(body)
        if path == '/api/system/incidents':
            return 201, self.diagnostics.save_incident(body)
        if path == '/api/vm/open' and body == {}:
            self.require_demo_idle()
            if diagnosis_busy(self.diagnostics):
                raise WebError('BUSY', 409)
            self.actions.open_terminal()
            return 202, dict(accepted=True)
        if path in ('/api/vm/refresh', '/api/vm/verify'):
            if type(body) is not dict or set(body) != {'action_id'}:
                raise WebError('INVALID_REQUEST')
            self.require_demo_idle()
            if diagnosis_busy(self.diagnostics):
                raise WebError('BUSY', 409)
            self.actions.start(path.rsplit('/', 1)[1], body['action_id'])
            return 202, dict(accepted=True)
        # No approval, execute, shell, URL, command or model-controlled write route.
        raise WebError('NOT_FOUND', 404)

    def close(self):
        try:
            self.diagnostics.close()
        finally:
            self.actions.close()
