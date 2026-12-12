"""Stale close timers are retired under the menu lock, not replayed or ignored."""
import subprocess,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from control_plane import demo
from control_plane.approval import ApprovalError

class DemoTimerTests(unittest.TestCase):
 def enable(self,*,cleanup_state=b'inactive',load=b'loaded'):
  events=[];timer=[load==b'loaded'];policy=SimpleNamespace(environment_id='linux-log-lab-hien',version='p1')
  def run(*args,**kw):
   events.append(args)
   if args==('/usr/bin/systemctl','stop','lla-demo-close.timer'):timer[0]=False
   if args[0]=='/usr/bin/systemd-run':
    if timer[0]:raise subprocess.CalledProcessError(1,args)
    timer[0]=True
  def probe(argv,**kw):
   if '--property=ActiveState' in argv:return SimpleNamespace(returncode=0,stdout=cleanup_state+b'\n')
   if '--property=LoadState' in argv:return SimpleNamespace(returncode=0,stdout=load+b'\n')
   return SimpleNamespace(returncode=3)
  with tempfile.TemporaryDirectory() as folder:
   with patch.object(demo,'OVERLAY',Path(folder)/'overlay.json'),patch.object(demo,'deployment',return_value=({'approval':SimpleNamespace(pw_gid=123)},policy,b'x'*32,False)),patch.object(demo.os,'geteuid',return_value=0),patch.object(demo.os,'fchown'),patch.object(demo,'run',side_effect=run),patch.object(demo.subprocess,'run',side_effect=probe),patch.object(Path,'exists',return_value=False),patch.object(demo,'close_gate'):
    demo.enable_gate()
  return events
 def test_stale_timer_does_not_break_next_menu_and_is_replaced_before_write_opt_in(self):
  events=self.enable()
  stop=events.index(('/usr/bin/systemctl','stop','lla-demo-close.timer'))
  mount=next(i for i,x in enumerate(events) if x[:2]==('/usr/bin/mount','--bind'))
  self.assertLess(stop,mount)
  self.assertEqual(sum(x[0]=='/usr/bin/systemd-run' for x in events),1)
  self.assertFalse(any('nginx.service' in x or 'restart' in x for x in events))
 def test_running_old_cleanup_must_not_be_killed_or_reopened(self):
  for state in (b'active',b'activating',b'deactivating',b'unknown'):
   with self.subTest(state=state),self.assertRaises(ApprovalError) as caught:self.enable(cleanup_state=state)
   self.assertEqual(caught.exception.code,'BUSY')
 def test_absent_timer_needs_no_stop_but_still_has_new_close_deadline(self):
  events=self.enable(load=b'not-found')
  self.assertNotIn(('/usr/bin/systemctl','stop','lla-demo-close.timer'),events)
  self.assertEqual(sum(x[0]=='/usr/bin/systemd-run' for x in events),1)

if __name__=='__main__':unittest.main()
