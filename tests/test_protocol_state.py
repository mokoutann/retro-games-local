"""Exercise original command names against isolated persisted player and realm data."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import solo_server
import test_saved_actions


class ProtocolStateTests(unittest.TestCase):
    setUp=test_saved_actions.SavedActionsTests.setUp
    restart=test_saved_actions.SavedActionsTests.restart
    call=test_saved_actions.SavedActionsTests.call
    register=test_saved_actions.SavedActionsTests.register

    def test_member_popup_reads_relationship_in_both_directions_and_live_map(self):
        a=self.game.profile["player_id"]
        b=self.register("好友资料")
        def lookup(pid,other):return self.call("lookupPlayerFriendStatus",route="bn-friend",pid=pid,uuid=other)
        self.assertEqual(lookup(a,b)["r"]["friendStatus"],0)
        self.call("inviteFriend",uuid=b)
        self.assertEqual((lookup(a,b)["r"]["friendStatus"],lookup(b,a)["r"]["friendStatus"]),(3,2))
        self.call("addFriend",pid=b,uuid=a)
        self.assertTrue(lookup(a,b)["r"]["friendView"]["online"])
        g=self.realm.player(b)
        g.progress.entities["90000"]={"type":"comp_mil_pvpflag","c":{"Placeable":{"x":10,"y":10},"ShieldGenerator":{"on":True}}}
        g.save()
        self.restart()
        r=lookup(a,b)["r"]
        self.assertEqual((r["friendStatus"],r["friendView"]["name"],r["friendView"]["online"]),(1,"好友资料",False))
        self.assertTrue(r["friendView"]["statuses"]["hasBattleFlag"] and r["friendView"]["statuses"]["shieldsUp"])
        self.call("blockFriend",pid=b,uuid=a)
        self.restart()
        self.assertFalse(lookup(a,b)["success"])
        self.assertFalse(lookup(b,a)["success"])

    def test_ranked_timeout_uses_real_clock_and_survives_restart(self):
        a=self.game.profile["player_id"]
        b=self.register("超时对手")
        for pid in (a,b):
            g=self.realm.player(pid)
            g.progress.units["s_trooper"]=4
            g.save()
        form=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        def call(pid,cmd,**data):return self.call(cmd,pid=pid,route="bn-pvp",**data)
        start=solo_server.now_ms()
        with patch("realm_pvp.now_ms",return_value=start):
            call(a,"getMatch",units=form)
            mid=call(b,"getMatch",units=form)["id"]
            call(a,"startAttackTimer",battleId=mid)
            self.assertFalse(call(a,"attackTimeOut",battleId=mid)["success"])
        for i in range(3):
            clock=start+(i+1)*21000
            with patch("realm_pvp.now_ms",return_value=clock):
                timed=call(a,"attackTimeOut",battleId=mid)
                if i<2:call(b,"pass",battleId=mid)
        self.assertEqual(timed["winner"],b)
        self.restart()
        with patch("realm_pvp.now_ms",return_value=clock+1):
            until=call(a,"getPvPInfo")["canMatchAt"]
            self.assertEqual(until,clock+600000)
            self.assertEqual(call(b,"getPvPInfo")["canMatchAt"],0)
            self.assertFalse(call(a,"getMatch",units=form)["success"])
        with patch("realm_pvp.now_ms",return_value=until):
            self.assertEqual(call(a,"getPvPInfo")["canMatchAt"],0)
            self.assertTrue(call(a,"getMatch",units=form)["waiting"])

    def test_live_arena_friend_rewards_ranked_sp_and_units_return_on_time(self):
        a=self.game.profile["player_id"]
        b=self.register("实时对手")
        for pid in (a,b):
            g=self.realm.player(pid)
            g.progress.units["s_trooper"]=1
            g.save()
        form=[{"unitType":"s_trooper","unitId":1,"tileId":0}]
        def money(pid):return self.realm.player(pid).progress.player["resources"]["wealth"]["money"]
        def available(pid):return self.call("getArmyView",pid=pid)["units"]["s_trooper"]["available"]
        def fight(invited):
            cmd="startInvitePvP" if invited else "getMatch"
            self.assertTrue(self.call(cmd,route="bn-pvp",units=form,**({"otherPlayer":b} if invited else {}))["waiting"])
            match=self.call(cmd,pid=b,route="bn-pvp",units=form,**({"otherPlayer":a} if invited else {}))["id"]
            self.assertEqual([available(p) for p in (a,b)],[0,0])
            self.call("advanceBattle",route="bn-pvp",battleId=match,unitId=1,thd={"1":55})
            import json
            return match,json.loads(self.realm.one("SELECT data FROM results WHERE player=? AND match=?",a,match)[0])
        base=solo_server.now_ms()
        before=[money(p) for p in (a,b)]
        mid,result=fight(True)
        self.assertGreater(result["rewards"]["amount"]["money"],0)
        self.restart()
        after=[money(p) for p in (a,b)]
        self.assertTrue(all(x>y for x,y in zip(after,before)))
        self.assertTrue(all(not self.call("getHealView",pid=p)["injuredUnits"] for p in (a,b)))
        self.assertEqual([available(p) for p in (a,b)],[0,0])
        self.assertFalse(self.call("getMatch",route="bn-pvp",units=form)["success"])
        later=base+7201000
        with patch("army_care.time.time_ns",return_value=later*1000000),patch("realm_pvp.now_ms",return_value=later):
            self.assertEqual([available(p) for p in (a,b)],[1,1])
            _,repeat=fight(True)
            self.assertEqual(repeat["rewards"]["amount"],{})
            self.assertEqual([money(p) for p in (a,b)],after)
        later+=7201000
        with patch("army_care.time.time_ns",return_value=later*1000000),patch("realm_pvp.now_ms",return_value=later):
            _,ranked=fight(False)
            self.restart()
            self.assertGreater(ranked["rewards"]["SP"],0)
            self.assertEqual(self.realm.player(a).progress.unit_customization("s_trooper")["sp"],ranked["rewards"]["SP"])
            daily=self.call("getPvPInfo")["victoryPoints"]
            self.assertEqual((daily["points"],daily["resetAt"]),(4,later+86400000))

    def test_guest_creation_keeps_save_and_location_report_guides_the_next_encounter(self):
        pid=self.call("createNewPlayer",route="auth")["uuid"]
        self.game.progress.units["s_trooper"]=7
        self.game.save()
        p=self.game.progress
        px,py=p.player["land"]["expansions"][0]
        hints=[[px*12+3,py*12+3]]
        self.assertEqual(self.call("validDefLocs",route="bn-player",locs=hints*2)["status"],"success")
        self.restart()
        self.assertEqual(self.call("createNewPlayer",route="auth")["uuid"],pid)
        self.assertEqual(self.game.progress.units["s_trooper"],7)
        self.assertFalse(self.call("validDefLocs",locs=[[1]])["success"])
        p=self.game.progress
        self.assertEqual(p.profile["defenseLocations"],hints)
        campaign=p.campaign
        name=next(k for k,v in campaign.armies.items() if v.get("units") and
                  v.get("placement",{}).get("_t")!="BNPlacementBuilding" and not v.get("placement",{}).get("pos") and
                  all(v.get("occupationSize",{}).get(axis,3)<=5 for axis in ("x","y")))
        self.assertTrue(campaign.spawn(campaign.HOME,name,"test-location"))
        zone=campaign.zones(campaign.HOME)["test-location"]
        self.assertEqual([zone["x"],zone["y"]],hints[0])

    def test_outpost_owner_can_accept_help_or_reject_then_clear_the_occupation(self):
        a=self.game.profile["player_id"]
        b=self.register("守城者")
        c=self.register("援军")
        for friend in (a,c):
            self.call("inviteFriend",pid=b,uuid=friend)
            self.call("addFriend",pid=friend,uuid=b)
        for pid in (a,b,c):
            g=self.realm.player(pid)
            g.progress.units["s_trooper"]=2
            g.progress.entities["90000"]={"type":"comp_mil_pvpflag","c":{"Placeable":{"x":20,"y":20},
                                         "ShieldGenerator":{"_t":"ShieldGenerator","on":False}}}
            g.progress.entities["90001"]={"type":"comp_resNode_iron","c":{"Placeable":{"x":70,"y":72},"BattleReward":{}}}
            g.save()
        form=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        def enter(n):
            self.call("getBattleLayout",enemyId=b,x=70,y=72,missionId="occupation")
            bid=self.call("startBattleWithLootables",enemyId=b,units=form,lootables=["90001"],req=n)["id"]
            self.call("advanceBattle",battleId=bid,done=True)
            return bid
        def win(pid,bid):
            match=self.call("startBattleOnArmy",pid=pid,battleId=bid,units=form)["battleId"]
            units=self.call("getBattleState",pid=pid,battleId=match)["state"]["players"]["defender"]["layout"]["units"]
            self.call("advanceBattle",pid=pid,battleId=match,athd={k:u["hp"] for k,u in units.items()},done=True)
        for n,decision in enumerate(("acceptFriendAssist","rejectHelpWithBattle"),1):
            bid=enter(900+n)
            win(c,bid)
            self.restart()
            zone=self.call("retrieveMyLandPossiblyCompressed",pid=b)["u"]["player"]["battle"]["zones"][bid]
            self.assertEqual(zone["defeatedByUser"],c)
            self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],2)
            self.assertFalse(self.call(decision,pid=c,battleId=bid,landUserId=b)["success"])
            self.assertEqual(self.call(decision,pid=b,battleId=bid,landUserId=b,req=910+n)["status"],"success")
            if decision=="rejectHelpWithBattle":
                self.assertFalse(self.call("startBattleOnArmy",pid=c,battleId=bid,units=form)["success"])
                win(b,bid)
            self.assertNotIn(bid,self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]["battle"]["zones"])

    def test_file_validation_announces_only_different_bytes_and_serves_them(self):
        import hashlib
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.request import urlopen
        assets=self.root/"assets"
        assets.mkdir()
        file=assets/"本地 file.json"
        file.write_bytes(b'{"version":1}')
        http=ThreadingHTTPServer(("127.0.0.1",0),solo_server.Discovery)
        http.game=self.game
        url="http://127.0.0.1:"+str(http.server_address[1])
        worker=Thread(target=http.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(http.server_close)
        self.addCleanup(worker.join,2)
        self.addCleanup(http.shutdown)
        with patch.object(solo_server,"ASSETS",assets), patch.object(solo_server,"URL",url):
            for cmd in ("validateFiles3","validateOnDemandFiles"):
                change=self.call(cmd,fileToSha1={file.name:"old","absent.png":""})
                entry=change["data"][file.name]
                self.assertIn("absent.png",change["missingFiles"])
                with urlopen(entry["url"],timeout=3) as response:body=response.read()
                self.assertEqual(body,file.read_bytes())
                self.assertEqual(entry["sha"],hashlib.sha1(body).hexdigest())
                self.assertTrue(self.call(cmd,fileToSha1={file.name:entry["sha"]})["valid"])
                self.assertFalse(self.call(cmd,fileToSha1={"../profile.json":"bad"})["success"])
                file.write_bytes(file.read_bytes()+b" ")

    def test_async_combat_injuries_are_readable_in_the_hospital_and_after_battle(self):
        b=self.register("竞技场防御")
        a=self.game.profile["player_id"]
        for pid in (a,b):
            g=self.realm.player(pid)
            g.progress.units["s_trooper"]=1
            g.save()
        g=self.game
        g.profile["nanopods"]=10
        g.progress.wallet({"resources":{"pvp_energy":1000}})
        form=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        battle=self.call("startCombatAgainstPlayer",enemyId=b,units=form,req=500,route="bn-async")["id"]
        self.call("advanceBattle",route="bn-async",battleId=battle,dthd={"1":55},done=True)
        self.restart()
        self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],0)
        self.assertEqual(self.call("getHealView")["injuredUnits"]["s_trooper"],1)
        self.assertNotIn("s_trooper",self.call("getHealView",pid=b)["injuredUnits"])
        self.call("healPvPUnit",route="bn-pvp",unitType="s_trooper",req=501)
        self.restart()
        self.call("healPvPUnit",route="bn-pvp",unitType="s_trooper",req=501)
        self.assertFalse(self.call("healPvPUnit",route="bn-pvp",unitType="s_trooper",req=502)["success"])
        self.assertEqual(self.game.profile["nanopods"],7)
        self.assertNotIn("s_trooper",self.call("getHealView")["injuredUnits"])
        self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],1)

    def test_friend_invasion_commits_defenses_garrison_tribute_and_withdrawal(self):
        a=self.game.profile["player_id"]
        b=self.register("要塞守方")
        self.call("inviteFriend",uuid=b)
        self.call("addFriend",pid=b,uuid=a)
        for pid in (a,b):
            g=self.realm.player(pid)
            g.profile["nanopods"]=20
            g.progress.units["s_trooper"]=3
            g.progress.entities["90000"]={"type":"comp_mil_pvpflag","c":{"Placeable":{"x":15,"y":15},
                         "ShieldGenerator":{"_t":"ShieldGenerator","on":True,"lastTurnedOffAt":0}}}
            g.save()
        self.assertFalse(self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]["battle"]["canBeAttacked"])
        for pid in (a,b):self.call("setShieldStatus",pid=pid,id=90000,status=False)
        defender=self.realm.player(b)
        p=defender.progress
        barracks=next(k for k,v in p.compositions.items() if v.get("componentConfigs",{}).get("Garrison",{}).get("unitCount",0)>=2)
        def place(key,kind,c):
            p.entities[key]={"type":kind,"c":{"Construction":{"isCollected":True},"Placeable":{"x":70,"y":72},**c}}
        place("90001",barracks,{})
        place("90002","comp_defCombat_armoredpillbox",{"DefenseStructure":{"_t":"DefenseStructure","state":"normal"}})
        place("90003","comp_resNode_iron",{"BattleReward":{"_t":"BattleReward"}})
        self.call("setGarrisonUnits",pid=b,id=90001,postOrder=["s_trooper","s_trooper"])
        self.assertTrue(self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]["battle"]["canBeAttacked"])
        self.call("getBattleLayout",enemyId=b,x=70,y=72,missionId="occupation")
        self.assertIn("units",self.call("getBattleLayout",enemyId=b,x=70,y=72,missionId="occupation"))
        form=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        bid=self.call("startBattleWithLootables",enemyId=b,units=form,lootables=["90003"],req=852)["id"]
        self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],2)
        state=self.call("getBattleState",battleId=bid)["state"]
        damaged={k:v["hp"] for k,v in state["players"]["defender"]["layout"]["units"].items()}
        self.assertEqual(len(damaged),3)
        self.call("advanceBattle",battleId=bid,athd=damaged,done=True,req=853)
        self.restart()
        self.call("advanceBattle",battleId=bid,athd=damaged,done=True,req=853)
        visited=self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]
        self.assertIn(bid,visited["battle"]["zones"])
        self.assertEqual(visited["entities"]["90002"]["c"]["DefenseStructure"]["state"],"damaged")
        started=solo_server.now_ms()
        for key,x,quote,base in (("91001",70,0,1000),("91002",70,1000,10000),("91003",95,0,1000)):
            building={"type":"comp_milUnit_barracks","c":{"Placeable":{"x":x,"y":72},"Project":{"_t":"Project"}}}
            self.realm.player(b).progress.entities[key]=building
            cost={"totalCost":{"time":base},"multipliers":{"zone":{"time":quote} if quote else None}}
            self.assertEqual(self.call("startProject2",pid=b,id=int(key),projectId="s_trooper",startedAt=started,cost=cost)["status"],"success")
        self.restart()
        ends=lambda:[self.realm.player(b).progress.entities[k]["c"]["Project"]["currentJob"]["completesAt"]-started for k in ("91001","91002","91003")]
        self.assertEqual(ends(),[10000,10000,1000])
        self.assertEqual(visited["entities"]["90001"]["c"]["Garrison"]["units"],[])
        self.assertEqual(self.call("getHealView",pid=b)["injuredUnits"]["s_trooper"],2)
        slots=self.call("getArmyView",pid=b)["garrisons"]["90001"]["units"]
        self.assertEqual([slot["status"] for slot in slots],["injured","injured"])
        self.call("healGarrisonUnit",pid=b,garrisonId=90001,unitName="s_trooper",req=855)
        self.restart()
        self.call("healGarrisonUnit",pid=b,garrisonId=90001,unitName="s_trooper",req=855)
        self.assertEqual(self.call("getHealView",pid=b)["injuredUnits"]["s_trooper"],1)
        self.assertEqual(self.realm.player(b).profile["nanopods"],17)
        self.assertEqual(self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]["entities"]["90001"]["c"]["Garrison"]["units"],["s_trooper"])
        self.assertIn(bid,self.call("retrieveMyLandPossiblyCompressed",pid=b)["u"]["player"]["battle"]["zones"])
        claim=dict(landUserId=b,battleId=bid,id="90003")
        self.assertFalse(self.call("collectOccupyRewards",req=858,**claim)["success"])
        due=visited["battle"]["zones"][bid]["tributeRefreshesAt"]
        with patch("realm_raids.now_ms",return_value=due+1),patch("realm_friends.now_ms",return_value=due+1):
            def loot_ready():return self.call("lookupPlayerFriendStatus",route="bn-friend",uuid=b)["r"]["friendView"]["statuses"]["lootReady"]
            self.assertTrue(loot_ready())
            payout=self.call("collectOccupyRewards",req=859,**claim)
            self.assertTrue(payout["collected"])
            self.restart()
            self.assertEqual(self.call("collectOccupyRewards",req=859,**claim),payout)
            self.assertFalse(self.call("collectOccupyRewards",req=860,**claim)["success"])
            self.assertFalse(loot_ready())
            self.call("withdrawOccupiedArmy",battleId=bid,landUserId=b,req=861)
            self.assertEqual(ends(),[10000,10000,1000])
            self.assertIn(bid,self.call("retrievePlayerLandPossiblyCompressed",id=b)["u"]["battle"]["withdraws"])
            self.assertFalse(self.call("disbandArmy",armyId=bid,req=862)["success"])
            self.assertTrue(self.call("hurryWithdraw",battleId=bid,landUserId=b,currency=2,req=863)["collected"])
            self.restart()
            self.assertTrue(self.call("hurryWithdraw",battleId=bid,landUserId=b,currency=2,req=863)["collected"])
            self.assertEqual(self.game.profile["nanopods"],18)
            self.assertFalse(self.call("getArmyView")["armies"])
            self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],3)

    def test_in_progress_battle_health_reload_and_results_share_one_roster(self):
        p=self.game.progress
        self.game.profile["nanopods"]=20
        p.units["s_trooper"]=2
        p.missions["completedMissions"].append("p01_BUILD_340_BuildOilPump")
        npc="raiderDepot2"
        self.call("getBattleLayout",enemyId=npc,x=0,y=0)
        units=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        zid=self.call("startBattleWithLootables",enemyId=npc,units=units,lootables=[])["battleId"]
        def state(**data):return self.call("getBattleState",battleId=zid,**data)["state"]
        original=state()
        own=lambda s:s["players"]["attacker"]["layout"]["units"]["1"]
        weapon=lambda s:own(s)["weapons"]["primary"]
        self.call("advanceBattle",battleId=zid,dthd={"1":13},attackerUnitId=1,
                  attackerAbility="gun_1shot",attackerWeapon="primary",done=False)
        self.restart()
        resumed=state(landUserId=npc)
        self.assertEqual(resumed["baseSeed"],original["baseSeed"])
        self.assertEqual((resumed["round"],own(resumed)["hp"],weapon(resumed)["weaponAmmo"]),(2,42,2))
        self.assertFalse(self.call("getBattleState",battleId=zid,landUserId="wrong")["success"])
        self.assertEqual(self.call("healBattleUnit",battleId=zid,unitId=1,req=701)["status"],"success")
        self.assertEqual(self.call("forceReloadAmmo",battleId=zid,unitId=1,weaponId="primary",req=702)["status"],"success")
        self.restart()
        self.call("healBattleUnit",battleId=zid,unitId=1,req=701)
        self.assertEqual(own(state())["hp"],55)
        self.assertEqual(weapon(state())["reloadTime"],3)
        for i in range(3):self.call("advanceBattle",battleId=zid,done=False,req=704+i)
        self.assertEqual(weapon(state()),{"reloadTime":0,"weaponAmmo":3})
        self.call("advanceBattle",battleId=zid,dthd={"1":55},done=False)
        self.call("cancelBattle",battleId=zid)
        self.assertFalse(self.call("getBattleState",battleId=zid)["success"])
        self.assertEqual(self.call("getHealView")["injuredUnits"]["s_trooper"],1)
        self.call("healLastBattleUnit",unitType="s_trooper",req=730)
        self.restart()
        self.call("healLastBattleUnit",unitType="s_trooper",req=730)
        self.assertFalse(self.call("healLastBattleUnit",unitType="s_trooper",req=731)["success"])
        self.assertEqual(self.call("getArmyView")["units"]["s_trooper"]["available"],2)
        self.assertNotIn("s_trooper",self.call("getHealView")["injuredUnits"])
        self.assertEqual(self.game.profile["nanopods"],16)

    def test_flag_and_async_energy_use_persisted_state(self):
        g=self.game
        b=self.register("守方")
        key="70007"
        g.progress.entities[key]={"type":"comp_mil_pvpflag","c":{"Placeable":{"x":2,"y":2},"Construction":{"isCollected":True}}}
        g.profile["nanopods"]=20
        g.progress.units["s_trooper"]=1
        g.save()
        target=self.realm.player(b)
        target.progress.units["s_trooper"]=1
        target.save()
        self.restart()
        self.call("setShieldStatus",id=key,status=False,req=751)
        self.assertFalse(self.call("setShieldStatus",id=key,status=True,req=752)["success"])
        self.call("hurryShield",id=key,currency=6,req=753)
        self.restart()
        self.call("hurryShield",id=key,currency=6,req=753)
        self.assertTrue(self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]["entities"][key]["c"]["ShieldGenerator"]["on"])
        self.assertEqual(self.game.profile["nanopods"],14)
        formation=[{"unitId":1,"unitType":"s_trooper","tileId":0}]
        def attack(seq):return self.call("startCombatAgainstPlayer",enemyId=b,units=formation,req=seq,route="bn-async")
        stock=self.game.progress.player["resources"]["wealth"]["resources"]
        stock["pvp_energy"]=0
        self.assertFalse(attack(755)["success"])
        stock["pvp_energy"]=1000
        self.game.save()
        zid=attack(756)["id"]
        self.restart()
        self.assertEqual(attack(756)["id"],zid)
        p=self.game.progress
        self.assertEqual(p.player["resources"]["wealth"]["resources"]["pvp_energy"],0)
        money=p.player["resources"]["wealth"]["money"]
        outcome=self.call("advanceBattle",route="bn-async",battleId=zid,athd={"1":55},done=True)
        gold=outcome["rewards"]["amount"]["money"]
        self.assertGreater(gold,0)
        self.restart()
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"],money+gold)
        self.assertEqual(attack(756)["id"],zid)

    def test_async_defense_limits_kill_sp_and_matchmaking_survive_reload(self):
        import json
        a=self.game.profile["player_id"]
        b=self.register("同级守方")
        c=self.register("同级挑战者")
        for pid in (a,b,c):
            game=self.realm.player(pid)
            game.progress.units["s_trooper"]=4
            game.progress.wallet({"resources":{"pvp_energy":5000}})
            game.save()
        form=[{"unitType":"s_trooper","unitId":i+1,"tileId":i} for i in range(3)]
        def call(cmd,pid,**data):return self.call(cmd,pid=pid,route="bn-async",**data)
        self.assertFalse(call("setDefenseFormation",b,units=form)["success"])
        with self.realm.db:self.realm.db.execute("INSERT OR REPLACE INTO defenses VALUES(?,?)",(b,json.dumps(form)))
        self.restart()
        self.assertEqual([u["tileId"] for u in call("getDefenseFormation",b)["Entry"]],[0,1])
        self.assertEqual(len(call("getDefenseFormation",c)["Entry"]),2)
        bid=call("startCombatAgainstPlayer",a,enemyId=b,units=form[:1])["id"]
        loss=call("advanceBattle",a,battleId=bid,athd={"1":55},dthd={"1":55},done=True)
        sp=self.game.progress.troops["s_trooper"]["stats"][0]["rewards"]["SP"]
        self.assertEqual((loss["winner"],loss["rewards"]["SP"]),(b,sp))
        self.restart()
        self.assertEqual(self.realm.player(a).progress.unit_customization("s_trooper")["sp"],sp)
        self.assertEqual(self.realm.player(b).progress.unit_customization("s_trooper")["sp"],0)
        other=call("startCombatAgainstPlayer",c,enemyId=b,units=form[:1])["id"]
        call("advanceBattle",c,battleId=other,dthd={"1":55},done=True)
        def opponents():return [p["playerID"] for p in call("findMatches",a)["opponents"]]
        self.restart()
        self.assertNotIn(b,opponents())
        self.assertFalse(call("setupCombatAgainstPlayer",a,playerID=b)["success"])
        energy=self.game.progress.player["resources"]["wealth"]["resources"]["pvp_energy"]
        self.assertFalse(call("startCombatAgainstPlayer",a,enemyId=b,units=form[:1],req=9101)["success"])
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["resources"]["pvp_energy"],energy)
        self.call("guestLogin",pid=b,route="auth")
        self.assertEqual(opponents()[:2],[c,b])
        # A host upgrading from a pre-rating build reconstructs the same order from old matches.
        with self.realm.db:
            self.realm.db.execute("DELETE FROM migrations WHERE name='async-ratings'")
            self.realm.db.execute("DELETE FROM async_ratings")
        self.restart()
        self.assertEqual(opponents()[:2],[c,b])

    def test_raid_casualties_read_back_from_map_and_preview_until_recovery(self):
        mid="p01_TRONK_040_AttackIron"
        npc="TronkBase"
        game=self.game
        game.progress.missions["completedMissions"].extend(("p01_TRONK_010_AttackRaiders","p01_TRONK_030_AttackTronk"))
        self.call("startMission",missionId=mid)
        enemy=game.profile["player_id"]+"/"+npc
        c=game.progress.campaign
        key,point=next((key,e["c"]["Placeable"]) for key,e in c.npc_entities(npc).items() if e["type"]=="comp_resNode_iron")
        args=dict(enemyId=enemy,x=point["x"],y=point["y"],missionId="occupation")
        before=self.call("getBattleLayout",**args)
        sources=c.state["raid"]["defenderSources"].copy()
        fixed=next((u,src.split("/")[0]) for u,src in sources.items() if src.endswith("/defense"))
        killed=next(u for u,src in sources.items() if "/garrison/" in src)
        alive=next(u for u,src in sources.items() if "/garrison/" in src and u!=killed)
        self.assertTrue(before["hasMoreUnits"])
        fight=self.call("startBattleWithLootables",enemyId=enemy,units=[],lootables=[key])
        hp=game.profile["pve"]["enemyHealth"]
        self.call("advanceBattle",battleId=fight["battleId"],athd={u:hp[u] for u in (fixed[0],killed)},done=False)
        self.call("cancelBattle",battleId=fight["battleId"])
        self.restart()
        c=self.game.progress.campaign
        def mapview():return self.call("retrievePlayerLandPossiblyCompressed",id=enemy)["u"]
        def preview():
            self.call("getBattleLayout",**args)
            return set(c.state["raid"]["defenderSources"].values())
        changed=mapview()
        self.assertEqual(changed["entities"][fixed[1]]["c"]["DefenseStructure"]["state"],"damaged")
        self.assertEqual({sources[killed],sources[fixed[0]]}.intersection(preview()),set())
        self.assertIn(sources[alive],preview())
        until=c.state["raidDefenders"][npc][sources[killed]]
        with patch("time.time",return_value=(until+10)/1000),patch("time.time_ns",return_value=(until+10)*1000000):
            restored=mapview()
            self.assertGreater(restored["lastModifiedAt"],changed["lastModifiedAt"])
            self.assertEqual(restored["entities"][fixed[1]]["c"]["DefenseStructure"]["state"],"normal")
            self.assertTrue({sources[killed],sources[fixed[0]]}.issubset(preview()))

    def test_stock_destroyed_barricades_cannot_defend(self):
        self.game.progress.missions["completedMissions"].append("p01_BUILD_340_BuildOilPump")
        c=self.game.progress.campaign
        npc="raiderDepot2"
        entities=c.npc_entities(npc)
        damaged={k:e for k,e in entities.items() if e["c"].get("DefenseStructure",{}).get("state")=="damaged"}
        self.assertEqual(len(damaged),28)
        for key,e in damaged.items():
            loc=e["c"]["Placeable"]
            self.call("getBattleLayout",enemyId=npc,x=loc["x"],y=loc["y"])
            self.assertFalse({k+"/defense" for k in damaged}.intersection(c.state["raid"]["defenderSources"].values()),key)

    def test_fixed_defense_repair_retries_and_early_collection(self):
        kind="comp_defCombat_armoredpillbox"
        key="77004"
        self.game.progress.entities[key]={"type":kind,"c":{"DefenseStructure":{"_t":"DefenseStructure","state":"damaged"},
                        "Construction":{"isCollected":True},"Placeable":{"x":0,"y":0}}}
        self.game.profile["nanopods"]=100
        self.game.save()
        self.assertEqual(self.call("repairDefenseStructure",id=key,req=31)["status"],"success")
        self.assertFalse(self.call("collectRepairDefenseStructure",id=key)["success"])
        self.restart()
        self.assertEqual(self.call("hurryRepairDefenseStructure",id=key,currency=2,req=32)["status"],"success")
        self.assertEqual(self.call("collectRepairDefenseStructure",id=key,req=33)["status"],"success")
        self.restart()
        self.assertEqual(self.call("hurryRepairDefenseStructure",id=key,currency=2,req=32)["status"],"success")
        self.assertEqual(self.call("repairDefenseStructure",id=key,req=31)["status"],"success")
        self.assertEqual(self.game.profile["nanopods"],98)
        self.assertEqual(self.game.progress.entities[key]["c"]["DefenseStructure"]["state"],"normal")

    def test_individual_material_and_arena_energy_purchases_commit_once(self):
        p=self.game.progress
        self.game.profile["nanopods"]=1000
        stock=p.player["resources"]["wealth"]["resources"]
        wood=stock.get("wood",0)
        price=p.missing_resource_price("wood",200)
        stock["pvp_energy"]=2200
        p.player["resources"]["resourceCapacity"]["pvp_energy"]=3000
        energy_price=p.missing_resource_price("pvp_energy",800)
        self.game.save()
        def material():return self.call("purchaseResourcesForItem",item="comp_milUnit_barracks",purchases={"wood":200},req=63)
        self.assertEqual(material()["status"],"success")
        def fill():return self.call("purchaseEnergy",route="bn-async",amount=1000,req=64)
        self.assertEqual(fill()["status"],"success")
        self.restart()
        self.assertEqual(fill()["status"],"success")
        self.assertEqual(material()["status"],"success")
        land=self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]
        self.assertEqual(land["resources"]["wealth"]["resources"]["wood"],wood+200)
        self.assertEqual(land["resources"]["wealth"]["resources"]["pvp_energy"],3000)
        self.assertEqual(self.game.profile["nanopods"],1000-price-energy_price)
        self.assertFalse(self.call("purchaseResourcesForItem",purchases={"wood":10,"unknown_item":5})["success"])
        self.assertFalse(self.call("purchaseEnergy",route="bn-async",amount=500)["success"])

    def test_guild_edits_and_garrison_retirement_survive_reconnect(self):
        a=self.game.profile["player_id"]
        b=self.register("访客")
        with self.realm.db:self.realm.create_guild(a,"远征队","OLD",{})
        info=dict(tag="NEW",desc="只收熟人",isOpen=False)
        self.call("editGuild",**info)
        self.assertFalse(self.call("editGuild",pid=b,**info)["success"])
        self.restart()
        row=self.realm.guild_info(self.realm.membership(a))
        self.assertEqual((row["tag"],row["desc"],row["isOpen"]),("NEW","只收熟人",False))
        p=self.game.progress
        key="77005"
        cfg=next(k for k,v in p.compositions.items() if v.get("componentConfigs",{}).get("Garrison",{}).get("unitCount",0)>=2)
        p.entities[key]={"type":cfg,"c":{"Construction":{"isCollected":True},"Placeable":{"x":1,"y":1}}}
        p.units["s_trooper"]=4
        self.assertEqual(self.call("setGarrisonUnits",id=key,postOrder=["s_trooper","s_trooper"])["status"],"success")
        def retire():return self.call("retireGarrisonUnit",garrisonId=key,unitName="s_trooper",req=77)
        self.assertEqual(retire()["status"],"success")
        self.restart()
        self.assertEqual(retire()["status"],"success")
        army=self.call("getArmyView")
        self.assertEqual(army["units"]["s_trooper"],{"total":3,"available":2})
        self.assertEqual(len(army["garrisons"][key]["units"]),1)

    def test_numbered_gold_purchase_and_individual_hauler_move(self):
        p=self.game.progress
        gold=next(iter(p.services.gold))
        self.game.profile["nanopods"]=10000
        self.game.save()
        result=self.call("purchaseGold",id=gold,req=90)
        self.assertEqual(result["status"],"success")
        balance=(self.game.profile["nanopods"],p.player["resources"]["wealth"]["money"])
        self.restart()
        self.assertEqual(self.call("purchaseGold",id=gold,req=90),result)
        p=self.game.progress
        self.assertEqual((self.game.profile["nanopods"],p.player["resources"]["wealth"]["money"]),balance)
        kind=next(k for k,v in p.compositions.items() if v.get("componentConfigs",{}).get("Depot",{}).get("maxHaulers",0))
        for key in ("70001","70002"):
            p.entities[key]={"type":kind,"c":{"Depot":{"haulersAssigned":0},"Placeable":{"x":1,"y":1}}}
        p.entities["71001"]={"type":"Hauler","c":{"Hauler":{"depotEntityId":0},"Placeable":{"x":2,"y":2}}}
        for seq,key in enumerate((70001,70002),100):
            self.assertEqual(self.call("assignHauler",depotId=key,haulerId=71001,req=seq)["status"],"success")
        self.restart()
        self.call("assignHauler",depotId=70001,haulerId=71001,req=100)
        entities=self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]["entities"]
        self.assertEqual(entities["71001"]["c"]["Hauler"]["depotEntityId"],70002)
        self.assertEqual(entities["70002"]["c"]["Depot"]["haulerEntityIds"],[71001])
        self.assertEqual(entities["70001"]["c"]["Depot"]["haulerEntityIds"],[])


