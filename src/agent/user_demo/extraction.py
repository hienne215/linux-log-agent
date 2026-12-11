"""Deterministic extraction from validated nginx -t; never an AI diagnosis."""
import re

_LOCATION = re.compile(r'(?P<file><demo>/conf/nginx\.conf):(?P<line>[1-9][0-9]{0,6})(?![0-9])')


def diagnostic_line(text):
    for line in text.splitlines():
        if _LOCATION.search(line):
            # Strip only nginx's timestamp/severity/PID prefix, not its diagnostic.
            return re.sub(r'^.*?\[[a-z]+\]\s*(?:[0-9]+#[0-9]+:\s*)?', '', line).strip()
    return None


def extract(results):
    config = results.get('check_config', {})
    if config.get('status') != 'ok' or config.get('data', {}).get('valid') is not False:
        return None
    text = config['data']['message']
    match = _LOCATION.search(text)
    if not match:
        return None  # No invented location for file-less diagnostics.
    location = match.group()
    configs = [e['evidence_id'] for e in config['evidence']
               if e['source'].endswith('nginx.test.v1') and e['excerpt'].endswith('\n'+text)]
    if not configs:
        return None
    diagnostic=diagnostic_line(text)
    logs = [e['evidence_id'] for e in results.get('query_journal', {}).get('evidence', [])
            if e['source'].endswith('journal.user.v1') and diagnostic_line(e['excerpt']) == diagnostic]
    return dict(origin='application', label='Ứng dụng trích xuất từ nginx -t (không phải AI)',
                file=match['file'], line=int(match['line']), diagnostic=text,
                config_evidence_ids=configs, log_evidence_ids=logs,
                log_matched=bool(logs))


def with_context(results):
    """Read only the SAME checked config hash; redact before UI/model projection.

    This is explicitly application context, not a new collector evidence ID.
    A concurrent edit makes the context unavailable, never silently stale.
    """
    x=extract(results)
    if not x:return None
    from .profile import ready,digest,DemoFailure
    from .rollback import safe_config
    try:
        content=ready()
        expected=re.search(r'config_sha256=([a-f0-9]{64});',results['check_config']['evidence'][0]['excerpt'])
        if not expected or digest(content)!=expected[1]:
            return dict(x,context_status='CONFIG_CHANGED')
        lines=safe_config(content).splitlines()
        if x['line']<=len(lines):
            x.update(line_preview=lines[x['line']-1][:240],context_status='HASH_MATCHED')
        else:x['context_status']='NO_SOURCE_LINE'
    except (OSError,ValueError,UnicodeError,DemoFailure):
        x['context_status']='UNAVAILABLE'
    return x
