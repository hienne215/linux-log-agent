"""No-match is distinct from inaccessible history; all IO here is synthetic."""
import json,unittest
from unittest.mock import AsyncMock,patch
from agent.diagnostics import system_diagnostics as source
from agent.diagnostics.journal_policy import window

BOOT='12345678-1234-4234-8234-123456789abc'
META=json.dumps([dict(index=0,boot_id=BOOT.replace('-',''),first_entry=1,last_entry=2)]).encode()

class EmptyJournalTests(unittest.IsolatedAsyncioTestCase):
 async def collect(self,tool,reply,metadata=(0,META,b'')):
  with patch.object(source,'run',AsyncMock(side_effect=[reply,metadata])) as run,patch.object(
      source,'boot_id',return_value=BOOT.replace('-',''),create=True),patch.object(
      source,'ram_snapshot',return_value=dict(MemTotal=8*1024**3,MemAvailable=2*1024**3)),patch.object(
      source,'auth_files',side_effect=source.SourceError('UNSUPPORTED')):
   data,ev=await source.collect_events(tool,{**window(), 'limit':100})
  return data,ev,run
 async def test_no_matches_with_readable_current_boot_is_empty_not_unavailable(self):
  for tool in ('memory_oom_events','failed_logins'):
   for payload in (b'',b'-- No entries --\n'):
    with self.subTest(tool=tool,payload=payload):
     data,ev,run=await self.collect(tool,(1,payload,b''))
     self.assertEqual(data['count'],0);self.assertEqual(data['events'],[])
     self.assertEqual(data['coverage'][0]['status'],'ok')
     self.assertIsNone(data['coverage'][0]['oldest_available_at'])
     self.assertTrue(ev);self.assertEqual(run.await_count,2)
     self.assertIn('--list-boots',run.await_args_list[1].args[0])
 async def test_clock_adjustment_metadata_does_not_invent_history_coverage(self):
  reversed_times=json.dumps([dict(index=0,boot_id=BOOT.replace('-',''),first_entry=20,last_entry=10)]).encode()
  data,_,_=await self.collect('memory_oom_events',(1,b'',b''),(0,reversed_times,b''))
  self.assertEqual(data['coverage'][0]['status'],'ok')
  self.assertIsNone(data['coverage'][0]['oldest_available_at'])
 async def test_no_matches_without_boot_metadata_never_claims_source_ok(self):
  for metadata in [(1,b'',b''),(0,b'[]',b''),(0,b'not-json',b''),
      (0,json.dumps([dict(index=-1,boot_id='a'*32,first_entry=1,last_entry=2)]).encode(),b'')]:
   with self.subTest(metadata=metadata):
    data,_,_=await self.collect('memory_oom_events',(1,b'',b''),metadata)
    self.assertEqual(data['coverage'][0]['status'],'unavailable')
 async def test_permission_diagnostic_is_not_empty_success_and_does_not_probe(self):
  data,_,run=await self.collect('memory_oom_events',(1,b'',b'Permission denied'))
  self.assertEqual(data['coverage'][0]['status'],'permission_denied');self.assertEqual(run.await_count,1)
 async def test_nonempty_error_payload_never_becomes_an_empty_success(self):
  data,_,run=await self.collect('memory_oom_events',(1,b'{"secret":"not-a-record"}',b''))
  self.assertEqual(data['coverage'][0]['status'],'unavailable');self.assertEqual(run.await_count,1)
 async def test_regular_empty_success_needs_no_extra_command(self):
  data,_,run=await self.collect('memory_oom_events',(0,b'',b''))
  self.assertEqual(data['coverage'][0]['status'],'ok');self.assertEqual(run.await_count,1)

if __name__=='__main__':unittest.main()
