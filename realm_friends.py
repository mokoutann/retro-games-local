"""The original Z2 friends service, scoped to accounts on this host."""
import time
import json
from progression import now_ms

COMMANDS = {
    "findUser", "inviteFriend", "addFriend", "blockFriend", "removeFriend",
    "getAllPendingFriends", "getInvitableFriends", "getFriends2", "getMutualFriends",
    "getMutualFriendsInAlphabetRange", "getMutualFriendCountsInAlphabetRanges", "lookupPlayerFriendStatus",
}


def collectible(realm, visitor, target):
    stamp = now_ms()
    for row in realm.db.execute("SELECT zone FROM land_raids WHERE attacker=? AND defender=? AND state='occupation' AND expires>?", (visitor,target,stamp)):
        zone = json.loads(row[0])
        if not zone.get("won") or not zone["tributeAt"] <= stamp < zone["occupyUntil"]:
            continue
        rules = realm.home.progress.campaign.battle_rules["zones"][zone["mode"]]
        interval = rules["successAction"][0]["tributeIntervalHour"] * 3600000
        cycle = (stamp-zone["tributeAt"])//interval+1
        if any(zone.get("collected",{}).get(k,0)<cycle for k in zone["loot"]):
            return True
    return False


def handle(realm, pid, cmd, data):
    def card(other):
        icon = realm.portrait(other)
        return {"uuid": other, "id": other, "username": realm.name(other), "iconUrl": icon,
                "iconURL": icon, "hasCurrentGame": True, "isGuest": False, "canMail":True,
                "playerInfo": {"id": other, "username": realm.name(other), "level": realm.level(other),
                               "iconUrl": icon}}

    rows = realm.db.execute("SELECT * FROM friends WHERE a=? OR b=?", (pid,pid))
    peers = {(row["b"] if row["a"] == pid else row["a"]): row for row in rows}
    if cmd == "lookupPlayerFriendStatus":
        other = data.get("uuid")
        if not isinstance(other,str) or other == pid or not realm.name(other):
            raise ValueError("找不到这名玩家")
        row = peers.get(other)
        if row and row["state"] == "blocked":
            raise ValueError("无法查看这名玩家")
        status = 0
        if row:
            status = 1 if row["state"] == "friends" else (3 if row["sender"] == pid else 2)
        game = realm.player(other)
        flags = [e["c"]["ShieldGenerator"] for e in game.progress.entities.values()
                 if "ShieldGenerator" in e["c"] and e["c"].get("Construction",{}).get("isCollected",True)]
        group = realm.membership(pid)
        statuses = {"_t":"FriendStatusFlags","isInTutorial":"p01_NEW2INTRO_100_TutorialEnd" not in game.progress.missions["completedMissions"],
                    "hasBattleFlag":bool(flags),"shieldsUp":any(f.get("on",True) for f in flags),
                    "isGuildMember":bool(group and group == realm.membership(other))}
        if status == 1:
            land = realm.friend_land(pid,other)
            zones = land["battle"]["zones"]
            statuses.update(occupied=bool(zones), withdrawing=bool(land["battle"]["withdraws"]),
                            needsHelp=any(z["attackerId"] != pid and not z.get("defeatedByUser") for z in zones.values()),
                            assistable=any(e["c"].get("Assistance",{}).get("assistable") for e in land["entities"].values()))
            statuses["lootReady"] = collectible(realm,pid,other)
        view = {"_t":"FriendClientView","name":realm.name(other),"uuid":other,"level":realm.level(other),
                "iconUrl":game.portrait_url(),"online":time.monotonic()-realm.last_seen.get(other,float("-inf"))<90,
                "statuses":statuses}
        return {"r":{"_t":"PlayerFriendStatusLookupResponse","friendStatus":status,"friendView":view}}
    if cmd in ("inviteFriend", "addFriend", "blockFriend", "removeFriend"):
        other = data.get("uuid")
        if not isinstance(other, str) or other == pid or not realm.name(other):
            raise ValueError("请选择本服的其他玩家")
        row = peers.get(other)
        a, b = sorted((pid, other))
        with realm.db:
            if cmd in ("removeFriend","blockFriend"):
                realm.db.execute("UPDATE building_help SET state='cancelled' WHERE state='pending' AND "
                                 "((owner=? AND helper=?) OR (owner=? AND helper=?))",(pid,other,other,pid))
            if cmd == "removeFriend":
                realm.db.execute("DELETE FROM friends WHERE a=? AND b=? AND (state!='blocked' OR sender=?)",(a,b,pid))
            elif row and row["state"] == "blocked" and (row["sender"] != pid or cmd != "blockFriend"):
                raise ValueError("无法向该玩家发送请求")
            elif cmd == "blockFriend":
                realm.db.execute("INSERT OR REPLACE INTO friends VALUES(?,?,?,?)",(a,b,pid,"blocked"))
            elif row and row["state"] == "friends":
                pass
            elif row and row["state"] == "pending" and row["sender"] == other:
                realm.db.execute("UPDATE friends SET state='friends' WHERE a=? AND b=?",(a,b))
            elif cmd == "inviteFriend":
                realm.db.execute("INSERT OR IGNORE INTO friends VALUES(?,?,?,?)",(a,b,pid,"pending"))
            else:
                raise ValueError("没有可以接受的好友请求")
        return {"success": True}
    if cmd == "findUser":
        query = str(data.get("usernameOrEmail","")).strip().casefold()
        users = [card(p["id"]) for p in realm.roster() if p["id"] != pid and p["name"].casefold() == query
                 and not (p["id"] in peers and peers[p["id"]]["state"] == "blocked")]
        return {"users": users}
    if cmd == "getAllPendingFriends":
        return {"requests": [card(other) for other,row in peers.items() if row["state"] == "pending" and row["sender"] == other]}
    friends = [card(other) for other,row in peers.items() if row["state"] == "friends"]
    friends.sort(key=lambda u: (u["username"].casefold(),u["uuid"]))
    if cmd == "getInvitableFriends":
        return {"invitableFriends": friends}
    def in_range(user, start, end):
        initial = user["username"][:1].upper()
        if start == end == "*":
            return not ("A" <= initial <= "Z")
        return str(start).upper() <= initial <= str(end).upper()
    if cmd == "getMutualFriendCountsInAlphabetRanges":
        # 4.7.1 addresses these seven slots by index, including * for Chinese names.
        pairs = [("A","D"),("E","H"),("I","L"),("M","P"),("Q","T"),("U","Z"),("*","*")]
        return {"friendsCount": [sum(in_range(u,start,end) for u in friends) for start,end in pairs]}
    if cmd == "getMutualFriendsInAlphabetRange":
        friends = [u for u in friends if in_range(u,data.get("startChar",""),data.get("endChar",chr(0x10ffff)))]
    offset = max(0,int(data.get("offset",0)))
    friends = friends[offset:offset+max(0,int(data.get("limit",100)))]
    return {"users": friends, "friends": friends}
