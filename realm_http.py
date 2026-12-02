"""Authenticated player API. Operator endpoints live on a separate loopback listener."""
from collections import defaultdict, deque
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parent


class PlayerHTTP(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def send(self,code,body,mime="application/json; charset=utf-8"):
        if not isinstance(body,bytes):
            body=json.dumps(body,ensure_ascii=False,separators=(",",":")).encode()
        self.send_response(code)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path=urlsplit(self.path).path
        if path=="/health":self.send(200,{"service":"bn-realm","version":1})
        elif path=="/":self.send(200,(ROOT/"community.html").read_bytes(),"text/html; charset=utf-8")
        elif path=="/community.js":self.send(200,(ROOT/"community.js").read_bytes(),"text/javascript; charset=utf-8")
        elif path=="/realm.css":self.send(200,(ROOT/"realm.css").read_bytes(),"text/css; charset=utf-8")
        else:self.send(404,{"error":"未找到"})

    def do_POST(self):
        realm=self.server.realm
        try:
            origin=self.headers.get("Origin")
            if origin and urlsplit(origin).netloc!=self.headers.get("Host"):
                raise PermissionError("来源不匹配")
            size=int(self.headers.get("Content-Length","0"))
            if self.headers.get_content_type()!="application/json" or not 0<size<=999999:
                raise ValueError("无效的请求长度或类型")
            path=urlsplit(self.path).path
            if path=="/v1/auth" and size>2048:raise ValueError("登录请求过长")
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict):raise ValueError("请求应为对象")
            with realm.lock:
                if path=="/v1/auth":
                    now=time.monotonic()
                    attempts=self.server.attempts[self.client_address[0]]
                    while attempts and now-attempts[0]>60:attempts.popleft()
                    if len(attempts)>=12:
                        self.send(429,{"error":"登录尝试过于频繁，稍后重试"});return
                    attempts.append(now)
                    token,pid=realm.authenticate(data.get("action"),data.get("name"),data.get("password"))
                    result={"token":token,"player":pid,"name":realm.name(pid)}
                else:
                    auth=self.headers.get("Authorization","")
                    token=auth[7:] if auth.startswith("Bearer ") else ""
                    pid=realm.identity(token)
                    result=self.dispatch(realm,pid,token,path,data)
            self.send(200,result)
        except PermissionError as exc:self.send(403,{"error":str(exc)})
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError,RecursionError) as exc:
            self.send(400,{"error":str(exc)[:240]})

    def dispatch(self,r,pid,token,path,data):
        from solo_server import GameChannel
        if path=="/v1/logout":
            r.logout(token);return {"ok":True}
        g=r.player(pid)
        if path=="/v1/news":
            from progression import now_ms
            return {"articles":r.news(now_ms())}
        if path=="/v1/game/open":
            identifier=secrets.token_urlsafe(16)
            r.channels[token]={"id":identifier,"channel":GameChannel(),"last":0}
            return {"channel":identifier,"player":pid,"name":r.name(pid),"layout":g.profile["layout"]}
        if path in ("/v1/game/frame","/v1/game/poll"):
            ch=r.channels.get(token)
            if not ch or ch["id"]!=data.get("channel"):raise ValueError("游戏连接已关闭")
            if path.endswith("/poll"):
                with g.account.authenticated_request():
                    return {"frames":ch["channel"].pushes(g),"layout":g.profile["layout"]}
            seq=data.get("sequence");frame=data.get("frame")
            if type(seq)!=int or not isinstance(frame,dict) or not isinstance(frame.get("cmd"),str) or (
                    frame.get("data") is not None and not isinstance(frame["data"],dict)):
                raise ValueError("游戏请求无效")
            signature=hashlib.sha256(json.dumps(frame,sort_keys=True).encode()).hexdigest()
            if seq==ch["last"] and signature==ch.get("signature"):return ch["reply"]
            if seq!=ch["last"]+1:raise ValueError("游戏请求顺序错误")
            if frame["cmd"]=="localCheckout":
                raise PermissionError("请通过账号入口和游戏商店操作")
            if frame["cmd"] in ("associateAccount","loginAccount"):
                frame={**frame,"data":{}}
            with g.account.authenticated_request():
                result={"frames":ch["channel"].exchange(g,frame),"layout":g.profile["layout"]}
            ch.update(last=seq,signature=signature,reply=result)
            return result
        if path=="/v1/state":
            guild=r.guild_view(pid)
            current=r.arena.get(r.arena.active[pid]) if pid in r.arena.active else None
            return {"me":{"id":pid,"name":r.name(pid),"level":r.level(pid),"nano":g.profile["nanopods"]},
                    "currentMatch":({"id":current["id"],"opponent":r.name(next(i for i in current["sides"] if i!=pid))} if current else None),
                    "players":r.roster(),"guild":guild,
                    "guilds":r.native(g,"findGuild",{})["guilds"],"world":r.chat(pid,"world"),
                    "chat":r.chat(pid,"guild") if r.membership(pid) else {"messages":[]},
                    "results":[json.loads(v["data"]) for v in r.db.execute(
                        "SELECT data FROM results WHERE player=? ORDER BY id DESC LIMIT 20",(pid,))]}
        if path=="/v1/action":
            action=data.get("action")
            if action=="chat":return r.chat(pid,data.get("room","world"),data["message"])
            if action=="forfeit":
                m=r.arena.get(data.get("match",""))
                if not m or r.arena.active.get(pid)!=m["id"]:raise ValueError("这场对战已结束")
                r.arena.finish(m,next(i for i in m["sides"] if i!=pid))
                return {"success":True}
            if action in ("createGuild","leaveGuild","tryJoinGuild","acceptRequestToJoinGuild","setGuildMessage",
                          "invitePlayerToPvP","acceptPvPInvite","rejectPvPInvite"):
                return r.native(g,action,data)
            raise ValueError("未知玩家操作")
        raise ValueError("接口不存在")


def listener(realm,bind,port,cert=None,key=None):
    loopback=bind=="localhost" or ipaddress.ip_address(bind).is_loopback
    if not loopback and not (cert and key):
        raise ValueError("对外监听需要 --cert 和 --key，或使用本机反向代理提供 HTTPS")
    server=ThreadingHTTPServer((bind,port),PlayerHTTP)
    try:
        server.realm=realm
        server.attempts=defaultdict(deque)
        if cert or key:
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version=ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cert,key)
            server.socket=ctx.wrap_socket(server.socket,server_side=True)
        return server
    except BaseException:
        server.server_close()
        raise
