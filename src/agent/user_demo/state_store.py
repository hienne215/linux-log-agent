"""Private bounded snapshots, not authentication or model-owned paths."""
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from agent.llm.async_adapter import _decode
from agent.llm.redaction import _clean
from .profile import ROOT, DemoFailure, ready, private_read, exclusive

LIMIT=1024*1024


class StateStore:
    def __init__(self,name,*,root=None):
        if name not in ('demo','rollback','system'):raise ValueError('INVALID_STATE_NAME')
        self.name=name;self.root=ROOT if root is None else Path(root)
        self.path=self.root/'run'/('web-'+name+'-state.json')

    def _validate_privacy(self,value):
        inspected=deepcopy(value)
        if self.name=='demo':
            state=inspected.get('payload',{}).get('state',{})
            # These two fields are checked Nginx source context, not embedded
            # JSON. Keep format handling as narrow as the rollback diff below.
            seen=set()
            for context in (state.get('extraction'), (state.get('audit') or {}).get('extraction')):
                if type(context) is not dict or 'line_preview' not in context:continue
                if id(context) in seen:continue
                seen.add(id(context))
                from .rollback import safe_config
                text=context['line_preview']
                if (type(text) is not str or len(text.encode())>960 or '\n' in text or '\r' in text
                        or context.get('context_status')!='HASH_MATCHED'
                        or context.get('file')!='<demo>/conf/nginx.conf'
                        or type(context.get('line')) is not int or not 1<=context['line']<=1000000
                        or text.lstrip().startswith(('{','[')) or safe_config(text.encode())!=text):raise ValueError()
                grammar=text.replace('{',' ').replace('}',' ')
                if _clean(grammar)!=grammar:raise ValueError()
                context['line_preview']='[validated redacted Nginx source line]'
        # A config diff is Nginx grammar, not a JSON fragment. Reuse the same
        # format-aware filter used to create it; never relax model redaction.
        action=inspected.get('payload',{}).get('action') if self.name=='rollback' else None
        if type(action) is dict and 'diff' in action:
            from .rollback import safe_config
            diff=action['diff']
            if type(diff) is not str or safe_config(diff.encode())!=diff:raise ValueError()
            action['diff']='[validated redacted config diff]'
        raw=json.dumps(inspected,ensure_ascii=False,allow_nan=False)
        if _clean(raw)!=raw:raise ValueError()

    def load(self):
        ready(self.root)
        try:raw=private_read(self.path,cap=LIMIT).decode('utf-8')
        except FileNotFoundError:return None
        except Exception:raise DemoFailure('SAVED_STATE_INVALID') from None
        try:
            value=_decode(raw)
            if (type(value) is not dict or set(value)!= {'version','payload'}
                    or value['version']!=1 or type(value['payload']) is not dict):raise ValueError()
            self._validate_privacy(value)
            return value['payload']
        except Exception:raise DemoFailure('SAVED_STATE_INVALID') from None

    def save(self,payload):
        ready(self.root)
        pending=self.path.with_name('pending-state-'+uuid4().hex)
        try:
            value=dict(version=1,payload=payload)
            raw=json.dumps(value,ensure_ascii=False,allow_nan=False)
            if len(raw.encode())>LIMIT:raise ValueError()
            self._validate_privacy(value)
            # Refuse symlink/unowned existing targets, even though replace itself
            # would not follow a symlink. Never change its permissions to proceed.
            if self.path.exists() or self.path.is_symlink():private_read(self.path,cap=LIMIT)
            exclusive(pending,raw.encode())
            os.replace(pending,self.path)
            directory=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(directory)
            finally:os.close(directory)
        except Exception:raise DemoFailure('STATE_SAVE_FAILED') from None
        finally:
            if pending.exists():pending.unlink()  # Only this call's unique file.


def retire_after_operator_reset():
    """Explicit healthy reset closes uncertainty; never asserts the old job ran."""
    for name in ('rollback','demo'):
        store=StateStore(name)
        if store.path.exists():
            previous=store.load() if name=='demo' else None
            store.save(dict(action=None,event='operator_reset') if name=='rollback'
                else dict(state=dict(phase='idle',cleanup_pending=False),report=None,
                    history=(previous or {}).get('history',[])))
