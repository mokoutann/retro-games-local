"""Keep original combat tables and the small 4.7.1 activity menu separate."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock

NATIVE = "CoopBossEventConfig.json"
STOCK = "SoloCoopBossStock.json"
HISTORY = Path(__file__).with_name("historical-strikes")
TABLES = ("BattleConfig","BattleUnits","BattleAbilities","BattleEncounters","BSEncounters","StatusEffectsConfig","StatusEffectFamiliesConfig","AnimationPacks","NavalEncounters","Missions","Dialogs","NPCs","RewardTables","Compositions","JobInfo")
RANKED_MATCH_COUNTERS = {"FinishRandomPvP":"local_ranked_match_finished", "WinRandomPvP":"local_ranked_match_won"}

@lru_cache(maxsize=None)
def historical(name):
    return json.loads((HISTORY/(name+".json")).read_bytes())


def early_strike_armies(originals):
    result = {}
    for period in historical("early-strikes").values():
        for band in period["bands"]:
            for key, recipe in band["armies"].items():
                army = originals.get(recipe["source"])
                if army is None:
                    continue
                units = []
                for index, slot in enumerate(army["units"]):
                    unit = recipe["replace"].get(str(index), slot["unitId"])
                    if unit is not None:
                        units.append(slot if unit == slot["unitId"] else dict(slot, unitId=unit))
                units.extend(recipe.get("add", ()))
                # The silver wolf source introduces fire/ice and their battle maps in BS13.
                restored = {k:v for k,v in army.items() if k not in ("envStatEff","bgImage")}
                result[key] = dict(restored, units=units, name=period["name"])
    return result


def with_history(name, original):
    if name == "JobInfo":
        jobs = original["jobs"]
        streamers = jobs.get("mill_lumber_09", {})
        prereqs = streamers.get("prereq", {})
        for key, rule in prereqs.items():
            if rule.get("_t") == "ActiveMissionPrereqConfig" and rule.get("missionActive") and not rule.get("missionIds"):
                # The two-minute paper streamers are listed for A Job Well Done
                # at both lumber mills. The three-hour Skarborough recipe is separate.
                fixed = {**prereqs, key:dict(rule, missionIds=["p01_FINAL_111_CelebrateStuff"])}
                return dict(original, jobs={**jobs, "mill_lumber_09":dict(streamers, prereq=fixed)})
        return original
    if name == "BattleConfig":
        patch = historical(name)
        settings = original["settings"]
        metadata = settings["unitTagMetaData"] | patch["settings"]["unitTagMetaData"]
        return dict(original, tags=original["tags"] | patch["tags"],
                    settings=dict(settings, unitTagMetaData=metadata))
    if name == "Compositions":
        result = original | historical(name)
        # Keep custom depot additions while restoring the two 4.8 menu positions.
        for building, index, unit in (("comp_milUnit_barracks", 1, "s_unicorn_trooper"),
                                      ("comp_milUnit_vehiclefactory", 0, "veh_artillery_mech")):
            if building not in result:
                continue
            config = result[building]["componentConfigs"]
            projects = config["ProjectList"]
            jobs = projects["jobs"]
            if unit not in jobs:
                projects = dict(projects, jobs=jobs[:index] + [unit] + jobs[index:])
                result[building] = dict(result[building], componentConfigs=dict(config, ProjectList=projects))
        return result
    if name=="NPCs":
        # Some 4.7.1 depots declare an occupation zone without the optional flag.
        # Explicitly peaceful versions of a base can use the same zone type.
        return {key:dict(npc,isAttackable=True) if "isAttackable" not in npc and "occupy" in npc.get("zoneIds",()) else npc
                for key,npc in original.items()}
    if name=="Missions":
        missions=original | historical(name)
        # The four introductory upgrade objectives describe the first upgrade.
        # Windows compares the zero-based building rank with level minus one.
        for mid in ("p01_HEALING_UpgradeHospital", "p01_UPGRADE_010_Farm",
                    "p01_UPGRADE_020_ToolShop", "p01_UPGRADE_030_Hovel"):
            mission = missions.get(mid)
            if mission:
                objectives = dict(mission["objectives"])
                for key, item in objectives.items():
                    rule = item["prereq"]
                    if rule["_t"] == "BuildingLevelPrereqConfig" and rule.get("level") == 1:
                        objectives[key] = dict(item, prereq=dict(rule, level=2))
                missions[mid] = dict(mission, objectives=objectives)
        for mid,mission in missions.items():
            # These two stock Windows predicates are client-only. Bind their
            # displayed progress to the same persistent counter as the arena.
            for key, item in mission.get("objectives", {}).items():
                rule = item["prereq"]
                result = RANKED_MATCH_COUNTERS.get(rule["_t"].removesuffix("PrereqConfig"))
                if result:
                    adapted = dict(rule,_t="DefeatEncounterPrereqConfig",encounterId=result,count=1)
                    mission = dict(mission,objectives={**mission["objectives"],key:dict(item,prereq=adapted)})
                    missions[mid] = mission
            if mission.get("hideIcon"):
                continue
            hint=mission.get("description") or f"mis_{mid}_localhint"
            if not mission.get("description") or not mission.get("startScript",{}).get("scriptId"):
                # The native expanded row always offers replay and dereferences startScript.scriptId.
                # Original objective hints provide a spoken fallback for visible missions without an intro.
                start=mission.get("startScript",{})
                missions[mid]=dict(mission,description=hint,startScript=start if start.get("scriptId") else {"scriptId":hint})
        return missions
    if name=="AnimationPacks":
        packs=dict.fromkeys([*original["animationPacks"],"s_unicorn_trooper_RAW4444","s_sniper_elite_black_RAW4444",
                             "deco_asyncramsey_statue_RAW4444",*historical(name)["animationPacks"]])
        return dict(original,animationPacks=list(packs))
    if name=="BSEncounters":
        return dict(original,armies=original["armies"] | historical(name)["armies"])
    if name=="BattleEncounters":
        icon="bundle://veh_ign_turret_plasma_icon.png"
        armies=original["armies"] | historical(name)["armies"]
        armies.update(early_strike_armies(armies))
        return dict(original,armies={k:dict(v,icon=icon.replace(".png","@2x.png")) if v.get("icon")==icon else v
                                     for k,v in armies.items()})
    if name in ("NavalEncounters","RewardTables"):
        return {**original,**{k:original[k] | extra for k,extra in historical(name).items()}}
    if name=="BattleUnits":
        result=original | historical(name)
        for unit,fields in historical("unit-4.8-fields").items():
            if unit in result:
                changed={k:v for k,v in fields.items() if result[unit].get(k,[])!=v}
                if changed:
                    result[unit]=result[unit] | changed
        key="s_sandworm_player_baby"
        if result.get(key,{}).get("frontIdleAnimation")=="sandwormSM_front_idle":
            result[key]=dict(result[key],frontIdleAnimation="sandwormSm_front_idle")
        key = "veh_flametank_heavy"
        if result.get(key, {}).get("backIcon") == "veh_flametank_heavy_green_back":
            # Both heavy tanks use the same front portrait and the same green back idle clip.
            result[key] = dict(result[key], backIcon="veh_tank_heavy_green_back")
        # The level-55 raider's native atlas names only its front attack with a "1".
        key = "s_raider_boomboom_55"
        if key in result:
            weapons = result[key]["weapons"]
            fixed = {slot: dict(weapon, backattackAnimation="s_raider_boomboom_55_back_attack")
                     for slot, weapon in weapons.items()
                     if weapon.get("backattackAnimation") == "s_raider_boomboom_55_back_attack1"}
            if fixed:
                result[key] = dict(result[key], weapons=weapons | fixed)
        return result
    if name in TABLES:
        # A new save can adopt a depot already prepared by an older release.
        return original | historical(name)
    return original
BACKGROUNDS = {
    "boss_rebel@2x": "叛军统帅",
    "boss_raider": "进袭者",
    "boss_SW": "银狼部队",
    "Infected_BossStrike_illustration_1136x640": "感染者",
    "boss_animalRaider_1136x640": "进袭者与野兽",
    "boss_rebel_girl_pilot_1136x640": "叛军飞行员",
    "Boss_Strike7": "银狼突袭",
    "boss_rebel_tanks_1136x640": "叛军坦克",
    "Boss_Strike_mad_scientist_1136x640": "疯狂科学家",
    "RaiderBosses_BossStrike1136x640": "进袭者首领",
    "Navy_BossStrike1136x640": "海军舰队",
}
_lock = RLock()
_event = re.compile(r"([a-zA-Z0-9_]+)/([0-9a-f]{12})")
_alias = re.compile(r"([a-zA-Z0-9_]+)__local_([0-9a-f]{12})/\2")


def background_file(key):
    return key + ("@2x.png" if key == "Boss_Strike7" else ".png")


def canonical_id(value):
    match = _alias.fullmatch(value) if isinstance(value, str) else None
    return "/".join(match.groups()) if match else value


def encode(config):
    return json.dumps(config, separators=(",", ":")).encode("ascii")


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def sync_cached_asset(assets,name,data):
    # The Windows client may consult its old remoteData copy before assets.
    # Only update existing overrides of a file owned by the local installer.
    root=assets.parent/"Z2"/"cache"/"remoteData"
    for cache in (root/name,root/"_resumeCache"/name):
        if cache.is_file() and cache.read_bytes()!=data:
            atomic_write(cache,data)


@lru_cache(maxsize=6)
def _stock(path, modified):
    data = json.loads(path.read_bytes())
    templates = {k:v for k,v in data.items() if "__local_" not in k} | historical("templates")
    for key, period in historical("early-strikes").items():
        if key not in templates:
            continue
        template = templates[key]
        if all(row["encounterId"].startswith("boss0_event_raiders_")
               for row in template.get("globalEventEncounters", ())):
            rows = [{"encounterId":army, "minLevel":band["minLevel"], "maxLevel":band["maxLevel"]}
                    for band in period["bands"] for army in band["armies"]]
            templates[key] = dict(template, globalEventEncounters=rows)
    return templates


def stock_templates(assets):
    with _lock:
        path = Path(assets)/STOCK
        if not path.is_file():
            path = path.with_name(NATIVE)
        return _stock(path, path.stat().st_mtime_ns)


def menu_tiers(tiers):
    result = []
    for tier in tiers:
        row = {key:value for key,value in tier.items() if key != "encounters"}
        if row.get("rewardImage"):
            # Two historical BS10 image keys end in a stray period.
            row["rewardImage"] = row["rewardImage"].rstrip(".")
        result.append(row)
    return result


def project_cards(cards, assets):
    """Replace the native menu before sending its event IDs, including on expiry."""
    assets = Path(assets)
    path = assets/NATIVE
    with _lock:
        stock = stock_templates(assets)
        if not stock:
            if cards:
                raise ValueError("缺少原版首领突袭模板，请重新导入 4.7.1 资源。")
            return {}
        if not (assets/STOCK).is_file():
            original=json.loads(path.read_bytes())
            atomic_write(assets/STOCK, encode({k:v for k,v in original.items() if "__local_" not in k}))
        ids, visible = {}, {}
        for card in cards:
            match = _event.fullmatch(card["id"])
            if not match or match[1] not in stock:
                continue
            template = stock[match[1]]
            alias = match[1]+"__local_"+match[2]
            ui = dict(template["uiConfig"], eventTitle=card["name"])
            if card.get("background") in BACKGROUNDS:
                ui["menuBG"] = card["background"]
            # Keep donation, guild and wave metadata. Only the host chooses armies.
            row = {k:v for k,v in template.items() if k not in ("tierInfo","uiConfig","globalEventEncounters")}
            visible[alias] = dict(row, uiConfig=ui, tierInfo=menu_tiers(card["tiers"]))
            ids[card["id"]] = alias+"/"+match[2]
        data = encode(visible)
        if path.stat().st_size != len(data) or path.read_bytes() != data:
            atomic_write(path, data)
        sync_cached_asset(assets,NATIVE,data)
        return ids


def restore_stock(assets):
    """An older launcher can use the same game installation after a normal exit."""
    with _lock:
        backup = Path(assets)/STOCK
        if backup.is_file():
            atomic_write(backup.with_name(NATIVE), backup.read_bytes())
