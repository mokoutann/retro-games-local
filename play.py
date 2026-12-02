"""Start the local service and the original Steam client together."""
import os
from pathlib import Path
import subprocess
import sys
import json
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime
import time
from urllib.request import urlopen
import webbrowser
import plistlib
from client_paths import NATIVE_GAME_ROOT, bind_native_game, client_directory, path_id, state_directory

if __name__ == "__main__":
    bind_native_game()

from chinese import prepare_commander

from solo_server import ROOT, URL, running
from panel import online
from contextlib import nullcontext

def set_endpoint(base, client=None):
    file=(client or client_directory())/"assets"/"MainBundleInfo.plist"
    config=plistlib.loads(file.read_bytes())
    values=config["Z2Common Values"]
    if values.get("Server List")==[base+"/"] and values.get("Instrumentation Server List")==[base+"/clientInstrumentation/report"]:return
    values["Server List"]=[base+"/"]
    values["Instrumentation Server List"]=[base+"/clientInstrumentation/report"]
    temp=file.with_suffix(".tmp")
    temp.write_bytes(plistlib.dumps(config,sort_keys=False))
    temp.replace(file)


def record_client_exit(start, code):
    end = datetime.now().astimezone().isoformat(timespec="seconds")
    release = os.environ.get("Z2BN_RELEASE", "local")
    line = f"{start} -> {end}  release={release}  exit=0x{code & 0xffffffff:08X}"
    try:
        handler = RotatingFileHandler(state_directory()/"client-exits.log", maxBytes=65536,
                                      backupCount=1, encoding="utf-8")
        try:
            handler.emit(logging.LogRecord("game", logging.INFO, "", 0, line, (), None))
        finally:
            handler.close()
    except OSError as exc:
        print(f"无法写入游戏退出记录 {exc}", file=sys.stderr)
    if code:
        print(f"游戏异常退出 {line}", file=sys.stderr, flush=True)


def wait_for_game(process, output, *, interval=30):
    """Keep a bounded history of this Windows process for post-exit rendering reports."""
    from collections import deque
    import ctypes
    from ctypes import wintypes
    from contextlib import suppress
    class Memory(ctypes.Structure):
        _fields_=[("cb",wintypes.DWORD),("faults",wintypes.DWORD)]+[
            (name,ctypes.c_size_t) for name in ("peakWorking","working","peakPaged","paged",
              "peakNonpaged","nonpaged","pagefile","peakPagefile","private")]
    samples=deque(maxlen=120)
    started=time.monotonic()
    try:
        handle=wintypes.HANDLE(int(process._handle))
        memory=ctypes.windll.psapi.GetProcessMemoryInfo
        handles=ctypes.windll.kernel32.GetProcessHandleCount
        gui=ctypes.windll.user32.GetGuiResources
        while process.poll() is None:
            record=Memory()
            record.cb=ctypes.sizeof(record)
            count=wintypes.DWORD()
            if memory(handle,ctypes.byref(record),record.cb) and handles(handle,ctypes.byref(count)):
                samples.append(f"{time.monotonic()-started:.1f},{record.private},{record.working},"
                               f"{count.value},{gui(handle,0)},{gui(handle,1)}")
            try:
                process.wait(timeout=interval)
            except subprocess.TimeoutExpired:
                pass
    except (AttributeError,OSError,ValueError):
        pass
    code=process.wait()
    if samples:
        path=output/"last-game-resources.csv"
        with suppress(OSError):
            tmp=path.with_suffix(".tmp")
            tmp.write_text(f"# pid={process.pid} release={os.environ.get('Z2BN_RELEASE','local')} "
                           f"exit=0x{code & 0xffffffff:08X}\n"
                           "elapsedSeconds,privateBytes,workingSetBytes,handles,gdiObjects,userObjects\n"
                           +"\n".join(samples)+"\n",encoding="utf-8")
            tmp.replace(path)
            if code:
                (output/"last-abnormal-game-resources.csv").write_bytes(path.read_bytes())
    return code


def launch_client():
    client = client_directory()
    alias = NATIVE_GAME_ROOT
    if alias.exists():
        if not alias.samefile(client):
            raise RuntimeError("C:\\BattleNations 已指向另一个游戏目录，请保留原目录并检查配置。")
    else:
        import _winapi
        _winapi.CreateJunction(str(client), str(alias))
    bin_dir = client / "bin"
    env = os.environ.copy()
    env.update(SteamAppId="251670", SteamGameId="251670")
    from boss_assets import restore_stock
    start = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        with subprocess.Popen([str(bin_dir/"battlenations.exe")],cwd=bin_dir,env=env) as process:
            code = wait_for_game(process,state_directory())
        record_client_exit(start, code)
        return code
    finally:
        restore_stock(client/"assets")


def leave_cached_guest_login(path):
    # The Windows client stores this flag in the GNUstep ASCII property-list format.
    if path.is_file():
        saved = path.read_bytes()
        guest = b'"user_guest" = <*BY>'
        if guest in saved:
            temp = path.with_suffix(".tmp")
            temp.write_bytes(saved.replace(guest, b'"user_guest" = <*BN>', 1))
            temp.replace(path)


def main():
    set_endpoint(URL)
    with nullcontext() if online() else running():
        def identity():
            with urlopen(URL+"/local/health",timeout=3) as response:
                health=json.load(response)
            if health.get("clientId") != path_id(client_directory()):
                raise ValueError("运行中的服务使用另一份客户端或旧版活动协议。请关闭该服务，再运行开始游戏。")
            return health["account"]
        account=identity()
        if account.get("gameLogin") and not account["signedIn"]:
            leave_cached_guest_login(client_directory()/"Z2"/"main"/"JujuLoginManager.plist")
        if account["registered"] and not account["signedIn"] and not account.get("gameLogin"):
            webbrowser.open(URL+"/local/#account")
            while not account["signedIn"]:
                time.sleep(1)
                account=identity()
        prepare_commander(account["name"])
        return launch_client()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        sys.exit(1)
