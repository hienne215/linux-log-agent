"""Local immutable incident records and bounded comparisons of validated snapshots."""
from copy import deepcopy
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from agent.cli.report_store import save_report, read_report, StoreError
from agent.llm.redaction import _clean
from agent.service_binding import memory_snapshot, inode_snapshot
from agent.incident_report import _MARKDOWN

ID = re.compile(r'[0-9a-f]{32}\Z')
PREFIX = '<!-- LLA_INCIDENT '


def now(): return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


def facts(name, result):
    """Counts/typed fields, not raw messages, process lists or sensitive addresses."""
    data = result['data']
    if data is None: return {'error': result['error_code']}
    keys = {
        'service_status': ('unit','load_state','active_state','sub_state'),
        'disk_usage': ('filesystem','used_percent','available_bytes'),
        'list_failed_units': ('count',), 'listening_ports': ('count',),
        'query_journal': ('count',), 'search_log': ('source_id','query','count'),
        'memory_oom_events': ('count','coverage'), 'failed_logins': ('count','coverage'),
        'detect_anomaly': ('insufficient_signals',), 'check_config': ('profile','valid'),
        'verify_fix': ('unit','overall_result'),
    }
    value = {k: deepcopy(data[k]) for k in keys.get(name, ()) if k in data}
    if name == 'disk_usage': value['inodes'] = inode_snapshot(result)
    if name == 'memory_oom_events': value['memory'] = memory_snapshot(result)
    if name == 'verify_fix':
        value['checks'] = [{'check_type': c['check_type'], 'result': c['result'],
                            'evidence_refs': list(c['evidence_refs'])} for c in data['checks']]
    if name == 'listening_ports':
        value['sockets'] = [{'protocol': p['protocol'], 'port': p['port']} for p in data['ports']]
    if name == 'detect_anomaly': value['finding_count'] = len(data['anomalies'])
    return value


def comparable(name, observation):
    # Evidence identities change on every read; compare outcomes, keep full refs in the ledger.
    values = deepcopy(observation['values'])
    if name == 'verify_fix':
        for check in values.get('checks', []): check.pop('evidence_refs', None)
    return {'values': values, 'status': observation['status'], 'truncated': observation['truncated']}


class SnapshotHistory:
    def __init__(self): self.records = {}
    def add(self, state, results, artifact):
        if state['cleanup_pending']: raise ValueError('CLEANUP_PENDING')
        record = {'id': state['id'], 'at': now(), 'scope': state['scope'],
                  'target': state.get('target','laptop này'), 'status': state['status'],
                  'mode': state.get('mode','chat'), 'tools': list(results),
                  'question': _clean(state.get('question',''))[:500],
                  'summary': _clean(state.get('summary',state.get('text','')))[:2000],
                  'elapsed_seconds': state.get('elapsed_seconds'),
                  'facts': {n: {'status': r['status'], 'truncated': r['truncated'],
                      'values': facts(n,r), 'evidence': [{k:e[k] for k in
                          ('evidence_id','source','observed_at','unit','redacted','truncated')} for e in r['evidence']]}
                      for n,r in results.items()}}
        # Input is the already validated canonical ledger; store detached copies.
        self.records[state['id']] = (deepcopy(record), artifact)
        while len(self.records)>10: self.records.pop(next(iter(self.records)))
        return deepcopy(record)
    def list(self): return [deepcopy(r[0]) for r in reversed(self.records.values())]
    def get(self, identity):
        if type(identity) is not str or not ID.fullmatch(identity) or identity not in self.records:
            raise ValueError('SNAPSHOT_NOT_FOUND')
        return self.records[identity]
    def compare(self, first, second):
        if first == second: raise ValueError('DISTINCT_SNAPSHOTS_REQUIRED')
        before,_ = self.get(first); after,_ = self.get(second)
        if before['target'] != after['target']: raise ValueError('TARGET_MISMATCH')
        if after['at'] <= before['at']: raise ValueError('TIME_ORDER')
        common = before['facts'].keys() & after['facts'].keys()
        if not common: raise ValueError('NO_COMMON_TOOLS')
        rows=[]
        for name in sorted(common):
            a,b = before['facts'][name], after['facts'][name]
            old_refs={e['evidence_id'] for e in a['evidence']};new_refs={e['evidence_id'] for e in b['evidence']}
            if old_refs & new_refs: raise ValueError('REUSED_EVIDENCE')
            rows.append({'tool': name, 'before': deepcopy(a), 'after': deepcopy(b),
                         'changed': comparable(name,a) != comparable(name,b),
                         'limited': any(x['status'] != 'ok' or x['truncated'] for x in (a,b))})
        return {'before': first, 'after': second, 'target': before['target'], 'rows': rows,
                'repair_verified': False,
                'limitation': 'So sánh hai lần quan sát; thay đổi không chứng minh quan hệ nhân quả hoặc đã sửa lỗi.'}


def validate_markdown(text):
    # Undo renderer escaping only for inspection, never for returned content.
    if type(text) is not str or len(text.encode('utf-8'))>70000:raise StoreError('REPORT_TOO_LARGE')
    decoded=html.unescape(re.sub(r'\\'+_MARKDOWN.pattern,r'\1',text))
    try:
        for _ in range(4):
            expanded=html.unescape(decoded)
            if expanded==decoded:break
            decoded=expanded
        else:raise ValueError()
        if _clean(decoded)!=decoded or not text.startswith(PREFIX):raise ValueError()
    except Exception:raise StoreError('UNSAFE_INCIDENT') from None


class IncidentArchive:
    """Only app-owned UUID report names, exclusive publication and private files."""
    def __init__(self, root=None):
        self.root = Path.home()/'.local/state/linux-log-agent/web-incidents' if root is None else Path(root)
    def _prepare(self, *, create=False):
        if create: self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd=os.open(self.root, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            info=os.fstat(fd)
            if info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700: raise StoreError('UNSAFE_ARCHIVE')
        finally:os.close(fd)
    def save(self, record, artifact, notes):
        if type(notes) is not str or len(notes.encode())>2048: raise StoreError('INVALID_NOTES')
        try:
            inspected=notes
            for _ in range(4):
                expanded=html.unescape(inspected)
                if expanded==inspected:break
                inspected=expanded
            else:raise StoreError('DATA_POLICY')
            cleaned=_clean(inspected)
            if cleaned!=inspected or inspected!=notes: notes='Ghi chú được ẩn vì có dữ liệu nhạy cảm hoặc encoding chưa tin cậy.'
        except Exception:raise StoreError('DATA_POLICY') from None
        identity=uuid4().hex
        metadata={'id':identity,'at':now(),'snapshot':record['id'],'target':record['target'],'status':record['status']}
        line=PREFIX+json.dumps(metadata,ensure_ascii=False)+' -->\n'
        safe=html.escape(notes,quote=True)
        safe=_MARKDOWN.sub(r'\\\1',safe)
        body=line+artifact+'\n## Ghi chú người dùng — chưa được xác minh\n\n'+''.join('> '+p+'\n' for p in safe.splitlines())
        validate_markdown(body)
        self._prepare(create=True)
        save_report('incident-'+identity+'.md',body,parent_path=self.root)
        return metadata
    def read(self, identity):
        if type(identity) is not str or not ID.fullmatch(identity): raise StoreError('INVALID_INCIDENT_ID')
        self._prepare()
        text=read_report('incident-'+identity+'.md',parent_path=self.root)
        validate_markdown(text)
        return text
    def list(self):
        if not self.root.exists(): return []
        self._prepare();directory=self.root/'reports'
        if not directory.exists():return []
        rows=[]
        # Listing is bounded. Read uses the existing no-follow FD checks.
        for path in sorted(directory.iterdir(),key=lambda p:p.name):
            if len(rows)>=100: break
            match=re.fullmatch(r'incident-([0-9a-f]{32})\.md',path.name)
            if not match:continue
            try:
                text=self.read(match[1]);first=text.splitlines()[0]
                meta=json.loads(first[len(PREFIX):-4])
                if (set(meta)!={'id','at','snapshot','target','status'} or meta['id']!=match[1]
                        or not ID.fullmatch(meta['snapshot'])):continue
                rows.append(meta)
            except (StoreError,ValueError,TypeError):continue
        return sorted(rows,key=lambda row:row['at'],reverse=True)
