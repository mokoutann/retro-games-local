"""Open the local control panel and start the server when the game is closed."""
import json
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from solo_server import ROOT, URL


def online():
    try:
        with urlopen(URL+"/local/health", timeout=0.7) as response:
            return json.load(response).get("service")=="bn-solo"
    except (OSError, URLError, ValueError):
        return False


def main():
    if not online():
        subprocess.Popen([sys.executable,"-B",str(ROOT/"solo_server.py")],cwd=ROOT,
                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        for _ in range(40):
            time.sleep(0.25)
            if online():
                break
        else:
            raise RuntimeError("本机服务未能启动，请检查本机端口和 local/server.log。")
    webbrowser.open(URL+"/local/")


if __name__=="__main__":
    main()
