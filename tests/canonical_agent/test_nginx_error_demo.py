"""Existing error-log tool: preserve real severity, bounded/private projection."""
import json,sys,unittest
from datetime import timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from agent.diagnostics import system_diagnostics as source
from agent.diagnostics.journal_policy import window,parse_stamp,marker_counts
from agent.service_binding import DiagnosticBinding
from agent.llm.redaction import _clean
from agent.mcp_client import StdioMCPClient,StdioConfig,MCPClientError
from agent.integration_boundary import ToolMessage
from agent.coordinator import Report
from agent.cli.brief import format_brief
ROOT=Path(__file__).resolve().parents[2]

class ErrorLogTests(unittest.TestCase):
    def rows(self,query='error',severity='error'):
        a={**window(),'query':query}
        at=parse_stamp(a['until'])-timedelta(seconds=1)
        line=at.strftime('%Y/%m/%d %H:%M:%S')+' ['+severity+'] directory index of "/private-canary/" is forbidden, client: 192.0.2.77'
        with patch.object(source,'fixed_lines',return_value=[line]),patch.object(source,'local_zone',return_value=timezone.utc):
            return source.nginx_file(a)
    def test_error_severity_is_searchable_even_without_word_in_body(self):
        rows=self.rows();self.assertEqual(len(rows),1)
        self.assertEqual(marker_counts(rows)['error'],1)
        self.assertNotIn('private-canary',json.dumps(rows));self.assertNotIn('192.0.2.77',json.dumps(rows))
    def test_non_error_severity_does_not_become_error(self):
        self.assertEqual(self.rows(severity='notice'),[])
        rows=self.rows(query='directory index',severity='notice')
        self.assertEqual(len(rows),1);self.assertEqual(marker_counts(rows)['error'],0)
    def test_app_registry_stays_with_existing_log_sources(self):
        b=DiagnosticBinding(None,ROOT,redact=_clean,tool='search_log')
        self.assertEqual(b.business['properties']['source_id']['enum'],['nginx_journal','nginx_error'])
        self.assertFalse(b.business_validator.is_valid(dict(source_id='nginx_access',query='error')))

class SDKTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_search_projection_and_cli_preserve_error_and_hide_raw(self):
        c=StdioMCPClient(StdioConfig(sys.executable,('-B',str(ROOT/'tests/canonical_agent/nginx_error_demo_fixture.py')),frozenset({'search_log'})))
        b=DiagnosticBinding(c,ROOT,redact=_clean,tool='search_log')
        try:
            await c.connect();await c.list_tools()
            result=await b.call_tool('search_log',dict(source_id='nginx_error',query='error'))
            env=result.structured_content
            self.assertEqual(env['status'],'partial');self.assertEqual(env['data']['count'],1)
            self.assertFalse(result.is_error);self.assertEqual(json.loads(result.content[0]['text']),env)
            self.assertEqual(env['evidence'][0]['source'],'collector.search_log.nginx_error.v1')
            observation=b.interpret(ToolMessage('search_log',json.dumps({'structuredContent':env}),False))
            self.assertEqual(json.loads(observation.note)['data']['literal_marker_counts']['error'],1)
            text=format_brief(Report('limited',execution_state='response_received'),{'search_log':env},question='Chi tiết thời điểm và nguồn log lỗi')
            self.assertIn('error: 1',text);self.assertIn('error log Nginx',text);self.assertIn('UTC',text)
            for raw in ('private-canary','192.0.2.77','fixture-canary'):
                self.assertNotIn(raw,json.dumps(env)+text+observation.note)
        finally:
            await c.disconnect()
        self.assertIsNone(c._owner)
    async def test_sdk_permission_and_output_limit_keep_errors_without_fake_evidence(self):
        for fault,code in [('permission','PERMISSION_DENIED'),('oversized','OUTPUT_LIMIT')]:
            c=StdioMCPClient(StdioConfig(sys.executable,('-B',str(ROOT/'tests/canonical_agent/nginx_error_demo_fixture.py'),fault),frozenset({'search_log'})))
            b=DiagnosticBinding(c,ROOT,redact=_clean,tool='search_log')
            try:
                await c.connect();await c.list_tools()
                with self.assertRaises(MCPClientError) as e:await b.call_tool('search_log',dict(source_id='nginx_error',query='error'))
                self.assertEqual(e.exception.code,code);self.assertFalse(b.evidence)
            finally:await c.disconnect()
            self.assertIsNone(c._owner)

if __name__=='__main__':unittest.main()
