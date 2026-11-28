"""The original Z2 friends service, scoped to accounts on this host."""

COMMANDS = {
    "findUser", "inviteFriend", "addFriend", "blockFriend", "removeFriend",
    "getAllPendingFriends", "getInvitableFriends", "getFriends2",
    "getMutualFriendsInAlphabetRange", "getMutualFriendCountsInAlphabetRanges",
}


def handle(realm, pid, cmd, data):
    def card(other):
        icon = realm.portrait(other)
        return {"uuid": other, "id": other, "username": realm.name(other), "iconUrl": icon,
                "iconURL": icon, "hasCurrentGame": True, "isGuest": False,
                "playerInfo": {"id": other, "username": realm.name(other), "level": realm.level(other),
                               "iconUrl": icon}}

    rows = realm.db.execute("SELECT * FROM friends WHERE a=? OR b=?", (pid,pid))
    peers = {(row["b"] if row["a"] == pid else row["a"]): row for row in rows}
    if cmd in ("inviteFriend", "addFriend", "blockFriend", "removeFriend"):
        other = data.get("uuid")
        if not isinstance(other, str) or other == pid or not realm.name(other):
            raise ValueError("请选择本服的其他玩家")
        row = peers.get(other)
        a, b = sorted((pid, other))
        with realm.db:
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
