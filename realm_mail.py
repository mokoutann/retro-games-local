"""4.7.1 player mail. Each participant has independent read and deletion cursors."""
from progression import now_ms


COMMANDS = {"getUnreadCount", "getConversationSummary", "getConversationMessages",
            "sendConversationMessage", "markAsReadUntil", "markAsDeletedUntil"}


def unread(db, pid):
    return db.execute("""
        SELECT count(*) FROM mail m LEFT JOIN mail_cursors c ON c.player=m.recipient AND c.peer=m.sender
        WHERE m.recipient=? AND m.id>max(coalesce(c.seen,0),coalesce(c.hidden,0))
    """,(pid,)).fetchone()[0]


def handle(realm, pid, cmd, data):
    db = realm.db
    if cmd == "getUnreadCount":
        total = unread(db,pid)
        return {"unreadCount":total,"count":total}
    if cmd == "getConversationSummary":
        rows = db.execute("""
            WITH mine AS (
                SELECT id,body,stamp,recipient,CASE WHEN sender=:p THEN recipient ELSE sender END peer
                FROM mail WHERE sender=:p OR recipient=:p
            ), visible AS (
                SELECT m.*,coalesce(c.seen,0) seen FROM mine m LEFT JOIN mail_cursors c
                ON c.player=:p AND c.peer=m.peer WHERE m.id>coalesce(c.hidden,0)
            )
            SELECT *,row_number() OVER(PARTITION BY peer ORDER BY id DESC) ordinal,
                   sum(recipient=:p AND id>seen) OVER(PARTITION BY peer) unread FROM visible ORDER BY id DESC
        """,{"p":pid})
        return {"listOfConversationSummaries":[{"uuid":r["peer"],"username":realm.name(r["peer"]),
                    "iconurl":realm.portrait(r["peer"]),"preview":r["body"],"timestamp":r["stamp"],
                    "unread":r["unread"],"isSystemUser":False} for r in rows if r["ordinal"]==1]}
    peer = data.get("withUuid" if cmd=="getConversationMessages" else "recipientUuid")
    if not isinstance(peer,str) or peer==pid or not realm.name(peer):
        raise ValueError("请选择本服其他玩家")
    cursor=realm.one("SELECT * FROM mail_cursors WHERE player=? AND peer=?",pid,peer)
    hidden=cursor["hidden"] if cursor else 0
    if cmd == "getConversationMessages":
        rows=db.execute("""SELECT * FROM mail WHERE id>? AND
            ((sender=? AND recipient=?) OR (sender=? AND recipient=?)) ORDER BY id""",(hidden,pid,peer,peer,pid))
        messages=[{"id":r["id"],"f":realm.name(r["sender"]),"m":r["body"],"t":r["stamp"]} for r in rows]
        return {"conversationMessages":{"messages":messages,"lastMessageId":messages[-1]["id"] if messages else hidden},
                "unreadCount":unread(db,pid)}
    if cmd=="sendConversationMessage":
        from realm import label
        body=label(data.get("content"),1000)
        a,b=sorted((pid,peer))
        if realm.one("SELECT 1 FROM friends WHERE a=? AND b=? AND state='blocked'",a,b):
            raise ValueError("无法向该玩家发送消息")
        with db:
            inserted=db.execute("INSERT OR IGNORE INTO mail(sender,recipient,body,stamp,ticket) VALUES(?,?,?,?,?)",
                                (pid,peer,body,now_ms(),data.get("_localOrder"))).rowcount
        if inserted:
            realm.arena.push(peer,"newMessageArrived",{"unreadCount":unread(db,peer),
                            "user":{"uuid":pid,"username":realm.name(pid),"iconUrl":realm.portrait(pid)}})
    else:
        deleting=cmd=="markAsDeletedUntil"
        end=data.get("deletedMessageId" if deleting else "readMessageId")
        if type(end) is not int or end<0:
            raise ValueError("消息编号无效")
        # Bound a cursor to an existing message in this conversation.
        last=realm.one("SELECT max(id) n FROM mail WHERE id<=? AND ((sender=? AND recipient=?) OR "
                       "(sender=? AND recipient=?))",end,pid,peer,peer,pid)["n"] or 0
        with db:
            db.execute("""INSERT INTO mail_cursors(player,peer,seen,hidden) VALUES(?,?,?,?)
                ON CONFLICT(player,peer) DO UPDATE SET seen=max(seen,excluded.seen),hidden=max(hidden,excluded.hidden)""",
                (pid,peer,last,last if deleting else 0))
    return {"success":True,"unreadCount":unread(db,pid)}
