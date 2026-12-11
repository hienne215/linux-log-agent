"""Canonical worker; only application-selected user-demo profiles."""
import asyncio,json,signal,sys,os,pwd
from pathlib import Path
os.environ['HOME']=pwd.getpwuid(os.geteuid()).pw_dir
os.environ['XDG_RUNTIME_DIR']='/run/user/'+str(os.geteuid())
os.environ['DBUS_SESSION_BUS_ADDRESS']='unix:path='+os.environ['XDG_RUNTIME_DIR']+'/bus'
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from agent.user_demo.collect import collect,TOOLS

async def run(tool,args):
    loop=asyncio.get_running_loop();task=asyncio.current_task()
    loop.add_signal_handler(signal.SIGTERM,lambda:None if task.cancelling() else task.cancel())
    try:return await collect(tool,args)
    finally:loop.remove_signal_handler(signal.SIGTERM)

def main():
    try:
        if len(sys.argv)!=2 or sys.argv[1] not in TOOLS:return 2
        raw=sys.stdin.buffer.read(16385)
        if len(raw)>16384:return 2
        from agent.llm.async_adapter import _decode
        response=asyncio.run(run(sys.argv[1],_decode(raw)))
        sys.stdout.write(json.dumps(response,ensure_ascii=False,allow_nan=False));return 0
    except BaseException:return 2

if __name__=='__main__':raise SystemExit(main())
