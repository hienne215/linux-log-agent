"""Official canonical scaffold with four fixed user-instance read backends."""
import asyncio,sys,os,pwd
from pathlib import Path
os.environ['HOME']=pwd.getpwuid(os.geteuid()).pw_dir
os.environ['XDG_RUNTIME_DIR']='/run/user/'+str(os.geteuid())
os.environ['DBUS_SESSION_BUS_ADDRESS']='unix:path='+os.environ['XDG_RUNTIME_DIR']+'/bus'
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from src.mcp_server.server import ServerScaffold
from agent.user_demo.collect import TOOLS

def main():
    worker=Path(__file__).with_name('worker.py').resolve()
    asyncio.run(ServerScaffold(backends={tool:(sys.executable,'-I','-B',str(worker),tool) for tool in TOOLS}).serve())

if __name__=='__main__':main()
