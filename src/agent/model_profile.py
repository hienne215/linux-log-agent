"""Application-owned interactive model; historical Adapter/benchmarks unchanged."""
import json
from urllib.request import Request, build_opener, ProxyHandler
from agent.llm.ollama import OllamaConfig, _NoRedirect
from agent.llm.async_adapter import _decode
from agent.integration_demo.preflight import available_ram, MIN_RAM, PreflightError

MODEL = 'qwen2.5:1.5b'
MODEL_DIGEST = '65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b'

def interactive_config(**kwargs):
    # A question cannot choose a model, command, endpoint or resource limits.
    if set(kwargs) - {'max_tool_calls', 'structured_conclusion'}:
        raise ValueError('INVALID_PROFILE')
    return OllamaConfig(model=MODEL, **kwargs)

def check():
    """Metadata only. No model pull, inference, subprocess or fallback."""
    try:
        ram=available_ram()
        if ram<MIN_RAM:raise PreflightError('RAM_LOW')
        config=interactive_config()
        opener=build_opener(ProxyHandler({}),_NoRedirect())
        def read(path,body=None):
            request=Request(config.endpoint+path,data=None if body is None else json.dumps(body).encode(),
                            headers={'Content-Type':'application/json'})
            with opener.open(request,timeout=5) as r:
                raw=r.read(1024*1024+1)
                if len(raw)>1024*1024:raise PreflightError('METADATA_LIMIT')
                return _decode(raw)
        models=read('/api/tags')['models']
        model=next((m for m in models if m.get('name')==MODEL),None)
        if model is None:raise PreflightError('MODEL_NOT_FOUND')
        if model.get('digest','').removeprefix('sha256:') != MODEL_DIGEST:
            raise PreflightError('MODEL_DIGEST_MISMATCH')
        show=read('/api/show',{'model':MODEL})
        if 'tools' not in show.get('capabilities',[]):raise PreflightError('TOOLS_UNSUPPORTED')
        return {'model':MODEL,'digest':model['digest'],'available_ram_gib':ram/1024**3,
                'inference_attempts':0,'mcp_subprocesses':0}
    except PreflightError:raise
    except Exception:raise PreflightError('METADATA_UNAVAILABLE') from None
