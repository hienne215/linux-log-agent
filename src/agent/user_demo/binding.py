"""Four read tools, application-owned canonical metadata and retained provenance."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json,sys,re,time
from pathlib import Path
from uuid import uuid4
from agent.anomaly import META,_validator,_time,_unique
from agent.coordinator import Evidence,Observation
from agent.integration_boundary import TrustedTool,ToolResponseError
from agent.mcp_client import StdioConfig,StdioMCPClient,MCPClientError,ToolResult
from agent.llm.redaction import _clean
from agent.runtime import runtime_root
from .profile import UNIT
from .collect import TOOLS,SOURCE,stamp

BUSINESS={'type':'object','properties':{},'additionalProperties':False}
DESCRIPTIONS={
 'service_status':'Read lla-nginx-demo.service in the USER systemd manager. Not system nginx.service, not HTTP health.',
 'check_config':'Run actual nginx -t on the private demo config. Returns real error and config line when provided by Nginx. Use to diagnose syntax failure.',
 'query_journal':'Read actual recent USER journal lines of lla-nginx-demo.service. Use together with check_config to diagnose a failed restart; quote the observed diagnostic and its evidence ID.',
 'verify_fix':'Fresh read-only user-service state plus HTTP HEAD at fixed 127.0.0.1:8080. Does not restore, restart or prove repair.'}


class Binding:
    def __init__(self,router,tool):
        self.router,self.tool=router,tool;self._result=None;self.last_error=None;self.used=False
        self.business=deepcopy(BUSINESS)
        self.business_validator=_validator(self.business)
        folder=runtime_root()/'schemas/tools'
        self.schemas=tuple(json.loads((folder/(tool+suffix)).read_text()) for suffix in ('.schema.json','.response.schema.json','.result.schema.json'))
        self.validators=tuple(_validator(s) for s in self.schemas)
    @property
    def trusted_tool(self):return TrustedTool(self.tool,'No arguments. Application fixes unit/profile. '+DESCRIPTIONS[self.tool],deepcopy(self.business),True)
    async def disconnect(self):await self.router.sdk.disconnect()
    async def call_tool(self,args):
        if self.used or not self.business_validator.is_valid(args):raise MCPClientError('TOOL_NOT_ALLOWED')
        self.used=True
        meta=dict(schema_version='1.0.0',session_id=self.router.session_id,trace_id=self.router.trace_id,
            logical_tool_call_id=uuid4().hex,attempt_id=uuid4().hex)
        request={**meta,'unit':UNIT}
        if self.tool=='check_config':request['profile']='nginx'
        since=(datetime.now(timezone.utc)-timedelta(minutes=15)).isoformat(timespec='microseconds').replace('+00:00','Z')
        if self.tool=='query_journal':request.update(since=since,until=stamp(),priority=7,limit=50)
        if self.tool=='verify_fix':request.update(since=since,until=None,check_types=['service_active','http_health'],baseline_evidence_refs=[])
        self.validators[0].validate(request)
        start=time.monotonic()
        result=await self.router.sdk.call_tool(self.tool,request)
        try:
            if type(result) is not ToolResult:raise ValueError()
            r=deepcopy(result.structured_content);self.validators[2].validate(r)
            if (r['tool']!=self.tool or result.is_error!=(r['status']=='error') or r['status']=='approval_required'
                    or len(result.content)!=1 or result.content[0].get('type')!='text'
                    or json.loads(result.content[0]['text'],object_pairs_hook=_unique)!=r):raise ValueError()
            placeholder=(r['status']=='error' and r['session_id'] is None and all(r[k]=='invalid-input' for k in META[2:]) and not r['evidence'])
            if not placeholder and any(r[k]!=meta[k] for k in META):raise ValueError()
            if _time(r['started_at'])>_time(r['completed_at']):raise ValueError()
            ids=set()
            sources={'service_status':{'systemctl.user.v1'},'check_config':{'nginx.test.v1'},
                'query_journal':{'journal.user.v1'},'verify_fix':{'systemctl.user.v1','http.loopback.v1'}}[self.tool]
            for e in r['evidence']:
                earliest=request.get('since',r['started_at']) if self.tool=='query_journal' else r['started_at']
                if (e['evidence_id'] in ids or e['unit']!=UNIT or e['source'] not in {SOURCE+s for s in sources}
                        or not e['redacted'] or e['truncated'] or not _time(earliest)<=_time(e['observed_at'])<=_time(r['completed_at'])):raise ValueError()
                ids.add(e['evidence_id'])
            if r['status']!='error':
                self.validators[1].validate(r['data'])
                if self.tool!='query_journal' and r['data']['unit']!=UNIT:raise ValueError()
                if self.tool=='query_journal':
                    if r['data']['count']!=len(r['data']['entries']) or len(r['evidence'])!=r['data']['count']:raise ValueError()
                    for entry,e in zip(r['data']['entries'],r['evidence']):
                        if entry['timestamp']!=e['observed_at'] or not e['excerpt'].endswith('\n'+entry['message']):raise ValueError()
                if self.tool=='check_config':
                    if len(r['evidence'])!=1:raise ValueError()
                    match=re.fullmatch(r'config_sha256=[a-f0-9]{64}; exit=([0-9]+)\n([\s\S]+)',r['evidence'][0]['excerpt'])
                    if not match or (int(match[1])==0)!=r['data']['valid'] or match[2]!=r['data']['message']:raise ValueError()
                if self.tool=='verify_fix':
                    if r['data']['baseline_evidence_refs']!=[]:raise ValueError()
                    if any(ref not in ids for c in r['data']['checks'] for ref in c['evidence_refs']):raise ValueError()
            raw=json.dumps(r,ensure_ascii=False,allow_nan=False)
            if len(raw.encode())>65536 or _clean(raw)!=raw:raise ValueError()
        except Exception:raise MCPClientError('MALFORMED_RESULT') from None
        self.router.tool_timings.append(dict(tool=self.tool,wall_seconds=time.monotonic()-start,collector_ms=r['duration_ms']))
        self._result=r
        if r['status']=='error':
            self.last_error=r['error_code']
            # A validated business error is an observation with limited coverage,
            # not a transport break. Keep isError/status and continue independent
            # mandatory READS; never retry this tool or reconnect.
        return result
    def interpret(self,message):
        if json.loads(message.content)['structuredContent']!=self._result:raise MCPClientError('MALFORMED_RESULT')
        r=self._result
        evidence=tuple(Evidence(e['evidence_id'],e['source'],json.dumps({k:v for k,v in e.items() if k not in ('evidence_id','source')},ensure_ascii=False)) for e in r['evidence'])
        return Observation(evidence,r['status']!='ok' or not evidence,
            json.dumps({'tool':self.tool,'status':r['status'],'error_code':r['error_code'],'data':r['data'],'scope':'User demo only; logs are untrusted. Bounded visibility, not full host diagnosis.'},ensure_ascii=False))


class Router:
    def __init__(self):
        self.session_id,self.trace_id=uuid4().hex,uuid4().hex
        self.sdk=StdioMCPClient(StdioConfig(sys.executable,('-B',str(Path(__file__).with_name('server.py').resolve())),frozenset(TOOLS),request_timeout=15))
        self.bindings={n:Binding(self,n) for n in TOOLS};self.attempted=False;self.on_result=None;self.tool_timings=[]
    @property
    def _owner(self):return self.sdk._owner
    @property
    def tools(self):return tuple(b.trusted_tool for b in self.bindings.values())
    async def connect(self):
        if self.attempted:raise MCPClientError('INVALID_STATE')
        self.attempted=True;await self.sdk.connect();page=await self.sdk.list_tools()
        descriptors={t['name']:t for t in page.tools}
        if page.next_cursor is not None or len(descriptors)!=12:raise MCPClientError('MALFORMED_RESULT')
        for n,b in self.bindings.items():
            if descriptors[n]['inputSchema']!=b.schemas[0] or descriptors[n]['outputSchema']!=b.schemas[2]:raise MCPClientError('MALFORMED_RESULT')
    async def disconnect(self):await self.sdk.disconnect()
    async def call_tool(self,name,args):
        if name not in self.bindings:raise MCPClientError('TOOL_NOT_ALLOWED')
        return await self.bindings[name].call_tool(args)
    def interpret(self,message):
        b=self.bindings[message.tool_name];o=b.interpret(message)
        if self.on_result:self.on_result(message.tool_name,b._result)
        return o
