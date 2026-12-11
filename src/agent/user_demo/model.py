"""Fixed demo-only model profiles and explicit no-generation warmup."""
import json
import time
from urllib.request import Request, build_opener, ProxyHandler
from agent.llm.ollama import OllamaConfig, _NoRedirect
from agent.llm.async_adapter import _decode
from agent.integration_demo.preflight import available_ram, MIN_RAM
from .profile import DemoFailure

# The comparison harness may select only these pinned application profiles.
PROFILES = {
    'qwen2.5:1.5b': '65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b',
    'qwen3.5:0.8b': 'de63045f29755d4721c09d54c9b45c2dadb644f4fd7d604d4cac90d96049971c',
}
DEFAULT_MODEL = 'qwen2.5:1.5b'  # Changed only after the measured comparison.


def config(model=None):
    name = DEFAULT_MODEL if model is None else model
    if name not in PROFILES:raise DemoFailure('MODEL_DENIED')
    return OllamaConfig(model=name, num_ctx=2048, num_predict=256,
                        structured_conclusion=True, conclusion_max_chars=180, think=False, keep_alive='15m')


def _request(path, body=None, timeout=10):
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request('http://127.0.0.1:11434'+path,
        data=None if body is None else json.dumps(body).encode(), headers={'Content-Type':'application/json'})
    with opener.open(request, timeout=timeout) as response:
        raw=response.read(1048577)
    if len(raw)>1048576:raise DemoFailure('OUTPUT_LIMIT')
    return _decode(raw)


def warmup(model=None):
    """Empty messages load the model; no prompt, tools or generated answer."""
    c=config(model)
    if available_ram()<MIN_RAM:raise DemoFailure('RAM_LOW')
    try:
        tag=next(m for m in _request('/api/tags')['models'] if m.get('name')==c.model)
        if tag.get('digest')!=PROFILES[c.model]:raise DemoFailure('MODEL_DIGEST_MISMATCH')
        start=time.monotonic()
        r=_request('/api/chat',dict(model=c.model,messages=[],stream=False,think=False,
            keep_alive='15m',options={'num_ctx':c.num_ctx,'num_predict':c.num_predict,'num_thread':c.num_thread}),45)
        if r.get('done') is not True or r.get('message',{}).get('content') or r.get('message',{}).get('thinking') or r.get('eval_count',0) != 0:
            raise DemoFailure('WARMUP_INVALID')
        return dict(model=c.model,digest=tag['digest'],wall_seconds=time.monotonic()-start,
                    load_seconds=r['load_duration']/1e9 if type(r.get('load_duration')) is int else None,generated_tokens=r.get('eval_count',0))
    except DemoFailure:raise
    except Exception:raise DemoFailure('WARMUP_FAILED') from None
