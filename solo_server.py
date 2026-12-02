"""Local single-player support for the original Battle Nations Windows client."""
import json
import logging
import os
from copy import deepcopy
from contextlib import contextmanager
from functools import lru_cache
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socketserver
import select
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
import uuid
from collections import OrderedDict
from progression import Progress, now_ms, stale_battle
import secret_vault
from boss_assets import NATIVE, canonical_id, project_cards, stock_templates, with_history
from local_account import LocalAccount
from local_services import NANOPOD_AMOUNTS, PRIMARY_POD_SKU
from client_paths import client_directory, path_id, state_directory

ROOT = Path(__file__).resolve().parent
ASSETS = client_directory() / "assets"
STATE = state_directory()
HOST = "127.0.0.1"
HTTP_PORT = int(os.environ.get("Z2BN_HTTP_PORT", "17815"))
GAME_PORT = int(os.environ.get("Z2BN_GAME_PORT", "17443"))
URL = f"http://{HOST}:{HTTP_PORT}"
NATIVE_ACCOUNT_COMMANDS = frozenset({"registerNewAccount", "getAccountInfo", "accountInfo",
                                     "getDeviceAccounts2", "loginAccount", "associateAccount"})
LOGIN_SETUP_COMMANDS = frozenset({"getSessionConfig2", "getPrimarySku", "getNewsUrls", "getInAppProducts2"})
SOCIAL_EVENT_ORDERS = frozenset({"sendConversationMessage","mysteryBoxPick","assistBuilding",
                                 "acceptAssistance","rejectAssistance","collect","collectReward","collectLootRewards",
                                 "collectOccupyRewards","withdrawOccupiedArmy","hurryWithdraw","disbandArmy","hurryCoolDown","healArmyUnit",
                                 "acceptFriendAssist","rejectHelpWithBattle"})
BATTLE_REQUESTS = frozenset({"startBattleOnArmy", "startBattleWithLootables",
                            "startCoopBossEventEncounter", "advanceBattle", "cancelBattle"})
SAVED_ACTION_REQUESTS = frozenset({"startJob", "collectJob", "hurryJobProduction", "startProject2",
                                 "collectProject", "hurryProjectProduction", "turnInCost",
                                 "createBuildingWithMods","createResourceBuildingWithMods","createLandExpansionWithMods",
                                 "collectConstructionWithMods","hurryConstruction","startBuildingUpgrade",
                                 "collectBuildingUpgrade","hurryBuildingUpgrade","assignHaulers",
                                 "moveBuildingWithMods","sellBuildingWithMods","sellResourceBuildingWithMods",
                                 "toggleBuilding","setGarrisonUnits","repairDefenseStructure","collectRepairDefenseStructure",
                                 "hurryRepairDefenseStructure","purchaseEnergy","purchaseResourcesForItem","retireGarrisonUnit",
                                 "healBattleUnit","healLastBattleUnit","healGarrisonUnit","healPvPUnit","forceReloadAmmo","setShieldStatus","hurryShield",
                                 "researchAbility","hurryAbilityResearch","collectAbilityResearch","assignUnitAbility",
                                 "unitLeveLUp","unitLevelUp","hurryUnitLevelUp","collectUnitLevelUp",
                                 "purchaseGold","purchaseRewardMultiplier","assignHauler"})
HEALING_REQUESTS = frozenset({"startHealing","removeQueuedHealing","hurryHealing","collectHealedUnits"})
TRANSFORMATION_REQUESTS = frozenset({"startTransformation","hurryTransformation","collectTransformation"})
LAYOUTS = {"LandLayout_1", "LandLayout_2", "LandLayout_3", "npc_3"}
OPENING_BATTLE = "p01_NEW2INTRO_020_OpeningBattle"
LAND_SETUP = "p01_NEW2INTRO_025_LandSetup"
DEFAULT_PORTRAIT = "BN_Avatar_1.png"
PORTRAIT_DIR = ROOT / "player-icons"
GAME_TITLE = "Battle Nations"
STEAM_BUNDLE = "com.z2.battlenations.steam"


@lru_cache(maxsize=1)
def portrait_files():
    return tuple(sorted(p.name for p in PORTRAIT_DIR.glob("BN_Avatar_*.png") if p.is_file()))


def player_icon_url(profile):
    name = profile.get("portrait")
    if name not in portrait_files():
        name = DEFAULT_PORTRAIT
    return f"{URL}/player-icons/{name}"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def manifest_bytes():
    return packed_manifest((ASSETS/"z2manifest.json").stat().st_mtime_ns, (ASSETS/NATIVE).stat().st_mtime_ns)


@lru_cache(maxsize=16384)
def asset_digest(path,modified,size):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha1").hexdigest()


def validate_assets(payload):
    requested=payload.get("fileToSha1")
    if not isinstance(requested,dict):
        return {"success":False,"error":"缺少待校验的资源清单。"}
    changes={}
    missing={}
    for name,remote_sha in requested.items():
        if not isinstance(name,str) or not name or name.startswith(("/","\\")) or any(part in ("",".","..") for part in name.split("/")) or any(ch in name for ch in ("\\",":","\0")):
            return {"success":False,"error":"资源文件名无效。"}
        path=(ASSETS/name).resolve()
        if not path.is_relative_to(ASSETS) or not path.is_file():
            missing[name]=True
            continue
        stat=path.stat()
        sha=asset_digest(path,stat.st_mtime_ns,stat.st_size)
        if not isinstance(remote_sha,str) or sha!=remote_sha.lower():
            changes[name]={"url":URL+"/"+quote(name,safe="/"),"sha":sha,"sha1":sha,"size":stat.st_size}
    return {"data":changes,"files":changes,"valid":not (changes or missing),"missingFiles":missing}


@lru_cache(maxsize=1)
def packed_manifest(modified, boss_modified):
    packaged = read_json(ASSETS / "z2manifest.json")
    hashes = {name: entry["sha"] for name, entry in packaged.items() if "sha" in entry}
    local_language=STATE/"chinese-assets.json"
    if local_language.is_file():
        hashes.update(read_json(local_language))
    for name in ("MainBundleInfo.plist", "z2manifest.json", "(null).json", "null.json","CoopBossEventConfig.json"):
        file = ASSETS / name
        if file.is_file():
            hashes[name] = hashlib.sha1(file.read_bytes()).hexdigest()
    return json.dumps({"version":"1.0.0", "files":hashes, "fileToSha1":hashes},
                      separators=(",", ":")).encode()


def prepare_layout_aliases(layout, assets=None):
    assets = assets or ASSETS
    data = (assets / f"{layout}.json").read_bytes()
    for name in ("(null).json", "null.json"):
        alias = assets / name
        if alias.exists() and alias.read_bytes() == data:
            continue
        temp = alias.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(alias)
    packed_manifest.cache_clear()


class LocalGame:
    def __init__(self, directory, identity=None):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "profile.json"
        self.lock = threading.RLock()
        self.realm = None
        self.shared_client = identity is not None
        self.session = str(uuid.uuid4())
        if self.path.exists():
            self.profile = read_json(self.path)
            if self.profile["layout"] not in LAYOUTS:
                raise ValueError("Unknown layout in profile.json")
        else:
            self.profile = {"player_id": str(uuid.uuid4().int % 90000000 + 10000000),
                            "device_id": str(uuid.uuid4()), "layout": "LandLayout_1"}
            if identity:
                self.profile["player_id"], name = identity
                self.profile["account"] = {"name":name}
        self.progress = Progress(self.profile, self.asset)
        self.account = LocalAccount(self.profile)
        self.account.signed_in = self.shared_client
        if self.profile["layout"] == "LandLayout_1" and not self.profile.get("initialized"):
            self.progress.world["mission"].update(activeMissions={}, pendingMissions={}, finishedMissions={}, completedMissions=[])
            self.progress.player["experience"].update(level=1, exp=0)
        self.profile["initialized"] = True
        self.save()
        if not self.shared_client:
            prepare_layout_aliases(self.profile["layout"])

    @staticmethod
    def asset(name):
        if name == "CoopBossEventConfig":
            return stock_templates(ASSETS)
        return with_history(name,read_json(ASSETS / (name + ".json")))

    def save(self):
        self.progress.objective_event("SavedState", None)
        if self.realm:
            for event in self.progress.services.events.values():
                if (event.get("competitionScore") or event.get("competitionPlayed")) and "competitionGuild" not in event:
                    gid=self.realm.membership(self.profile["player_id"])
                    event["competitionGuild"]=str(gid) if gid else ""
                    row=self.realm.one("SELECT name FROM guilds WHERE id=?",gid) if gid else None
                    event["competitionGuildName"]=row["name"] if row else ""
                    count=self.realm.one("SELECT count(*) AS n FROM members WHERE guild=?",gid)["n"]
                    config=self.progress.services.competitions.get(event.get("rankConfig"),{})
                    event["competitionWeight"]=next((v["percent"] for v in config.get("guildWeights",())
                        if v["countMin"]<=count<=v["countMax"]),100)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as file:
            json.dump(self.profile, file, ensure_ascii=False, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(self.path)

    def user(self):
        player_id = self.profile["player_id"]
        exp = self.progress.player["experience"]
        name=self.account.status()["name"] or "LocalPlayer"
        icon = self.portrait_url()
        message = self.profile.get("statusMessage", "")
        return {"_t": "JujuUser", "uuid": player_id, "username": name,
                "isCurrentUser": True, "hasCurrentGame": True, "isGuest": not self.account.status()["signedIn"],
                "password": "", "Z2Points": 0, "facebookId": "", "gameCenterId": "",
                "registrationSource": "steam", "canMail": self.realm is not None, "canInvite": False,
                "iconURL": icon, "iconUrl": icon, "statusMessage": message, "message": message,
                "usersBadgeCount": sum(n>=100 for n in self.profile.get("badges",{}).values()),
                "totalBadges":len(self.profile.get("badges",{})),
                "friendOption": 0, "lastActiveGame": GAME_TITLE,
                "playerInfo": {"_t": "PlayerInfo", "Id": player_id, "username": name,
                               "level": exp["level"], "type": 0, "iconUrl": icon, "currentExperience": exp["exp"],
                               "experienceNeeded": self.progress.levels[str(exp["level"])]["nextLevelXp"]},
                "currencyBalances": {"GOLD": self.profile["nanopods"], "CASH": 0}}

    def portrait_url(self):
        return player_icon_url(self.profile)

    def badges(self, cmd, data):
        target = self
        if cmd == "awardToUser2":
            alias, percent = data.get("alias"), data.get("percentComplete")
            if (not isinstance(alias,str) or not 0<len(alias)<=160 or type(percent) not in (int,float)
                    or not 0<=percent<=100):
                return {"success":False,"msg":"徽章或进度无效"}
            badges=self.profile.setdefault("badges",{})
            old=badges.get(alias,0)
            if percent>old:
                badges[alias]=percent
                self.save()
            return {"success":True,"alias":alias,"percentComplete":max(old,percent)}
        pid=data.get("uuid")
        if pid and pid!=self.profile["player_id"]:
            if not isinstance(pid,str) or not self.realm or not self.realm.name(pid):
                return {"success":False,"msg":"玩家不存在"}
            target=self.realm.player(pid)
        badges=target.profile.get("badges",{})
        return {"count":sum(v>=100 for v in badges.values()),"badges":[
            {"alias":key,"name":key,"desc":"","points":0,"percentComplete":v,"completedSteps":v,
             "totalSteps":100,"userHasBadge":v>=100,"jujuPoints":0,"requirement":key,
             "iconUrl":URL+"/bnLogo_en@2x.png"} for key,v in sorted(badges.items())]}

    def community_home(self, cmd, data):
        if cmd == "getUserIcons":
            return {"icons": [f"{URL}/player-icons/{name}" for name in portrait_files()], "currentIconUrl": self.portrait_url()}
        if cmd == "setIconUrl":
            value = data.get("iconUrl")
            # A remote player's gateway serves its own copies of the images on a different port.
            name = value.rsplit("/", 1)[-1] if isinstance(value, str) else ""
            if name not in portrait_files():
                return {"success": False, "errors": [["iconUrl", "请选择列表中的头像"]]}
            self.profile["portrait"] = name
            self.save()
            return {"success": True, "iconUrl": self.portrait_url()}
        if cmd == "setMessage":
            message = data.get("message")
            if not isinstance(message, str) or len(message) > 500:
                return {"success": False, "errors": [["message", "个人状态过长或格式有误"]]}
            self.profile["statusMessage"] = message
            self.save()
            return {"message": message}
        target = self
        pid = data.get("uuid")
        if pid and pid != self.profile["player_id"]:
            if not self.realm or not isinstance(pid, str) or not self.realm.name(pid):
                return {"success": False, "errors": [["uuid", "找不到这位玩家"]]}
            target = self.realm.player(pid)
        player = target.user()["playerInfo"]
        name = target.profile.get("account", {}).get("name") or player["username"]
        player.update(username=name, currentExp=player["currentExperience"])
        if cmd == "getHomeInfo":
            return {"uuid": target.profile["player_id"], "username": name, "isCurrentUser": target is self,
                    "isGuest": not bool(target.profile.get("account")), "hasCurrentGame": True,
                    "iconUrl": target.portrait_url(), "message": target.profile.get("statusMessage", ""),
                    "z2Points": 0, "gameInfo": player, "lastActiveGame": GAME_TITLE}
        game = {"title": GAME_TITLE, "iconUrl": URL + "/bnLogo_en@2x.png", "largeIconUrl": URL + "/bnLogo_en@2x.png",
                "skus": [{"appId": STEAM_BUNDLE, "platform": "SteamWindows"}], "players": [player],
                "numBadges":sum(n>=100 for n in target.profile.get("badges",{}).values()),
                "totalBadges":len(target.profile.get("badges",{}))}
        return {"games": [game], "lastActiveGame": GAME_TITLE}

    def native_account(self, cmd, payload):
        """The avatar dialog asks for the account, then logs in or associates the guest player."""
        try:
            if cmd == "getDeviceAccounts2":
                if self.account.locked and self.account.uses_game_login:
                    return {"accounts": [{"uuid": self.profile["player_id"], "username": self.profile["account"]["name"],
                                          "hasCurrentGame": True, "credentialTypes": ["Z2Cred"], "isGuest": False}], "guestActive": False}
                users = [self.user()] if self.account.status()["signedIn"] else []
                return {"accounts": users, "guestActive": not bool(users)}
            if self.shared_client or self.account.player_request.get():
                if cmd == "registerNewAccount":
                    raise ValueError("这个角色已经登录服务器账号。请在玩家大厅创建其他账号。")
            else:
                cred = payload.get("cred", payload)
                if not isinstance(cred, dict):
                    raise ValueError("账号资料无效")
                name, password = cred.get("username"), cred.get("password")
                if cmd == "registerNewAccount":
                    previous = self.profile.get("account")
                    action = "register" if previous is None else "login"
                    if previous is not None and previous["name"] != name:
                        raise ValueError("当前战役已经绑定其他指挥官")
                    self.update_account(action, name, password)
                    if previous is None:
                        self.profile["account"]["loginMethod"] = "game"
                        self.save()
                elif name is not None or password is not None:
                    self.account.update("login", name, password)
                elif not self.account.signed_in:
                    raise ValueError("请先登录本机账号")
            user = self.user()
            if cmd in ("getAccountInfo", "accountInfo"):
                account = dict(user, credentialTypes=["Z2Cred"])
                return {"account": account, "credentialTypes": ["Z2Cred"], "needsPlayer": False}
            return user
        except ValueError as exc:
            return {"success": False, "errors": [["base", str(exc)]]}

    def update_account(self, action, name, password):
        if action == "register" and self.realm:
            self.realm.require_available_name(name)
        self.account.update(action, name, password)
        if self.realm and action in ("login","register"):self.realm.reset_defenses_on_login(self.profile["player_id"])

    def land(self):
        self.progress.player["serverTime"] = now_ms()
        self.progress.player["tutorialComplete"] = "p01_NEW2INTRO_100_TutorialEnd" in self.progress.missions["completedMissions"]
        self.progress.world["rewardMultipliers"] = {"promoMultipliers":[],
            "rewardMultipliers":self.progress.services.active_boosts(now_ms())}
        if self.realm:
            from realm_assistance import home_view
            from realm_raids import land,loot_view
            world=home_view(self.realm,self,self.progress.world)
            zones,withdraws=land(self.realm,self.profile["player_id"])
            entities=loot_view(self.realm,self,world["player"]["entities"])
            if zones or withdraws or entities is not world["player"]["entities"]:
                battle=world["player"]["battle"]
                return dict(world,player=dict(world["player"],entities=entities,battle=dict(battle,zones=battle["zones"]|zones,
                                 withdraws=battle.get("withdraws",{})|withdraws)))
            return world
        return self.progress.world

    def mission_layout(self, mission_id):
        mission = self.progress.definitions.get(mission_id, {})
        steps = mission.get("objectives", {}).get("0", {}).get("steps", [])
        effects = steps[0].get("startEffects") if steps else None
        if isinstance(effects, dict):
            return effects.get("swap_land", {}).get("landLayout")

    def swap_mission_land(self, mission_id):
        layout = self.mission_layout(mission_id)
        if (layout not in LAYOUTS or layout == self.profile["layout"]
                or mission_id in self.progress.missions["completedMissions"]):
            return False
        if layout == "npc_3":
            # Only the legacy opening battle leads to this temporary farm.
            completed = self.progress.missions["completedMissions"]
            if (self.profile["layout"] != "LandLayout_1" or OPENING_BATTLE in completed
                    or "p01_INTRO_020_OpeningBattle" not in completed):
                return False
        if layout == "LandLayout_1" and self.profile["layout"] != "npc_3":
            return False
        world = self.asset("cachedInitialSwap_" + layout)
        if mission_id == LAND_SETUP:
            # The stock base snapshot completes the opening battle. Keep any mission
            # progress that arrived before the client's request to return home.
            old = self.progress.missions
            new = world["mission"]
            new["completedMissions"] = list(dict.fromkeys(new["completedMissions"] + old["completedMissions"]))
            for group in ("pendingMissions", "activeMissions", "finishedMissions"):
                new[group].update({mid: state for mid, state in old[group].items()
                                   if mid not in new["completedMissions"]})
        if not self.shared_client:
            prepare_layout_aliases(layout)
        self.profile.update(layout=layout, world=world)
        self.progress = Progress(self.profile, self.asset)
        logging.info("LAYOUT %s", layout)
        return True

    def prepare_tutorial_home(self, returning_from_battle=False):
        missions = self.progress.missions
        if self.profile["layout"] != "LandLayout_1":
            return False
        ready = (OPENING_BATTLE in missions["completedMissions"] or OPENING_BATTLE in missions["finishedMissions"]
                 or LAND_SETUP in missions["pendingMissions"] or LAND_SETUP in missions["activeMissions"]
                 or (returning_from_battle and OPENING_BATTLE in missions["activeMissions"]))
        return ready and self.swap_mission_land(LAND_SETUP)

    def save_battle_reply(self, order, result):
        if order:
            receipts = self.profile.setdefault("battleReceipts", {})
            receipts[order] = result
            if len(receipts) > 256:
                del receipts[next(iter(receipts))]
        self.save()
        return result

    def record_saved_action(self,order):
        if order:
            receipts=self.profile.setdefault("productionReceipts",{})
            receipts[order]=True
            if len(receipts)>256:
                del receipts[next(iter(receipts))]

    def reply(self, cmd, payload, route="", *, returning_from_battle=False, world_map=None, visited_npc=None):
        with self.lock:
            if cmd in NATIVE_ACCOUNT_COMMANDS:
                return self.native_account(cmd, payload)
            if self.account.locked and not (self.account.uses_game_login and cmd in LOGIN_SETUP_COMMANDS):
                reason = "请使用已绑定的游戏账号登录" if self.account.uses_game_login else "请在本机指挥部登录"
                return {"success":False,"status":"error","error":reason,"errors":[["base",reason]]}
            if self.realm:
                self.realm.last_seen[self.profile["player_id"]]=time.monotonic()
            if cmd in ("getHomeInfo", "getGameInfoForAccount2", "getUserIcons", "setIconUrl", "setMessage"):
                return self.community_home(cmd, payload)
            campaign = self.progress.campaign
            services = self.progress.services
            stamp = now_ms()
            order = payload.get("_localOrder") if cmd in BATTLE_REQUESTS else None
            if order and order in self.profile.get("battleReceipts", {}):
                return self.profile["battleReceipts"][order]
            action_order = payload.get("_localOrder") if cmd in SAVED_ACTION_REQUESTS else None
            if action_order and action_order in self.profile.get("productionReceipts", {}):
                if cmd in ("purchaseGold","purchaseRewardMultiplier"):
                    return {"status":"success","currencyBalances":self.user()["currencyBalances"]}
                return {"status":"success"}
            if cmd in ("heartbeat", "getAsyncResults", "getWorldMap", "retrieveMyLandPossiblyCompressed",
                       "retrievePlayerLandPossiblyCompressed"):
                event_changes=services.tick(stamp)
                if campaign.refresh(stamp) or event_changes:
                    self.save()
            elif services.sync_mission_tags(stamp):
                self.save()
            if self.realm:
                result=self.realm.native(self,cmd,payload,route)
                if result is not None:return result
            if cmd in ("getGuildChatMessages","sendGuildChatMessage","getGuildChatMessagesCount"):
                if cmd=="sendGuildChatMessage":
                    try:
                        services.say(payload.get("message"),self.user()["username"],stamp)
                    except ValueError as exc:
                        return {"error":str(exc)}
                    self.save()
                feed = services.chat_feed(payload.get("lastShownMessageId",0))
                return {"guildChatMessages":feed, "guildChatMessagesCount":len(feed["messages"])}
            if cmd in ("getCurrentPlayerGuild","getNonMemberPlayerGuild"):
                return services.guild()
            if cmd in ("purchaseGold","purchaseRewardMultiplier"):
                try:
                    if cmd=="purchaseGold":
                        services.action({"action":"gold","offer":payload.get("id")},stamp)
                    else:
                        services.buy_boost(payload.get("offerId",""),stamp)
                except ValueError as exc:
                    return {"error":str(exc)}
                self.record_saved_action(action_order)
                self.save()
                return {"status":"success","currencyBalances":self.user()["currencyBalances"]}
            if cmd=="localCheckout":
                try:
                    receipt=services.checkout(str(uuid.UUID(payload["orderId"])),payload["amount"],stamp)
                except (KeyError,TypeError,ValueError) as exc:
                    return {"success":False,"error":str(exc)}
                self.save()
                return {"success":True,"receipt":receipt,"currencyBalances":self.user()["currencyBalances"]}
            if cmd=="getProductPrices":
                return {"productPrices":{v["identifier"]:v["price"] for v in services.products(URL,stamp)["products"]}}
            if cmd=="getStoreContentPromos":
                return services.store_promos(stamp)
            if cmd=="purchaseUnit":
                kind=payload.get("unitType")
                order=payload.get("_localOrder") or str(uuid.uuid4())
                receipt=services.state.get("listingOrders",{}).get(order)
                if receipt:
                    if kind not in services.listings[receipt["productId"]]["rewards"].get("units",{}):
                        return {"success":False,"error":"订单与所选单位不符"}
                    return {"success":True,"unitType":kind,"currencyBalances":self.user()["currencyBalances"]}
                options=[item for item in services.listings.values() if item["kind"]=="unit"
                         and kind in item["rewards"].get("units",{}) and services.available(item,stamp)]
                if not options:
                    return {"success":False,"error":"这项限时招募已结束"}
                item=min(options,key=lambda v:(v["price"],v["end"],v["id"]))
                try:
                    services.buy_listing(item["id"],order,stamp)
                except ValueError as exc:
                    return {"success":False,"error":str(exc)}
                self.save()
                return {"success":True,"unitType":kind,"currencyBalances":self.user()["currencyBalances"]}
            if cmd=="beginSteamPurchase":
                sku=payload.get("productId")
                order_key=payload.get("_localOrder") or str(uuid.uuid4())
                result={"productId":sku,"orderId":order_key,"currencyBalances":self.user()["currencyBalances"]}
                try:
                    receipt=(services.checkout(order_key,NANOPOD_AMOUNTS[sku],stamp) if sku in NANOPOD_AMOUNTS
                             else services.buy_listing(sku,order_key,stamp))
                except ValueError as exc:
                    # This is an application-level decline of a resolved local product. Old
                    # clients interpret the reserved 'error' key as a structured network error.
                    return {**result,"success":False,"status":"unavailable","message":str(exc)}
                self.save()
                return {"success":True,"productId":sku,"orderId":receipt["orderId"],"currencyBalances":self.user()["currencyBalances"]}
            if cmd=="getInterestingCoopBossEventIds":
                cards = services.boss_menu_cards(stamp)
                return {"coopBossEventIds":[card["id"] for card in cards], "localBossCards":cards}
            if cmd == "currentEventData" and "bn-mystery-box" in route:
                event=secret_vault.active(services,stamp)
                return secret_vault.contents(services,event,URL)
            if cmd=="mysteryBoxPick" and "bn-mystery-box" in route:
                try:return secret_vault.pick(self,payload,stamp,URL,payload.get("_displayedVault"))
                except ValueError as exc:return {"success":False,"errors":[["base",str(exc)]],"error":str(exc)}
            if cmd == "getEvents" and any(service in route for service in ("bn-invasion", "bn-minigvg")):
                return {"completedEvents": []}
            if cmd in ("getCoopBossEventStatus","getCoopBossEventEncounter","startCoopBossEventEncounter","collectReward","payForProgress","endCoopBossEvent"):
                native_id=payload.get("coopBossEventId")
                event=services.events.get(canonical_id(native_id))
                is_boss=bool(event and event["kind"]=="boss")
                if cmd=="startCoopBossEventEncounter":
                    if not is_boss or not services.active(event,stamp):
                        return self.save_battle_reply(order,stale_battle("这期首领突袭当前未开放，请重新打开活动列表。"))
                    zone=services.encounter(event,stamp)
                    if not zone or payload.get("encounterId",zone["encounterId"])!=zone["encounterId"]:
                        return self.save_battle_reply(order,stale_battle("该场挑战已变更，请重新打开首领突袭。"))
                    return self.save_battle_reply(order,self.progress.start_battle(zone,payload))
                if not is_boss:
                    return {"errors":[["base","这期首领突袭已不在活动列表中。"]]}
                if cmd=="getCoopBossEventEncounter":
                    zone=services.encounter(event,stamp)
                    if not zone:
                        # The native preview callback accepts nil on a failed request.
                        return {"errors":[["base","当前没有可挑战的阵容，请重新打开活动列表。"]]}
                    return {"encounterId":zone["encounterId"],"encounterLevel":zone["defenderLevel"],
                            "encounterIconUrl":zone["defenderIconUrl"],"encounterUnits":zone["units"],"encounterCustomization":{}}
                def native_status():
                    status=services.boss_status(event,stamp)
                    status["eventId"]=native_id
                    for reward in status["collectibleRewards"]:
                        reward["coopBossEventId"]=native_id
                    if native_id != event["id"]:
                        status["currentTier"] = len(status["collectibleRewards"])
                        status["isPrestigeTier"] = False
                        status["prestigeCompletions"] = 0
                        for reward in status["collectibleRewards"]:
                            reward["tier"] += reward["prestigeLevel"]
                            reward["prestigeLevel"] = 0
                        status["localBossCards"] = services.boss_menu_cards(stamp, open_event=event["id"])
                    return status
                if cmd in ("getCoopBossEventStatus","endCoopBossEvent"):
                    return native_status()
                status=services.boss_status(event,stamp)
                if cmd=="collectReward":
                    tier=payload.get("tier",-1)
                    prestige=payload.get("prestigeLevel",0)
                    last=len(services.tiers(event))-1
                    if native_id!=event["id"] and type(tier) is int and tier>last and type(prestige) is int and prestige==0:
                        tier,prestige=last,tier-last
                    if (type(tier) is int and type(prestige) is int and prestige>=0
                            and any(r["tier"]==tier and r["prestigeLevel"]==prestige for r in status["collectibleRewards"])
                            and services.claim(event,tier+prestige,stamp)):
                        self.save()
                    return native_status()
                if not services.active(event,stamp):
                    return native_status()
                if cmd=="payForProgress":
                    cfg=services.bosses[event["template"]]
                    price=cfg["tierInfo"][status["currentTier"]].get("tierProgressCost",cfg["defaultProgressCost"])
                    order=payload.get("_localOrder")
                    if order and order in event.get("donationReceipts", {}):
                        return native_status()
                    if self.progress.spend(price["amount"], payload.get("costReduction")):
                        event["points"]+=price["awardedPoints"]
                        if order:
                            event.setdefault("donationReceipts", {})[order]=price["awardedPoints"]
                        self.save()
                    return native_status()
            if cmd == "getWorldMap":
                name=payload.get("worldMapId") or "WORLD_MAP"
                if campaign.can_open_map(name):
                    if name in campaign.npcs and campaign.visible(name):
                        self.progress.objective_event("EnterOpponentLand",name)
                    self.progress.objective_event("EnterState", "WorldMap")
                    self.save()
                return campaign.map_view(name)
            if cmd == "retrievePlayerLandPossiblyCompressed":
                target = str(payload.get("id", ""))
                if self.realm and target != self.profile["player_id"] and self.realm.name(target):
                    try:
                        land = self.realm.friend_land(self.profile["player_id"], target)
                    except ValueError as exc:
                        return {"success":False,"error":str(exc),"errors":[["base",str(exc)]]}
                    if self.progress.objective_event("EnterState", "OpponentLand"):
                        self.save()
                    return {"u":land}
                npc = target.rsplit("/", 1)[-1]
                if campaign.visible(npc) and campaign.npcs[npc].get("landLayout"):
                    self.progress.objective_event("EnterOpponentLand", npc)
                    self.progress.objective_event("EnterState", "OpponentLand")
                    self.save()
                    return {"u": campaign.visit(npc,stamp)}
                reason="这个地点尚未解锁或不存在。"
                return {"u":{},"success":False,"error":reason,"errors":[["base",reason]]}
            if cmd=="assistBuilding":
                npc=str(payload.get("helpee","")).rsplit("/",1)[-1]
                result=campaign.assist(npc,str(payload.get("id","")),stamp)
                if "error" not in result:
                    self.save()
                return result
            if cmd=="getBattleLayout":
                npc=str(payload.get("enemyId","")).rsplit("/",1)[-1]
                result=campaign.raid_preview(npc,payload)
                if result:
                    self.save()
                    return result
                return stale_battle("该地点当前不能袭击，请返回地图重新选择。")
            if cmd=="collectLootRewards":
                target=str(payload.get("landUserId",""))
                npc=target.rsplit("/",1)[-1]
                key=str(payload.get("id",""))
                if target in (npc,self.profile["player_id"]+"/"+npc) and npc in campaign.npcs:
                    until=campaign.state.get("looted",{}).get(npc,{}).get(key,0)
                    if until>stamp:
                        return {"status":"success","collected":True}
                    return stale_battle("这座建筑没有本次胜利可领取的战利品。")
            if cmd=="getBattleState":
                user=self.user()
                return self.progress.battle_state(payload,{"id":self.profile["player_id"],"type":"user",
                    "username":user["username"],"iconUrl":user["iconUrl"],"level":self.progress.player["experience"]["level"]})
            if cmd=="startBattleWithLootables":
                npc=str(payload.get("enemyId","")).rsplit("/",1)[-1]
                zone=campaign.state.get("raid",{})
                if zone.get("landId")!=npc or not campaign.visible(npc):
                    return self.save_battle_reply(order,stale_battle("袭击目标已变化，请回到地图重新选择建筑。"))
                result=self.progress.start_battle(zone,payload)
                if "battleId" not in result:
                    return self.save_battle_reply(order,result)
                loot=payload.get("lootables") or []
                self.profile["pve"]["lootables"]=[str(entry.get("id","") if isinstance(entry,dict) else entry) for entry in loot]
                return self.save_battle_reply(order, result)
            if cmd == "getSessionConfig2":
                return {"_t": "JujuSessionConfiguration", "bundleID": STEAM_BUNDLE,
                        "serverTimeMillis": int(time.time()*1000), "sessionGUID": self.session,
                        "gameName": "Battle Nations", "defaultCurrency": "GOLD",
                        "defaultCurrencyType": "GOLD", "currencyTypes": {
                            k: {"_t": "JujuCurrencyInfo", "id": k, "name": k, "description": k,
                                "imageUrlSmall": URL + "/icon.png", "imageUrlLarge": URL + "/icon.png"}
                            for k in ("GOLD", "CASH")}, "hasLeaderboards": False,
                        "primarySku": PRIMARY_POD_SKU, "shortLinkUrl": URL+"/",
                        "iconUrl": URL+"/icon.png", "linkUrl": URL+"/", "fanPageUrl":URL+"/",
                        "appleAppId":"0", "socialLookupBatchSize":100, "facebookBatchSize":100,
                        "gameCenterFriendsReportTimeInterval":300, "gameCenterFriendsReportBatchSize":100,
                        "userFriendsListLimit":100}
            if cmd=="createNewPlayer":
                if self.shared_client or self.profile.get("account"):
                    return {"success":False,"error":"此存档已经绑定账号，请使用原账号登录。"}
                # LocalGame creates the guest and saves its UUID before accepting requests.
                return self.user()
            if cmd == "guestLogin":
                return self.user()
            if cmd == "retrieveMyLandPossiblyCompressed":
                swapped = self.prepare_tutorial_home(returning_from_battle)
                if self.progress.objective_event("EnterState", "MyLand") or swapped:
                    self.save()
                return {"u": self.land()}
            if cmd == "hurryResourceProduction":
                if not self.progress.hurry_resources(payload):
                    return {"success": False, "error": "无法加速，请核对资源建筑、仓库空间和能量球余额"}
                self.save()
                return {"status": "success"}
            if cmd == "swapLand":
                target = payload.get("landLayout")
                if target == self.mission_layout(LAND_SETUP) and self.prepare_tutorial_home(returning_from_battle=True):
                    self.save()
                if target == self.profile["layout"]:
                    return {"status":"success"}
                reason = "当前剧情尚未切换到请求的基地地图"
                return {"success":False,"status":"error","error":reason,"errors":[["base",reason]]}
            if cmd in ("getArmyView", "getArmyFromServer"):
                from realm_raids import armies
                care = self.progress.care
                return {"units": {k: {"available": care.available(k), "total": n} for k, n in self.progress.units.items()},
                          "garrisons": {key: {"units": [{"unitName": k, "status": "normal"} for k in roster]+[
                              {"unitName":k,"status":"injured"} for k,n in self.profile.get("injuryOrigins",{}).get("garrison/"+key,{}).items()
                              for _ in range(n)]}
                                        for key,roster in care.garrisons.items()},
                        "armies":armies(self.realm,self.profile["player_id"]) if self.realm else [],"hasExtraUnits":False,
                        "customization": {"map": {k: self.progress.unit_customization(k) for k, n in
                                                  self.progress.units.items() if n and k in self.progress.troops},
                                          **({"abResearch": self.profile["research"]} if self.profile.get("research") else {}),
                                          **({"lvlUpgrade": self.profile["promotion"]} if self.profile.get("promotion") else {})}}
            if cmd=="getHealView":
                care=self.progress.care
                care.update(now_ms())
                views = [{**{k:v for k,v in view.items() if k!="readyAt"}, "queuedHeals":[{k:v for k,v in q.items() if k!="paid"}
                          for q in view["queuedHeals"]]} for view in care.hospitals.values()]
                return {"injuredUnits": care.injured, "healingViews":views}
            if cmd == "getTransformationView":
                return self.progress.care.transform(cmd,payload,stamp)
            if cmd in HEALING_REQUESTS or cmd in TRANSFORMATION_REQUESTS:
                order = payload.get("_localOrder")
                receipts = self.profile.setdefault("healingReceipts", {})
                if order and order in receipts:
                    cached = receipts[order]
                    return cached if isinstance(cached,dict) else {"status":"success"}
                refund = None
                if cmd in TRANSFORMATION_REQUESTS:
                    result = self.progress.care.transform(cmd,payload,stamp)
                    if "error" in result:
                        return result
                else:
                    changed = self.progress.mutate(cmd, payload)
                    if not changed:
                        return {"success":False, "error":"治疗队列、伤兵或费用已变化，请重新打开医院。"}
                    result = {"status":"success"}
                    if cmd == "removeQueuedHealing":
                        refund = changed["refund"]
                if order:
                    receipts[order] = result
                    if len(receipts) > 256:
                        del receipts[next(iter(receipts))]
                self.save()
                return dict(result,localHealRefund=refund) if refund is not None else result
            if cmd == "startBattleOnArmy":
                zone = campaign.find_zone(str(payload.get("battleId")))
                if not zone:
                    return self.save_battle_reply(order,stale_battle("地图上的敌军已离开，请重新选择目标。"))
                if zone.get("localEvent"):
                    event=services.events.get(zone["localEvent"])
                    if not event or not services.active(event,stamp):
                        return self.save_battle_reply(order,stale_battle("这场活动遭遇已结束，请返回地图。"))
                return self.save_battle_reply(order,self.progress.start_battle(zone,payload))
            if cmd in ("advanceBattle", "cancelBattle"):
                response = self.progress.battle_turn(cmd, payload)
                return self.save_battle_reply(order, response)
            if cmd == "startMission":
                mission = self.progress.definitions.get(payload.get("missionId"))
                if mission:
                    logging.info("MISSION %s", payload["missionId"])
                    mid = payload["missionId"]
                    was_active = mid in self.progress.missions["activeMissions"]
                    self.swap_mission_land(payload["missionId"])
                    target = self.mission_layout(mid)
                    if (target in ("npc_3", "LandLayout_1") and self.profile["layout"] != target
                            and mid not in self.progress.missions["completedMissions"]):
                        return {"status":"error","success":False,"error":"该任务属于另一条开场教学。"}
                    if not self.progress.mutate(cmd, payload):
                        return {"status":"error","success":False,"error":"当前等级或活动未满足此限时任务的接取条件"}
                    if (world_map or visited_npc) and not was_active and mid in self.progress.missions["activeMissions"]:
                        self.progress.objective_event("EnterOpponentLand", visited_npc or world_map, mission_id=mid)
                        self.progress.objective_event("EnterState", "OpponentLand" if visited_npc else "WorldMap", mission_id=mid)
                    self.save()
                    return {"status": "success", "mission": mission, "data": mission}
            if cmd == "assignHaulers":
                try:
                    changed = self.progress.assign_haulers(payload)
                except ValueError as exc:
                    return {"success": False, "error": str(exc)}
                if not changed and not action_order:
                    return {"status":"success"}
                changed = True
            elif cmd=="startProject2" and self.realm:
                from realm_raids import work_rate
                rate=work_rate(self.realm,self,payload.get("id"))
                changed=self.progress.mutate(cmd,payload,work_rate=rate)
            else:
                changed = self.progress.mutate(cmd, payload)
            if changed:
                self.record_saved_action(action_order)
                self.save()
                if cmd == "collectJob" and isinstance(changed,dict):
                    return {"status":"success",**changed}
                return {"status": "success"}
            if cmd == "scheduleMission" and payload.get("missionId") in self.progress.definitions:
                return {"status":"error","success":False,"error":"当前等级或活动未满足此限时任务的接取条件"}
            if cmd in ("completeMission", "syncStep"):
                reason = "任务目标尚未完成，无法领奖。" if cmd == "completeMission" else "这个任务步骤无效。"
                return {"status":"error","success":False,"error":reason,"errors":[["base",reason]]}
            if changed is False:
                reason = "当前目标或存档状态不满足操作条件（" + cmd + "）"
                return {"success":False,"status":"error","error":reason,"errors":[["base",reason]]}
            if cmd in ("validateFiles3", "validateOnDemandFiles"):
                return validate_assets(payload)
            if cmd == "getInAppProducts2":
                return services.products(URL, stamp)
            if cmd in ("getPromoPopupInfo","getPromoPopupForProductId"):
                if cmd=="getPromoPopupInfo" and route not in ("bn-promo","promo"):
                    return {"popupMode":"None","dialogParams":{}}
                result=services.promo_popup(payload.get("productId","") if cmd=="getPromoPopupForProductId" else None, URL,stamp)
                if cmd=="getPromoPopupInfo" and result["popupMode"]=="Server":self.save()
                return result
            if cmd.lower() == "gettapjoyidandsecret":
                return {"status":"success", "tapjoyId":"offline", "tapjoySecret":"offline"}
            if cmd == "getPrimarySku":
                return {"primarySku":PRIMARY_POD_SKU,"sku":PRIMARY_POD_SKU}
            if cmd == "getNewsUrls":
                return {"community":URL+"/news/community/"}
            if cmd in ("getGameBadgesForUserAndApplication2","awardToUser2"):
                return self.badges(cmd,payload)
            if cmd=="getUnreadCount" and not self.realm:
                return {"unreadCount":0,"count":0}
            if cmd == "heartbeat":
                return {"serverTime":int(time.time()*1000)}
            if cmd == "getAsyncResults" and not self.realm:
                return {"results":[]}
            if cmd == "reconnect" and route == "rcpn":
                return {"status":"success"}
            if cmd in ("connect", "logEvent", "userLaunchedApp", "userConnectedNotification"):
                return {"status":"success"}
            logging.warning("Unapplied game command %s on %s", cmd, route)
            reason = "本机服务未执行此操作（" + cmd + "）"
            return {"success": False, "status": "error", "error": reason, "errors":[["base",reason]]}


class Discovery(BaseHTTPRequestHandler):
    def news_items(self):
        game=self.server.game
        with game.lock:
            return game.realm.news(now_ms()) if game.realm else []

    def log_message(self, *_):
        pass

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        logging.info("HTTP %s", path[:200])
        if path=="/promo-details":
            from html import escape
            query=parse_qs(urlsplit(self.path).query)
            title,contents,price=(escape(query.get(k,[""])[0][:2000]) for k in ("title","contents","price"))
            body=(f'<!doctype html><meta charset="utf-8"><h2>{title}</h2><p>{contents}</p><p>{price}</p>').encode()
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/local/"):
            if self.headers.get("Host") != f"{HOST}:{self.server.server_port}":
                self.send_error(403)
                return
            game=self.server.game
            if path=="/local/":
                body=(ROOT/"control.html").read_bytes()
                mime="text/html; charset=utf-8"
            elif path=="/local/control.js":
                body=(ROOT/"control.js").read_bytes()
                mime="text/javascript; charset=utf-8"
            elif path=="/local/realm.css":
                body=(ROOT/"realm.css").read_bytes()
                mime="text/css; charset=utf-8"
            elif path in ("/local/players","/local/operator.js"):
                file="operator.html" if path.endswith("players") else "operator.js"
                body=(ROOT/file).read_bytes()
                mime=("text/html" if file.endswith("html") else "text/javascript")+"; charset=utf-8"
            elif path=="/local/roster":
                with game.lock:
                    selector=parse_qs(urlsplit(self.path).query).get("player",[""])[0]
                    roster=game.realm.roster()
                    if selector and selector not in [p["id"] for p in roster]:
                        self.send_error(404);return
                    view={"players":roster,"selected":game.realm.inspect(selector or game.realm.home_id)}
                    view["publications"]=[dict(json.loads(r["data"]),id=r["id"]) for r in game.realm.db.execute("SELECT id,data FROM publications")]
                    body=json.dumps(view,ensure_ascii=False).encode()
                mime="application/json; charset=utf-8"
            elif path=="/local/health":
                body=json.dumps({"service":"bn-solo","version":3,"account":game.account.status(),
                    "desktopRelease":os.environ.get("Z2BN_RELEASE", ""),
                    "saveId":path_id(STATE),"clientId":path_id(ASSETS.parent)}).encode()
                mime="application/json"
            elif path=="/local/state":
                with game.lock:
                    view={} if game.account.locked else game.progress.services.catalog(now_ms())
                    if view and game.realm:
                        pid=game.profile["player_id"]
                        view["messages"]=game.realm.chat(pid,"guild" if game.realm.membership(pid) else "world")["messages"]
                        players=game.realm.roster()
                        target=parse_qs(urlsplit(self.path).query).get("publishFor",["all"])[0]
                        if target!="all" and not any(p["id"]==target for p in players):
                            self.send_error(404,"Unknown publication target")
                            return
                        view["publishTargets"]=players
                        view["calendarAudience"]=target
                        if target=="all":
                            view["calendar"]=game.realm.publication_calendar(view["localTime"])
                        else:
                            selected=game if target==pid else game.realm.player(target)
                            calendar=view if selected is game else selected.progress.services.catalog(view["localTime"])
                            shared={local_id:publication for publication,local_id in selected.profile.get("sharedPublications",{}).items()}
                            view["calendar"]={kind:[dict(row,publicationId=shared.get(row["id"])) for row in calendar[kind]]
                                              for kind in ("events","listings")}
                    body=json.dumps(dict(view,account=game.account.status()),ensure_ascii=False).encode()
                mime="application/json"
            else:
                self.send_error(404)
                return
        elif path.rstrip("/") == "/api/game_servers/available":
            game = self.server.game
            if game.account.locked and not game.account.uses_game_login:
                self.send_error(403,"Sign in to the local campaign first")
                return
            query = parse_qs(urlsplit(self.path).query)
            lookup = json.loads(query.get("customerLookupIds", ["{}"])[0])
            steam_id = str(lookup.get("steamid", ""))
            obj = {"game_server":{"uri":f"zp://{HOST}:{GAME_PORT}/", "name":"Local"},
                   "auth":{"method":"device", "device_id":game.profile["device_id"], "steam_id":steam_id,
                           "session":game.session, "status":"authenticated"},
                   "session":{"id":game.session, "expires":time.time()+86400, "created":time.time()},
                   "timestamp":int(time.time()*1000), "result":"success", "result_code":0}
            body, mime = json.dumps(obj).encode(), "application/json"
        elif path.rstrip("/") in ("", "/clientInstrumentation/report"):
            body, mime = b"{}", "application/json"
        elif path.startswith("/player-icons/"):
            name = path.removeprefix("/player-icons/")
            if name not in portrait_files():
                self.send_error(404)
                return
            body, mime = (PORTRAIT_DIR / name).read_bytes(), "image/png"
        elif path.startswith("/news/community/") and Path(path).name=="manifest.json":
            try:items=self.news_items()
            except (ValueError,OSError):
                self.send_error(503);return
            articles=[]
            for item in items:
                url=f"http://{HOST}:{self.server.server_port}/promo-details?"+urlencode({"title":item["title"],"contents":item["contents"],"price":""})
                articles.append({**item,"URL":url,"url":url})
            body,mime=json.dumps({"articles":articles},ensure_ascii=False).encode(),"application/json"
        elif Path(path).name == "manifest.json":
            body, mime = manifest_bytes(), "application/json"
        else:
            file = (ASSETS / path.lstrip("/")).resolve()
            if not file.is_file() and path.startswith("/en/"):
                file = (ASSETS / path[4:]).resolve()
            if not file.is_relative_to(ASSETS) or not file.is_file():
                self.send_error(404)
                return
            body = file.read_bytes()
            mime = {".json": "application/json", ".png": "image/png"}.get(file.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        if path.startswith("/local/"):
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Frame-Options","DENY")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path=urlsplit(self.path).path
        if path in ("/local/action","/local/account","/local/admin"):
            host=f"{HOST}:{self.server.server_port}"
            if (self.headers.get("Host")!=host or self.headers.get("Origin")!="http://"+host
                    or self.headers.get_content_type()!="application/json"):
                self.send_error(403)
                return
            try:
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=(8192 if path=="/local/account" else 131072):
                    raise ValueError("请求长度无效")
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError("请求格式无效")
                game=self.server.game
                with game.lock:
                    receipt=None
                    if path=="/local/admin":
                        receipt=game.realm.admin(data)
                    elif path=="/local/account":
                        game.update_account(data.get("action"),data.get("name"),data.get("password"))
                        game.save()
                    else:
                        if game.account.locked:
                            raise ValueError("请先登录本机账号")
                        request_id=str(uuid.UUID(data["requestId"]))
                        ledger=game.progress.services.state.setdefault("receipts",[])
                        if data.get("action") in ("nanopods","buyListing"):
                            receipt=game.progress.services.action(dict(data,requestId=request_id),now_ms())
                            game.save()
                        elif request_id not in ledger:
                            if data.get("action")=="chat" and game.realm:
                                game.realm.chat(game.profile["player_id"],"guild" if game.realm.membership(game.profile["player_id"]) else "world",data["message"])
                            else:game.progress.services.action(data,now_ms())
                            ledger.append(request_id)
                            del ledger[:-1000]
                            game.save()
                code,body=200,json.dumps({"ok":True,"success":True,"receipt":receipt}).encode()
            except (ValueError,KeyError,TypeError,AttributeError) as exc:
                code,body=400,json.dumps({"error":str(exc)},ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if urlsplit(self.path).path == "/api/game_servers/available":
            self.do_GET()
            return
        self.send_response(204 if urlsplit(self.path).path == "/clientInstrumentation/report" else 404)
        self.end_headers()


class GameChannel:
    def __init__(self):
        self.announced = set()
        self.visible_zones = set()
        self.world_map = None
        self.visited_npc = None
        self.recent = OrderedDict()
        self.previous_balance = None
        self.connection_id = str(uuid.uuid4())
        self.defense_login = None
        self.displayed_vault = None
        self.in_opening_battle = False
        self.serial = 0

    def exchange(self, game, message):
        frames = []
        refund = None
        extra_xp = 0
        data = json.dumps(message,separators=(",",":")).encode()
        cmd = message.get("cmd", "")
        logging.info("GAME %s", cmd)
        payload = message.get("data") or {}
        if any(word in cmd.lower() for word in ("mission", "entit", "structure", "build", "job", "train",
                    "collect", "transaction", "action", "battle", "expansion", "simulation", "project",
                    "syncstep", "taxes", "construction", "upgrade", "encounter", "combat", "turnin", "unit", "hauler", "heal", "payforprogress")):
            logging.info("GAME DATA %s %s", cmd, json.dumps(payload, ensure_ascii=True)[:5000])
        if (cmd in BATTLE_REQUESTS or cmd in SAVED_ACTION_REQUESTS or cmd in HEALING_REQUESTS
                or cmd in TRANSFORMATION_REQUESTS or cmd in SOCIAL_EVENT_ORDERS
                or cmd in ("beginSteamPurchase","purchaseUnit","createBNGuild","donateGoldToGuild","payForProgress","startCombatAgainstPlayer")):
            # A retry of this request on the same session reads its existing local order.
            session=message.get("ses")
            if not session or session=="0":
                session=self.connection_id
            req=message.get("req")
            if req not in (None, 0, "", "0"):
                item = (payload.get("productId") or payload.get("unitType") or payload.get("coopBossEventId")
                        or payload.get("entity") or payload.get("battleId") or payload.get("enemyId"))
                if cmd in SAVED_ACTION_REQUESTS or cmd in TRANSFORMATION_REQUESTS or cmd in SOCIAL_EVENT_ORDERS or cmd in ("collectHealedUnits","startCombatAgainstPlayer"):
                    item = json.dumps(payload, sort_keys=True, separators=(",",":"))
                order=uuid.uuid5(uuid.NAMESPACE_OID, f"{session}/{req}/{cmd}/{item}")
            else:
                order = (None if cmd in BATTLE_REQUESTS or cmd in SAVED_ACTION_REQUESTS or cmd in HEALING_REQUESTS
                         or cmd in TRANSFORMATION_REQUESTS else uuid.uuid4())
            payload={**payload,"_localOrder":str(order) if order else None}
        with game.lock:
            if cmd=="mysteryBoxPick":
                payload={**payload,"_displayedVault":self.displayed_vault}
            if game.account.locked:
                result = game.reply(cmd, payload, str(message.get("to", "")))
                if not game.account.locked:
                    self.previous_balance = game.profile["nanopods"]
                self.serial += 1
                req = message.get("req", 0)
                return [{"cmd":cmd, "req":req, "ack":req, "res":self.serial, "ses":message.get("ses",""),
                         "to":message.get("to",""), "data":result}]
            if self.previous_balance is None:
                self.previous_balance = game.profile["nanopods"]
            ready_before = set(game.progress.missions["finishedMissions"])
            was_in_battle = bool(game.profile.get("pve")) or self.in_opening_battle
            replayable = message.get("req") not in (None, 0, "", "0") and cmd.startswith(("start","advance","cancel","collect","hurry",
                "purchase","beginSteamPurchase","complete","create","turnIn","sendGuild","payForProgress","swap","assign",
                "moveBuilding","sell","toggle","updateSimulation","scheduleMission","syncStep","donate","tryJoin","leaveGuild","removeQueuedHealing",
                "reject","kick","promote","demote","changeGuild","setGuild","setIcon","setMessage","addFriend","inviteFriend","blockFriend","removeFriend"))
            if replayable and data in self.recent and cmd not in ("purchaseGold","purchaseRewardMultiplier"):
                result = self.recent[data]
            else:
                # 4.7.1 requests home when leaving the scripted battle, before starting LandSetup.
                result = game.reply(cmd, payload, str(message.get("to","")),
                                    returning_from_battle=self.in_opening_battle, world_map=self.world_map,
                                    visited_npc=self.visited_npc)
                if cmd=="guestLogin" and game.realm and result.get("uuid") and self.defense_login!=result["uuid"]:
                    game.realm.reset_defenses_on_login(result["uuid"])
                    self.defense_login=result["uuid"]
                if cmd == "removeQueuedHealing":
                    refund = result.pop("localHealRefund", None)
                if cmd == "collectJob":
                    extra_xp = result.pop("localExtraJobXP",0)
                if cmd == "startMission" and payload.get("missionId") == OPENING_BATTLE:
                    self.in_opening_battle = OPENING_BATTLE in game.progress.missions["activeMissions"]
                elif cmd == "retrieveMyLandPossiblyCompressed":
                    # Reopening mid-battle first restores the tutorial. The next home is its exit.
                    self.in_opening_battle = (game.profile["layout"] == "LandLayout_1"
                                              and OPENING_BATTLE in game.progress.missions["activeMissions"])
                if replayable:
                    self.recent[data] = deepcopy(result)
                    if len(self.recent)>128:
                        self.recent.popitem(last=False)
            result = deepcopy(result)
            if cmd=="currentEventData" and "bn-mystery-box" in str(message.get("to","")):
                event=secret_vault.active(game.progress.services,now_ms())
                self.displayed_vault=event["id"] if event and not result.get("hasEnded",True) else None
            campaign = game.progress.campaign
            if cmd == "getWorldMap":
                self.visited_npc = None
                region = payload.get("worldMapId") or "WORLD_MAP"
                self.world_map = region if campaign.can_open_map(region) else None
                self.visible_zones = {key for key in self.visible_zones if not key[0]}
                if self.world_map:
                    self.visible_zones.update((region,zid) for zid in result.get("encounters",{})
                                              if zid in campaign.zones(region))
            elif cmd in ("retrieveMyLandPossiblyCompressed","retrievePlayerLandPossiblyCompressed"):
                self.world_map = None
                self.visited_npc = None
                self.visible_zones = {key for key in self.visible_zones if not key[0]}
                if cmd == "retrievePlayerLandPossiblyCompressed" and result.get("u", {}).get("user", {}).get("type") == "npc":
                    self.visited_npc = str(payload["id"]).rsplit("/", 1)[-1]
                    self.visible_zones.update((self.visited_npc,zid) for zid in result["u"]["battle"]["zones"])
            zones_by_map = {"":game.progress.zones}
            if self.visited_npc:
                zones_by_map[self.visited_npc] = campaign.zones(self.visited_npc)
            if self.world_map and campaign.can_open_map(self.world_map):
                zones_by_map[self.world_map] = campaign.zones(self.world_map)
            current_zones = {(region,zid) for region,zones in zones_by_map.items() for zid in zones}
            added = {}
            if cmd in ("startMission", "heartbeat", "getAsyncResults"):
                added = {(region,zid):deepcopy(zones_by_map[region][zid])
                         for region,zid in current_zones-self.visible_zones}
            ready = deepcopy(game.progress.missions["finishedMissions"])
            ready_steps = {mid:list(game.progress.definitions[mid]["objectives"]) for mid in ready}
            in_battle = bool(game.profile.get("pve")) or self.in_opening_battle
        reply = {"req":message.get("req",0), "ses":message.get("ses",""), "cmd":cmd,
                 "to":message.get("to","")}
        self.serial += 1
        reply.update(ack=message.get("req", 0), res=self.serial, data=result)
        frames.append(reply)
        if extra_xp:
            self.serial += 1
            frames.append({"cmd":"bundleAwarded","ack":message.get("req",0),"res":self.serial,
                           "data":{"bundle":{"amount":{"money":0,"resources":{}},"units":{},"XP":extra_xp}}})
        if refund:
            amount = {"money":refund.get("money", 0), "resources":{k:n for k,n in refund.get("resources", {}).items() if n}}
            if amount["money"] or amount["resources"]:
                self.serial += 1
                frames.append({"cmd":"bundleAwarded", "ack":message.get("req",0), "res":self.serial,
                               "data":{"bundle":{"amount":amount,"units":{},"XP":0}}})
        if cmd == "retrieveMyLandPossiblyCompressed":
            self.visible_zones = current_zones
        if not in_battle and cmd in ("startMission", "heartbeat", "getAsyncResults"):
            for region,zid in sorted(added):
                self.serial += 1
                npc_land = region == self.visited_npc
                frames.append({"cmd": "npcOccupy" if npc_land else "raiderAttacked", "ack": message.get("req", 0),
                               "res": self.serial, "data": {"npcId" if npc_land else "worldMapId": region,
                                                           "zone": added[region,zid]}})
                self.visible_zones.add((region,zid))
        if not in_battle and cmd in ("heartbeat","getAsyncResults"):
            for region,zid in sorted(self.visible_zones - current_zones):
                self.serial += 1
                frames.append({"cmd": "battleAreaRemoved", "ack": message.get("req", 0),
                                 "res": self.serial, "data": {"id": zid, "worldMapId":region}})
            self.visible_zones.intersection_update(current_zones)
        newly_ready = set(ready) - ready_before
        if (not in_battle and cmd not in BATTLE_REQUESTS and
                (cmd in ("getAsyncResults", "heartbeat", "collectProject", "collectJob", "collectTaxes",
                         "collectConstructionWithMods", "createBuildingWithMods", "startProject2", "startJob")
                 or (newly_ready and not was_in_battle))):
            finished = set(ready)
            fresh = finished - self.announced
            if fresh:
                self.serial += 1
                frames.append({"cmd": "prereqsComplete", "ack": message.get("req", 0), "res": self.serial,
                    "data": {"missions": {mid: ready_steps[mid] for mid in fresh}}})
                self.serial += 1
                frames.append({"cmd": "missionsComplete", "ack": message.get("req", 0),
                                 "res": self.serial, "data": {"missions": {
                                     mid: ready[mid] for mid in fresh}}})
                logging.info("MISSION READY %s", sorted(fresh))
            self.announced = finished

        reconnected = cmd == "reconnect" and message.get("to") == "rcpn" and result.get("status") == "success"
        return frames+self.pushes(game, message.get("req", 0), force_balance=reconnected)

    def pushes(self,game,ack=None,*,force_balance=False):
        with game.lock:
            if game.account.locked:return []
            frames=[]
            balance=game.profile["nanopods"]
            if force_balance or (self.previous_balance is not None and self.previous_balance != balance):
                self.previous_balance=balance
                self.serial+=1
                frame={"cmd":"updateData","res":self.serial,"data":{"currencyBalances":{"GOLD":balance,"CASH":0}}}
                if ack is not None:frame["ack"]=ack
                frames.append(frame)
            if not game.realm:return frames
            for cmd,body in game.realm.arena.drain(game.profile["player_id"]):
                self.serial+=1
                frames.append({"cmd":cmd,"res":self.serial,"data":{**body,cmd:body}})
            return frames


class GameConnection(socketserver.StreamRequestHandler):
    rbufsize=0
    def handle(self):
        try:
            self.read_commands()
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            return

    def read_commands(self):
        channel = GameChannel()
        while True:
            if not select.select([self.connection],[],[],0.6)[0]:
                for frame in channel.pushes(self.server.game):self.send_frame(frame)
                continue
            header = self.read_exact(6)
            if len(header) != 6 or not header.isdigit():
                return
            length = int(header)
            data = self.read_exact(length)
            if len(data) != length:
                return
            message = json.loads(data)
            for frame in channel.exchange(self.server.game,message):
                self.send_frame(frame)

    def read_exact(self,n):
        result=bytearray()
        while len(result)<n:
            chunk=self.connection.recv(n-len(result))
            if not chunk:break
            result.extend(chunk)
        return bytes(result)

    def send_frame(self, frame):
        if "localBossCards" in frame.get("data",{}):
            data=dict(frame["data"])
            ids=project_cards(data.pop("localBossCards"),ASSETS)
            if "coopBossEventIds" in data:
                data["coopBossEventIds"]=[ids[e] for e in data["coopBossEventIds"] if e in ids]
            frame=dict(frame,data=data)
        encoded = json.dumps(frame, separators=(",", ":"), ensure_ascii=True).encode()
        self.wfile.write(f"{len(encoded):06}".encode() + encoded)


@contextmanager
def running(bind=HOST, realm_port=None, cert=None, key=None):
    from realm import Realm
    from realm_http import listener
    STATE.mkdir(exist_ok=True)
    logging.basicConfig(filename=STATE/"server.log", level=logging.INFO,
                        format="%(asctime)s %(message)s", encoding="utf-8")
    with ThreadingHTTPServer((HOST, HTTP_PORT), Discovery) as http, \
         socketserver.ThreadingTCPServer((HOST, GAME_PORT), GameConnection) as tcp:
        tcp.daemon_threads = True
        tcp.game = http.game = LocalGame(STATE)
        realm=Realm(tcp.game)
        try:
            with listener(realm,bind,HTTP_PORT+3 if realm_port is None else realm_port,cert,key) as players:
                realm.ports=(http.server_port,tcp.server_address[1],players.server_port)
                manifest_bytes()
                for service in (http,tcp,players):
                    threading.Thread(target=service.serve_forever,daemon=True).start()
                logging.info("READY %s %s community=%s:%s",HTTP_PORT,GAME_PORT,bind,players.server_port)
                try:yield realm
                finally:
                    for service in (players,tcp,http):service.shutdown()
        finally:
            with realm.lock:realm.db.close()


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser(description="Battle Nations 单机与共享服务器")
    parser.add_argument("--bind",default=HOST,help="玩家服务监听地址")
    parser.add_argument("--realm-port",type=int,default=17818)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    args=parser.parse_args()
    with running(args.bind,args.realm_port,args.cert,args.key):
        threading.Event().wait()
