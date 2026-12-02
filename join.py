"""Connect the original desktop client to a player account on another host."""
import argparse
from contextlib import contextmanager
import getpass
import json
from pathlib import Path
import select
import socketserver
import ssl
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError,URLError
from urllib.parse import parse_qs,urlsplit
from urllib.request import build_opener,HTTPRedirectHandler,HTTPSHandler,Request
import uuid
from client_paths import bind_native_game

if __name__ == "__main__":
    bind_native_game()

import solo_server as solo
from chinese import prepare_commander
from play import launch_client,set_endpoint


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):return None


class Remote:
    def __init__(self,url,ca=None):
        self.url=url.rstrip("/")
        parts=urlsplit(self.url)
        if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or
            parts.scheme!="https" and not (parts.scheme=="http" and parts.hostname in ("localhost","127.0.0.1","::1"))):
            raise ValueError("请输入服务器的 HTTPS 地址。本机测试也可使用 http://127.0.0.1")
        context=ssl.create_default_context()
        if ca:context.load_verify_locations(cafile=ca)
        self.http=build_opener(NoRedirect(),HTTPSHandler(context=context))
        self.token=""

    def post(self,path,data):
        headers={"Content-Type":"application/json"}
        if self.token:headers["Authorization"]="Bearer "+self.token
        req=Request(self.url+path,json.dumps(data,separators=(",",":")).encode(),headers)
        try:
            with self.http.open(req,timeout=25) as r:return json.load(r)
        except HTTPError as e:
            try:msg=json.load(e).get("error",str(e.code))
            except ValueError:msg=str(e.code)
            raise ValueError(msg) from None

    def login(self,action,name,password):
        auth=self.post("/v1/auth",{"action":action,"name":name,"password":password})
        self.token=auth["token"]
        return auth["name"]


class Assets(solo.Discovery):
    def news_items(self):
        return self.server.news_source.post("/v1/news",{})["articles"]

    def do_GET(self):
        path=urlsplit(self.path).path.rstrip("/")
        if path.startswith("/local"):
            self.send_error(404);return
        if path!="/api/game_servers/available":
            return super().do_GET()
        query=parse_qs(urlsplit(self.path).query)
        lookup=json.loads(query.get("customerLookupIds",["{}"])[0])
        sid=self.server.discovery_id
        body=json.dumps({"game_server":{"name":"Shared","uri":f"zp://127.0.0.1:{self.server.game_port}/"},
            "auth":{"method":"device","device_id":sid,"steam_id":str(lookup.get("steamid","")),"session":sid,"status":"authenticated"},
            "session":{"id":sid,"expires":time.time()+86400,"created":time.time()},
            "timestamp":int(time.time()*1000),"result":"success","result_code":0}).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(body)))
        self.send_header("Content-Type","application/json");self.end_headers();self.wfile.write(body)

    def do_POST(self):
        if urlsplit(self.path).path.startswith("/local"):self.send_error(404)
        else:super().do_POST()


def client_urls(value,local):
    if isinstance(value,str) and value.startswith(solo.URL+"/"):return local+value[len(solo.URL):]
    if isinstance(value,list):return [client_urls(item,local) for item in value]
    if isinstance(value,dict):return {k:client_urls(v,local) for k,v in value.items()}
    return value


class Forward(solo.GameConnection):
    def read_commands(self):
        peer=self.server.remote
        opened=peer.post("/v1/game/open",{})
        channel=opened["channel"]
        self.server.set_layout(opened["layout"])
        seq=0
        while True:
            if not select.select([self.connection],[],[],0.65)[0]:
                packet=peer.post("/v1/game/poll",{"channel":channel})
            else:
                header=self.read_exact(6)
                if len(header)!=6 or not header.isdigit():return
                size=int(header)
                raw=self.read_exact(size)
                if len(raw)!=size:return
                frame=json.loads(raw)
                # The shared host uses its own authenticated account. Platform login data stays on this PC.
                if frame.get("cmd") in solo.NATIVE_ACCOUNT_COMMANDS or frame.get("cmd") in ("guestLogin","getSessionConfig2"):
                    frame["data"]={}
                seq+=1
                data={"channel":channel,"sequence":seq,"frame":frame}
                try:packet=peer.post("/v1/game/frame",data)
                except (URLError,TimeoutError,ConnectionError):packet=peer.post("/v1/game/frame",data)
            self.server.set_layout(packet["layout"])
            for msg in packet["frames"]:
                self.send_frame(client_urls(msg,self.server.local_url))


@contextmanager
def gateway(remote,http_port=17825,game_port=17453,apply_layout=solo.prepare_layout_aliases):
    with ThreadingHTTPServer((solo.HOST,http_port),Assets) as http,socketserver.ThreadingTCPServer((solo.HOST,game_port),Forward) as tcp:
        http.game_port=tcp.server_address[1]
        http.news_source=remote
        http.discovery_id=str(uuid.uuid4())
        tcp.daemon_threads=True
        tcp.remote=remote
        tcp.local_url=f"http://127.0.0.1:{http.server_port}"
        current=None
        def set_layout(name):
            nonlocal current
            if name not in solo.LAYOUTS:raise ValueError("服务器返回了未知地图")
            if current!=name:
                apply_layout(name);current=name
        tcp.set_layout=set_layout
        for server in (http,tcp):threading.Thread(target=server.serve_forever,daemon=True).start()
        try:yield tcp.local_url,http.game_port
        finally:
            for server in (tcp,http):server.shutdown()


def main():
    parser=argparse.ArgumentParser(description="加入一台 Battle Nations 服务器")
    parser.add_argument("url",nargs="?")
    parser.add_argument("--ca",help="额外信任的服务器 CA 证书 PEM 文件")
    parser.add_argument("--register",action="store_true")
    args=parser.parse_args()
    peer=Remote(args.url or input("服务器地址：").strip(),args.ca)
    name=peer.login("register" if args.register else "login",input("指挥官名称：").strip(),getpass.getpass("服务器密码："))
    old=solo.read_json(solo.STATE/"profile.json") if (solo.STATE/"profile.json").is_file() else {}
    try:
        with gateway(peer) as (url,_):
            set_endpoint(url)
            prepare_commander(name)
            return launch_client()
    finally:
        set_endpoint(solo.URL)
        solo.prepare_layout_aliases(old.get("layout","LandLayout_1"))
        prepare_commander("")
        try:peer.post("/v1/logout",{})
        except (ValueError,OSError):pass


if __name__=="__main__":
    try:raise SystemExit(main())
    except (ValueError,OSError,RuntimeError) as exc:raise SystemExit("连接失败："+str(exc))
