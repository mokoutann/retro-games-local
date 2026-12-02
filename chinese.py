"""Install the bundled Simplified Chinese assets for the local English Steam slot."""
import hashlib
import json
import os
from pathlib import Path
import shutil
from boss_assets import HISTORY, TABLES, atomic_write, historical, sync_cached_asset, with_history
from client_paths import backup_directory, client_directory, state_directory


ALERT_ATLAS = {"ALERTS_RAW4444_0.z2raw","ALERTS_RAW4444_Metadata.json","ALERTS_RAW4444_Timeline.bin"}


def visual_resource(name):
    return name.lower().endswith((".png",".jpg",".jpeg",".z2raw","_metadata.json","_timeline.bin"))


def reconcile_visual_cache(assets, backup, overrides):
    """The original client can load its remote or resume copy ahead of the installed image."""
    manifest = json.loads((assets/"z2manifest.json").read_bytes())
    remote = assets.parent/"Z2"/"cache"/"remoteData"
    folders = (remote, remote/"_resumeCache")
    names = set(ALERT_ATLAS)
    for folder in folders:
        if folder.is_dir():
            names.update(f.name for f in folder.iterdir() if visual_resource(f.name) and f.is_file())
    unresolved = []
    for name in sorted(names):
        digest = overrides.get(name) or manifest.get(name, {}).get("sha")
        if not isinstance(digest,str) or len(digest)!=40 or any(c not in "0123456789abcdef" for c in digest):
            continue
        original = assets/name
        caches = [folder/name for folder in folders if (folder/name).is_file()]
        recovery = backup/digest
        good = None
        damaged = []
        for file in (original,*caches):
            data = file.read_bytes() if file.is_file() else None
            if data is not None and hashlib.sha1(data).hexdigest()==digest:
                good = data
            else:
                damaged.append((file,data))
        if good is None and recovery.is_file():
            data = recovery.read_bytes()
            if hashlib.sha1(data).hexdigest()==digest:
                good = data
        if good is None:
            unresolved.append(name)
            continue
        for file,old in damaged:
            # Preserve any independently customized primary before replacing it.
            if file == original and old is not None:
                backup.mkdir(parents=True,exist_ok=True)
                previous = backup/hashlib.sha1(old).hexdigest()
                if not previous.exists():
                    atomic_write(previous,old)
            atomic_write(file,good)
        if name in ALERT_ATLAS and not recovery.is_file():
            backup.mkdir(parents=True,exist_ok=True)
            atomic_write(recovery,good)
    if unresolved:
        print("本机没有与游戏清单一致的贴图副本，请从完整 4.7.1 depot 补回："+"、".join(unresolved))
    return unresolved


def center_unit_card(layout):
    bindings={r.get("toId"):r.get("name") for r in layout["connectionRecords"] if r.get("connectionType")==0}
    pending=list(layout["rootObjects"])
    while pending:
        children=pending.pop().get("children",[])
        pending.extend(children)
        card=next((c for c in children if c.get("imageResourceName")=="UnitTab.png"),None)
        icon=next((c for c in children if bindings.get(c["_xibObjectId"]) in ("unitIconImage","unitImage")),None)
        if card and icon:
            # Both 4.7.1 cards have the same painted tab and HP baseline.
            cx=card["frameOrigin"]["x"]+card["frameSize"]["x"]/2
            icon.update(frameOrigin={"x":cx-31,"y":24},frameSize={"x":62,"y":54},contentMode=1)


def barracks_labels(data, item):
    layout=json.loads(data)
    center_unit_card(layout)
    named={r.get("toId"):r.get("name") for r in layout["connectionRecords"] if r.get("connectionType")==0}
    nodes=list(layout["rootObjects"])
    while nodes:
        node=nodes.pop()
        nodes.extend(node.get("children", []))
        if node.get("_t")!="Z2Label":
            continue
        name=named.get(node.get("_xibObjectId"))
        if name not in {"unitNameLabel","buildTimeLabel","costLabel","timeLabel","unitCostTitleText","numUnitsLabel","populationLabel"}:
            continue
        node["font"]["size"]=max(12,node["font"]["size"])
        node["shadowColor"]={"a":0,"r":0,"g":0,"b":0}
        if item or name in {"buildTimeLabel","costLabel","timeLabel","numUnitsLabel","populationLabel"}:
            node["textColor"]={"a":1,"r":0.12,"g":0.13,"b":0.08}
        else:
            node["textColor"]={"a":1,"r":1,"g":1,"b":1}
    return json.dumps(layout,ensure_ascii=True,separators=(",",":")).encode("ascii")

def mission_speaker_label(data):
    layout=json.loads(data)
    nodes=list(layout["rootObjects"])
    while nodes:
        node=nodes.pop()
        nodes.extend(node.get("children",[]))
        roles={a.get("value") for a in node.get("ibExternalUserDefinedRuntimeAttributes",[]) if a.get("keyPath")=="sid"}
        if "MissionList_ItemExpanded_speakerContainingView" not in roles:
            continue
        node["clipsSubviews"]=1
        children=node["children"]
        label=next(c for c in children if any(a.get("value")=="MissionList_ItemExpanded_speakerNameLabel"
                   for a in c.get("ibExternalUserDefinedRuntimeAttributes",[])))
        # The portrait already supplies the nameplate. Older prepared depots
        # can have both an extra image and an opaque fill on the label itself.
        children[:] = [c for c in children if c.get("_xibObjectId") != "solo-speaker-plaque"]
        portrait = next(c for c in children if any(
            a.get("value") == "MissionList_ItemExpanded_speakerImageView"
            for a in c.get("ibExternalUserDefinedRuntimeAttributes", [])))
        left = portrait["frameOrigin"]["x"]
        width = portrait["frameSize"]["x"]
        x = max(0, left)
        label.update(frameOrigin={"x":x,"y":250},frameSize={"x":width-2*(x-left),"y":26},
                     autoresizingMask=12,textAlignment=1,opaqueForDevice=0,
                     backgroundColor={"a":0,"r":0,"g":0,"b":0})
        label["font"]["size"]=16
    return json.dumps(layout,separators=(",",":")).encode("ascii")

def enemy_caption(data):
    layout = json.loads(data)
    names = {r.get("toId"):r.get("name") for r in layout["connectionRecords"] if r.get("connectionType")==0}
    nodes = list(layout["rootObjects"])
    while nodes:
        node = nodes.pop()
        nodes.extend(node.get("children", []))
        roles = {r.get("value") for r in node.get("ibExternalUserDefinedRuntimeAttributes", [])
                 if r.get("keyPath") == "sid"}
        if names.get(node["_xibObjectId"]) == "enemyName" or "HUD_Enemy_nameLabel" in roles:
            node["textAlignment"] = 1
            node["frameOrigin"]["y"] = 1
            node["frameSize"]["y"] = round(layout["rootObjects"][0]["frameSize"]["y"] * 0.31)
    return json.dumps(layout,separators=(",",":")).encode("ascii")

def troop_information(data):
    layout=json.loads(data)
    root=layout["rootObjects"][0]
    # The desktop build loads the 480x320 phone panel. Keep the projector
    # and its grid at their native size; give the scrolling text the extra room.
    stock_size = root["frameSize"] == {"x":480,"y":320}
    if not stock_size and root["frameSize"] != {"x":544,"y":368}:
        return data
    center_unit_card(layout)
    nodes={}
    pending=[root]
    while pending:
        node=pending.pop()
        nodes[node["_xibObjectId"]]=node
        pending.extend(node["children"])
    def grow(ids,x=0,y=0):
        for key in ids.split():
            size=nodes[key]["frameSize"]
            size["x"]+=x
            size["y"]+=y
    def move(ids,x=0,y=0):
        for key in ids.split():
            origin=nodes[key]["frameOrigin"]
            origin["x"]+=x
            origin["y"]+=y
    if stock_size:
        grow("113 1 109 112 111",64,48)
        grow("103 257 46",64)
        move("53",64)
        move("257",y=48)
        grow("6 219",48,48)
        move("105",24,48)
        move("183 54 50",55)
        move("51 52",48)
        grow("51",16,40)
        move("52",y=45)
    # TopTab is 480x50 at logical resolution. Aspect-fit leaves 32 empty
    # points on either side of the enlarged panel, underneath the back button.
    nodes["103"]["contentMode"] = 0
    # Fit the caption, native textured bar, and sub-bar on separate rows.
    nodes["165"].update(frameOrigin={"x":26,"y":-3},frameSize={"x":119,"y":16})
    nodes["168"]["frameOrigin"]["y"] = 14
    nodes["236"].update(frameOrigin={"x":-1,"y":0},frameSize={"x":124,"y":13})
    nodes["259"]["frameOrigin"]["y"] = 30
    for key in ("168","260"):
        nodes[key].update(backgroundColor={"a":1,"r":0.29,"g":0.28,"b":0.22})
    return json.dumps(layout,separators=(",",":")).encode("ascii")


def resource_count_label(data):
    layout = json.loads(data)
    root = layout["rootObjects"][0]
    outlets = {r["name"]:r["toId"] for r in layout["connectionRecords"] if r["connectionType"] == 0}
    nodes = {n["_xibObjectId"]:n for n in root["children"]}
    label, icon = nodes[outlets["costLabel"]], nodes[outlets["iconView"]]
    left = icon["frameOrigin"]["x"] + icon["frameSize"]["x"] + 1
    label.update(frameOrigin={"x":left,"y":0}, frameSize={"x":root["frameSize"]["x"]-left,"y":root["frameSize"]["y"]},
                 textAlignment=0, adjustsFontSizeToFitWidth=1)
    label["font"]["size"] = 12
    return json.dumps(layout,separators=(",",":")).encode("ascii")


def install(commander=None, client=None):
    client = client or client_directory()
    assets = client/"assets"
    backup = backup_directory(client)/"original-language"
    backup.mkdir(parents=True, exist_ok=True)
    hashes = {}

    def replace(name, data):
        dst = assets/name
        if dst.exists() and not (backup/name).exists():
            shutil.copy2(dst,backup/name)
        digest = hashlib.sha1(data).hexdigest()
        if not dst.is_file() or hashlib.sha1(dst.read_bytes()).hexdigest()!=digest:
            temp = dst.with_suffix(".zh-tmp")
            temp.write_bytes(data)
            temp.replace(dst)
        sync_cached_asset(assets,name,data)
        hashes[name] = digest

    for source in assets.glob("*_zh-Hans.json"):
        name = source.name.replace("_zh-Hans","_en")
        if not (assets/name).is_file():
            continue
        original = backup/name if (backup/name).exists() else assets/name
        base=json.loads(original.read_text(encoding="utf-8-sig"))
        translated=json.loads(source.read_text(encoding="utf-8-sig"))
        base.update({k:v for k,v in translated.items() if v})
        if name=="BattleNations_en.json":
            # The 4.7.1 string lookup lowercases identifiers such as shortName.
            for key, value in historical("strings").items():
                if key != key.lower():
                    base.pop(key, None)
                base[key.lower()] = value
        if name=="BattleNations_en.json" and commander:
            # The Steam HUD uses this single caption even for a locally signed-in device.
            base["guest"]=commander.replace("%","％")
        # The original Windows resource reader expects ASCII JSON with Unicode escapes.
        replace(name,json.dumps(base,ensure_ascii=True,separators=(",",":")).encode("ascii"))
    for localized in assets.glob("*_zh-Hans*"):
        name=localized.name.replace("_zh-Hans","_en")
        if localized.suffix.lower() in (".png",".jpg") and (assets/name).exists():
            replace(name,localized.read_bytes())
    # Use locally installed Simplified Chinese UI faces, keeping their actual bold
    # weight. No Windows font data is included in the portable service package.
    system_fonts=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
    for dst in sorted(assets.glob("LiberationSans-*.ttf")):
        face=system_fonts/("msyhbd.ttc" if "Bold" in dst.name else "msyh.ttc")
        replace(dst.name,(face if face.is_file() else assets/"ukai.ttf").read_bytes())
    for filename in ("BarrackStructureContextMenu-xib.json","BarrackStructureContextMenuItem-xib.json"):
        original=backup/filename if (backup/filename).is_file() else assets/filename
        if original.is_file():
            replace(filename,barracks_labels(original.read_bytes(),"Item" in filename))
    filename="MissionList_ItemExpanded-xib.json"
    original=backup/filename if (backup/filename).is_file() else assets/filename
    if original.is_file():
        replace(filename,mission_speaker_label(original.read_bytes()))
    for filename in ("EnemyHUD-xib.json", "EnemyHUD~ipad-xib.json", "HUD_Enemy-xib.json"):
        original = backup/filename if (backup/filename).is_file() else assets/filename
        if original.is_file():
            replace(filename,enemy_caption(original.read_bytes()))
    for filename, edit in (("TroopInfoView_newStats-xib.json",troop_information),
                           ("ContextMenuItemResource-xib.json",resource_count_label)):
        original=backup/filename if (backup/filename).is_file() else assets/filename
        if original.is_file():
            replace(filename,edit(original.read_bytes()))
    for path in assets.glob("CoOpBossRewardPreviewView*xib.json"):
        original=backup/path.name if (backup/path.name).is_file() else path
        layout=json.loads(original.read_bytes())
        names={r.get("toId"):r.get("name") for r in layout["connectionRecords"] if r.get("connectionType")==0}
        scale=2 if "~ipad" in path.name else 1
        nodes=list(layout["rootObjects"])
        while nodes:
            node=nodes.pop()
            nodes.extend(node.get("children",[]))
            name=names.get(node.get("_xibObjectId"))
            if name in ("leftButton","rightButton"):
                node["frameOrigin"]={"x":(37 if name=="leftButton" else 144)*scale,"y":2*scale}
                node["frameSize"]={"x":22*scale,"y":27*scale}
        replace(path.name,json.dumps(layout,separators=(",",":")).encode("ascii"))
    for name in TABLES:
        filename=name+".json"
        source=backup/filename if (backup/filename).exists() else assets/filename
        if source.is_file():
            merged=with_history(name,json.loads(source.read_bytes()))
            replace(filename,json.dumps(merged,separators=(",",":")).encode("ascii"))
    for image in HISTORY.glob("*.png"):
        replace(image.name,image.read_bytes())
    for sound in HISTORY.glob("*.caf*"):
        replace(sound.name,sound.read_bytes())
    for dialog in HISTORY.glob("mis_*.json"):
        replace(dialog.name,dialog.read_bytes())
    for pack in historical("AnimationPacks")["animationPacks"]:
        for suffix in ("_Metadata.json","_Timeline.bin","_0.z2raw"):
            file=HISTORY/(pack+suffix)
            replace(file.name,file.read_bytes())
    backdrops=Path(__file__).with_name("boss-backgrounds")
    for image in backdrops.glob("*.png"):
        replace(image.name,image.read_bytes())
    manifest_name = "z2manifest.json"
    original_manifest = backup/manifest_name
    manifest = json.loads((original_manifest if original_manifest.exists() else assets/manifest_name).read_bytes())
    for name, digest in hashes.items():
        if name in manifest:
            manifest[name]["sha"] = digest
        elif (backdrops/name).is_file() or (HISTORY/name).is_file():
            manifest[name]={"sha":digest}
    replace(manifest_name,json.dumps(manifest,separators=(",",":")).encode("ascii"))
    index = state_directory()/"chinese-assets.json"
    temp=index.with_suffix(".tmp")
    temp.write_text(json.dumps(hashes,sort_keys=True),encoding="utf-8")
    temp.replace(index)
    reconcile_visual_cache(assets,backup_directory(client)/"visual-recovery",hashes)
    print(f"简体中文资源就绪，共 {len(hashes)} 个文件")


def prepare_commander(name):
    assets = client_directory()/"assets"
    guest=json.loads((assets/"BattleNations_zh-Hans.json").read_bytes())["guest"]
    desired=name.replace("%","％") if name else guest
    if json.loads((assets/"BattleNations_en.json").read_bytes()).get("guest")!=desired:
        install(name)
    else:
        index=state_directory()/"chinese-assets.json"
        published=json.loads(index.read_bytes()) if index.is_file() else {}
        root=assets.parent/"Z2"/"cache"/"remoteData"
        cached={p.name for folder in (root,root/"_resumeCache") if folder.is_dir() for p in folder.iterdir() if p.is_file()}
        for key in published.keys() & cached:
            if not visual_resource(key):
                sync_cached_asset(assets,key,(assets/key).read_bytes())
        reconcile_visual_cache(assets,backup_directory(assets.parent)/"visual-recovery",published)


if __name__=="__main__":
    install()
