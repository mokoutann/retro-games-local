"""Compile searchable panel labels from the client's Simplified Chinese stock assets."""
import json,re
from pathlib import Path
from collections import defaultdict
from client_paths import client_directory
from boss_assets import stock_templates, historical

a=globals().get("assets") or client_directory()/"assets"
def asset(name):return json.loads((a/(name+".json")).read_bytes())
names={}
for book in ("BattleNations","Extra","Delta"):
    names.update({k.lower():v for k,v in asset(book+"_zh-Hans").items()})
names.update({k.lower():v for k,v in historical("strings").items()})
def zh(key):return names.get(str(key).lower(),"")
def tags(x):
    if isinstance(x,dict):
        if x.get("_t")=="ActiveTagPrereqConfig":yield from x.get("tags",[])
        for v in x.values():yield from tags(v)
    if isinstance(x,list):
        for v in x:yield from tags(v)

out={}; examples=defaultdict(list)
for d in asset("Missions").values():
    title=zh(d.get("title"))
    if title:
        for tag in tags(d):
            if title not in examples[tag]:examples[tag].append(title)
for k,u in asset("BattleUnits").items():
    title=zh(u.get("name"))
    if title:
        out[k]=title
        for tag in tags(u):
            if title not in examples[tag]:examples[tag].append(title)
group={"arenachallenge":"竞技场挑战","infected":"感染者","zombie_invasion":"感染者入侵",
       "raider_animals":"进袭者与野兽","raideranimals":"进袭者与野兽","raider_invasion":"进袭者入侵",
       "rebelair_invasion":"叛军空袭","rebel_invasion":"叛军入侵","animal":"野兽出没",
       "bigfootinvasion":"大脚怪入侵","frontier":"边境遭遇"}
for k,t in asset("BattleEncounters")["tables"].items():
    if not k.startswith("event"):continue
    family=next((v for s,v in group.items() if s in k.lower()),"入侵")
    lv=re.search(r"(\d+)(?:-|_to_)(\d+)",k)
    label=family+(" · "+lv[1]+"–"+lv[2]+" 级" if lv else "")
    out[k]=label+(" · 快速刷新" if k.endswith("_FAST") else " · 含首领" if k.endswith("_with_boss") else "")
    for tag in tags(t):
        if family not in examples[tag]:examples[tag].append(family)
for k,b in stock_templates(a).items():
    if "__local_" in k:continue
    label=zh(b.get("uiConfig",{}).get("eventTitle"))
    test=any(x in k.lower() for x in ("_qa","test"))
    idx=re.match(r"boss(\d+)",k)
    title=label or ("首领突袭" if idx else "首领突袭测试模板")
    out[k]=title+(" · 第 "+idx[1]+" 期" if idx else "")+("（测试）" if test and idx else "")
for tag,titles in examples.items():
    out[tag]=" / ".join(titles[:2])
for i,s in enumerate(("one","two","three","four","five"),1):out["promo_login_day"+s]=f"第 {i} 天登录奖励"
out.update(promo_invasion_zombie14="感染者入侵",promo_invasion_zombies_month="感染者活动月",
           promo_arborday_mis="植树节 · 护林行动",promo_TEST="测试活动",promo_LEVELCAP="等级上限活动",
           promo_aclogin_reward="登录奖励",promo_ac2_pvpenergy="竞技场能量",tf2_promo_tag="军团要塞 2 联动",
           gym_promo="训练馆活动",mis_DefeatCrazyBlades_fix="击败狂刃任务修正",promo_invasion_raiders="进袭者入侵（第一组）",
           promo_invasion_raiders_2="进袭者入侵（第二组）",promo_invasion_rebel="叛军入侵",promo_invasion_silverwolf="银狼入侵",
           promo_xmas2014="2014 年圣诞节",s_sniper_elite_black="精英狙击手（黑）",s_sniper_elite_white="精英狙击手（白）",
           s_sniper_elite_yellow="精英狙击手（黄）",veh_artillery_mech="炮兵机甲",veh_flametank_heavy="重型火焰坦克")
(a/"SoloActivityNames.json").write_text(json.dumps(out,ensure_ascii=False,separators=(",",":")),encoding="utf8")
