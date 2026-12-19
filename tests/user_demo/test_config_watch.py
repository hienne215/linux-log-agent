"""Real Linux inotify on disposable files; no service/approval/model operations."""
import json
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

from agent.user_demo.config_watch import ConfigWatch, KEEP, report_context
from agent.user_demo.profile import digest, exclusive


class ConfigWatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        os.chmod(self.root, 0o700)
        for name in ('conf', 'logs', 'run', 'history'):
            (self.root/name).mkdir(mode=0o700)
        self.file = self.root/'conf/nginx.conf'
        exclusive(self.file, b'worker_processes 1;\n')
        self.watchers = []
        self.addCleanup(self.close_watchers)

    def close_watchers(self):
        for watcher in self.watchers:
            watcher.close()

    def watch(self):
        watcher = ConfigWatch(root=self.root)
        self.watchers.append(watcher)
        watcher.start()
        self.assertEqual(watcher.status, 'watching', watcher.error)
        return watcher

    def replace(self, data):
        pending = self.root/'conf/editor-temp'
        exclusive(pending, data)
        os.replace(pending, self.file)

    def until(self, watcher, count=1):
        deadline = time.monotonic()+3
        while time.monotonic() < deadline:
            value = watcher.snapshot()
            if len(value['events']) >= count:
                return value
            time.sleep(.01)
        self.fail('No inotify observation: '+str(watcher.snapshot()))

    def test_initial_baseline_does_not_invent_historical_edits(self):
        w = self.watch()
        s = w.snapshot()
        self.assertEqual(s['events'], [])
        self.assertIsNone(s['actor'])
        self.assertEqual(s['source'], 'application.inotify.v1')
        self.assertIsNone(s['diagnosis_link'])

    def test_atomic_replacement_and_in_place_save_have_real_redacted_diff(self):
        w = self.watch()
        self.replace(b'worker_processes wrong;\n')
        first = self.until(w)['events'][-1]
        self.assertIn('-worker_processes 1;', first['diff'])
        self.assertIn('+worker_processes wrong;', first['diff'])
        self.assertIsNone(first['actor'])
        self.assertEqual(first['after_sha256'], digest(self.file.read_bytes()))
        self.file.write_bytes(b'worker_processes 2;\n')
        self.assertEqual(self.until(w, 2)['events'][-1]['after_sha256'], digest(self.file.read_bytes()))

    def test_unrelated_file_and_identical_save_do_not_count_as_changes(self):
        w = self.watch()
        exclusive(self.root/'conf/unrelated.conf', b'not watched')
        self.replace(self.file.read_bytes())
        # Directly drain eventual events; identical bytes are not a proven edit.
        with w.lock:
            w._observe()
        self.assertEqual(w.snapshot()['events'], [])

    def test_secret_is_redacted_before_diff_or_persistence(self):
        w = self.watch()
        secret = b'watch-test-only-canary'
        self.replace(b'worker_processes 1;\nset $MYSQL_PWD '+secret+b';\n')
        event = self.until(w)['events'][-1]
        self.assertNotIn(secret.decode(), event['diff'])
        self.assertIn('REDACTED', event['diff'])
        w.close()
        self.assertNotIn(secret, w.path.read_bytes())
        self.assertEqual(w.path.stat().st_mode & 0o777, 0o600)
        # Safe history is readable on restart, but not an authenticated audit log.
        self.watch()

    def test_invalid_encoding_withholds_diff_without_raw_error(self):
        w = self.watch()
        self.replace(b'worker_processes \xff;\n')
        event = self.until(w)['events'][-1]
        self.assertTrue(event['diff_truncated'])
        self.assertIn('withheld', event['diff'])

    def test_credentials_on_both_sides_never_reach_diff(self):
        from agent.user_demo.config_watch import _diff
        from agent.user_demo.profile import DemoFailure
        before = b'proxy_set_header Authorization "Bearer test-only-before-canary";\n# endpoint=http://demo-user:demo-password@localhost/\n'
        after = b'proxy_set_header Authorization "Bearer test-only-after-canary";\n# MYSQL_PWD=demo-password\n'
        text, _ = _diff(before, after)
        for secret in ('test-only-before-canary', 'test-only-after-canary', 'demo-password'):
            self.assertNotIn(secret, text)
        with self.assertRaises(DemoFailure):
            _diff(b'worker_processes 1;\n', b'# -----BEGIN PRIVATE KEY-----\n# synthetic fixture only\n')

    def test_duplicate_history_ids_and_editor_claims_are_rejected(self):
        w = self.watch()
        self.replace(b'worker_processes 8;\n')
        self.until(w)
        w.close()
        value = json.loads(w.path.read_text())
        for invalid in ('duplicate', 'editor'):
            copy = json.loads(json.dumps(value))
            if invalid == 'duplicate':
                copy['events'].append(copy['events'][0].copy())
            else:
                copy['events'][0]['actor'] = 'unverified-editor'
            w.path.write_text(json.dumps(copy))
            rejected = ConfigWatch(root=self.root)
            self.watchers.append(rejected)
            rejected.start()
            self.assertEqual(rejected.error, 'CHANGE_HISTORY_INVALID')

    def test_offline_change_is_detected_without_inventing_edit_time_or_diff(self):
        w = self.watch()
        w.close()
        self.replace(b'worker_processes 3;\n')
        resumed = self.watch().snapshot()
        event = resumed['events'][-1]
        self.assertEqual(event['kind'], 'changed_while_offline')
        self.assertEqual(event['diff'], '')
        self.assertEqual(resumed['coverage'], 'OFFLINE_GAP')
        self.assertIsNone(event['actor'])

    def test_symlink_is_not_read_and_watching_continues_after_safe_replacement(self):
        w = self.watch()
        other = self.root/'private'
        exclusive(other, b'outside-canary')
        self.file.unlink()
        self.file.symlink_to(other)
        event = self.until(w)['events'][-1]
        self.assertEqual(event['kind'], 'read_unavailable')
        self.assertIsNone(event['after_sha256'])
        self.assertNotIn('outside-canary', json.dumps(w.snapshot()))
        self.replace(b'worker_processes 4;\n')
        self.assertEqual(self.until(w, 2)['events'][-1]['after_sha256'], digest(self.file.read_bytes()))
        self.assertEqual(other.read_bytes(), b'outside-canary')

    def test_unsafe_or_malformed_history_is_not_overwritten(self):
        path = self.root/'run/config-changes.json'
        exclusive(path, b'{"version":1,"version":2}')
        w = ConfigWatch(root=self.root)
        self.watchers.append(w)
        w.start()
        self.assertEqual(w.status, 'unavailable')
        self.assertEqual(w.error, 'CHANGE_HISTORY_INVALID')
        self.assertEqual(path.read_bytes(), b'{"version":1,"version":2}')
        self.assertIsNone(w.fd)

    def test_retention_is_bounded_and_secret_history_is_rejected(self):
        w = self.watch()
        with w.lock:
            for i in range(KEEP+5):
                w._record('a'*64, 'b'*64, 'content_changed', 'diff')
            w._save()
        w.close()
        self.assertEqual(len(w.snapshot()['events']), KEEP)
        value = json.loads(w.path.read_text())
        value['events'][0]['diff'] = '+set $MYSQL_PWD hidden-test-canary;\n'
        w.path.write_text(json.dumps(value))
        corrupt = ConfigWatch(root=self.root)
        self.watchers.append(corrupt)
        corrupt.start()
        self.assertEqual(corrupt.error, 'CHANGE_HISTORY_INVALID')

    def test_overflow_is_marked_and_invalid_frame_is_rejected(self):
        w = self.watch()
        from agent.user_demo.profile import DemoFailure
        with w.lock:
            self.assertTrue(w._events(struct.pack('iIII', -1, 0x4000, 0, 0)))
            self.assertEqual(w.coverage, 'EVENTS_LOST')
            with self.assertRaises(DemoFailure):
                w._events(b'broken')
            with self.assertRaises(DemoFailure):
                w._events(struct.pack('iIII', 1, 8, 0, 200))
            with self.assertRaises(DemoFailure):
                w._events(struct.pack('iIII', 1, 0x8000, 0, 0))

    def result(self, content_hash):
        message = 'unknown directive "worker_processess" in <demo>/conf/nginx.conf:2'
        return dict(check_config=dict(status='ok', data=dict(valid=False, message=message),
            completed_at='2099-01-01T00:00:00.000000Z', evidence=[dict(evidence_id='real-config-id',
            source='collector.user_demo.nginx.test.v1', excerpt='config_sha256='+content_hash+'; exit=1\n'+message)]),
            query_journal=dict(evidence=[dict(evidence_id='real-log-id', source='collector.user_demo.journal.user.v1', excerpt=message)]))

    def test_link_requires_exact_checked_hash_and_preserves_original_evidence(self):
        w = self.watch()
        self.replace(b'worker_processess 1;\n')
        s = self.until(w)
        results = self.result(s['current_sha256'])
        link = w.snapshot(results)['diagnosis_link']
        self.assertEqual(link['config_evidence_ids'], ['real-config-id'])
        self.assertEqual(link['log_evidence_ids'], ['real-log-id'])
        self.assertEqual(link['line'], 2)
        self.assertIn('NOT_PROOF', link['meaning'])
        self.assertIsNone(w.snapshot(self.result('0'*64))['diagnosis_link'])
        results['check_config']['completed_at'] = '2000-01-01T00:00:00Z'
        self.assertIsNone(w.snapshot(results)['diagnosis_link'])

    def test_valid_or_missing_evidence_does_not_turn_edit_into_cause(self):
        w = self.watch()
        self.replace(b'worker_processes 5;\n')
        s = self.until(w)
        results = self.result(s['current_sha256'])
        results['check_config']['data']['valid'] = True
        self.assertIsNone(w.snapshot(results)['diagnosis_link'])
        self.assertIsNone(w.snapshot({})['diagnosis_link'])

    def test_close_reaps_thread_closes_fd_and_is_idempotent(self):
        w = self.watch()
        fd = w.fd
        w.close()
        self.assertFalse(w.thread.is_alive())
        with self.assertRaises(OSError):
            os.fstat(fd)
        w.close()
        self.assertEqual(w.status, 'closed')

    def test_inotify_failure_does_not_claim_watching(self):
        w = ConfigWatch(root=self.root)
        self.watchers.append(w)
        with patch('agent.user_demo.config_watch.ctypes.CDLL', side_effect=OSError()):
            w.start()
        self.assertEqual(w.status, 'unavailable')
        self.assertIsNone(w.thread)
        self.assertIsNone(w.fd)

    def test_report_labels_observation_not_editor_or_mcp_evidence(self):
        w = self.watch()
        self.replace(b'worker_processes 6;\n')
        text = report_context(self.until(w))
        self.assertIn('Chưa xác định người sửa', text)
        self.assertIn('Không phải evidence MCP', text)
        self.assertNotIn('worker_processes 6', text)  # No raw config in report.
