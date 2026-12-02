"""Two native-wire clients, administrative HTTP, persistence and event isolation."""
from contextlib import ExitStack
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import solo_server as s
from join import Remote,gateway


class Wire:
    def __init__(self,stack,port):
        self.sock=stack.enter_context(socket.create_connection(("127.0.0.1",port),timeout=8))
        self.file=stack.enter_context(self.sock.makefile("rb"))
        self.serial=0;self.events=[]

    def read(self):
        size=self.file.read(6)
        assert len(size)==6,size
        return json.loads(self.file.read(int(size)))

    def call(self,cmd,data=None,route="game"):
        self.serial+=1
        raw=json.dumps({"cmd":cmd,"data":data or {},"req":self.serial,"ses":"game","to":route}).encode()
        self.sock.sendall(f"{len(raw):06}".encode()+raw)
        while True:
            result=self.read()
            if result.get("req")==self.serial:return result["data"]
            self.events.append(result)

    def event(self,name):
        while True:
            for i,e in enumerate(self.events):
                if e["cmd"]==name:return self.events.pop(i)["data"]
            self.events.append(self.read())


class SharedTest(unittest.TestCase):
    def test_home_and_portrait_persist_per_player(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(s, "STATE", Path(temp)), patch.object(s, "HTTP_PORT", 0), patch.object(s, "GAME_PORT", 0), patch.object(s, "prepare_layout_aliases"), patch.object(s.logging, "basicConfig"):
            with s.running(realm_port=0) as realm, ExitStack() as stack:
                native = Wire(stack, realm.ports[1])
                home = native.call("guestLogin")["uuid"]
                realm.home.profile["portrait"] = "npc_sergeant.png"
                realm.home.save()
                default = native.call("getHomeInfo", {"uuid": home}, "gameConf")["iconUrl"]
                self.assertTrue(default.endswith("/BN_Avatar_1.png"))
                games = native.call("getGameInfoForAccount2", {"uuid": home}, "account")["games"]
                self.assertEqual(games[0]["skus"][0]["platform"], "SteamWindows")
                peer = Remote(f"http://127.0.0.1:{realm.ports[2]}")
                peer.login("register", "头像测试", uuid.uuid4().hex)
                local, port = stack.enter_context(gateway(peer, 0, 0, lambda _: None))
                remote = Wire(stack, port)
                player = remote.call("guestLogin")["uuid"]
                icons = remote.call("getUserIcons", {}, "avtr")
                self.assertEqual(len(set(icons["icons"])), 13)
                for url in icons["icons"]:
                    self.assertTrue(url.startswith(local + "/player-icons/BN_Avatar_"))
                    with urlopen(url) as picture:
                        self.assertEqual(picture.headers.get_content_type(), "image/png")
                        header = picture.read(24)
                        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                        self.assertEqual((int.from_bytes(header[16:20]), int.from_bytes(header[20:24])), (128, 128))
                selected = next(url for url in icons["icons"] if url.endswith("/BN_Avatar_Ninja.png"))
                self.assertEqual(remote.call("setIconUrl", {"iconUrl": selected}, "avtr")["iconUrl"], selected)
                self.assertIn("errors", remote.call("setIconUrl", {"iconUrl": "missing.png"}, "avtr"))
                self.assertEqual(remote.call("getHomeInfo", {"uuid": player}, "gameConf")["iconUrl"], selected)
                self.assertEqual(native.call("getHomeInfo", {"uuid": home}, "gameConf")["iconUrl"], default)
            with s.running(realm_port=0) as realm, ExitStack() as stack:
                native = Wire(stack, realm.ports[1])
                profile = native.call("getHomeInfo", {"uuid": player}, "gameConf")
                self.assertEqual(profile["iconUrl"].split("/")[-1], selected.split("/")[-1])
                self.assertEqual(profile["username"], "头像测试")
                self.assertFalse(profile["isCurrentUser"])

    def test_avatar_registration_and_account_resume(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(s,"STATE",Path(temp)),patch.object(s,"HTTP_PORT",0),patch.object(s,"GAME_PORT",0),patch.object(s,"prepare_layout_aliases"),patch.object(s.logging,"basicConfig"):
            name="ReturningPlayer"
            password=uuid.uuid4().hex[:14]
            cred={"cred":{"_t":"Z2Cred","username":name,"password":password}}
            with s.running(realm_port=0) as realm,ExitStack() as stack:
                native=Wire(stack,realm.ports[1])
                pid=native.call("guestLogin")["uuid"]
                g=realm.home
                g.profile["nanopods"]=37
                g.progress.units["s_trooper"]=5
                g.progress.player["experience"].update(level=3,exp=12)
                g.save()
                before=native.call("retrieveMyLandPossiblyCompressed")["u"]
                user=native.call("registerNewAccount",cred,"auth")
                self.assertEqual((user["uuid"],user["isGuest"]),(pid,False))
                self.assertEqual(native.call("registerNewAccount",cred,"auth")["uuid"],pid)
                account=native.call("getAccountInfo",cred,"auth")["account"]
                self.assertEqual((account["username"],account["uuid"]),(name,pid))
                self.assertEqual(native.call("getDeviceAccounts2",{},"auth")["accounts"][0]["uuid"],pid)
                self.assertNotIn(password,g.path.read_text(encoding="utf8"))
            with s.running(realm_port=0) as realm,ExitStack() as stack:
                server=f"http://127.0.0.1:{realm.ports[2]}"
                self.assertTrue(realm.home.account.locked)
                other=Remote(server);other.login("register","OtherPlayer",password)
                with self.assertRaises(ValueError):Remote(server).login("register",name,password)
                with self.assertRaises(ValueError):Remote(server).login("login",name,"incorrect-password")
                pc=Remote(server);pc.login("login",name,password)
                second=Wire(stack,stack.enter_context(gateway(pc,0,0,lambda _:None))[1])
                user=second.call("guestLogin")
                self.assertEqual((user["uuid"],user["username"],user["currencyBalances"]["GOLD"]),(pid,name,37))
                world=second.call("retrieveMyLandPossiblyCompressed")["u"]
                self.assertEqual(world["mission"],before["mission"])
                for key in ("entities","experience","resources","land"):
                    self.assertEqual(world["player"][key],before["player"][key])
                self.assertEqual(second.call("getArmyView")["units"]["s_trooper"]["total"],5)
                self.assertIn("errors",second.call("registerNewAccount",cred,"auth"))
                self.assertTrue(realm.home.account.locked)
                self.assertFalse((Path(temp)/"players"/pid).exists())
                self.assertNotEqual(other.post("/v1/state",{})["me"]["id"],pid)
                native = Wire(stack, realm.ports[1])
                self.assertTrue(realm.home.account.status()["gameLogin"])
                self.assertIn("gameName", native.call("getSessionConfig2"))
                self.assertTrue(native.call("getDeviceAccounts2", {}, "auth")["accounts"][0]["hasCurrentGame"])
                self.assertIn("errors", native.call("guestLogin"))
                self.assertIn("error", native.call("retrieveMyLandPossiblyCompressed"))
                self.assertIn("errors", native.call("loginAccount", {"cred":{"username":name,"password":"incorrect-password"}}, "auth"))
                self.assertTrue(realm.home.account.locked)
                self.assertEqual(native.call("loginAccount", cred, "auth")["uuid"], pid)
                self.assertFalse(realm.home.account.locked)
                self.assertEqual(native.call("retrieveMyLandPossiblyCompressed")["u"]["mission"], before["mission"])

    def test_host(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(s,"STATE",Path(temp)),patch.object(s,"HTTP_PORT",0),patch.object(s,"GAME_PORT",0),patch.object(s,"prepare_layout_aliases"),patch.object(s.logging,"basicConfig"):
            with s.running(realm_port=0) as realm,ExitStack() as stack:
                admin_port,_,public=realm.ports
                base=f"http://127.0.0.1:{public}";local=f"http://127.0.0.1:{admin_port}"
                def admin(data):
                    req=Request(local+"/local/admin",json.dumps(data).encode(),{"Content-Type":"application/json","Origin":local})
                    with urlopen(req) as response:return json.load(response)
                with self.assertRaises(HTTPError):urlopen(base+"/local/roster")
                a,b,outsider=(Remote(base) for _ in range(3))
                for remote,name in [(a,"甲"),(b,"乙"),(outsider,"丙")]:remote.login("register",name,"test-only-campaign")
                with self.assertRaises(ValueError):Remote(base).login("login","甲","wrong-pass")
                first=Wire(stack,stack.enter_context(gateway(a,0,0,lambda _:None))[1])
                second=Wire(stack,stack.enter_context(gateway(b,0,0,lambda _:None))[1])
                aa=first.call("guestLogin")["uuid"];bb=second.call("guestLogin")["uuid"]
                self.assertNotEqual(aa,bb)
                self.assertTrue(first.call("sendConversationMessage",{"recipientUuid":bb,"content":"活动开始了"},"chat")["success"])
                self.assertEqual(second.call("getUnreadCount",{},"chat")["unreadCount"],1)
                messages=second.call("getConversationMessages",{"withUuid":aa},"chat")["conversationMessages"]
                self.assertEqual(messages["messages"][-1]["m"],"活动开始了")
                second.call("markAsReadUntil",{"recipientUuid":aa,"readMessageId":messages["lastMessageId"]},"chat")
                self.assertEqual(second.call("getUnreadCount",{},"chat")["unreadCount"],0)
                self.assertFalse(first.call("retrievePlayerLandPossiblyCompressed",{"id":bb})["success"])
                first.call("inviteFriend",{"uuid":bb})
                second.call("addFriend",{"uuid":aa})
                self.assertEqual(first.call("getMutualFriends")["friends"][0]["uuid"],bb)
                visited=first.call("retrievePlayerLandPossiblyCompressed",{"id":bb})["u"]
                self.assertEqual(visited["user"]["id"],bb)
                self.assertEqual(visited["land"],second.call("retrieveMyLandPossiblyCompressed")["u"]["player"]["land"])
                def change(pid,action,**fields):return {"player":pid,"requestId":str(uuid.uuid4()),"action":action,**fields}
                req=change(aa,"adjust",field="nano",delta=80)
                admin(req);admin(req);admin(change(aa,"adjust",field="nano",delta=-5))
                self.assertEqual(a.post("/v1/state",{})["me"]["nano"],75)
                self.assertEqual(b.post("/v1/state",{})["me"]["nano"],0)
                with self.assertRaises(HTTPError):admin(change(bb,"adjust",field="nano",delta=-2))
                # Three consecutive live matches require three separately available units.
                for p in (aa,bb):admin(change(p,"unit",unit="s_trooper",delta=3))
                group=first.call("createGuild",{"name":"共同前哨","tag":"BN","startOpen":True})
                gid=group["gameGuild"]["guildId"]
                self.assertEqual(second.call("tryJoinGuild",{"guildId":gid})["gameGuild"]["guildId"],gid)
                first.call("sendGuildChatMessage",{"message":"你好，乙"})
                self.assertEqual(second.call("getGuildChatMessages")["guildChatMessages"]["messages"][-1]["username"],"甲")
                self.assertFalse(outsider.post("/v1/state",{})["chat"]["messages"])
                outsider.post("/v1/action",{"action":"chat","room":"world","message":"世界消息"})
                self.assertEqual(a.post("/v1/state",{})["world"]["messages"][-1]["message"],"世界消息")
                special=change(aa,"publish",event={"kind":"gift","name":"甲的补给","money":10})
                admin(special)
                cards=lambda w:w.call("getInAppProducts2")["products"]
                self.assertTrue(any(c["name"]=="甲的补给" for c in cards(first)))
                self.assertFalse(any(c["name"]=="甲的补给" for c in cards(second)))
                global_event=change("all","publish",event={"kind":"gift","name":"全服补给","money":30})
                admin(global_event);admin(global_event)
                manifest=second.call("getNewsUrls",{},"gameConf")["community"]+"zh-Hans/manifest.json"
                with urlopen(manifest) as response:articles=json.load(response)["articles"]
                self.assertEqual([item["title"] for item in articles],["全服补给"])
                with urlopen(articles[0]["URL"]) as response:self.assertIn("全服补给",response.read().decode())
                for target in ("all",aa,bb):
                    with urlopen(local+"/local/state?publishFor="+target) as resp:
                        panel=json.load(resp)
                    self.assertIn(aa,[p["id"] for p in panel["publishTargets"]])
                    rows=panel["calendar"]["listings"]
                    shared=[r for r in rows if r["name"]=="全服补给"]
                    self.assertEqual([r["publicationId"] for r in shared],[global_event["requestId"]])
                    if target=="all":
                        home=next(p["id"] for p in panel["publishTargets"] if p["home"])
                        self.assertTrue(shared[0]["active"])
                        self.assertNotIn("bought",shared[0])
                        self.assertNotIn("eligible",shared[0])
                    self.assertEqual(any(r["name"]=="甲的补给" for r in rows),target==aa)
                self.assertEqual(sum(c["name"]=="全服补给" for c in cards(second)),1)
                admin(change(home,"publish",event={"kind":"gift","name":"房主个人","money":1}))
                with urlopen(local+"/local/state?publishFor="+home) as resp:
                    home_rows=json.load(resp)["calendar"]["listings"]
                personal=next(r for r in home_rows if r["publicationId"]==global_event["requestId"])
                admin(change(home,"close",id=personal["id"]))
                with urlopen(local+"/local/state?publishFor=all") as resp:
                    group_rows=json.load(resp)["calendar"]["listings"]
                self.assertFalse(any(r["name"]=="房主个人" for r in group_rows))
                self.assertTrue(next(r for r in group_rows if r["id"]==global_event["requestId"])["active"])
                self.assertTrue(any(c["name"]=="全服补给" and c["visibleInCatalog"] for c in cards(second)))
                admin(change("all","close",id=global_event["requestId"]))
                self.assertFalse(any(c["name"]=="全服补给" for c in cards(first)))
                formation=[{"unitType":"s_trooper","unitId":1,"tileId":0}]
                drill = {"missionId":"p01_PVP_010_FinishRandomPVP"}
                for wire in (first,second):
                    self.assertEqual(wire.call("startMission",drill)["status"],"success")
                first.call("setDefenseFormation",{"units":formation},"bn-async")
                self.assertTrue(any(v["playerID"]==aa for v in second.call("findMatches",{},"bn-async")["opponents"]))
                self.assertTrue(second.call("setupCombatAgainstPlayer",{"playerID":aa},"bn-async")["Entry"])
                admin(change(bb,"adjust",field="pvp_energy",delta=1000))
                async_match=second.call("startCombatAgainstPlayer",{"enemyId":aa,"units":formation},"bn-async")
                won=second.call("advanceBattle",{"battleId":async_match["id"],"athd":{"1":55},"done":True},"bn-async")
                self.assertEqual(won["winner"],bb)
                self.assertEqual(len(first.call("getAsyncResults")["results"]),1)
                self.assertEqual(first.call("getAsyncResults")["results"],[])
                for wire in (first,second):
                    self.assertIn("errors",wire.call("completeMission",drill))
                first.call("getMatch",{"units":formation},"bn-pvp")
                match=second.call("getMatch",{"units":formation},"bn-pvp")
                self.assertIn(bb,first.event("pvpGameStarted")["view"]["scene"]["players"])
                self.assertIn(aa,second.event("pvpGameStarted")["view"]["scene"]["players"])
                self.assertFalse(second.call("pass",{"battleId":match["id"],"stateCount":0},"bn-pvp")["success"])
                first.call("startAttackTimer",{"stateCount":1},"bn-pvp")
                self.assertEqual(second.event("pvpStartAttackTimer")["stateCount"],1)
                first.call("pass",{"battleId":match["id"],"stateCount":2},"bn-pvp")
                self.assertEqual(second.event("pvpPlayerTurnUpdate")["turn"],bb)
                end=second.call("advanceBattle",{"battleId":match["id"],"stateCount":3,"unitId":1,"thd":{"1":55}},"bn-pvp")
                self.assertEqual(end["winner"],bb)
                for wire in (first,second):
                    self.assertEqual(wire.call("completeMission",drill)["status"],"success")
                self.assertFalse(first.event("pvpGameFinished")["youWon"])
                self.assertTrue(second.event("pvpGameFinished")["youWon"])
                self.assertEqual(second.call("getPvPInfo")["victoryPoints"]["points"],4)
                self.assertFalse(second.call("collectPvPRewards",{"slot":0})["success"])
                for _ in range(2):
                    self.assertTrue(first.call("getMatch",{"units":formation},"bn-pvp")["waiting"])
                    rematch=second.call("getMatch",{"units":formation},"bn-pvp")
                    self.assertIn("id",rematch,rematch)
                    first.call("cancelBattle",{"battleId":rematch["id"]},"bn-pvp")
                prize=second.call("collectPvPRewards",{"slot":0})
                self.assertTrue(prize["victoryPoints"]["rewardsCollected"][0])
                self.assertEqual(prize["rewards"]["amount"]["money"],10)
                gold=realm.player(bb).progress.player["resources"]["wealth"]["money"]
                second.call("collectPvPRewards",{"slot":0})
                self.assertEqual(realm.player(bb).progress.player["resources"]["wealth"]["money"],gold)
                self.assertEqual(len(a.post("/v1/state",{})["results"]),4)
                # Admin refresh uses stock level gates and persists a real zone.
                game=realm.player(aa)
                with game.lock:
                    game.profile["layout"]="LandLayout_3"
                    game.progress.player["experience"]["level"]=36
                    game.progress.player["land"]["expansions"]=[[0,0],[1,1]]
                    game.save()
                admin(change(aa,"boss",table="lvl_36_to_40_outpost_bosses"))
                self.assertTrue(any(v.get("table")=="lvl_36_to_40_outpost_bosses" for v in game.progress.zones.values()))
            with s.running(realm_port=0) as reopened:
                remote=Remote(f"http://127.0.0.1:{reopened.ports[2]}");remote.login("login","甲","test-only-campaign")
                state=remote.post("/v1/state",{})
                self.assertEqual((state["me"]["id"],state["me"]["nano"],state["guild"]["gameGuild"]["guildId"]),(aa,75,gid))
                self.assertEqual(len(state["results"]),4)


if __name__=="__main__":unittest.main()
