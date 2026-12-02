"""Read back original client actions from a newly opened host and player save."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_server as server
from realm import Realm


class SavedActionsTests(unittest.TestCase):
    def test_private_mail_unread_read_delete_and_badges(self):
        a=self.game.profile["player_id"]
        b=self.register("私信收件人")
        c=self.register("其他指挥官")
        def send(req):return self.call("sendConversationMessage",recipientUuid=b,content="收到请回复",route="chat",req=req)
        self.assertTrue(send(1)["success"])
        self.restart()
        self.assertTrue(send(1)["success"])
        self.assertEqual(self.call("getUnreadCount",pid=b,route="chat")["unreadCount"],1)
        self.assertEqual(self.call("getUnreadCount",pid=c,route="chat")["unreadCount"],0)
        summary=self.call("getConversationSummary",pid=b,route="chat")["listOfConversationSummaries"]
        self.assertEqual([(r["uuid"],r["unread"]) for r in summary],[(a,1)])
        view=self.call("getConversationMessages",pid=b,withUuid=a)["conversationMessages"]
        self.assertEqual([x["m"] for x in view["messages"]],["收到请回复"])
        end=view["lastMessageId"]
        self.assertEqual(self.call("markAsReadUntil",pid=b,recipientUuid=a,readMessageId=end)["unreadCount"],0)
        self.call("markAsDeletedUntil",pid=b,recipientUuid=a,deletedMessageId=end)
        self.assertFalse(self.call("getConversationSummary",pid=b)["listOfConversationSummaries"])
        self.assertTrue(self.call("getConversationSummary")["listOfConversationSummaries"])
        self.call("awardToUser2",pid=b,alias="first",percentComplete=100)
        self.call("awardToUser2",pid=b,alias="first",percentComplete=50)
        self.restart()
        badges=self.call("getGameBadgesForUserAndApplication2",uuid=b)
        self.assertTrue(badges["badges"][0]["userHasBadge"])
        self.assertEqual(badges["count"],1)
        self.assertEqual(self.call("getGameInfoForAccount2",uuid=b)["games"][0]["numBadges"],1)

    def test_friend_help_survives_restart_and_pays_each_participant_once(self):
        a=self.game.profile["player_id"]
        b=self.register("协助访客")
        self.call("inviteFriend",uuid=b)
        self.call("addFriend",pid=b,uuid=a)
        key="73001"
        p=self.game.progress
        p.entities[key]={"type":"comp_resMine_stone","c":{"Placeable":{"x":1,"y":2,"flip":0},
                         "Construction":{"isCollected":True},"RequireWorkers":{"currentWorkers":1}}}
        self.game.save()
        visit=lambda:self.call("retrievePlayerLandPossiblyCompressed",pid=b,id=a)["u"]
        self.assertTrue(visit()["entities"][key]["c"]["Assistance"]["assistable"])
        help_request=lambda:self.call("assistBuilding",pid=b,id=key,helpee=a,req=557)
        offer=help_request()
        self.assertIn("reward",offer)
        self.restart()
        self.assertEqual(help_request(),offer)
        self.assertFalse(visit()["entities"][key]["c"]["Assistance"]["assistable"])
        own=self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]
        self.assertIn(b,own["entities"][key]["c"]["Assistance"]["AvailableAssistances"])
        first=self.call("acceptAssistance",helper=b,buildingIds=[int(key)],req=858)
        self.assertIn(key,first["entities"])
        after=deepcopy(self.game.progress.player["resources"])
        self.restart()
        self.assertEqual(self.call("acceptAssistance",helper=b,buildingIds=[int(key)],req=858),first)
        self.assertFalse(self.call("acceptAssistance",helper=b,buildingIds=[key])["entities"])
        self.assertEqual(after,self.game.progress.player["resources"])

    def test_vault_store_promotion_and_sold_out_content_follow_real_state(self):
        s=self.game.progress.services
        stamp=server.now_ms()
        sku=s.publish({"kind":"gift","name":"测试补充包","money":250,"limit":1},stamp)
        content=self.call("getStoreContentPromos")
        wire=content["storeSpecialBundle"][0]["uniqueId"]
        self.assertIn(wire,content["overrideMap"])
        popup=self.call("getPromoPopupForProductId",productId=wire,route="promo")
        self.assertEqual(popup["dialogParams"]["title"],"测试补充包")
        self.assertTrue(self.call("beginSteamPurchase",productId=wire)["success"])
        self.assertFalse(self.call("getStoreContentPromos")["storeSpecialBundle"])
        self.assertEqual(self.call("getPromoPopupForProductId",productId=wire)["popupMode"],"None")
        s.publish({"kind":"vault","template":"secretVault1"},stamp)
        self.assertTrue(self.call("currentEventData",route="bn-mystery-box")["hasEnded"])
        self.game.progress.player["experience"]["level"]=25
        self.game.profile["nanopods"]=800
        view=self.call("currentEventData",route="bn-mystery-box")
        self.assertEqual(view["maxLevelForBracket"],29)
        self.assertEqual(view["pickOptions"]["B"]["freePicks"],1)
        before=sum(self.game.progress.units.values())
        draw=lambda:self.call("mysteryBoxPick",req=800,pickOption="B",route="bn-mystery-box")
        result=draw()
        self.assertEqual((len(result["rolled"]),len(result["free"])),(10,1))
        self.restart()
        self.assertEqual(draw(),result)
        self.assertEqual(sum(self.game.progress.units.values()),before+11)
        self.assertEqual(self.game.profile["nanopods"],800-view["pickOptions"]["B"]["cost"])

    def test_published_competitions_score_real_members_and_pay_after_close(self):
        import uuid
        from realm_competition import tier_for_rank
        a=self.game.profile["player_id"]
        b=self.register("竞技对手")
        with self.realm.db:
            self.realm.create_guild(a,"第一公会","AAA",{})
            self.realm.create_guild(b,"第二公会","BBB",{})
        def publish(event):
            rid=str(uuid.uuid4())
            self.realm.admin(dict(player="all",action="publish",requestId=rid,event=event))
            return rid
        def close(rid):
            self.realm.admin(dict(player="all",action="close",requestId=str(uuid.uuid4()),id=rid))
        s=self.game.progress.services
        fam=next(k for k in s.matches.families if "infected" in k or "zombie" in k)
        rid=publish(dict(kind="infected",template=fam,rankConfig="invasionEvent9"))
        eid=self.game.profile["sharedPublications"][rid]
        route="bn-invasion"
        self.assertFalse(self.call("getEvents",route=route)["currentEvent"]["hasParticipated"])
        s.won({"localEvent":eid},server.now_ms())
        self.game.save()
        board=self.call("getInvasionLeaderboardInfo",route=route,eventId="invasionEvent9")
        self.assertEqual(board["playerScore"]["score"],50)
        self.assertEqual(board["guildScore"]["rank"],1)
        self.assertFalse(self.call("getInvasionLeaderboardInfo",pid=b,route=route,eventId="invasionEvent9")["playerLeaderboard"])
        close(rid)
        reward=self.call("getEvents",route=route)["completedEvents"][0]["playerReward"]
        self.assertEqual(reward["amount"]["currency"],200)
        config=s.invasion_configs["invasionEvent9"]
        self.assertEqual(tier_for_rank(config["fixedRewards"],4)["rewards"]["amount"]["currency"],100)
        pods=self.game.profile["nanopods"]
        claim=lambda:self.call("collect",route=route,eventId="invasionEvent9",req=9001)
        original=claim()
        self.restart()
        self.assertEqual(claim(),original)
        self.assertEqual(self.game.profile["nanopods"],pods+200)
        self.assertEqual(self.call("getEvents",route=route)["completedEvents"],[])
        rid=publish(dict(kind="minigvg",template="config_march2015"))
        groups=self.realm
        arena=groups.arena
        other=groups.player(b)
        for game in (self.game,other):
            game.progress.units["s_trooper"]=2
            game.save()
        scores=self.call("findMatches",route="bn-async")["miniGVGScores"]
        self.assertGreater(scores[b],0)
        m=arena.create(a,b,arena.defense(self.game),arena.defense(other),"async")
        arena.finish(m,a)
        self.assertIs(self.call("getAsyncResults",pid=b)["results"][-1]["winner"],False)
        self.assertIs(self.call("getAsyncResults")["results"][-1]["winner"],True)
        points=self.call("getMiniGvGLeaderboardInfo",route="bn-minigvg",eventId="config_march2015")["playerScore"]["score"]
        self.assertEqual(points,scores[b])
        self.assertTrue(self.call("getEvents",pid=b,route="bn-minigvg")["currentEvent"]["hasParticipated"])
        m=arena.create(a,b,arena.defense(self.game),arena.defense(other),"async")
        arena.finish(m,b)
        self.assertGreater(self.call("getMiniGvGLeaderboardInfo",pid=b,route="bn-minigvg",eventId="config_march2015")["playerScore"]["score"],0)
        self.assertLess(self.call("getMiniGvGLeaderboardInfo",route="bn-minigvg",eventId="config_march2015")["playerScore"]["score"],points)
        tier=self.call("getNextTierInfo",route="bn-minigvg")
        self.assertEqual(tier["rankOfNextTier"],1)
        self.assertGreater(tier["pointsToNextTier"],0)
        close(rid)
        self.restart()
        self.assertEqual(self.call("getEvents",pid=b,route="bn-minigvg")["completedEvents"][0]["guildRank"],1)

    def test_native_missing_commands_and_notification_reconnect(self):
        for name in ("getUnknownLocalFeature","findUnknownLocalFeature","retrieveUnknownLocalFeature","unknownLocalAction"):
            with self.subTest(name=name), self.assertLogs(level="WARNING") as trace:
                result=self.call(name)
                self.assertFalse(result["success"])
                self.assertEqual(result["errors"][0][0],"base")
                self.assertIn(name,trace.output[0])
        self.game.profile["nanopods"] = 111
        channel=server.GameChannel()
        frames=channel.exchange(self.game,dict(cmd="reconnect",req=10,ses="session",to="rcpn",data={}))
        self.assertEqual(frames[0]["data"]["status"],"success")
        self.assertEqual(frames[1]["data"]["currencyBalances"]["GOLD"],111)
        self.assertFalse(channel.pushes(self.game))
        for name in ("advanceBattle","cancelBattle"):
            self.assertEqual(self.call(name,battleId="missing")["battle"]["type"],"outOfDate")

    def test_friend_visit_reads_persisted_land_and_respects_relationship(self):
        guest=self.game.profile["player_id"]
        friend=self.register("来访玩家")
        host=self.game.progress
        key=next(k for k,e in host.entities.items() if "Placeable" in e["c"])
        host.entities[key]["c"]["Placeable"]["x"]=29
        self.game.save()
        def visit(): return self.call("retrievePlayerLandPossiblyCompressed",pid=friend,id=guest)
        self.assertFalse(visit()["success"])
        self.call("inviteFriend",uuid=friend)
        self.assertEqual(self.call("getMutualFriends",pid=friend)["friends"],[])
        self.assertFalse(visit()["success"])
        self.call("addFriend",pid=friend,uuid=guest)
        self.restart()
        self.assertEqual([u["uuid"] for u in self.call("getMutualFriends",pid=friend)["friends"]],[guest])
        land=visit()["u"]
        self.assertEqual(land["user"]["id"],guest)
        self.assertEqual(land["user"]["type"],"user")
        self.assertEqual(land["entities"][key]["c"]["Placeable"]["x"],29)
        self.assertEqual(land["land"],self.game.progress.player["land"])
        self.assertFalse({"army","resources","account","mission","player"} & land.keys())
        self.call("blockFriend",uuid=friend)
        self.assertFalse(visit()["success"])

    def test_backlogged_chat_and_async_results_page_without_skipping(self):
        first=self.call("sendGuildChatMessage",message="起点")["guildChatMessages"]["lastShownMessageId"]
        pid=self.game.profile["player_id"]
        with self.realm.db:
            self.realm.db.executemany("INSERT INTO messages(room,player,body,stamp) VALUES('world',?,?,1)",
                                      [(pid,str(i)) for i in range(101)])
            self.realm.db.execute("INSERT INTO messages(room,player,body,stamp) VALUES('guild/7',?,'hidden',1)",(pid,))
            import json
            self.realm.db.executemany("INSERT INTO results(player,data,match) VALUES(?,?,?)",
                [(pid,json.dumps({"mode":mode,"match":str(i)}),str(i)) for i,mode in enumerate(["live"]*20+["async"]*21)])
        self.assertEqual(self.call("getGuildChatMessagesCount",lastShownMessageId=first)["guildChatMessagesCount"],101)
        page=self.call("getGuildChatMessages",lastShownMessageId=first)["guildChatMessages"]
        self.assertEqual([row["message"] for row in page["messages"]],list(map(str,range(100))))
        self.assertEqual(self.call("getGuildChatMessages",lastShownMessageId=page["lastShownMessageId"])["guildChatMessages"]["messages"][0]["message"],"100")
        reports=self.call("getAsyncResults")["results"]
        self.assertEqual([row["match"] for row in reports],list(map(str,range(20,40))))
        self.restart()
        self.assertEqual([row["match"] for row in self.call("getAsyncResults")["results"]],["40"])
        self.assertEqual(self.call("getAsyncResults")["results"],[])

    def test_stale_battle_starts_leave_the_current_battle_playable(self):
        p = self.game.progress
        p.player["experience"]["level"]=25
        now = server.now_ms()
        old = self.call("startBattleOnArmy",battleId="disappeared",units=[])
        self.assertEqual(old.get("battle", {}).get("type"),"outOfDate")
        event_id = p.services.publish({"kind":"boss","template":"boss18_event_RebelQuake"},now)
        fields = {"coopBossEventId":event_id}
        preview = self.call("getCoopBossEventEncounter",**fields)
        fight = self.call("startCoopBossEventEncounter",**fields,encounterId=preview["encounterId"],units=[])
        self.assertTrue(fight["battleId"])
        original = deepcopy(p.profile["pve"])
        for command, args in (
            ("startCoopBossEventEncounter",{**fields,"encounterId":"outdated-preview"}),
            ("startCoopBossEventEncounter",{"coopBossEventId":"missing-publication"}),
            ("startBattleOnArmy",{"battleId":"removed-since-preview"}),
            ("startBattleWithLootables",{"enemyId":"missing-raid-preview"}),
        ):
            with self.subTest(command=command,args=args):
                denied=self.call(command,units=[],**args)
                self.assertEqual(denied["battle"]["type"],"outOfDate")
                self.assertTrue(denied["battle"]["message"])
                self.assertNotIn("battleId",denied)
                self.assertEqual(original,p.profile["pve"])
        p.services.action({"action":"close","id":event_id},now)
        for publication in (event_id,"missing-publication"):
            preview_error=self.call("getCoopBossEventEncounter",coopBossEventId=publication)
            self.assertEqual(preview_error["errors"][0][0],"base")
            self.assertNotIn("encounterId",preview_error)
        denied=self.call("startCoopBossEventEncounter",**fields,encounterId=preview["encounterId"],units=[],req=9800)
        self.assertEqual(denied["battle"]["type"],"outOfDate")
        self.restart()
        self.assertEqual(self.call("startCoopBossEventEncounter",**fields,encounterId=preview["encounterId"],units=[],req=9800),denied)
        self.assertEqual(original,self.game.profile["pve"])
        self.assertIn("rewards",self.call("advanceBattle",battleId=fight["battleId"],athd=original["enemyHealth"],done=True))

    def test_invasion_cannot_start_from_a_marker_after_expiry_between_heartbeats(self):
        p=self.game.progress
        t=server.now_ms()
        p.player["experience"]["level"]=25
        event=p.services.publish({"kind":"invasion","template":"event_infected","minutes":1},t)
        p.services.tick(t)
        zid=next(z["id"] for z in p.zones.values() if z.get("localEvent")==event)
        p.services.events[event]["end"]=t-1
        refused=self.call("startBattleOnArmy",battleId=zid,units=[])
        self.assertEqual(refused.get("battle",{}).get("type"),"outOfDate")
        self.assertNotIn("pve",p.profile)

    def test_second_raid_preview_does_not_replace_a_fight_in_progress(self):
        p=self.game.progress
        # Use original NPC, building and defender data from an attack mission.
        mid,rule=next((mid,r["prereq"]) for mid,m in p.definitions.items()
                      for r in m.get("objectives",{}).values()
                      if r.get("prereq",{}).get("_t")=="AttackNPCBuildingPrereqConfig")
        self.call("startMission",missionId=mid)
        npc=rule["npcId"]
        point=next(e["c"]["Placeable"] for e in p.campaign.npc_entities(npc).values() if e["type"]==rule["compositionName"])
        request={"enemyId":npc,"missionId":"occupy","x":point["x"],"y":point["y"]}
        self.assertIn("units",self.call("getBattleLayout",**request))
        first=self.call("startBattleWithLootables",enemyId=npc,lootables=[],units=[])
        self.assertIn("battleId",first)
        hp=dict(p.profile["pve"]["enemyHealth"])
        self.assertEqual(p.profile["pve"].pop("raidEncounter")["id"],first["battleId"])
        self.game.save()
        self.restart()
        p=self.game.progress
        self.assertIn("units",self.call("getBattleLayout",**request))
        new_id=p.campaign.state["raid"]["id"]
        self.assertNotEqual(new_id,first["battleId"])
        self.restart()
        result=self.call("advanceBattle",battleId=first["battleId"],athd=hp,done=True)
        self.assertIn("landRewards",result)
        self.assertEqual(self.game.progress.campaign.state["raid"]["id"],new_id)
        self.assertEqual(self.call("startBattleWithLootables",enemyId=npc,lootables=[],units=[])["battleId"],new_id)

    def test_event_and_roaming_tables_skip_unplaceable_formations(self):
        import random
        p = self.game.progress
        world = p.campaign
        p.entities.clear()
        p.zones.clear()
        p.player["land"]["expansions"] = [[0,0]]
        p.player["experience"]["level"] = 30
        family = "event_zombie_invasion"
        key = p.services.matches.invasion(family)
        rows = world.tables[key]["encounters"]
        weights = [r["spawnPercent"] for r in rows]
        # Pick a real seed whose first formation requires a trap the player doesn't have.
        def requires_trap(seed):
            first = random.Random(seed).choices(rows, weights=weights)[0]
            return world.armies[first["encounterId"]]["placement"]["_t"] == "BNPlacementBuilding"
        seed = next(n for n in range(100) if requires_trap(n))
        roaming = world.spawn_from_table(world.HOME, key, "ordinary", random.Random(seed), roaming=True)
        self.assertEqual(roaming["table"], key)
        self.assertEqual(world.armies[roaming["encounterId"]]["placement"]["_t"], "BNPlacementRandom")
        p.zones.clear()
        stamp = server.now_ms()
        eid = p.services.publish({"kind":"invasion","template":family}, stamp)
        event = p.services.events[eid]
        event["round"] = next(n for n in range(100) if requires_trap(f"local-event-{eid}-{n}"))
        p.services.tick(stamp)
        zone, = [z for z in p.zones.values() if z.get("localEvent") == eid]
        self.assertEqual(zone["eventTable"], key)
        self.assertFalse(zone["table"])
        self.game.save()
        self.restart()
        p = self.game.progress
        self.assertEqual(p.campaign.find_zone(zone["id"]), zone)
        p.zones.clear()
        key = p.services.matches.invasion("event_bigfootinvasion")
        self.assertIsNone(p.campaign.spawn_from_table(p.campaign.HOME,key,"bigfoot",random.Random(1)))
        p.entities["601"] = {"type":"comp_civJob_farm","c":{"Placeable":{"x":10,"y":11}}}
        monster = p.campaign.spawn_from_table(p.campaign.HOME,key,"bigfoot",random.Random(1))
        self.assertEqual((monster["x"], monster["y"]), (10,11))

    def test_civilian_battles_distinguish_capture_lethal_damage_and_living_targets(self):
        p = self.game.progress
        names = [name for name, row in p.encounters.items()
                 if any(unit.get("mustApprehend") for unit in row["units"])]
        self.assertEqual(len(names), 16)
        for index, name in enumerate(names):
            world = p.campaign
            zid = "arrest-" + name
            self.assertTrue(world.spawn(world.HOME, name, zid, effect={"x":0,"y":0}))
            zone = world.find_zone(zid)
            self.call("startBattleOnArmy", battleId=zid, units=[])
            if index == 0:
                # An all-civilian formation still has important opponents alive.
                self.assertFalse(self.call("advanceBattle", battleId=zid, done=True)["rewards"])
                self.call("startBattleOnArmy", battleId=zid, units=[])
            for unit in zone["units"]:
                uid = str(unit["id"])
                hp = self.game.profile["pve"]["enemyHealth"][uid]
                self.call("advanceBattle", battleId=zid, athd={uid:hp}, done=False,
                          attackerAbility="capture" if unit.get("mustNotDie") else "hovertank_1shot",
                          attackerTargetTileId=unit["gridId"])
            if index == 0:
                self.game.save()
                expected = dict(self.game.profile["pve"])
                self.restart()
                p = self.game.progress
                self.assertEqual(self.game.profile["pve"], expected)
            self.assertTrue(self.call("advanceBattle", battleId=zid, done=True)["rewards"], name)
            self.assertIsNone(p.campaign.find_zone(zid))
        zid = "incorrect-capture"
        world = p.campaign
        self.assertTrue(world.spawn(world.HOME, names[0], zid, effect={"x":0,"y":0}))
        zone = world.find_zone(zid)
        first, second = zone["units"][:2]
        self.call("startBattleOnArmy", battleId=zid, units=[])
        health = self.game.profile["pve"]["enemyHealth"]
        # A lethal status tick on another tile during a capture is still a casualty.
        ids = [str(u["id"]) for u in (first, second)]
        self.call("advanceBattle", battleId=zid, athd={i:health[i] for i in ids}, done=False,
                  attackerAbility="capture", attackerTargetTileId=first["gridId"])
        self.assertEqual(self.game.profile["pve"]["captured"], ids[:1])
        self.assertFalse(self.call("advanceBattle", battleId=zid, athd=dict(health), done=True)["rewards"])
        self.assertIsNotNone(world.find_zone(zid))

    def test_story_defeat_retires_only_encounters_whose_objective_is_finishing(self):
        from progression import fresh_mission
        p = self.game.progress
        cases = [(mid, key, obj["prereq"]["encounterId"]) for mid, mission in p.definitions.items()
                 for key, obj in mission.get("objectives", {}).items()
                 if obj.get("prereq", {}).get("_t") == "FinishBattlePrereqConfig"
                 and p.encounters.get(obj["prereq"]["encounterId"], {}).get("despawnOnFinish")]
        self.assertGreaterEqual(len(cases), 13)
        for mid, key, name in cases:
            zid = "story-" + name
            p.missions["activeMissions"][mid] = fresh_mission(p.definitions[mid])
            self.assertTrue(p.campaign.spawn(p.campaign.HOME, name, zid, mid=mid, effect={"x":0,"y":0}))
            self.call("startBattleOnArmy", battleId=zid, units=[])
            self.call("cancelBattle", battleId=zid)
            self.assertIsNotNone(p.campaign.find_zone(zid))
            self.call("startBattleOnArmy", battleId=zid, units=[])
            result = self.call("advanceBattle", battleId=zid, done=True)
            self.assertFalse(result["rewards"])
            self.assertIsNone(p.campaign.find_zone(zid))
            self.assertNotIn(name, p.profile.get("won_encounters", {}).get(mid, []))
            record = {**p.missions["finishedMissions"], **p.missions["activeMissions"]}
            self.assertEqual(record[mid]["objectives"]["prereqs"][key]["currentCount"], 1)
        # Recover a stale completed map target in a pre-update save.
        mid, _, name = cases[0]
        self.assertTrue(p.campaign.spawn(p.campaign.HOME, name, "legacy-story", mid=mid, effect={"x":0,"y":0}))
        # A mission explicitly requiring victories must keep a failed attempt available.
        mid = "p01_HUNTER_010_BigGameHunter"
        name = "mis_p01_HUNTER_010_BigGameHunter_enc1"
        self.assertTrue(p.campaign.spawn(p.campaign.HOME, name, "hunter", mid=mid, effect={"x":0,"y":0}))
        self.call("startBattleOnArmy", battleId="hunter", units=[])
        self.call("advanceBattle", battleId="hunter", done=True)
        self.game.save()
        self.restart()
        self.assertIsNone(self.game.progress.campaign.find_zone("legacy-story"))
        self.assertIsNotNone(self.game.progress.campaign.find_zone("hunter"))

    def test_endgame_vehicle_repairs_and_previous_hover_weapon_slots(self):
        p = self.game.progress
        hover = "veh_hovertank"
        legacy = ["solo_hover_laser", "solo_hover_rockets", "solo_hover_cannon"]
        canonical = ["hovertank_lasershot", "rockets_checker", "hovertank_1shot"]
        p.units[hover] = 1
        entry = p.unit_customization(hover)
        entry.update(slots=[{"ab": key} for key in legacy], all=dict.fromkeys(legacy, "unlocked"))
        self.game.save()
        self.restart()
        for _ in range(2):
            view = self.call("getArmyView")["customization"]["map"][hover]
            self.assertEqual([slot["ab"] for slot in view["slots"]], canonical)
            self.assertEqual(set(view["all"]), set(canonical))
            self.game.save()
            self.restart()
        p = self.game.progress
        vehicle_shop = next(k for k,v in p.compositions.items()
                            if v.get("componentConfigs", {}).get("Healing", {}).get("tag") == "VRB")
        for index, kind in enumerate((hover, "air_assaultcraft", "veh_tank_mech")):
            key = str(71000 + index)
            p.entities[key] = {"type":vehicle_shop,"c":{"BuildingUpgrade":{"level":0}}}
            p.care.injured[kind] = 1
            cost = p.troops[kind]["healCost"]
            stock = p.player["resources"]["wealth"]
            stock["money"] = cost["money"]
            stock["resources"].update(cost["resources"])
            action = {"unitName":kind,"entity":int(key),"currentTime":1000}
            self.assertFalse(p.mutate("startHealing",action))
            # All three are at the ordinary level-one repair bay (150% input).
            stock["money"] = (cost["money"]*3+1)//2
            stock["resources"].update({k:(n*3+1)//2 for k,n in cost["resources"].items()})
            self.assertTrue(p.mutate("startHealing",action))
            self.assertEqual(p.care.hospitals[key]["activeHeal"]["healing"], kind)
            self.assertEqual(stock["money"], 0)
            self.assertNotIn(kind, p.care.injured)
        p.care.update(10**15)
        self.game.save()
        self.restart()
        for index, kind in enumerate((hover, "air_assaultcraft", "veh_tank_mech")):
            self.assertEqual(self.game.progress.care.hospitals[str(71000+index)]["toCollect"], [kind])

    def test_formation_limits_cover_original_tags_and_scripted_departures(self):
        p = self.game.progress
        def roster(kind, count):
            return [{"unitType":kind, "unitId":i+1, "tileId":i} for i in range(count)]
        self.assertEqual(len(p.deploy_limits), 10)
        for kind, limit in (("veh_artillery_mech",3), ("s_unicorn_trooper",4)):
            p.units[kind] = limit+1
            units = roster(kind,limit+1)
            self.assertEqual(len(self.realm.arena.formation(self.game, units[:-1])),limit)
            with self.assertRaises(ValueError):
                self.realm.arena.formation(self.game, units)
            self.assertIn("battleId", p.start_battle({"id":"current","units":[]},{"units":units[:-1]}))
            self.assertFalse(p.start_battle({"id":"new","units":[]},{"units":units})["success"])
            self.assertEqual(p.profile["pve"]["zone"], "current")
        units = roster("veh_artillery_mech_mis",4)
        for unit in units:
            unit["spawned"] = True
        self.assertFalse(p.deployment_error(units))
        self.assertTrue(p.deployment_error(units + roster("veh_artillery_mech",1)))

    def test_48_mission_rewards_and_naval_followup_survive_restart(self):
        p = self.game.progress
        rule = p.definitions["n02_RBARMY_030_searching"]["startRules"]
        p.missions["completedMissions"].append("n02_RBARMY_010_silence")
        self.assertTrue(all(p.campaign.rule(x["prereq"]) for x in rule.values()))
        awards = {"p01_MERITS_030_TrainArsonist":2500, "p01_NEW2INTRO_100_TutorialEnd":5000,
                  "p01_RDVIL_040_ActivateMoneyTree":5000, "p01_UPGRADE_030_Hovel":5000,
                  "p01_ZOEY1_010_BuildHovel":5000}
        p.player["experience"]["level"] = 70
        balance = p.player["resources"]["wealth"]["money"]
        for mid, amount in awards.items():
            p.missions["finishedMissions"][mid] = {}
            self.call("completeMission",missionId=mid)
            self.call("completeMission",missionId=mid)
            balance += amount
            self.assertEqual(p.player["resources"]["wealth"]["money"],balance)
        self.restart()
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"],balance)

    def test_building_level_targets_use_the_displayed_rank_and_legacy_upgrades(self):
        from progression import fresh_mission
        p = self.game.progress
        p.entities.clear()
        count = 0
        first_upgrades = {"p01_HEALING_UpgradeHospital", "p01_UPGRADE_010_Farm",
                          "p01_UPGRADE_020_ToolShop", "p01_UPGRADE_030_Hovel"}
        for mid, info in p.definitions.items():
            for key, objective in info.get("objectives", {}).items():
                rule = objective.get("prereq", {})
                if rule.get("_t") != "BuildingLevelPrereqConfig":
                    continue
                count += 1
                with self.subTest(mission=mid):
                    rank = 2 if mid in first_upgrades else rule["level"]
                    entity = {"type":rule["compositionIds"][0],"c":{
                        "Construction":{"isCollected":False},"BuildingUpgrade":{"level":rank-1}}}
                    p.entities["94000"] = entity
                    entry = fresh_mission(info)
                    p.missions["activeMissions"][mid] = entry
                    state = entry["objectives"]["prereqs"][key]
                    p.objective_event("ConstructionStarted", None, mission_id=mid)
                    self.assertEqual(state["currentCount"], 0)
                    entity["c"]["Construction"]["isCollected"] = True
                    if rank > 1:
                        entity["c"]["BuildingUpgrade"]["level"] = rank-2
                        p.objective_event("BuildingUpgrade", None, mission_id=mid)
                        self.assertEqual(state["currentCount"], 0)
                    entity["c"]["BuildingUpgrade"]["level"] = rank-1
                    p.objective_event("BuildingUpgrade", None, mission_id=mid)
                    self.assertEqual(state["currentCount"], 1)
        self.assertEqual(count, 48)
        mid = "p01_CLOVER_030_UpgradetoTen"
        p.services.publish({"kind":"tag","template":"promo_clover_mis"}, server.now_ms())
        p.entities["94000"] = {"type":"comp_civJob_clover","c":{
            "BuildingUpgrade":{"level":9,"upgradeCompletesAt":0}}}
        p.missions["finishedMissions"].pop(mid, None)
        p.missions["activeMissions"][mid] = fresh_mission(p.definitions[mid])
        self.game.save()
        self.restart()
        self.assertIn(mid, self.game.progress.missions["finishedMissions"])
        self.assertEqual(self.call("collectBuildingUpgrade", id=94000)["status"], "error")
        self.assertEqual(self.call("startBuildingUpgrade", id=94000, startedAt=1)["status"], "error")

    def test_production_and_upgrades_collect_only_after_the_completion_time(self):
        p = self.game.progress
        p.wallet({"money":200000,"resources":{"stone":9000}})
        stamp = server.now_ms()
        p.missions["completedMissions"].append("p01_NEWINTRO_145_StartMission")
        self.assertTrue(p.create(dict(id=94001,type="comp_mil_hospital",createdAt=stamp)))
        self.assertFalse(p.mutate("collectConstructionWithMods", {"id":94001}))
        with patch("progression.now_ms",return_value=stamp+7200000):
            self.assertTrue(p.mutate("collectConstructionWithMods", {"id":94001}))
        self.assertTrue(p.mutate("startBuildingUpgrade", {"id":94001, "startedAt":stamp}))
        self.assertFalse(p.mutate("collectBuildingUpgrade", {"id":94001}))
        with patch("progression.now_ms",return_value=stamp+3600000):
            self.assertTrue(p.mutate("collectBuildingUpgrade", {"id":94001}))
            self.assertFalse(p.mutate("collectBuildingUpgrade", {"id":94001}))
        for component, production in (("Project","s_trooper"),("Job","job_farm_05")):
            entry = {"c":{component:{"currentJob":{
                "jobId":production,"completesAt":stamp+1000,"rewards":{"XP":1}}}}}
            with patch("progression.now_ms",return_value=stamp+999):
                self.assertFalse(p.activity("collect"+component,{},entry))
            with patch("progression.now_ms",return_value=stamp+1000):
                self.assertTrue(p.activity("collect"+component,{},entry))
                self.assertFalse(p.activity("collect"+component,{},entry))
        facilities = 0
        for name, composition in p.compositions.items():
            levels = composition["componentConfigs"].get("BuildingUpgrade", {}).get("levels")
            if not levels:
                continue
            facilities += 1
            p.entities["94002"] = {"type":name, "c":{"BuildingUpgrade":{
                "level":len(levels)-1,"upgradeCompletesAt":0}}}
            self.assertFalse(p.mutate("startBuildingUpgrade", {"id":94002,"startedAt":stamp}),name)
        self.assertEqual(facilities, 92)

    def test_promotional_training_uses_the_original_facility_tag_price_and_level(self):
        p = self.game.progress
        p.wallet({"currency":200,"money":100000,"resources":{"bars":100,"gear":100}})
        cases = (("comp_milUnit_barracks", 1, "s_unicorn_trooper", "promo_unicorn_trooper"),
                 ("comp_milUnit_vehiclefactory", 0, "veh_artillery_mech", "promo_artillery_mech_unit"))
        stamp = server.now_ms()
        for index, (building, position, unit, tag) in enumerate(cases):
            key = 92500 + index
            p.entities[str(key)] = {"type":building,"c":{"Project":{"_t":"Project"}}}
            menu = p.compositions[building]["componentConfigs"]["ProjectList"]["jobs"]
            self.assertEqual((menu[position], menu.count(unit)), (unit, 1))
            payload = {"id":key, "startedAt":stamp-60000, "projectId":unit}
            p.player["experience"]["level"] = 15
            self.assertFalse(p.mutate("startProject2", payload))
            p.services.publish({"kind":"tag", "template":tag}, stamp-1)
            p.player["experience"]["level"] = 14
            self.assertFalse(p.mutate("startProject2", payload))
            p.player["experience"]["level"] = 15
            self.assertFalse(p.mutate("startProject2", dict(payload, projectId=cases[1-index][2])))
            self.assertEqual(self.call("startProject2", **payload)["status"], "success")
            self.assertEqual(self.call("collectProject", id=key)["status"], "success")
        self.restart()
        p = self.game.progress
        for _, _, unit, _ in cases:
            self.assertEqual(p.units[unit], 1)
        self.assertEqual(p.profile["nanopods"],125)
        self.assertEqual(p.player["resources"]["wealth"]["resources"]["bars"],90)
        self.assertEqual(p.player["resources"]["wealth"]["resources"]["gear"],90)

    def test_arena_wins_unlock_ramseys_glory_and_recover_after_interrupted_save(self):
        main = "p00_ASYNC2_010_nextfight"
        unlock = "p00_ASYNC2_050_statue"
        statue = "deco_asyncramsey_statue"
        pid = self.game.profile["player_id"]
        other = self.register("Arena Defender")
        for player in (pid, other):
            g = self.realm.player(player)
            g.progress.player["experience"]["level"] = 15
            g.progress.units["s_trooper"] = 2
            g.save()
        p = self.game.progress
        # One retreat and forty victories each spend one arena entry.
        p.wallet({"resources":{"pvp_energy":41*self.realm.arena.async_rules["fightCost"]}})
        p.wallet({"money":100})
        place = dict(id=92600, type=statue, createdAt=1, x=4, y=4)
        self.assertFalse(p.mutate("createBuildingWithMods", place))
        p.services.publish({"kind":"tag","template":"promo_async2_ltm"}, server.now_ms())
        milestones = [mid for mid in p.definitions if mid.startswith("p00_ASYNC2_")
                      and mid != unlock]
        self.assertEqual(len(milestones),4)
        for mid in milestones:
            self.call("startMission", missionId=mid)
        formation = [{"unitType":"s_trooper","unitId":1,"tileId":0}]
        def start(n):
            return self.call("startCombatAgainstPlayer", enemyId=other, units=formation, req=4000+n,route="bn-async")["id"]
        self.call("cancelBattle", battleId=start(0), route="bn-async")
        for n in range(1,41):
            battle = start(n)
            damage = {str(u["unitId"]):u["hp"] for u in self.realm.arena.get(battle)["sides"][other]}
            action = dict(battleId=battle, athd=damage, done=True, route="bn-async")
            if n == 10:
                # Simulate a restart between committing the shared result and saving either player's missions.
                with patch.object(self.realm.arena, "apply_mission_results"):
                    self.assertEqual(self.call("advanceBattle", **action)["winner"],pid)
                self.restart()
            else:
                self.assertEqual(self.call("advanceBattle", **action)["winner"],pid)
            self.call("advanceBattle", **action)
            p = self.game.progress
            entry = (p.missions["activeMissions"] | p.missions["finishedMissions"])[main]
            self.assertEqual(entry["objectives"]["prereqs"]["0"]["currentCount"], n)
        self.call("completeMission", missionId=main)
        self.call("startMission", missionId=unlock)
        self.assertIn(unlock, p.missions["completedMissions"])
        before = p.player["resources"]["wealth"]["money"]
        self.call("createBuildingWithMods", **place)
        self.assertFalse(p.mutate("createBuildingWithMods", dict(place,id=92601)))
        self.restart()
        p = self.game.progress
        self.assertEqual(p.entities["92600"]["type"],statue)
        self.assertNotIn("Construction",p.entities["92600"]["c"])
        self.assertEqual(p.player["resources"]["wealth"]["money"], before-10)
        cfg = p.compositions[statue]["componentConfigs"]
        self.assertEqual(cfg["RadialMod"]["stats"],{"money":10,"xp":12})
        self.assertEqual(cfg["RadialMod"]["radius"],10)

    def test_native_shortfall_prices_and_boss_donation_retry(self):
        p = self.game.progress
        p.player["experience"]["level"] = 46
        wealth = p.player["resources"]["wealth"]
        wealth["resources"].update(concrete=0, iron=5)
        wealth["money"] = 500
        self.game.profile["nanopods"] = 31
        cost = {"resources":{"concrete":1000, "iron":35}, "money":600}
        approved = {"costReduction":{"concrete":1000,"iron":30,"money":100,"z2points":0}}
        self.assertEqual(p.payment(cost, approved), {"currency":31, "resources":{"concrete":0,"iron":5},"money":500})
        wealth["resources"]["iron"] += 5
        nested = {"costReduction":{"resources":{"concrete":1000,"iron":30},"money":100,"z2points":0}}
        reduced = p.payment(cost,nested)
        self.assertEqual(reduced["resources"]["iron"],10)
        self.assertLessEqual(reduced["currency"],31)
        wealth["resources"]["iron"] -= 5
        for invalid in (None, {"concrete":999}, {"concrete":-1}, {"money":True}, {"z2points":100}):
            self.assertFalse(p.spend(cost, invalid))
        self.assertFalse(p.spend({**cost, "currency":1}, approved))
        self.assertEqual((self.game.profile["nanopods"],wealth["money"],wealth["resources"]["iron"]), (31,500,5))
        for lvl, price in ((1,34),(30,34),(46,29),(60,26),(70,26)):
            p.player["experience"]["level"] = lvl
            self.assertEqual(p.missing_resource_price("concrete", 1000), price)
            self.assertEqual(p.missing_resource_price("sbars", 1), 50)
        p.player["experience"]["level"] = 46
        svc = p.services
        eid = svc.publish({"kind":"boss","template":"boss17_event_SW_and_Naval"}, server.now_ms())
        event = svc.events[eid]
        event["points"] = sum(row["requiredCompletionPoints"] for row in svc.tiers(event))
        old = event["points"]
        fields = {"coopBossEventId":eid,"costReduction":{"eventItem":"Boss Event pay for progress",
                  "costReduction":{"concrete":1000,"money":0,"z2points":0}}}
        self.call("payForProgress", req=101, **fields)
        self.restart()
        self.call("payForProgress", req=101, **fields)
        self.call("payForProgress", req=102, **fields)
        self.assertEqual(self.game.profile["nanopods"], 2)
        self.assertEqual(self.game.progress.services.events[eid]["points"], old+1000)

    def test_guild_gold_shortfall_records_full_credit_and_exact_debit(self):
        p = self.game.progress
        p.player["experience"]["level"] = 46
        p.player["resources"]["wealth"]["money"] = 2000
        self.game.profile["nanopods"] = 5
        fields = {"name":"补差测试","tag":"SUB","startOpen":True,
                  "costReduction":{"costReduction":{"money":8000,"z2points":0}}}
        self.call("createBNGuild", req=103, **fields)
        self.assertEqual(self.game.profile["nanopods"],1)
        self.assertEqual(p.player["resources"]["wealth"]["money"],0)
        donation = {"gold":500,"costReduction":{"costReduction":{"money":500}}}
        self.call("donateGoldToGuild", req=104, **donation)
        self.restart()
        self.call("createBNGuild", req=103, **fields)
        info = self.call("donateGoldToGuild", req=104, **donation)["playerGuild"]["guildInfo"][0]
        self.assertEqual((info["experience"],self.game.profile["nanopods"]), (500,0))
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"],0)

    def test_first_repair_slot_and_each_waiting_slot_across_facility_levels(self):
        p = self.game.progress
        kinds = {"Hospital":"s_trooper","SRB":"ship_tactical_sub","VRB":"veh_tank_light"}
        fixtures = [(name, row["componentConfigs"]) for name,row in p.compositions.items()
                    if "Healing" in row.get("componentConfigs", {})]
        self.assertEqual(len(fixtures), 6)
        stamp = server.now_ms()
        for facility, cfg in fixtures:
            kind = kinds[cfg["Healing"]["tag"]]
            for rank, level in enumerate(cfg["BuildingUpgrade"]["levels"]):
                with self.subTest(facility=facility, rank=rank):
                    p.entities["75001"] = {"type":facility,"c":{"BuildingUpgrade":{"level":rank}}}
                    p.care.hospitals.pop("75001", None)
                    slots = level["maximumHealingQueueSize"]
                    p.care.injured[kind] = slots + 2
                    fields = {"entity":75001,"unitName":kind,"currentTime":stamp,
                              "cost":{"totalCost":{"time":120000,"money":0}}}
                    for _ in range(slots + 1):
                        self.assertTrue(p.mutate("startHealing", fields))
                    self.assertFalse(p.mutate("startHealing", fields))
                    self.assertEqual(p.care.injured[kind], 1)
                    self.assertEqual(len(p.care.hospitals["75001"]["queuedHeals"]), slots)
                    p.care.update(stamp + (slots+1)*120000)
                    self.assertEqual(p.care.hospitals["75001"]["toCollect"], [kind]*(slots+1))
        p.care.injured["s_trooper"] = 1
        self.assertFalse(p.mutate("startHealing", {**fields,"unitName":"s_trooper"}))

    def test_healing_cancel_refunds_inventory_and_notifies_the_client_once(self):
        p = self.game.progress
        stamp = server.now_ms()
        p.entities["75101"] = {"type":"comp_mil_hospital","c":{"BuildingUpgrade":{"level":1}}}
        p.care.injured["s_trooper"] = 4
        p.player["resources"]["wealth"]["money"] = 910
        p.player["resources"]["wealth"]["resources"]["iron"] = 0
        self.game.profile["nanopods"] = 5
        body = dict(entity=75101, unitName="s_trooper", currentTime=stamp,
                    cost={"totalCost":{"money":180,"resources":{"iron":3},"time":120000}},
                    costReduction={"costReduction":{"iron":3,"money":0,"z2points":0}})
        for req in (41,42,43):
            self.call("startHealing", req=req, **body)
        self.restart()
        self.call("startHealing", req=43, **body)
        ch = self.channels[self.game.profile["player_id"]]
        command = {"req":44, "ses":"tests","cmd":"removeQueuedHealing","data":{"entity":75101,"slot":0}}
        frames = ch.exchange(self.game,command)
        award, = [f["data"]["bundle"] for f in frames if f["cmd"] == "bundleAwarded"]
        self.assertEqual(award["amount"], {"money":180,"resources":{}})
        self.assertFalse(any(f["cmd"] == "bundleAwarded" for f in ch.exchange(self.game,command)))
        self.restart()
        self.call("removeQueuedHealing", req=44, entity=75101, slot=0)
        p = self.game.progress
        self.assertEqual(len(p.care.hospitals["75101"]["queuedHeals"]), 1)
        self.assertEqual((p.player["resources"]["wealth"]["money"],p.profile["nanopods"],p.care.injured["s_trooper"]),
                         (550,3,2))

    def test_storage_limit_preserves_bonus_stock_and_handles_simulation_retries(self):
        self.call("startMission", missionId=server.OPENING_BATTLE)
        self.call("retrieveMyLandPossiblyCompressed")
        p = self.game.progress
        resources = p.player["resources"]
        stock = resources["wealth"]["resources"]
        maximum = resources["resourceCapacity"]["oil"]
        stock["oil"] = maximum - 5
        # Missions and bundles may put a player over capacity.
        p.grant({"amount":{"resources":{"oil":30}}})
        p.grant({"amount":{"resources":{"oil":60}, "money":10}}, storage_limited=True)
        self.assertEqual(stock["oil"], maximum + 25)
        self.assertTrue(p.spend({"resources":{"oil":35}}))
        stamp = resources["resourcesUpdatedAt"] + 1
        for _ in range(2):
            self.call("updateSimulation", resourcesUpdatedAt=stamp, resourcesDelta={"oil":20})
        self.assertEqual(stock["oil"], maximum)
        self.assertTrue(p.spend({"resources":{"oil":5}}))
        self.call("updateSimulation", resourcesUpdatedAt=stamp+1, resources={"oil":maximum+12})
        self.restart()
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["resources"]["oil"], maximum)

    def test_every_visible_mission_has_a_loadable_hint_and_replay(self):
        from boss_assets import historical
        missions=self.game.progress.definitions
        dialogs=self.game.asset("Dialogs")
        characters=self.game.asset("Characters")
        language=self.game.asset("BattleNations_en") | historical("strings")
        for mid,mission in missions.items():
            if mission.get("hideIcon"):
                continue
            for ref in (mission["description"],mission["startScript"]["scriptId"]):
                pages=dialogs.get(ref)
                if pages is None:
                    pages=server.read_json(server.ASSETS/(ref+".json"))
                self.assertIsInstance(pages,list,(mid,ref))
                self.assertTrue(pages,(mid,ref))
        for ref,pages in historical("Dialogs").items():
            self.assertEqual(pages,server.read_json(Path(server.__file__).parent/"historical-strikes"/(ref+".json")))
            for page in pages:
                self.assertIn(page["speaker"],characters,ref)
                for paragraph in page["text"]:
                    for text in paragraph.values():
                        self.assertIn(text.lower(),language,(ref,text))
        kraken=missions["n02_KRAK_020_found"]
        self.assertEqual([len(dialogs[kraken[k]["scriptId"]]) for k in ("startScript","finishScript","completeScript")],[3,5,1])
        for objective in [*missions["n02_KRAK_010_seek"]["objectives"].values(), *kraken["objectives"].values()]:
            camera = {key:int(value) for key,value in objective["npcCameraStartPos"].items()}
            for formation in kraken["serverEffects"][0]["encounters"]:
                self.assertEqual(camera,{key:formation[key] for key in ("x","y")})

    def test_boss_hud_only_announces_ids_present_in_native_assets(self):
        from io import BytesIO
        import json
        from boss_assets import NATIVE, encode, stock_templates
        assets=self.root/"native assets"
        assets.mkdir()
        (assets/NATIVE).write_bytes(encode(stock_templates(server.ASSETS)))
        service=self.game.progress.services
        now=server.now_ms()
        event_id=service.publish({"kind":"boss","template":"boss18_event_RebelQuake","name":"地震"},now)
        data=self.call("getInterestingCoopBossEventIds")
        data["coopBossEventIds"].append("obsolete_template/000000000000")
        data["localBossCards"].append({"id":"obsolete_template/000000000000"})
        wire=object.__new__(server.GameConnection)
        wire.wfile=BytesIO()
        with patch.object(server,"ASSETS",assets):
            wire.send_frame({"cmd":"getInterestingCoopBossEventIds","data":data})
        ids=json.loads(wire.wfile.getvalue()[6:])["data"]["coopBossEventIds"]
        self.assertEqual(len(ids),1)
        self.assertEqual(server.canonical_id(ids[0]),event_id)
        self.assertTrue(json.loads((assets/NATIVE).read_bytes())[ids[0].split("/")[0]]["uiConfig"]["missionIcon"])

    def test_2014_offers_follow_poster_levels_quota_and_native_receipts(self):
        from boss_assets import historical
        now=server.now_ms()
        p=self.game.progress
        svc=p.services
        presets={k:v for k,v in historical("shop-gifts").items() if k.startswith("y2014_")}
        self.assertEqual(len(presets),46)
        for key,preset in presets.items():
            with self.subTest(key=key):
                sku=svc.publish({"kind":"gift","shopTemplate":key,"start":now,"minutes":1},now)
                item=svc.listings[sku]
                lo,hi=item["minLevel"],item["maxLevel"]
                self.assertEqual(item["limit"],preset.get("limit",1))
                for level,eligible in ((lo-1,False),(lo,True),(min(hi,70),True),(hi+1,False)):
                    p.player["experience"]["level"]=level
                    self.assertEqual(svc.available(item,now),eligible)
                p.player["experience"]["level"]=lo
                self.assertFalse(svc.available(item,now-1))
                self.assertFalse(svc.available(item,now+60000))
        p.player["experience"]["level"]=25
        key="y2014_apr_munitions_460"
        row=next(v for v in svc.listings.values() if v["name"]==presets[key]["name"])
        wire=next(v["identifier"] for v in self.call("getInAppProducts2")["products"] if v["name"]==row["name"])
        def balances(p):
            wealth=p.player["resources"]["wealth"]
            return (p.units.get("veh_artillery_heavy",0),p.profile["nanopods"],wealth["money"],
                    *(wealth["resources"].get(k,0) for k in ("skull","tooth")))
        before=balances(p)
        for req in (801,801,802):
            self.assertTrue(self.call("beginSteamPurchase",productId=wire,req=req)["success"])
        self.restart()
        p=self.game.progress
        self.assertEqual(balances(p),tuple(a+b for a,b in zip(before,(2,920,100000,40,40))))
        self.assertTrue(p.services.available(p.services.listings[row["id"]],now))
        barge=presets["y2014_jun_value_2800"]
        self.assertEqual((barge["units"],barge["resources"]),({"s_laser_sniper":2},{"tooth":40,"sgear":20}))

    def test_wiki_gifts_and_mech_unit_event_in_native_protocol(self):
        from boss_assets import historical
        now=server.now_ms()
        p=self.game.progress
        svc=p.services
        for key,preset in historical("shop-gifts").items():
            sku=svc.publish({"kind":"gift","shopTemplate":key},now)
            item=svc.listings[sku]
            self.assertEqual(item["rewards"]["units"],preset["units"])
            self.assertEqual(item["rewards"]["amount"]["resources"],preset["resources"])
            self.assertEqual(item["rewards"]["amount"]["currency"],preset["currency"])
        p.player["experience"]["level"]=19
        offer=next(v for v in svc.listings.values() if v["name"]==historical("shop-gifts")["jan_20_500"]["name"])
        def card():
            return next(v for v in self.call("getInAppProducts2")["products"] if v["name"]==offer["name"])
        self.assertFalse(card()["visibleInCatalog"])
        p.player["experience"]["level"]=20
        initial=(p.units.get("s_sniper_super",0),p.profile["nanopods"],p.player["resources"]["wealth"]["money"],
                 p.player["resources"]["wealth"]["resources"]["iron"])
        self.assertTrue(card()["visibleInCatalog"])
        self.assertTrue(self.call("beginSteamPurchase",productId=card()["identifier"])["success"])
        self.assertFalse(card()["visibleInCatalog"])
        self.restart()
        p=self.game.progress
        self.assertEqual((p.units["s_sniper_super"],p.profile["nanopods"],p.player["resources"]["wealth"]["money"],
                          p.player["resources"]["wealth"]["resources"]["iron"]),tuple(a+b for a,b in zip(initial,(1,500,30000,3000))))
        svc=p.services
        key="promo_artillery_mech_unit"
        mission="p00_MECHGUN_010_attack"
        event=svc.publish({"kind":"tag","template":key,"name":"实验炮兵试用"},now)
        self.assertIn(key,[tag for row in self.call("retrieveMyLandPossiblyCompressed")["u"]["tags"]["activeTags"] for tag in row["tags"]])
        rule=p.definitions[mission]["persistenceRules"]["0"]["prereq"]
        self.assertTrue(p.campaign.rule(rule))
        self.call("startMission",missionId=mission)
        zone=next(z for z in p.zones.values() if z.get("missionId")==mission)
        army=p.encounters[zone["encounterId"]]
        self.assertEqual(sum(u["unitId"]=="veh_artillery_mech_mis" for u in army["playerUnits"]),3)
        fight=self.call("startBattleOnArmy",battleId=zone["id"],units=[])
        self.call("advanceBattle",battleId=fight["battleId"],athd=dict(p.profile["pve"]["enemyHealth"]),done=True)
        self.call("completeMission",missionId=mission)
        self.assertIn(mission,p.missions["completedMissions"])
        svc.action({"action":"close","id":event},now)
        self.assertNotIn(key,[tag for row in self.call("retrieveMyLandPossiblyCompressed")["u"]["tags"]["activeTags"] for tag in row["tags"]])
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, "prepare_layout_aliases"))
        self.realm = None
        self.restart()
        self.addCleanup(lambda: self.realm.db.close())

    def restart(self):
        if self.realm:
            self.realm.db.close()
        self.game = server.LocalGame(self.root)
        self.realm = Realm(self.game)
        self.channels = {}
        self.serial = 0

    def call(self, cmd, *, pid=None, route="game", req=None, **fields):
        game = self.realm.player(pid) if pid else self.game
        channel = self.channels.setdefault(game.profile["player_id"], server.GameChannel())
        self.serial += 1
        frame = dict(cmd=cmd, req=req or self.serial, ses="tests", to=route, data=fields)
        return channel.exchange(game, frame)[0]["data"]

    def register(self, name):
        return self.realm.authenticate("register", name, "test-password")[1]

    def test_building_completion_and_legacy_hospital_healing(self):
        progress=self.game.progress
        stamp=server.now_ms()
        progress.wallet({"currency":1,"money":200000,"resources":{"stone":9000,"iron":5000}})
        progress.missions["completedMissions"].append("p01_NEWINTRO_145_StartMission")
        self.call("createBuildingWithMods",id=73001,type="comp_mil_hospital",createdAt=stamp)
        self.assertIn("73001", progress.entities)
        self.assertFalse(progress.create(dict(id=73002,type="comp_mil_hospital",createdAt=stamp)))
        # Preserve a second legacy construction without asking a new game to build two unique hospitals.
        progress.entities["73002"] = deepcopy(progress.entities["73001"])
        progress.care.injured["s_trooper"]=2
        job=dict(entity=73001,unitName="s_trooper",currentTime=stamp,cost={"totalCost":{"time":100,"money":5}})
        self.assertFalse(progress.mutate("startHealing",job))
        self.assertFalse(progress.mutate("startBuildingUpgrade",{"id":73001,"startedAt":stamp}))
        self.assertEqual(self.call("hurryConstruction",id=73001,currency=1)["status"], "success")
        self.assertEqual(self.call("collectConstructionWithMods",id=73001)["status"], "success")
        self.assertTrue(progress.mutate("startHealing",job))
        # A pre-fix server could save a live queue alongside the builder.
        broken=progress.entities["73001"]["c"]["Construction"]
        broken.update(isCollected=False,completesAt=stamp+7200000)
        progress.entities["73002"]["c"]["Construction"]["completesAt"]=stamp-1
        self.game.save()
        self.restart()
        entity=self.call("retrieveMyLandPossiblyCompressed")["u"]["player"]["entities"]
        self.assertTrue(entity["73001"]["c"]["Construction"]["isCollected"])
        self.assertEqual(entity["73001"]["c"]["Construction"]["completesAt"],0)
        self.assertFalse(entity["73002"]["c"]["Construction"]["isCollected"])
        self.assertEqual(self.call("getHealView")["healingViews"][0]["toCollect"],["s_trooper"])
        before=self.game.progress.units.get("s_trooper",0)
        self.call("collectHealedUnits",entity=73001,currentTime=stamp+10000)
        self.call("collectHealedUnits",entity=73001,currentTime=stamp+10001)
        self.assertEqual(self.game.progress.units["s_trooper"],before+1)
        self.call("startBuildingUpgrade",id=73001,startedAt=stamp)
        self.restart()
        self.assertGreater(self.game.progress.entities["73001"]["c"]["BuildingUpgrade"]["upgradeCompletesAt"],stamp)

    def test_hospital_queue_blocks_replacement_and_recovers_orphan_once(self):
        p=self.game.progress
        p.wallet({"money":200000,"resources":{"stone":9000,"iron":9000}})
        stamp=server.now_ms()
        self.assertFalse(p.create(dict(id=74001,type="comp_mil_hospital",x=1,y=1,createdAt=0)))
        p.missions["completedMissions"].append("p01_NEWINTRO_145_StartMission")
        self.assertTrue(p.create(dict(id=74001,type="comp_mil_hospital",x=1,y=1,createdAt=0)))
        self.assertTrue(p.mutate("collectConstructionWithMods",{"id":74001}))
        kind="s_trooper"
        p.care.hospitals["74001"]={"entityId":74001,"activeHeal":{"healing":kind,"startedAt":stamp-30,"collectAt":stamp-20},
            "queuedHeals":[{"queued":kind,"healTimeMs":10},{"queued":kind,"healTimeMs":10**8}],"toCollect":[]}
        p.care.update(stamp)
        self.assertEqual(p.care.hospitals["74001"]["toCollect"],[kind,kind])
        self.assertFalse(p.mutate("sellBuildingWithMods",{"id":74001}))
        self.assertFalse(p.mutate("swapBuilding",{"oldId":74001,"newId":74002,"swapWith":"comp_mil_hospital"}))
        # An older save reused the entity ID for a different building.
        p.entities["74001"]["type"]="comp_milUnit_barracks"
        before=p.units.get(kind,0);injured=p.care.injured.get(kind,0)
        self.game.save()
        for _ in range(2):
            self.restart()
            self.assertFalse(self.call("getHealView")["healingViews"])
            self.assertEqual(self.game.progress.units[kind],before+2)
            self.assertEqual(self.game.progress.care.injured[kind],injured+1)
            self.game.save()

    def test_shop_refreshes_registered_wallet_and_replays_a_numbered_click_once(self):
        account={"username":"本机测试","password":"test-password"}
        self.game.reply("registerNewAccount",{"cred":account})
        self.restart()
        channel=server.GameChannel()
        def exchange(cmd,req,**fields):
            return channel.exchange(self.game,dict(cmd=cmd,req=req,ses="shop-test",to="game",data=fields))
        self.assertTrue(self.game.account.locked)
        self.assertEqual(exchange("loginAccount",1,cred=account)[0]["data"]["currencyBalances"]["GOLD"],0)
        products=exchange("getInAppProducts2",2)[0]["data"]["products"]
        self.assertEqual([p["quantity"] for p in products if p["visibleInCatalog"]], [20,40,110,230,500,1300,2800])
        sku=products[1]["identifier"]
        for req,expected in ((3,40),(4,80),(0,120),(0,160)):
            frames=exchange("beginSteamPurchase",req,productId=sku)
            self.assertEqual(frames[-1]["cmd"],"updateData")
            self.assertEqual(frames[-1]["data"]["currencyBalances"]["GOLD"],expected)
            if req:
                self.assertEqual(len(exchange("beginSteamPurchase",req,productId=sku)),1)
        self.game.progress.wallet({"currency":11})
        self.game.save()
        self.assertEqual(channel.pushes(self.game)[0]["data"]["currencyBalances"]["GOLD"],171)
        self.assertEqual(channel.pushes(self.game),[])
        self.restart()
        self.assertEqual(self.game.profile["nanopods"],171)

    def test_decorations_apply_move_and_sell(self):
        self.game.progress.wallet({"money": 10000, "resources": {"stone": 50, "iron": 2500}})
        self.call("createBuildingWithMods", id=70001, type="comp_res_resourcedepot", createdAt=1)
        self.call("collectConstructionWithMods", id=70001)
        self.call("createBuildingWithMods", id=70002, type="deco_anchor", createdAt=1, modsApplied=[70001])
        self.restart()
        def applied():
            return self.game.progress.entities["70001"]["c"]["RadialModBuffable"]["appliedMods"]
        self.assertEqual(applied(), [70002])
        self.call("moveBuildingWithMods", id=70002, x=9, y=9, flip=0, modsRemoved={"70002": [70001]})
        self.restart()
        self.assertEqual(applied(), [])
        self.call("moveBuildingWithMods", id=70001, x=9, y=10, flip=0, modsApplied=[70002])
        self.assertEqual(applied(), [70002])
        self.call("sellBuildingWithMods", id=70002)
        self.restart()
        self.assertEqual(applied(), [])
        self.assertNotIn("70002", self.game.progress.entities)

    def test_decoration_missions_count_distinct_houses_and_restore_old_placements(self):
        self.game.progress.wallet({"money": 50000, "currency": 500, "resources": {"iron": 1000}})
        houses = list(range(76001, 76005))
        for house in houses:
            self.call("createBuildingWithMods", id=house, type="comp_civHouse_bunker", createdAt=1)
            self.call("collectConstructionWithMods", id=house)
        for mid, kind, required in (("p01_RDIAL_010_RadialFlower", "deco_flowersWhite", 4),
                                    ("p01_RDIAL_020_RadialBarrel", "deco_barrel_toxic", 2)):
            with self.subTest(mission=mid):
                self.call("startMission", missionId=mid)
                def counts():
                    entry = self.game.progress.missions["activeMissions"][mid]
                    return [entry["objectives"]["prereqs"][key]["currentCount"] for key in ("0", "1")]

                a, b = 76100 + required, 76200 + required
                self.call("createBuildingWithMods", id=a, type=kind, createdAt=1, modsApplied=houses[:1])
                self.call("createBuildingWithMods", id=b, type=kind, createdAt=1, modsApplied=houses[:1])
                self.assertEqual(counts(), [1, 2])
                self.call("sellBuildingWithMods", id=a)
                self.assertEqual(counts(), [1, 1])
                self.call("moveBuildingWithMods", id=b, x=12, y=15, flip=0, modsRemoved={str(b): houses[:1]})
                self.assertEqual(counts(), [0, 1])
                entity = self.game.progress.entities[str(b)]
                self.assertNotIn("Construction", entity["c"])
                entity["c"]["Construction"] = {"_t":"Construction", "isCollected":False, "createdAt":5, "completesAt":5}
                self.game.save()
                self.restart()
                self.assertNotIn("Construction", self.game.progress.entities[str(b)]["c"])
                self.assertEqual(counts(), [0, 1])
                self.call("createBuildingWithMods", id=a, type=kind, createdAt=2, modsApplied=houses[:required])
                self.assertIn(mid, self.game.progress.missions["finishedMissions"])
                self.call("completeMission", missionId=mid)
                self.restart()
                self.assertIn(mid, self.game.progress.missions["completedMissions"])

    def test_sold_out_gift_replies_with_a_product_and_preserves_one_grant(self):
        service=self.game.progress.services
        cached={p["identifier"]:p for p in self.call("getInAppProducts2")["products"]}
        sku=service.publish({"kind":"gift","name":"战舰","unit":"ship_battleship_med","limit":1},server.now_ms())
        card=next(p for p in self.call("getInAppProducts2")["products"] if p["name"]=="战舰")
        self.assertFalse(cached[card["identifier"]]["visibleInCatalog"])
        self.game.save()
        wire=card["identifier"]
        first=self.call("beginSteamPurchase",req=40,productId=wire)
        self.assertTrue(first["success"])
        self.assertEqual(self.call("beginSteamPurchase",req=40,productId=wire),first)
        self.restart()
        repeat=self.call("beginSteamPurchase",req=41,productId=wire)
        self.assertFalse(repeat["success"])
        self.assertEqual(repeat["productId"],wire)
        self.assertTrue(repeat["orderId"])
        self.assertEqual(self.game.progress.units["ship_battleship_med"],1)
        self.assertEqual(self.game.progress.services.listings[sku]["bought"],1)
        self.assertFalse(next(x for x in self.call("getInAppProducts2")["products"] if x["shortIdentifier"]=="战舰")["visibleInCatalog"])

    def test_prestige_thresholds_rewards_and_repeated_claim_after_restart(self):
        now=server.now_ms()
        svc=self.game.progress.services
        eid=svc.publish({"kind":"boss","template":"boss17_event_SW_and_Naval",
                         "tierOverrides":{"9":{"unit:veh_hoverbike":0,"unit:s_shock":2}}},now)
        event=svc.events[eid]
        tiers=svc.tiers(event)
        cutoff=sum(t["requiredCompletionPoints"] for t in tiers)
        last=tiers[-1]["requiredCompletionPoints"]
        fields={"coopBossEventId":eid}
        for extra in range(1,12):
            event["points"]=cutoff-1
            before=self.call("getCoopBossEventStatus",**fields)
            self.assertEqual(before["pointCompletionThreshold"],cutoff)
            event["points"]=cutoff
            status=self.call("getCoopBossEventStatus",**fields)
            self.assertEqual(status["currentTier"],9)
            self.assertTrue(status["isPrestigeTier"])
            self.assertEqual(status["prestigeCompletions"],extra-1)
            self.assertEqual(status["basePointThreshold"],cutoff)
            cutoff+=last << extra
            self.assertEqual(status["pointCompletionThreshold"],cutoff)
            self.assertEqual(status["collectibleRewards"][-1]["prestigeLevel"],extra-1)
        count=self.game.progress.units.get("s_shock",0)
        self.game.save()
        self.restart()
        for extra in (6,0,5):
            self.call("collectReward",**fields,tier=9,prestigeLevel=extra)
            self.restart()
            self.call("collectReward",**fields,tier=9,prestigeLevel=extra)
        self.assertEqual(self.game.progress.units["s_shock"],count+6)
        self.assertTrue(self.call("getCoopBossEventEncounter",**fields)["encounterUnits"])
        self.assertEqual(self.game.progress.services.catalog(now)["events"][0]["stage"],21)

    def test_windows_prestige_rows_match_claims_donations_and_reconnect(self):
        from boss_assets import NATIVE, encode, project_cards, stock_templates
        svc = self.game.progress.services
        now = server.now_ms()
        template = "boss17_event_SW_and_Naval"
        eid = svc.publish({"kind":"boss", "template":template, "tierOverrides":{
            "9":{"unit:veh_hoverbike":0, "unit:s_shock":2}}}, now)
        event = svc.events[eid]
        tiers = svc.tiers(event)
        event["points"] = sum(t["requiredCompletionPoints"] for t in tiers) + 2 * tiers[-1]["requiredCompletionPoints"] - 1
        event["claimed"] = list(range(9))
        assets = self.root / "prestige-menu"
        assets.mkdir()
        (assets/NATIVE).write_bytes(encode({template:stock_templates(server.ASSETS)[template]}))
        cards = self.call("getInterestingCoopBossEventIds")["localBossCards"]
        fields = {"coopBossEventId":project_cards(cards, assets)[eid]}
        prototype = cards[0]["tiers"]
        self.assertEqual(prototype[10]["rewards"], tiers[-1]["rewards"])
        self.assertEqual(prototype[11]["requiredCompletionPoints"], 4 * tiers[-1]["requiredCompletionPoints"])
        status = self.call("getCoopBossEventStatus", **fields)
        self.assertEqual(status["currentTier"], 10)
        self.assertFalse(status["isPrestigeTier"])
        price = tiers[-1].get("tierProgressCost", svc.bosses[template]["defaultProgressCost"])
        self.game.progress.wallet(price["amount"])
        status = self.call("payForProgress", **fields)
        self.assertEqual(status["currentTier"], 11)
        self.assertEqual(status["collectibleRewards"][-1]["tier"], 10)
        initial = self.game.progress.units.get("s_shock", 0)
        self.call("collectReward", tier=9, prestigeLevel=0, **fields)
        self.call("collectReward", tier=10, prestigeLevel=0, **fields)
        self.restart()
        self.call("collectReward", tier=9, prestigeLevel=1, **fields)
        self.call("collectReward", tier=11, prestigeLevel=0, **fields)
        self.assertEqual(self.game.progress.units["s_shock"], initial + 4)
        svc = self.game.progress.services
        svc.events[eid]["closed"] = True
        status = self.call("endCoopBossEvent", **fields)
        self.assertEqual(status["localBossCards"][0]["id"], eid)
        self.assertFalse(self.call("getInterestingCoopBossEventIds")["coopBossEventIds"])

    def test_historical_strikes_all_player_levels_and_gunship_claim(self):
        from boss_assets import historical
        svc=self.game.progress.services
        now=server.now_ms()
        all_units=self.game.progress.troops
        self.assertEqual(len(historical("BSEncounters")["armies"]),684)
        for army in historical("BSEncounters")["armies"].values():
            self.assertTrue(army["units"])
            self.assertTrue(all(u["unitId"] in all_units for u in army["units"]))
            self.assertEqual(len(army["units"]),len({(u["waveNumber"],u["gridId"]) for u in army["units"]}))
        for key in historical("templates"):
            cfg=svc.bosses[key]
            for level in range(1,71):
                self.game.progress.player["experience"]["level"]=level
                for tier in range(10):
                    matches=svc.matches.boss(key,cfg,tier)
                    self.assertTrue(matches,(key,level,tier))
                    self.assertTrue(all(r["minLevel"]<=level<=r["maxLevel"] for r in matches))
        key="boss18_event_RebelQuake"
        eid=svc.publish({"kind":"boss","template":key},now)
        fields={"coopBossEventId":eid}
        self.game.progress.player["experience"]["level"]=25
        encounter=self.call("getCoopBossEventEncounter",**fields)
        self.assertTrue(encounter["encounterId"].startswith("bs18_lv25_30_"))
        self.assertTrue(self.call("startCoopBossEventEncounter",**fields,encounterId=encounter["encounterId"],units=[])["battleId"])
        svc.events[eid]["points"]=sum(t["requiredCompletionPoints"] for t in svc.bosses[key]["tierInfo"])
        self.call("collectReward",tier=9,**fields)
        self.restart()
        self.assertEqual(self.game.progress.units["air_assaultcraft"],1)

    def test_unit_portrait_is_centered_on_both_stock_card_layouts(self):
        import json
        from chinese import barracks_labels,troop_information
        from client_paths import backup_directory
        for filename,edit in (("BarrackStructureContextMenu-xib.json",lambda d:barracks_labels(d,False)),
                              ("TroopInfoView_newStats-xib.json",troop_information)):
            path=backup_directory(server.ASSETS.parent)/"original-language"/filename
            original=(path if path.exists() else server.ASSETS/filename).read_bytes()
            updated=edit(original)
            self.assertEqual(edit(updated),updated)
            layout=json.loads(updated)
            names={c.get("toId"):c.get("name") for c in layout["connectionRecords"] if c.get("connectionType")==0}
            todo=list(layout["rootObjects"])
            while todo:
                children=todo.pop().get("children",[])
                todo.extend(children)
                tab=next((n for n in children if n.get("imageResourceName")=="UnitTab.png"),None)
                if tab:
                    unit=next(n for n in children if names.get(n["_xibObjectId"]) in ("unitIconImage","unitImage"))
                    center=lambda n:n["frameOrigin"]["x"]+n["frameSize"]["x"]/2
                    self.assertEqual(center(unit),center(tab))
                    self.assertLessEqual(unit["frameOrigin"]["y"]+unit["frameSize"]["y"],80)
                    break
            else:self.fail(filename)

    def test_boss_native_challenge_and_adjusted_tier_survive_reconnect(self):
        progress=self.game.progress
        progress.player["experience"]["level"]=25
        service=progress.services
        event_id=service.publish({"kind":"boss","template":"boss0_event_raiders","name":"波次",
            "tierOverrides":{"0":{"points":1,"currency":27,"resource:steel":0,"unit:s_shock":2}}},server.now_ms())
        service.tick(server.now_ms())
        self.assertFalse(any(z.get("localEvent")==event_id for z in progress.zones.values()))
        self.assertIn(event_id,self.call("getInterestingCoopBossEventIds")["coopBossEventIds"])
        fields={"coopBossEventId":event_id}
        preview=self.call("getCoopBossEventEncounter",**fields)
        self.assertTrue(preview["encounterUnits"])
        self.assertIn("_21-25_",preview["encounterId"])
        self.assertTrue(self.call("getCoopBossEventStatus",**fields)["participated"])
        from boss_assets import project_cards, canonical_id, stock_templates, encode, NATIVE
        assets=self.root/"test-assets"
        assets.mkdir()
        (assets/NATIVE).write_bytes(encode(stock_templates(server.ASSETS)))
        cards=self.call("getInterestingCoopBossEventIds")["localBossCards"]
        ids=project_cards(cards,assets)
        self.assertEqual(canonical_id(ids[event_id]),event_id)
        projection=server.read_json(assets/"CoopBossEventConfig.json")[ids[event_id].split("/")[0]]
        tier=projection["tierInfo"][0]
        self.assertEqual(projection["uiConfig"]["eventTitle"],"波次")
        self.assertEqual(tier["rewards"]["units"],{"s_shock":2})
        self.assertNotIn("steel",tier["rewards"]["amount"]["resources"])
        self.assertEqual(tier["rewardImage"],"shocktrooper_icon")
        battle=self.call("startCoopBossEventEncounter",**fields,encounterId=preview["encounterId"],units=[])
        self.restart()
        progress=self.game.progress
        remaining=progress.profile["pve"]["enemyHealth"].copy()
        result=self.call("advanceBattle",battleId=battle["battleId"],athd=remaining,done=True)
        self.assertGreater(result["bossPoints"],0)
        before=progress.profile["nanopods"]
        self.call("collectReward",**fields,tier=0)
        self.call("collectReward",**fields,tier=0)
        self.assertEqual(progress.profile["nanopods"],before+27)
        self.assertEqual(progress.units["s_shock"],2)
        self.assertFalse(any(z.get("localEvent")==event_id for z in progress.zones.values()))

    def test_all_boss_backgrounds_and_native_menu_lifecycle(self):
        from boss_assets import (BACKGROUNDS, NATIVE, STOCK, background_file, canonical_id,
                                 encode, menu_tiers, project_cards, restore_stock, stock_templates)
        svc=self.game.progress.services
        now=server.now_ms()
        catalog=svc.catalog(now)
        self.assertEqual(set(catalog["bossDefaultBackgrounds"].values()), set(BACKGROUNDS))
        self.assertEqual((len(catalog["bosses"]),len(BACKGROUNDS)),(22,11))
        assets=self.root/"art"
        assets.mkdir()
        stock=stock_templates(server.ASSETS)
        artwork={p.name.lower() for folder in (server.ASSETS,Path(server.__file__).parent/"boss-backgrounds",Path(server.__file__).parent/"historical-strikes")
                 for p in folder.glob("*.png")}
        for key in catalog["bosses"]:
            cfg=stock[key]
            keys=[cfg["uiConfig"]["missionIcon"],*(tier["rewardImage"] for tier in menu_tiers(cfg["tierInfo"]))]
            for image in keys:
                self.assertTrue(any((image+suffix).lower() in artwork for suffix in (".png","@2x.png")), (key,image))
        template="boss0_event_raiders"
        legacy=dict(stock)
        legacy[template+"__local_aaaaaaaaaaaa"]=stock[template]
        (assets/NATIVE).write_bytes(encode(legacy))
        ids=[]
        for key in BACKGROUNDS:
            filename=background_file(key)
            self.assertEqual((Path(server.__file__).parent/"boss-backgrounds"/filename).read_bytes()[:8],b"\x89PNG\r\n\x1a\n")
            self.assertEqual(catalog["bossBackgrounds"][key]["file"],filename)
            ids.append(svc.publish({"kind":"boss","template":template,"name":"背景","background":key},now))
        with self.assertRaises(ValueError):
            svc.publish({"kind":"boss","template":template,"name":"无效","background":"unknown"},now)
        cards=self.call("getInterestingCoopBossEventIds")["localBossCards"]
        self.assertTrue(all("encounters" not in t for card in cards for t in card["tiers"]))
        projected=project_cards(cards,assets)
        menu=server.read_json(assets/NATIVE)
        self.assertEqual(len(menu),11)
        for event,key in zip(ids,BACKGROUNDS):
            alias=projected[event]
            self.assertEqual(canonical_id(alias),event)
            self.assertEqual(menu[alias.split("/")[0]]["uiConfig"]["menuBG"],key)
        size=(assets/NATIVE).stat().st_size
        self.assertLess(size,(assets/STOCK).stat().st_size//8)
        mtime=(assets/NATIVE).stat().st_mtime_ns
        project_cards(cards,assets)
        self.assertEqual((assets/NATIVE).stat().st_mtime_ns,mtime)
        project_cards(cards[:1],assets)
        self.assertEqual(len(server.read_json(assets/NATIVE)),1)
        project_cards([],assets)
        self.assertEqual(server.read_json(assets/NATIVE),{})
        self.assertEqual(stock_templates(assets),stock)
        restore_stock(assets)
        self.assertEqual(server.read_json(assets/NATIVE),stock)

    def test_invasion_and_legacy_publication_select_each_players_level(self):
        progress=self.game.progress
        service=progress.services
        event_id=service.publish({"kind":"infected","template":"event_61-100_infected","name":"感染者"},server.now_ms())
        self.assertEqual(service.events[event_id]["template"],"event_infected")
        catalog=service.catalog(server.now_ms())
        self.assertIn("event_infected",catalog["invasions"])
        self.assertNotIn("event_61-100_infected",catalog["invasions"])
        for level,expected in ((7,None),(25,"event_20-30_infected"),(31,"event_31-40_infected"),(70,"event_61-100_infected")):
            progress.player["experience"]["level"]=level
            for template in ("event_infected","event_61-100_infected"):
                self.assertEqual(service.matches.invasion(template),expected)
            service.tick(server.now_ms())
            tags={tag for row in service.tags(server.now_ms())["activeTags"] for tag in row["tags"]}
            self.assertEqual(tags,{"promo_invasion_zombie14"} if expected else set())
            zones=[z for z in progress.zones.values() if z.get("localEvent")==event_id]
            if expected:
                self.assertEqual([z["eventTable"] for z in zones],[expected])
            else:self.assertFalse(zones)

    def test_resource_hurry_and_simulation_replay(self):
        progress = self.game.progress
        progress.entities["70003"] = {"type":"comp_resMine_coal", "c":{"Construction":{"isCollected":True}}}
        stock = progress.player["resources"]
        stock["wealth"]["resources"]["coal"] = 0
        stock["resourceCapacity"]["coal"] = 55
        self.game.profile["nanopods"] = 5
        self.game.save()
        def hurry(stamp, amount=30, price=1):
            return self.call("hurryResourceProduction", id=70003, resources={"coal": amount}, currency=price, updatedAt=stamp)
        self.assertFalse(hurry(1, price=3)["success"])
        self.assertEqual(hurry(2)["status"], "success")
        self.restart()
        self.assertEqual(hurry(2)["status"], "success")
        self.assertFalse(hurry(2, amount=20)["success"])
        self.assertFalse(hurry(3)["success"])
        stamp = self.game.progress.player["resources"]["resourcesUpdatedAt"] + 1
        for unused in range(2):
            self.assertEqual(self.call("updateSimulation", resourcesUpdatedAt=stamp, resourcesDelta={"coal": 1})["status"], "success")
        self.restart()
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["resources"]["coal"], 31)
        self.assertEqual(self.game.profile["nanopods"], 4)

    def test_paid_guild_invites_and_roles(self):
        guest, third = self.register("忍者"), self.register("另一位玩家")
        owner = self.realm.home_id
        wealth = self.game.progress.player["resources"]["wealth"]
        wealth["money"] = 11000
        group = dict(name="测试公会", tag="QA", startOpen=False)
        self.assertFalse(self.call("createBNGuild", **group)["success"])
        self.game.progress.player["experience"]["level"] = 10
        self.game.save()
        guild = self.call("createBNGuild", req=50, **group)["gameGuild"]["guildId"]
        self.assertEqual(wealth["money"], 1000)
        self.assertTrue(self.call("tryJoinGuild", pid=guest, guildId=guild)["pending"])
        self.call("rejectRequestToJoinGuild", playerId=guest)
        self.call("sendGuildInvite", playerId=guest, message="加入我们")
        self.assertEqual(self.call("getCurrentPlayerGuild", pid=guest)["playerGuild"]["invites"][0]["guildId"], guild)
        self.call("rejectGuildInvite", pid=guest, guildId=guild)
        self.assertTrue(self.call("tryJoinGuild", pid=guest, guildId=guild)["pending"])
        self.call("acceptRequestToJoinGuild", playerId=guest)
        self.call("promoteToOfficer", playerId=guest)
        self.call("setGuildMessage", pid=guest, message="公告")
        self.call("sendGuildInvite", pid=guest, playerId=third)
        self.call("tryJoinGuild", pid=third, guildId=guild)
        self.assertFalse(self.call("promoteToOfficer", playerId=third)["success"])
        self.assertFalse(self.call("kickGuildMember", pid=guest, playerId=owner)["success"])
        self.assertFalse(self.call("donateGoldToGuild", gold=5000)["success"])
        self.call("donateGoldToGuild", req=80, gold=500)
        self.assertEqual(wealth["money"], 500)
        self.restart()
        self.call("createBNGuild", req=50, **group)
        info = self.call("donateGoldToGuild", req=80, gold=500)["playerGuild"]["guildInfo"][0]
        self.assertFalse(self.call("donateGoldToGuild", req=80, gold=5000)["success"])
        self.assertEqual(self.game.progress.player["resources"]["wealth"]["money"], 500)
        self.assertEqual((info["experience"],info["message"],info["memberCount"]), (500,"公告",3))
        self.assertEqual(next(m["role"] for m in info["members"] if m["playerId"] == guest), "Officer")
        self.call("changeGuildLeader", playerId=guest)
        self.call("kickGuildMember", pid=guest, playerId=third)
        self.restart()
        self.assertFalse(self.call("getCurrentPlayerGuild", pid=third)["hasGuild"])
        info = self.call("getCurrentPlayerGuild", pid=guest)["playerGuild"]["guildInfo"][0]
        self.assertEqual(next(m["role"] for m in info["members"] if m["playerId"] == guest), "Leader")

    def test_pending_accepted_and_blocked_friends(self):
        alpha, beta = self.register("Alpha"), self.register("玩家乙")
        self.call("setIconUrl", pid=beta, iconUrl="BN_Avatar_Ninja.png")
        self.assertEqual(self.call("findUser", pid=alpha, usernameOrEmail="玩家乙")["users"][0]["uuid"], beta)
        self.call("inviteFriend", pid=alpha, uuid=beta)
        self.restart()
        self.assertEqual(self.call("getAllPendingFriends", pid=beta)["requests"][0]["uuid"], alpha)
        self.call("addFriend", pid=beta, uuid=alpha)
        self.restart()
        self.assertTrue(self.call("getFriends2", pid=alpha)["users"][0]["iconUrl"].endswith("BN_Avatar_Ninja.png"))
        self.assertEqual(self.call("getMutualFriendCountsInAlphabetRanges", pid=alpha)["friendsCount"][-1], 1)
        self.assertEqual(self.call("getMutualFriendsInAlphabetRange", pid=alpha,startChar="*",endChar="*")["users"][0]["uuid"], beta)
        self.assertEqual(self.call("getInvitableFriends", pid=beta)["invitableFriends"][0]["uuid"], alpha)
        self.assertEqual(self.call("getFriends2")["users"], [])
        self.call("blockFriend", pid=alpha, uuid=beta)
        self.assertFalse(self.call("inviteFriend", pid=alpha, uuid=beta)["success"])
        self.call("removeFriend", pid=beta, uuid=alpha)
        self.restart()
        self.assertFalse(self.call("inviteFriend", pid=beta, uuid=alpha)["success"])
        self.call("removeFriend", pid=alpha, uuid=beta)
        self.assertTrue(self.call("inviteFriend", pid=beta, uuid=alpha)["success"])

    def test_inactive_events_and_unhandled_write(self):
        self.assertTrue(self.call("currentEventData", route="bn-mystery-box")["hasEnded"])
        self.assertEqual(self.call("getEvents", route="bn-invasion")["completedEvents"], [])
        before = self.game.path.read_bytes()
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.call("unsupportedStateChange")["success"])
        self.assertEqual(self.game.path.read_bytes(), before)
