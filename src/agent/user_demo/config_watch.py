"""Bounded, non-root change observations of the private demo config only.

inotify reports filesystem events, NOT the identity of the editor. This local
history is neither a canonical MCP observation nor an authenticated audit log.
"""
import ctypes
from copy import deepcopy
import difflib
import json
import os
from pathlib import Path
import re
import select
import struct
import threading
from uuid import uuid4

from .profile import ROOT, DemoFailure, digest, exclusive, private_read, ready
from .collect import stamp
from .rollback import safe_config

LIMIT = 131072
KEEP = 12
DIFF_LIMIT = 4096
_HEADER = struct.Struct('iIII')
_MASK = 0x00000008 | 0x00000004 | 0x00000080 | 0x00000100 | 0x00000200 | 0x00000040 | 0x00000400 | 0x00000800
_OVERFLOW = 0x00004000
_LOST = 0x00008000 | 0x00000400 | 0x00000800


def _diff(before, after):
    # Redact BOTH sides before computing a diff; raw config lives only in memory.
    from agent.llm.redaction import _PRIVATE
    if _PRIVATE.search(before.decode('utf-8')) or _PRIVATE.search(after.decode('utf-8')):
        raise DemoFailure('DIFF_REDACTION_UNCERTAIN')
    left = safe_config(before).splitlines(True)
    right = safe_config(after).splitlines(True)
    value = ''.join(difflib.unified_diff(left, right, fromfile='previous/nginx.conf', tofile='observed/nginx.conf'))
    clipped = len(value.encode()) > DIFF_LIMIT
    return value.encode()[:DIFF_LIMIT].decode('utf-8', errors='ignore'), clipped


def report_context(snapshot):
    """Only fixed metadata/validated IDs; never raw config or an invented MCP ID."""
    import html
    payload = dict(source=snapshot['source'], coverage=snapshot['coverage'],
        status=snapshot['status'], diagnosis_link=snapshot['diagnosis_link'],
        recent_changes=[{k: e[k] for k in ('change_id', 'observed_at', 'kind', 'before_sha256', 'after_sha256')}
                        for e in snapshot['events'][-3:]])
    return ('\n## Theo dõi thay đổi cấu hình — ứng dụng quan sát\n\n'
        'Chưa xác định người sửa. Thời điểm phát hiện không phải thời điểm sửa chính xác. '
        'Hash trùng chỉ liên kết cùng nội dung được kiểm tra; không tự chứng minh nguyên nhân. '
        'Không phải evidence MCP hoặc audit log độc lập; lịch sử chỉ có khi ứng dụng theo dõi.\n\n'
        '<pre>'+html.escape(json.dumps(payload, ensure_ascii=False, indent=2))+'</pre>\n')


class ConfigWatch:
    def __init__(self, *, root=None):
        self.root = ROOT if root is None else Path(root)
        self.path = self.root/'run/config-changes.json'
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = None
        self.fd = None
        self.before = None
        self.events = []
        self.current_hash = None
        self.status = 'not_started'
        self.coverage = 'STARTS_WITH_APPLICATION'
        self.error = None
        self.started_at = None

    def _load(self):
        try:
            from agent.llm.async_adapter import _decode
            value = _decode(private_read(self.path, cap=LIMIT))
        except FileNotFoundError:
            return None
        except Exception:
            raise DemoFailure('CHANGE_HISTORY_INVALID') from None
        try:
            if type(value) is not dict or set(value) != {'version', 'current_hash', 'events'} or value['version'] != 1:
                raise ValueError()
            if value['current_hash'] is not None and not re.fullmatch('[a-f0-9]{64}', value['current_hash']):
                raise ValueError()
            events = value['events']
            if type(events) is not list or len(events) > KEEP:
                raise ValueError()
            ids = set()
            for e in events:
                if type(e) is not dict or set(e) != {'change_id', 'observed_at', 'before_sha256', 'after_sha256', 'diff', 'diff_truncated', 'kind', 'actor'}:
                    raise ValueError()
                if not re.fullmatch('chg-[a-f0-9]{24}', e['change_id']) or e['actor'] is not None:
                    raise ValueError()
                if e['change_id'] in ids:
                    raise ValueError()
                ids.add(e['change_id'])
                from datetime import datetime
                if not e['observed_at'].endswith('Z') or datetime.fromisoformat(e['observed_at'].replace('Z', '+00:00')).utcoffset().total_seconds() != 0:
                    raise ValueError()
                for key in ('before_sha256', 'after_sha256'):
                    if e[key] is not None and not re.fullmatch('[a-f0-9]{64}', e[key]):
                        raise ValueError()
                if e['kind'] not in ('content_changed', 'changed_while_offline', 'read_unavailable') or type(e['diff_truncated']) is not bool:
                    raise ValueError()
                if type(e['diff']) is not str or len(e['diff'].encode()) > DIFF_LIMIT:
                    raise ValueError()
                # Strip diff markers before checking secret-bearing directives.
                lines = [line[1:] if line.startswith(('+', '-', ' ')) else line for line in e['diff'].splitlines(True)]
                plain = ''.join(lines)
                from agent.llm.redaction import _PRIVATE
                if _PRIVATE.search(plain) or safe_config(plain.encode()) != plain:
                    raise ValueError()
            self.events = events
            return value['current_hash']
        except Exception:
            raise DemoFailure('CHANGE_HISTORY_INVALID') from None

    def _save(self):
        raw = json.dumps(dict(version=1, current_hash=self.current_hash, events=self.events), ensure_ascii=False).encode()
        if len(raw) > LIMIT:
            raise DemoFailure('CHANGE_HISTORY_LIMIT')
        if self.path.exists() or self.path.is_symlink():
            private_read(self.path, cap=LIMIT)
        pending = self.path.with_name('pending-change-'+uuid4().hex)
        try:
            exclusive(pending, raw)
            os.replace(pending, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if pending.exists():
                pending.unlink()  # Only this call's unique file.

    def _record(self, old, new, kind, diff='', clipped=False):
        self.events.append(dict(change_id='chg-'+uuid4().hex[:24], observed_at=stamp(),
            before_sha256=old, after_sha256=new, diff=diff, diff_truncated=clipped, kind=kind, actor=None))
        self.events = self.events[-KEEP:]

    def start(self):
        with self.lock:
            if self.status != 'not_started':
                return
            try:
                ready(self.root)
                previous = self._load()
                libc = ctypes.CDLL(None, use_errno=True)
                libc.inotify_init1.argtypes = [ctypes.c_int]
                libc.inotify_init1.restype = ctypes.c_int
                libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
                libc.inotify_add_watch.restype = ctypes.c_int
                self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                if self.fd < 0:
                    self.fd = None
                    raise OSError()
                # Watch the directory so atomic editor/rollback replacements work.
                if libc.inotify_add_watch(self.fd, os.fsencode(self.root/'conf'), _MASK | 0x01000000 | 0x02000000) < 0:
                    raise OSError()
                self.before = ready(self.root)
                self.current_hash = digest(self.before)
                self.started_at = stamp()
                if previous is not None or self.events:
                    self.coverage = 'OFFLINE_GAP'
                if previous is not None and previous != self.current_hash:
                    self._record(previous, self.current_hash, 'changed_while_offline')
                self._save()
                self.status = 'watching'
                self.thread = threading.Thread(target=self._run, name='lla-config-watch', daemon=False)
                self.thread.start()
            except Exception as error:
                if self.fd is not None:
                    os.close(self.fd)
                    self.fd = None
                self.status = 'unavailable'
                self.error = error.code if isinstance(error, DemoFailure) else 'INOTIFY_UNAVAILABLE'

    def _events(self, data):
        offset = 0
        changed = False
        while offset < len(data):
            if len(data)-offset < _HEADER.size:
                raise DemoFailure('INOTIFY_INVALID_FRAME')
            _, mask, _, size = _HEADER.unpack_from(data, offset)
            offset += _HEADER.size
            if size > len(data)-offset:
                raise DemoFailure('INOTIFY_INVALID_FRAME')
            name = data[offset:offset+size].split(b'\0', 1)[0]
            offset += size
            if mask & _OVERFLOW:
                self.coverage = 'EVENTS_LOST'
                changed = True
            if mask & _LOST:
                raise DemoFailure('INOTIFY_WATCH_LOST')
            if name == b'nginx.conf':
                changed = True
        return changed

    def _observe(self):
        try:
            after = ready(self.root)
        except (OSError, DemoFailure):
            if self.current_hash is not None:
                self._record(self.current_hash, None, 'read_unavailable')
            self.current_hash = None
            self.before = None
            self.coverage = 'READ_GAP'
            self._save()
            return
        after_hash = digest(after)
        if after_hash == self.current_hash:
            return  # Multiple kernel events are not multiple proven edits.
        try:
            diff, clipped = _diff(self.before, after) if self.before is not None else ('', False)
        except (DemoFailure, UnicodeError, ValueError):
            diff, clipped = '[Diff withheld: redaction could not be verified.]', True
        self._record(self.current_hash, after_hash, 'content_changed', diff, clipped)
        self.current_hash = after_hash
        self.before = after
        self._save()

    def _run(self):
        try:
            while not self.stop.is_set():
                if not select.select([self.fd], [], [], .2)[0]:
                    continue
                with self.lock:
                    if self._events(os.read(self.fd, 65536)):
                        self._observe()
        except Exception as error:
            with self.lock:
                self.status = 'unavailable'
                self.error = error.code if isinstance(error, DemoFailure) else 'CHANGE_MONITOR_FAILED'

    def snapshot(self, results=None):
        with self.lock:
            value = dict(status=self.status, source='application.inotify.v1', file='<demo>/conf/nginx.conf',
                started_at=self.started_at, coverage=self.coverage, error=self.error, actor=None,
                current_sha256=self.current_hash, events=deepcopy(self.events), diagnosis_link=None)
        # Correlate checked bytes with a prior observed change, never infer an editor
        # or a causal chain merely from timestamps. Keep original evidence IDs.
        from .extraction import extract
        x = extract(results or {})
        if x:
            checked = (results or {})['check_config']
            match = re.search(r'config_sha256=([a-f0-9]{64});', checked['evidence'][0]['excerpt'])
            completed = checked.get('completed_at', '')
            event = next((e for e in reversed(value['events']) if match and e['after_sha256'] == match[1]
                and match[1] == value['current_sha256'] and e['observed_at'] <= completed), None)
            if event:
                value['diagnosis_link'] = dict(change_id=event['change_id'], file=x['file'], line=x['line'],
                    config_evidence_ids=x['config_evidence_ids'], log_evidence_ids=x['log_evidence_ids'],
                    log_matched=x['log_matched'], meaning='SAME_CHECKED_BYTES_NOT_PROOF_OF_EDITOR_OR_CAUSALITY')
        return value

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()  # Retain ownership until bounded reads/persistence finish.
        with self.lock:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            if self.status == 'watching':
                self.status = 'closed'
