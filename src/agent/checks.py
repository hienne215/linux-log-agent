"""Explicit user-selected checks. No model, keyword routing or implicit repair."""
from copy import deepcopy
from dataclasses import replace
from agent.coordinator import Decision
from agent.read_only import ReadOnlySession, run_session

# Each button is an explicit application-owned operation; no URL/command/path.
CHECKS = {
    'service': ('service_status', {'unit': 'nginx.service'}),
    'health': ('verify_fix', {'unit': 'nginx.service'}),
    'disk': ('disk_usage', {'filesystem': 'root'}),
    'ports': ('listening_ports', {'protocol': 'tcp', 'port': 80}),
    'failed': ('list_failed_units', {}),
    'journal': ('query_journal', {'unit': 'nginx.service', 'priority': 7, 'lookback_minutes': 1440}),
    'search': ('search_log', {'source_id': 'nginx_error', 'query': 'error', 'lookback_minutes': 1440}),
    'oom': ('memory_oom_events', {}), 'auth': ('failed_logins', {}),
    'anomaly': ('detect_anomaly', {'unit': 'nginx.service'}),
    'config': ('check_config', {'profile': 'nginx'}),
}


class CheckPlan:
    """One explicit read, then a reference-only summary from actual observations."""
    last_error = last_reason = None
    def __init__(self, tool, arguments, adapter):
        self.tool, self.arguments, self.adapter = tool, deepcopy(arguments), adapter
        self.used = False
    async def choose(self, question, observations):
        if not self.used:
            self.used = True
            return Decision(tool=self.tool, arguments=deepcopy(self.arguments))
        refs = tuple(e.id for o in observations for e in o.evidence)
        return Decision(conclusion='Đã đọc công cụ theo lựa chọn trực tiếp; không có suy luận AI.', citations=refs)
    async def finish_cleanup(self):
        await self.adapter.finish_cleanup()


async def run_check(question, backend, scope, *, on_result=None, target='local'):
    if scope not in CHECKS: raise ValueError('INVALID_CHECK')
    # Reuse the same session, Bridge validation, canonical bindings and cleanup.
    # The unused mock adapter is only a lifecycle object, never invoked/spawned.
    session = ReadOnlySession(scope=scope, backend='mock', target=target)
    tool, arguments = CHECKS[scope]
    if not session.client.bindings[tool].business_validator.is_valid(arguments):
        raise ValueError('INVALID_CHECK')
    session.model = CheckPlan(tool, arguments, session.adapter)
    session.coordinator.model = session.model
    session.backend = 'none'
    report, results = await run_session(session, question, on_result=on_result)
    assert session.adapter.calls_used == 0
    return replace(report, llm_turns=0, conclusion=''), results
