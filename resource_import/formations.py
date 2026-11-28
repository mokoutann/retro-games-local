"""Read encounter formations from the player's archive and historical Wiki pages."""
import json
import re
from collections import defaultdict
from hashlib import sha256


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return sha256(data).hexdigest()


def native_army(army):
    return dict(army, units=[dict(unit, waveNumber=unit.get("waveNumber", 0)) for unit in army["units"]])


def wiki_waves(text):
    battles = re.split(r"(?im)^==\s*Battle\s+(\d+)\s*:\s*.+?\s*==\s*$", text)
    for number, body in zip(battles[1::2], battles[2::2]):
        lineup = []
        for wave, content in enumerate(re.findall(r"(?is)\{\{BattleMap\b(.*?)\}\}", body)):
            fields = {k.lower():v.strip() for k,v in re.findall(r"(?m)^\s*\|\s*(\w+)\s*=\s*([^\n|]*)",content)}
            for slot in range(1,16):
                alias = fields.get("enemy"+str(slot),"")
                if alias and alias.lower() not in ("none","empty"):
                    rank = re.search(r"(?i)(?:level|lv\.?)\s*(\d+)",fields.get("title"+str(slot),""))
                    lineup.append((slot-1, wave, alias, fields.get("link"+str(slot),""), int(rank[1]) if rank else 0))
        yield int(number), lineup


def wiki_name_key(alias, article, level, band):
    return "|".join(map(str,(alias,article,level,band)))


def wiki_digest(text):
    return sha256(text.replace("\r\n","\n").replace("\r","\n").rstrip("\n").encode()).hexdigest()


def restore_formations(spec, tables, pages):
    wanted = set(spec["native"].values())
    native = {}
    for table in tables:
        for army in table.get("armies",{}).values():
            if "units" in army:
                normalized = native_army(army)
                digest = fingerprint(normalized)
                if digest in wanted:
                    native[digest] = normalized
        if native.keys() >= wanted:
            break
    if wanted - native.keys():
        raise ValueError("需要包含 BS18 原编队的 Android 4.8.0 OBB。")
    armies = {key:native[digest] for key,digest in spec["native"].items()}
    readers = defaultdict(list)
    for name, read in pages:
        readers[name.split("__",1)[0].split(".",1)[0]].append(read)
    for page_id, page in spec["pages"].items():
        for read in readers[page_id]:
            text = read().decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n")
            if wiki_digest(text) == page["sha256"]:
                break
        else:
            raise ValueError(f'缺少 Wiki 原始页面或版本不符：{page["title"]}，修订 {page["revision"]}。请运行 py -3 resource_import/fetch_wiki.py。')
        for number,slots in wiki_waves(text):
            key = page["prefix"]+str(number)
            if key not in spec["metadataByArmy"]:
                continue
            units=[]
            for grid,wave,alias,article,level in slots:
                lookup=wiki_name_key(alias,article,level,page["maxLevel"])
                unit=spec["unitAliases"].get(lookup,alias)
                units.append(dict(gridId=grid,unitId=unit,waveNumber=wave))
            armies[key]=dict(spec["metadata"][spec["metadataByArmy"][key]],units=units)
    return {"armies":armies}
