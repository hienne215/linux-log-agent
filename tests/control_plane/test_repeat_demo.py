"""Repeatable, separately confirmed actions. Fake D-Bus only; no Linux writes."""
import asyncio
from datetime import datetime,timezone
from pathlib import Path
import sqlite3,tempfile,unittest
from unittest.mock import AsyncMock,patch
from control_plane.approval import ApprovalCoordinator,ApprovalError,GrantCodec,Policy
from control_plane.state import CoordinatorState
from control_plane.ledger import HelperLedger,JobResult
from control_plane.helper import HelperRunner
from control_plane.systemd import SystemdJob
from control_plane.protocol import ApprovalEndpoint,Port
from control_plane.runtime import ApprovalService
from test_helper import FakeBus,JOB

class RepeatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        p=Path(self.temp.name);self.a=p/'approval';self.h=p/'helper'
        self.a.mkdir(mode=0o700);self.h.mkdir(mode=0o700)
        self.policy=Policy('synthetic-lab','p1',15001,15002,frozenset({15003}))
        self.codec=GrantCodec(self.policy,b'x'*32,'epoch-one')
        self.store=CoordinatorState(self.a,self.codec);self.addCleanup(self.store.close)
        self.core=ApprovalCoordinator(self.codec,store=self.store)
        self.ledger=HelperLedger(self.h,self.codec);self.addCleanup(self.ledger.close)
        self.session=self.core.open_session(peer_uid=15003)

    def grant(self):
        a=self.core.propose(peer_uid=15001,session_id=self.session,trace_id='test-trace',unit='nginx.service',evidence_ids=['synthetic-evidence'])
        return a,self.core.approve(a.action_id,peer_uid=15003)

    async def test_two_completed_actions_use_new_ids_grants_and_fresh_bus_owners(self):
        buses=[]
        def factory():
            bus=FakeBus();buses.append(bus);return SystemdJob(bus)
        runner=HelperRunner(self.ledger,factory)
        previous=None
        for _ in range(2):
            action,grant=self.grant()
            if previous:self.assertNotEqual(action.action_id,previous)
            result=await runner.execute(grant,peer_uid=15002)
            self.assertTrue(result.attempt.executed);self.assertFalse(result.cleanup_pending)
            self.core.complete(action.action_id,peer_uid=15002)
            with self.assertRaises(ApprovalError):await runner.execute(grant,peer_uid=15002)
            # A rejected replay may create/close a driver, but must never write.
            previous=action.action_id
        self.assertEqual(sum(len(b.writes) for b in buses),2)
        self.assertTrue(all(not b.connected for b in buses))
        self.assertEqual(len([b for b in buses if b.writes]),2)
        self.assertFalse(runner.cleanup_pending)
        with sqlite3.connect(self.h/'ledger.sqlite') as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM audit').fetchone()[0],2)

    async def test_job_done_without_cleanup_is_still_locked(self):
        action,grant=self.grant();bus=FakeBus();bus.release_cleanup.clear()
        runner=HelperRunner(self.ledger,lambda:SystemdJob(bus))
        outcome=await runner.execute(grant,peer_uid=15002,cleanup_seconds=.01)
        self.assertTrue(outcome.attempt.executed);self.assertTrue(outcome.cleanup_pending)
        # Even a second correctly signed action cannot bypass helper cleanup.
        other_core=ApprovalCoordinator(self.codec)
        session=other_core.open_session(peer_uid=15003)
        other=other_core.propose(peer_uid=15001,session_id=session,trace_id='other',unit='nginx.service',evidence_ids=['synthetic-evidence'])
        token=other_core.approve(other.action_id,peer_uid=15003)
        with self.assertRaises(ApprovalError):self.ledger.consume(token,peer_uid=15002)
        bus.release_cleanup.set();self.assertTrue(await runner.finish_cleanup())
        self.core.complete(action.action_id,peer_uid=15002)
        self.ledger.consume(token,peer_uid=15002)  # fresh explicit grant only
        self.assertEqual(len(bus.writes),1)

    async def test_unknown_failed_and_cancelled_jobs_never_release_unit(self):
        for index,result in enumerate([JobResult(JOB,error_code='TIMEOUT'),JobResult(JOB,'failed'),JobResult(JOB,'canceled')]):
            folder=self.h/str(index);folder.mkdir(mode=0o700)
            core=ApprovalCoordinator(self.codec);session=core.open_session(peer_uid=15003)
            a=core.propose(peer_uid=15001,session_id=session,trace_id='unknown',unit='nginx.service',evidence_ids=['synthetic-evidence'])
            grant=core.approve(a.action_id,peer_uid=15003)
            with HelperLedger(folder,self.codec) as ledger:
                ledger.consume(grant,peer_uid=15002);ledger.finish(a.action_id,result)
                with self.assertRaises(ApprovalError):ledger.confirm_cleanup(a.action_id)
                self.assertEqual(ledger.status(a.action_id).outcome,result.outcome)

    async def test_completed_receipt_survives_reopen_without_replaying_old_approval(self):
        action,grant=self.grant();runner=HelperRunner(self.ledger,lambda:SystemdJob(FakeBus()))
        await runner.execute(grant,peer_uid=15002)
        self.core.complete(action.action_id,peer_uid=15002)
        self.store.close();self.ledger.close()
        self.store=CoordinatorState(self.a,self.codec);self.addCleanup(self.store.close)
        self.core=ApprovalCoordinator(self.codec,store=self.store)
        self.ledger=HelperLedger(self.h,self.codec);self.addCleanup(self.ledger.close)
        self.session=self.core.open_session(peer_uid=15003)
        next_action,next_grant=self.grant()
        self.assertNotEqual(next_action.action_id,action.action_id)
        self.ledger.consume(next_grant,peer_uid=15002)
        with self.assertRaises(ApprovalError):self.core.approve(action.action_id,peer_uid=15003)
        with self.assertRaises(ApprovalError):self.ledger.consume(grant,peer_uid=15002)

    async def test_only_authenticated_helper_success_with_cleanup_releases_coordinator(self):
        action,grant=self.grant();endpoint=ApprovalEndpoint(self.core)
        fields={k:getattr(action,k) for k in ('action_id','session_id','trace_id','environment_id')}
        good=dict(fields,unit='nginx.service',outcome='succeeded',executed=True,job_path=JOB,job_result='done',error_code=None,cleanup_pending=False)
        class Handoff:
            async def read_status(inner,channel,a):return dict(response)
        service=ApprovalService(endpoint,Handoff(),write_enabled=True,helper_connect=AsyncMock(return_value=object()))
        for change in [{'cleanup_pending':True},{'executed':None,'outcome':'execution_unknown'}, {'action_id':'forged'}]:
            response=good|change
            try:await service.dispatch(dict(version=1,op='execution_status',action_id=action.action_id),Port.CONTROL,15003)
            except ApprovalError:pass
            with self.assertRaises(ApprovalError):self.grant()
        response=good
        await service.dispatch(dict(version=1,op='execution_status',action_id=action.action_id),Port.CONTROL,15003)
        self.grant()

    async def test_reader_or_operator_cannot_directly_mark_completion(self):
        action,grant=self.grant()
        for uid in (15001,15003):
            with self.assertRaises(ApprovalError):self.core.complete(action.action_id,peer_uid=uid)
        with self.assertRaises(ApprovalError):self.grant()

    async def test_fresh_runtime_driver_connects_once_and_is_not_reused(self):
        buses=[]
        for _ in range(2):
            bus=FakeBus();bus.connected=False
            async def connect(bus=bus):
                bus.connected=True
                return bus
            bus.connect=AsyncMock(side_effect=connect)
            driver=SystemdJob(bus,connect=True);buses.append(bus)
            deadline=asyncio.get_running_loop().time()+1
            await driver.prepare(deadline)
            await driver.restart(deadline,lambda:None)
            self.assertTrue(await driver.finish_cleanup())
            bus.connect.assert_awaited_once()
        self.assertEqual(sum(len(b.writes) for b in buses),2)
        self.assertTrue(all(not b.connected for b in buses))

    async def test_legacy_unique_unit_migration_preserves_history_and_unknown(self):
        p=self.h/'legacy';p.mkdir(mode=0o700)
        dbpath=p/'ledger.sqlite'
        with sqlite3.connect(dbpath) as db:
            db.executescript("""
CREATE TABLE attempts(action_id TEXT PRIMARY KEY,unit TEXT UNIQUE NOT NULL,environment_id TEXT NOT NULL,
epoch TEXT NOT NULL,session_id TEXT NOT NULL,trace_id TEXT NOT NULL,params_sha256 TEXT NOT NULL,consumed_ns INTEGER NOT NULL);
CREATE TABLE audit(action_id TEXT PRIMARY KEY REFERENCES attempts(action_id),event TEXT NOT NULL,
approver_uid INTEGER NOT NULL,policy_version TEXT NOT NULL,consumed_at TEXT NOT NULL);
CREATE TABLE outcomes(action_id TEXT PRIMARY KEY REFERENCES attempts(action_id),event TEXT NOT NULL,
job_path TEXT,job_result TEXT,error_code TEXT,observed_at TEXT NOT NULL);
""")
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)',('legacy-unknown','nginx.service','synthetic-lab','old-epoch','old-session','trace','sha',1))
            db.execute('INSERT INTO audit VALUES (?,?,?,?,?)',('legacy-unknown','intent_consumed',15003,'p1','2026-01-01T00:00:00Z'))
        dbpath.chmod(0o600)
        with HelperLedger(p,self.codec) as ledger:
            action,grant=self.grant()
            with self.assertRaises(ApprovalError) as raised:ledger.consume(grant,peer_uid=15002)
            self.assertEqual(raised.exception.code,'UNIT_LOCKED')
            with sqlite3.connect(dbpath) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM audit').fetchone()[0],1)
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(db.execute('SELECT * FROM releases').fetchall(),[])

    async def test_previous_closed_generation_done_is_reusable_but_history_is_retained(self):
        action,grant=self.grant()
        self.ledger.consume(grant,peer_uid=15002)
        self.ledger.finish(action.action_id,JobResult(JOB,'done'))
        self.ledger.close()
        newcodec=GrantCodec(self.policy,b'x'*32,'epoch-two')
        core=ApprovalCoordinator(newcodec)
        session=core.open_session(peer_uid=15003)
        other=core.propose(peer_uid=15001,session_id=session,trace_id='new',unit='nginx.service',evidence_ids=['synthetic-evidence'])
        token=core.approve(other.action_id,peer_uid=15003)
        with HelperLedger(self.h,newcodec) as ledger:
            ledger.consume(token,peer_uid=15002)
            self.assertTrue(ledger.status(action.action_id).executed)
            with self.assertRaises(ApprovalError):ledger.consume(grant,peer_uid=15002)

if __name__=='__main__':unittest.main()
