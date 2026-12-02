"""Local economy, chat and operator-published PvE events."""
import random
import uuid
from boss_assets import BACKGROUNDS, background_file, historical, menu_tiers
from event_matches import EventMatches, family

# Historical Z2 sizes, including the retired vial. All packs are local grants.
NANOPOD_PACKS = {
    f"local.battlenations.pods{count}": (count, "nanopod_" + icon)
    for count, icon in ((20, "vial"), (40, "bucket"), (110, "trunk"), (230, "barrel"),
                        (500, "supplycrate"), (1300, "shippingcontainer"), (2800, "barge"))
}
# A client can still have an old offer on screen during a server update.
NANOPOD_AMOUNTS = {sku: item[0] for sku, item in NANOPOD_PACKS.items()}
NANOPOD_AMOUNTS.update({"local.battlenations.pods25": 25, "local.battlenations.pods100": 100})
PRIMARY_POD_SKU = "local.battlenations.pods40"
OFFER_PREFIX="local.battlenations.special."
SHOP_TEMPLATES = {
    "gift": {"field_supply": {"name":"前线补给礼包","money":2500,"resource":"wood","quantity":50},
             "training": {"name":"步兵增援礼包","unit":"s_trooper","unitCount":2},
             **historical("shop-gifts")},
    "unit": {"shock": {"name":"限时招募 · 冲击步兵","unit":"s_shock","unitCount":1,"price":20},
             "bs18_hover":{"name":"反重力坦克","unit":"veh_hovertank","unitCount":1,"price":75},
             "bs19_nt1":{"name":"NT-1 机械坦克","unit":"veh_tank_mech","unitCount":1,"price":70}},
    "sale": {"reserve": {"name":"军需补给促销","money":5000,"price":10,"original":25}},
}


def bounded(value, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"数值须在 {low} 至 {high} 之间")
    return value


def stock_tags(value):
    if isinstance(value,dict):
        if value.get("_t")=="ActiveTagPrereqConfig":
            yield from value.get("tags",[])
        for child in value.values():
            if isinstance(child,(list,dict)):
                yield from stock_tags(child)
    elif isinstance(value,list):
        for child in value:
            yield from stock_tags(child)


class LocalServices:
    def __init__(self, progress, asset):
        self.g = progress
        self.p = progress.profile
        self.state = self.p.setdefault("services", {})
        self.events = self.state.setdefault("events", {})
        self.listings = self.state.setdefault("listings", {})
        for index,item in enumerate(self.listings.values(),1):
            item.setdefault("nativeSlot",index)
        self.messages = self.state.setdefault("chat", [])
        self.boosts = self.state.setdefault("boosts", {})
        self.offers = asset("RewardMultiplierOffers")["rewardMultipliers"]
        self.gold = {item["identifier"]:item for item in asset("PurchaseGoldConfig")["goldProducts"]}
        self.bosses = {k:v for k,v in asset("CoopBossEventConfig").items() if "__local_" not in k}
        translations = {key.lower():value for key,value in (asset("BattleNations_zh-Hans") | historical("strings")).items()}
        self.unit_names = {k:translations.get(v.get("name","").lower(),k) for k,v in progress.troops.items()
                           if v.get("side")=="Player" and v.get("stats") and v.get("weapons")}
        self.stock_tags=sorted({tag for source in (progress.definitions,progress.campaign.tables,
            progress.troops,progress.jobs,progress.compositions) for tag in stock_tags(source)})
        # Early saves omit zero balances for late resources such as plasma.
        self.resources=set(asset("WealthManagerConfig")["resourceTypeOrder"])-{"currency","z2points","XP","money","time"}
        self.labels = {k:translations.get(v.get("uiConfig",{}).get("eventTitle","").lower(),k) for k,v in self.bosses.items()}
        self.labels.update({k:translations.get(k) or translations.get(k+"_name",k) for k in self.resources})
        self.strike_armies = asset("BSEncounters")["armies"]
        progress.encounters.update(self.strike_armies)
        self.matches=EventMatches(progress)
        self.invasion_configs=asset("InvasionEventConfig")
        self.guild_configs=asset("MiniGVGConfig")
        self.competitions={**self.invasion_configs,**self.guild_configs}
        self.labels.update(secretVault1="第一期秘密金库",config_dec2014="2014 年 12 月公会战",config_march2015="2015 年 3 月公会战")
        self.invasion_tags = self.invasion_tags_by_family()

    def invasion_tags_by_family(self):
        # Fast invasion tables often name the mission that enables them
        # instead of listing a tag. Earlier missions explicitly request some
        # of those same tables and have their own historical event tag.
        requested, result = {}, {}
        for mission in self.g.definitions.values():
            for effect in mission.get("serverEffects", ()):
                key = effect.get("encounterTable", "")
                if effect["_t"] == "SpawnEncountersEffect" and key.startswith("event_"):
                    tags = requested.setdefault(family(key), set())
                    for group in ("startRules", "persistenceRules"):
                        tags.update(stock_tags(mission.get(group, {})))
        for group, keys in self.matches.families.items():
            linked = set()
            direct = {}
            for key in keys:
                floor = self.matches.limits[key][0]
                for rule in self.g.campaign.tables[key].get("prereqs", {}).values():
                    for tag in stock_tags(rule):
                        direct[tag] = min(direct.get(tag, floor), floor)
                    if rule["_t"] != "ActiveMissionPrereqConfig" or not rule.get("missionActive", True) or rule.get("inverse"):
                        continue
                    for mid in rule["missionIds"]:
                        mission = self.g.definitions.get(mid, {})
                        for name in ("startRules", "persistenceRules"):
                            linked.update(stock_tags(mission.get(name, {})))
            floor = min(self.matches.limits[k][0] for k in keys)
            result[group] = direct or dict.fromkeys(requested.get(group) or linked, floor)
        return result

    def multiplier(self, name, stamp):
        return max([100]+[v["multipliers"].get(name,100) for v in self.active_boosts(stamp)])

    def active_boosts(self, stamp):
        rows=[v for v in self.boosts.values() if v["expiresAt"]>stamp]
        for e in self.events.values():
            if e["kind"]=="multiplier" and self.active(e,stamp):
                offer=self.offers[e["template"]]
                rows.append({"id":"RewardMultiplierOffers."+e["template"],"exclusionId":offer.get("exclusionId",e["template"]),
                             "expiresAt":e["end"],"multipliers":offer["multipliers"]})
        return rows

    def buy_boost(self, identifier, stamp):
        name = identifier.split(".")[-1]
        offer = self.offers.get(name)
        if not offer:
            raise ValueError("找不到这个 Boost")
        group = offer.get("exclusionId",name)
        if group in self.boosts and self.boosts[group]["expiresAt"]>stamp:
            raise ValueError("同类 Boost 仍在生效")
        if not self.g.spend(offer["cost"]):
            raise ValueError("余额不足")
        self.boosts[group] = {"id":"RewardMultiplierOffers."+name, "exclusionId":group,
            "expiresAt":stamp+1000*offer["lengthInSeconds"],"multipliers":offer["multipliers"]}

    def say(self, message, author, stamp):
        if not isinstance(message,str) or not message.strip() or len(message)>500:
            raise ValueError("消息长度须为 1 至 500 字")
        mid = self.state.get("lastChatId",0)+1
        self.state["lastChatId"] = mid
        self.messages.append({"id":mid,"username":author,"message":message.strip(),"playerId":self.p["player_id"],
                              "timestamp":stamp,"chatType":0})
        del self.messages[:-500]

    def chat_feed(self, cursor):
        items = [m for m in self.messages if m["id"]>int(cursor or 0)]
        return {"lastShownMessageId":self.state.get("lastChatId",0),"messages":items}

    def guild(self):
        member = {"playerId":self.p["player_id"],"uuid":self.p["player_id"],"username":self.p.get("account",{}).get("name","LocalPlayer"),
                  "role":1,"playerLevel":self.g.player["experience"]["level"],"iconUrl":""}
        info = {"guildId":"1","name":"Local Outpost","tag":"SOLO","guildLevel":1,"message":"",
                "desc":"Local campaign","maxMemberCount":1,"isFull":True,"isOpen":False,"members":[member],"joinRequests":[]}
        return {"hasGuild":True, "playerGuild":{"guildInfo":[info],"pendingJoinRequest":[],"invites":[],
                "chatFullScreenUpdateRate":5,"chatOffScreenUpdateRate":30},"gameGuild":{"guildId":"1","guildLevel":1}}

    def products(self, url, stamp, *, include_listings=True):
        products=[]
        active_slots=set()
        for sku,(quantity,icon) in NANOPOD_PACKS.items():
            title=f"{quantity} 个能量球"
            products.append({"identifier":sku,"shortIdentifier":title,"productId":sku,
                "type":"GOLD","currencyType":"GOLD","name":title,"localizedName":title,"quantity":quantity,
                "localizedDescription":"本机补给","originalQuantity":quantity,
                "visibleInCatalog":True,"price":"免费","cost":0,"imageUrl":url+"/"+icon+".png"})
        for sku,item in (self.listings.items() if include_listings else ()):
            if not self.active(item,stamp):
                continue
            available=self.available(item,stamp)
            unit=next(iter(item["rewards"].get("units",{})),None)
            image=self.g.troops[unit].get("icon","").removeprefix("bundle://") if unit else "nanopod_trunk.png"
            if unit and not image.endswith(".png"):
                image+="@2x.png"
            wire=OFFER_PREFIX+str(item["nativeSlot"])
            active_slots.add(item["nativeSlot"])
            products.append({"identifier":wire,"shortIdentifier":item["name"],"productId":wire,
                "type":"GOLD","currencyType":"GOLD","name":item["name"],"localizedName":item["name"],
                "quantity":1,"originalQuantity":1,"localizedDescription":self.contents(item),
                "visibleInCatalog":available,"price":self.list_price(item) if available else "已领完","cost":0,
                "imageUrl":url+"/"+image})
        # The Windows client only creates product objects at login. A later refresh
        # can reveal an existing ID, but ignores an unknown one. Reserve unused
        # IDs for live publications. Never recycle a slot for another reward.
        last=max((v["nativeSlot"] for v in self.listings.values()),default=0) if include_listings else 0
        for index in range(1,last+65):
            if index in active_slots:continue
            wire=OFFER_PREFIX+str(index)
            products.append({"identifier":wire,"productId":wire,"shortIdentifier":"","type":"GOLD",
                "currencyType":"GOLD","name":"","localizedName":"","quantity":1,"originalQuantity":1,
                "visibleInCatalog":False,"localizedDescription":"","imageUrl":url+"/nanopod_trunk.png","price":"—","cost":0})
        return {'products':products,'productsWithBundles':[],'displayOffers':False,'shouldAdvertise':False,
                'description':'本机补给','receiptUrl':url+'/local/orders','receipturl':url+'/local/orders'}

    def store_promos(self, stamp):
        overrides, bundles = {}, []
        for item in sorted(self.listings.values(),key=lambda i:i["nativeSlot"]):
            if not self.available(item,stamp):continue
            wire=OFFER_PREFIX+str(item["nativeSlot"])
            unit=next(iter(item["rewards"].get("units",{})),None)
            image=(self.g.troops[unit].get("icon") or "nanopod_trunk.png").removeprefix("bundle://") if unit else "nanopod_trunk.png"
            if not image.endswith(".png"):image+="@2x.png"
            title,contents,price=item["name"],self.contents(item),self.list_price(item)
            overrides[wire]={"uniqueId":wire,"localizedName":title,"localizedDescription":contents,
                             "mainImageName":image,"reward":contents,"purchaseButtonText":price,
                             "impactBannerTitle":title,"impactBannerEndTime":item["end"],"promoBannerTitle":title}
            bundles.append({"uniqueId":wire,"localizedName":title,"purchaseButtonText":price,
                    "impactBannerTitle":title,"impactBannerEndTime":item["end"],"topIconName":image,"midIconName":image,
                    "contentGroupTop":{"text":title,"imageName":image},"contentGroupMid":{"text":contents,"imageName":image},
                    "contentGroupBot":{"text":price,"imageName":"resource_currency.png"}})
        return {"overrideMap":overrides,"storeSpecialBundle":bundles}

    def promo_popup(self, product, url, stamp):
        from urllib.parse import urlencode
        choices=[v for v in self.listings.values() if self.available(v,stamp) and
                 (product is None or product in (v["id"],OFFER_PREFIX+str(v["nativeSlot"])))]
        seen=self.state.get("shownPromos",[])
        if product is None:choices=[i for i in choices if i["id"] not in seen]
        if not choices:return {"popupMode":"None","dialogParams":{}}
        item=max(choices,key=lambda x:(x["start"],x["nativeSlot"]))
        if product is None:self.state.setdefault("shownPromos",[]).append(item["id"])
        return {"popupMode":"Server","dialogParams":{"title":item["name"],"promoName":item["name"],
            "promoId":item["id"],"promoEndTime":item["end"],"advertisedProductId":OFFER_PREFIX+str(item["nativeSlot"]),
            "leftButtonLabel":"关闭","leftButtonAction":"","rightButtonLabel":"确定","rightButtonAction":"",
            "htmlUrl":url+"/promo-details?"+urlencode({"title":item["name"],"contents":self.contents(item),"price":self.list_price(item)})}}

    def available(self, item, stamp):
        within_quota = item["limit"] == 0 or item["bought"] < item["limit"]
        return self.active(item,stamp) and self.eligible_level(item) and within_quota

    def eligible_level(self,item):
        level=self.g.player["experience"]["level"]
        return item.get("minLevel",1)<=level<=item.get("maxLevel",1000)

    @staticmethod
    def list_price(item):
        return f'{item["price"]} 能量球' if item["price"] else "免费"

    def contents(self, item):
        reward=item["rewards"]
        amount=reward["amount"]
        parts=[f"{n} {label}" for n,label in ((amount.get("money"),"金币"),(amount.get("currency"),"能量球"),
               (reward.get("XP"),"经验")) if n]
        parts.extend(f"{n} {self.labels.get(k,k)}" for k,n in amount.get("resources",{}).items() if n)
        parts.extend(f"{self.unit_names[k]} × {n}" for k,n in reward.get("units",{}).items())
        return "、".join(parts)

    def buy_listing(self, sku, order_id, stamp):
        if isinstance(sku,str) and sku.startswith(OFFER_PREFIX):
            sku=next((k for k,v in self.listings.items() if OFFER_PREFIX+str(v["nativeSlot"])==sku),sku)
        orders=self.state.setdefault("listingOrders",{})
        if order_id in orders:
            if orders[order_id]["productId"]!=sku:
                raise ValueError("订单已用于另一件商品")
            return orders[order_id]
        item=self.listings.get(sku)
        if not item or not self.available(item,stamp):
            raise ValueError("商品未开放、等级不符或已达限购次数")
        if not self.g.spend({"currency":item["price"]}):
            raise ValueError("能量球不足")
        self.g.grant(item["rewards"])
        item["bought"]+=1
        orders[order_id]={"orderId":order_id,"productId":sku,"paidAt":stamp,"success":True}
        return orders[order_id]

    def active(self, event, stamp):
        return event["start"]<=stamp<event["end"] and not event.get("closed")

    def tags(self, stamp):
        by_tag = {}
        for event in self.events.values():
            if not self.active(event, stamp):
                continue
            if event["kind"] == "tag":
                levels = {event["template"]:1}
            elif event["kind"] in ("infected","invasion"):
                levels = self.invasion_tags.get(family(event["template"]), {})
            else:
                continue
            # The native client compares the array length before and after
            # removing requested tags. Duplicate active tags fail that check.
            for tag, minimum in levels.items():
                if self.g.player["experience"]["level"] < minimum:
                    continue
                window = (event["end"], -minimum)
                if tag not in by_tag or window > by_tag[tag]:
                    by_tag[tag] = window
        return {"activeTags":[{"tags":[tag], "minLevel":-minimum, "expiresAt":end}
                              for tag, (end, minimum) in sorted(by_tag.items())]}

    def managed_tables(self, stamp):
        return {key for e in self.events.values() if e["kind"] in ("invasion","infected") and self.active(e,stamp)
                for key in self.matches.families.get(family(e["template"]),())}

    def catalog(self, stamp):
        bosses=sorted((k for k,v in self.bosses.items() if k.startswith("boss") and not k.endswith("_QA")
                       and v.get("uiConfig") and v.get("tierInfo")),key=lambda k:int(k.split("_",1)[0][4:]) or 1000)
        events = []
        for event in reversed(list(self.events.values())):
            row = dict(event, active=self.active(event, stamp))
            if event["kind"]=="boss":
                status=self.boss_status(event,stamp)
                row["claimable"]=[r["tier"]+r["prestigeLevel"] for r in status["collectibleRewards"] if not r["isCollected"]]
                row["stage"]=status["currentTier"]+1+(status["prestigeCompletions"]+1 if status["isPrestigeTier"] else 0)
                row["target"]=status["pointCompletionThreshold"]
            events.append(row)
        return {"player":self.g.player["experience"], "wallet":{"nanopods":self.p["nanopods"],
                "money":self.g.player["resources"]["wealth"]["money"]},
                "units":sum(self.g.units.values()), "messages":self.messages[-60:],
                "events":events,"listings":[dict(v,active=self.active(v,stamp),eligible=self.eligible_level(v),available=self.available(v,stamp),
                    contents=self.contents(v)) for v in reversed(list(self.listings.values()))],
                "unitNames":self.unit_names,"stockTags":self.stock_tags,
                "invasionTables":sorted(self.matches.families),
                "guildCompetitions":[k for k in self.guild_configs if k!="config_test"],
                "invasionCompetitions":[k for k in self.invasion_configs if k!="invasionTest"],
                "boosts":self.active_boosts(stamp),
                "offers":{k:{"cost":v["cost"],"seconds":v["lengthInSeconds"],"effects":v["multipliers"]} for k,v in self.offers.items()},
                "gold":self.gold, "bosses":bosses,"shopTemplates":SHOP_TEMPLATES,
                "bossBackgrounds":{k:{"name":v,"file":background_file(k)} for k,v in BACKGROUNDS.items()},
                "bossDefaultBackgrounds":{k:self.bosses[k]["uiConfig"]["menuBG"] for k in bosses},
                "bossTiers":{k:[{"points":t["requiredCompletionPoints"],"rewards":t["rewards"]}
                                for t in self.bosses[k]["tierInfo"]] for k in bosses},
                "invasions":sorted(k for k in self.matches.families if "infected" in k or "zombie" in k),
                "resources":sorted(self.resources),
                "labels":{**self.labels,**self.matches.labels()},"localTime":stamp}

    def checkout(self, order_id, amount, stamp):
        quantity = bounded(amount,1,100000)
        orders = self.state.setdefault("orders",{})
        if order_id in orders:
            if orders[order_id]["amount"]!=quantity:
                raise ValueError("此订单号已用于另一笔金额")
            return orders[order_id]
        self.g.wallet({"currency":quantity})
        orders[order_id]={"orderId":order_id,"amount":quantity,"success":True,"paidAt":stamp,
                          "balanceAfter":self.p["nanopods"]}
        return orders[order_id]

    def publish(self, data, stamp):
        template = data.get("template")
        kind = data.get("kind")
        if kind in SHOP_TEMPLATES and data.get("shopTemplate"):
            preset=SHOP_TEMPLATES[kind].get(data["shopTemplate"])
            if not preset:raise ValueError("未知商店模板")
            data={**preset,**data}
        name = (data.get("name") or self.labels.get(template) or template or "").strip()
        if not name or len(name)>80:
            raise ValueError("活动名称须为 1 至 80 字")
        start = bounded(data.get("start",stamp),0,4102444800000)
        duration = bounded(data.get("minutes",1440),1,525600)*60000
        if start+duration<=stamp:
            raise ValueError("活动结束时间已经过去")
        reward = {k:bounded(data.get(k,0),0,10000000) for k in ("money","currency","xp")}
        stock = data.get("resource")
        if stock and stock not in self.resources:
            raise ValueError("未知资源")
        bundle={"XP":reward["xp"],"amount":{"money":reward["money"],"currency":reward["currency"],
                "resources":{stock:bounded(data.get("quantity",0),0,10000000)} if stock else {}}}
        if kind in ("gift","unit","sale"):
            unit=data.get("unit")
            min_level=bounded(data.get("minLevel",1),1,1000)
            max_level=bounded(data.get("maxLevel",1000),min_level,1000)
            for field,allowed,contents,limit in (
                ("resources",self.resources,bundle["amount"]["resources"],10000000),
                ("units",self.unit_names,bundle.setdefault("units",{}),1000)):
                extra=data.get(field,{})
                if not isinstance(extra,dict) or any(k not in allowed for k in extra):
                    raise ValueError("礼包中有无效资源或单位")
                for key,number in extra.items():
                    if number:=bounded(number,0,limit):
                        contents[key]=number
            if unit:
                if unit not in self.unit_names:
                    raise ValueError("请选择可用的玩家单位")
                bundle["units"][unit]=bounded(data.get("unitCount",1),1,1000)
            if kind=="unit" and not bundle["units"]:
                raise ValueError("限时单位需要选择部队")
            price=bounded(data.get("price",0),0,1000000)
            original=bounded(data.get("original",price),0,1000000)
            if kind=="sale" and original<=price:
                raise ValueError("促销原价须高于活动价")
            sku="local.battlenations.offer."+uuid.uuid4().hex
            listing={"id":sku,"kind":kind,"name":name,"start":start,"end":start+duration,"price":price,
                     "nativeSlot":1+max((v["nativeSlot"] for v in self.listings.values()),default=0),
                     "original":original if kind=="sale" else price,"rewards":bundle,"bought":0,
                     "minLevel":min_level,"maxLevel":max_level,
                     "limit":bounded(data.get("limit",1),0,10000)}
            if not self.contents(listing):
                raise ValueError("请至少设置一种礼包内容")
            self.listings[sku]=listing
            return sku
        if kind in ("infected","invasion") and isinstance(template,str):template=family(template)
        if ((kind=="boss" and template not in self.bosses) or
            (kind=="tag" and template not in self.stock_tags) or
            (kind=="multiplier" and template not in self.offers) or
            (kind in ("infected","invasion") and (template not in self.matches.families
                or (kind=="infected" and not any(k in template for k in ("infected","zombie")))))
            or (kind=="vault" and template!="secretVault1")
            or (kind=="minigvg" and template not in self.guild_configs)
            or kind not in ("boss","infected","invasion","tag","multiplier","vault","minigvg")):
            raise ValueError("请选择有效的活动模板")
        adjustments={}
        background=data.get("background")
        if background and (kind!="boss" or background not in BACKGROUNDS):
            raise ValueError("请选择原版首领突袭背景")
        if kind=="boss" and data.get("tierOverrides"):
            rows=data["tierOverrides"]
            if not isinstance(rows,dict):raise ValueError("无效阶段奖励")
            for key,changes in rows.items():
                if not isinstance(key,str) or not key.isdecimal() or int(key)>=len(self.bosses[template]["tierInfo"]):
                    raise ValueError("阶段不存在")
                if not isinstance(changes,dict):raise ValueError("阶段设置无效")
                for field,number in changes.items():
                    group,_,identifier=field.partition(":")
                    if not (field in ("points","money","currency","xp") or
                            group=="resource" and identifier in self.resources or
                            group=="unit" and identifier in self.unit_names):
                        raise ValueError("阶段奖励类型无效")
                    bounded(number,1 if field=="points" else 0,100000000)
                adjustments[key]=dict(changes)
        rank=None
        if kind in ("invasion","infected"):
            from realm_competition import invasion_template
            rank=data.get("rankConfig") or invasion_template(template)
            if rank is not None and rank not in self.invasion_configs:raise ValueError("入侵排名模板无效")
        if kind=="minigvg":rank=template
        eid=template+"/"+uuid.uuid4().hex[:12]
        self.events[eid]={"id":eid,"kind":kind,"template":template,"name":name,"start":start,"end":start+duration,
                          "rewards":bundle,"points":0,"wins":0,"claimed":[],"nextSpawn":0}
        if adjustments:self.events[eid]["tierOverrides"]=adjustments
        if background:self.events[eid]["background"]=background
        if rank:self.events[eid]["rankConfig"]=rank
        return eid

    def tiers(self,event):
        from copy import deepcopy
        tiers=self.bosses[event["template"]]["tierInfo"]
        if not event.get("tierOverrides"):return tiers
        tiers=list(tiers)
        for index,changes in event["tierOverrides"].items():
            idx=int(index)
            tier=tiers[idx]=dict(tiers[idx],rewards=deepcopy(tiers[idx]["rewards"]))
            reward=tier["rewards"]
            for key,value in changes.items():
                group,_,name=key.partition(":")
                if key=="points":tier["requiredCompletionPoints"]=value
                elif key=="xp":reward["XP"]=value
                elif group in ("unit","resource"):
                    dest=reward.setdefault("units",{}) if group=="unit" else reward.setdefault("amount",{}).setdefault("resources",{})
                    if value:dest[name]=value
                    else:dest.pop(name,None)
                else:reward.setdefault("amount",{})[key]=value
            if any(k!="points" for k in changes):
                amount=reward.get("amount",{})
                icons=[self.g.troops[k]["icon"].removesuffix(".png").removesuffix("@2x") for k,n in reward.get("units",{}).items() if n]
                icons.extend("resource_"+k for k,n in amount.get("resources",{}).items() if n)
                icons.extend("resource_"+k for k in ("currency","money") if amount.get(k))
                tier["rewardImage"]=next(iter(icons),"resource_xp")
        return tiers

    def boss_status(self, event, stamp):
        tiers=self.tiers(event)
        base=0
        index=0
        prestige=0
        rewards=[]
        while True:
            needed=max(1,int(tiers[index]["requiredCompletionPoints"])) << prestige
            if event["points"]<base+needed:
                break
            rewards.append({"tier":index,"isCollected":index+prestige in event["claimed"],
                            "prestigeLevel":prestige,"coopBossEventId":event["id"]})
            base+=needed
            if index<len(tiers)-1:
                index+=1
            else:
                prestige+=1
        return {"eventId":event["id"],"currentPoints":event["points"],"currentTier":index,"basePointThreshold":base,
                "pointCompletionThreshold":base+needed,
                "prestigeCompletions":max(0,prestige-1),"participated":True,"isPrestigeTier":prestige>0,
                "collectibleRewards":rewards,"endTime":event["end"],"hasEnded":not self.active(event,stamp),
                "concluded":not self.active(event,stamp)}

    def boss_menu_cards(self, stamp, *, open_event=None):
        cards = []
        for event in self.events.values():
            if event["kind"] != "boss" or stamp < event["start"]:
                continue
            status = self.boss_status(event, stamp)
            earned = status["collectibleRewards"]
            if status["hasEnded"] and event["id"] != open_event and all(r["isCollected"] for r in earned):
                continue
            tiers = menu_tiers(self.tiers(event))
            final = tiers[-1]
            # 4.7.1 labels a reward with its array index. Give each earned
            # prestige repeat its own row and keep the next row available
            # when a donation or battle advances an already-open menu.
            if len(earned) >= len(tiers) - 1:
                for repeat in range(1, len(earned) - len(tiers) + 3):
                    tiers.append(dict(final, requiredCompletionPoints=final["requiredCompletionPoints"] << repeat))
            cards.append({"id":event["id"], "name":event["name"], "background":event.get("background"), "tiers":tiers})
        return cards

    def encounter(self, event, stamp):
        land=self.g.campaign.HOME
        zid="local-event-"+event["id"]+"-"+str(event.get("round",event["wins"]))
        if not self.active(event,stamp):
            return None
        if event["kind"]=="boss":
            ongoing = self.g.profile.get("pve", {}).get("bossEncounter")
            if ongoing and ongoing["id"] == zid:
                return ongoing
        if event["kind"]!="boss" and zid in self.g.zones:
            return self.g.zones[zid]
        rng=random.Random(zid)
        if event["kind"]!="boss":
            key=self.matches.invasion(event["template"])
            if not key:return None
            zone=self.g.campaign.spawn_from_table(land,key,zid,rng)
            if zone:
                zone.update(localEvent=event["id"],eventTable=key)
            return zone
        cfg=self.bosses[event["template"]]
        tier=self.boss_status(event,stamp)["currentTier"]
        choices=self.matches.boss(event["template"],cfg,tier)
        if not choices:
            return None
        name=rng.choices(choices,weights=[r.get("spawnPercent",1) for r in choices])[0]["encounterId"]
        encounter=self.g.encounters[name]
        return {"id":zid,"missionId":"","landId":land,"localEvent":event["id"],"bossStrike":True,
                "playerLevel":self.g.player["experience"]["level"],
                "encounterId":name,"units":self.g.campaign.encounter_units(encounter),
                "defenderLevel":encounter.get("level",1),"defenderIconUrl":encounter.get("icon",""),
                "landBounds":{}}

    def claim(self, event, tier, stamp):
        if not event or event["kind"]!="boss":
            return False
        earned=self.boss_status(event,stamp)["collectibleRewards"]
        if type(tier) is not int or not any(r["tier"]+r["prestigeLevel"]==tier and not r["isCollected"] for r in earned):
            return False
        tiers=self.tiers(event)
        self.g.grant(tiers[min(tier,len(tiers)-1)]["rewards"])
        event["claimed"].append(tier)
        return True

    def sync_mission_tags(self, stamp):
        tags=self.tags(stamp)
        changed=self.g.world.get("tags")!=tags
        if changed:
            self.g.world["tags"]=tags
        return self.g.campaign.cancel_expired_missions(stamp) or changed

    def tick(self, stamp):
        changed=self.sync_mission_tags(stamp)
        campaign=self.g.campaign
        fighting=self.p.get("pve",{}).get("zone")
        managed=self.managed_tables(stamp)
        requested=campaign.requested_tables(self.g.missions["activeMissions"], stamp).keys()
        gated={k for k,t in campaign.tables.items() if any(r.get("_t")=="ActiveTagPrereqConfig" and not campaign.rule(r)
               for r in t.get("prereqs",{}).values())}
        # Ungated event tables are started exclusively by a mission or by a
        # published event. Published enemies use eventTable, not the roaming
        # table field. This also retires wrong quest-only tables from old saves.
        unrequested = {key for key, table in campaign.tables.items() if key.startswith("event_") and not table.get("prereqs")}
        closed_tables = (gated | unrequested) - requested
        remove_roaming = closed_tables | (managed - requested)
        for token in list(campaign.timers):
            if token.rsplit("/",1)[-1] in closed_tables:
                del campaign.timers[token]
                changed=True
        for zones in (self.g.zones,*campaign.remote.values()):
            for zid,z in list(zones.items()):
                if z.get("table") in remove_roaming and not z.get("missionId") and zid!=fighting:
                    del zones[zid]
                    changed=True
        for event in self.events.values():
            if event["kind"]=="boss":
                # Old hosts put Boss Strikes on the base map. An ongoing legacy battle can finish.
                for zid,zone in list(self.g.zones.items()):
                    if zone.get("localEvent")==event["id"] and zid!=self.p.get("pve",{}).get("zone"):
                        del self.g.zones[zid]
                        changed=True
                continue
            if event["kind"] in ("tag","multiplier","vault","minigvg"):
                continue
            if self.active(event,stamp):
                table=self.matches.invasion(event["template"])
                allowed={row["encounterId"] for row in campaign.tables[table]["encounters"]} if table else set()
                for zid,zone in list(self.g.zones.items()):
                    if zone.get("localEvent")!=event["id"] or zid==fighting:continue
                    if zone.get("eventTable",table)!=table or zone["encounterId"] not in allowed:
                        del self.g.zones[zid]
                        event["nextSpawn"]=0
                        changed=True
                if stamp>=event["nextSpawn"]:
                    if not table:continue
                    interval=self.g.campaign.tables[table]["spawnIntervalMinutes"]
                    event["nextSpawn"]=stamp+max(1000,round(60000*random.uniform(interval["min"],interval["max"])))
                    self.encounter(event,stamp)
                    changed=True
            else:
                for zid,z in list(self.g.zones.items()):
                    if z.get("localEvent")==event["id"] and self.p.get("pve",{}).get("zone")!=zid:
                        del self.g.zones[zid]
                        changed=True
        return changed

    def won(self, zone, stamp):
        event=self.events.get(zone.get("localEvent"))
        if event and self.active(event,stamp):
            event["wins"]+=1
            if event.get("rankConfig") in self.invasion_configs:
                points=5 if event["rankConfig"] in ("invasionEvent1","invasionEvent2") else 50
                event["competitionScore"]=event.get("competitionScore",0)+points
            return event["rewards"]
        return {}

    def score(self, zone, health, stamp):
        event=self.events.get(zone.get("localEvent"))
        if not event or not self.active(event,stamp):
            return 0
        killed=[u for u in zone["units"] if health[str(u["id"])]==0]
        if event["kind"]=="boss":
            level=zone.get("playerLevel",self.g.player["experience"]["level"])
            rules=self.bosses[event["template"]].get("waveProgressMultipliers",[])
            weights=next((r["multipliers"] for r in rules if r.get("minLevel",1)<=level<=r.get("maxLevel",100)),[1])
            points=sum(int(self.g.troops[u["unitName"]]["stats"][u["level"]].get("pv",0)*
                           weights[min(u.get("waveNumber",0),len(weights)-1)]) for u in killed)
        else:
            points=len(killed)
        event["points"]+=points
        return points

    def action(self, data, stamp):
        action=data.get("action")
        if action=="publish":
            self.publish(data,stamp)
            self.tick(stamp)
        elif action=="close":
            item=self.events.get(data.get("id")) or self.listings.get(data.get("id"))
            if not item:
                raise ValueError("活动不存在")
            item["closed"]=True
            self.tick(stamp)
        elif action=="buyListing":
            return self.buy_listing(data.get("id"),data["requestId"],stamp)
        elif action=="claim":
            if not self.claim(self.events.get(data.get("id")),data.get("tier"),stamp):
                raise ValueError("此阶段没有可领取的奖励")
        elif action=="nanopods":
            return self.checkout(data["requestId"],data.get("amount"),stamp)
        elif action=="boost":
            self.buy_boost(data.get("offer",""),stamp)
        elif action=="gold":
            offer=self.gold.get(data.get("offer"))
            if not offer or not self.g.spend(offer["cost"]):
                raise ValueError("商品无效或纳米舱不足")
            self.g.grant(offer["rewards"])
        elif action=="chat":
            self.say(data.get("message"),self.p.get("account",{}).get("name","LocalPlayer"),stamp)
        else:
            raise ValueError("未知操作")
