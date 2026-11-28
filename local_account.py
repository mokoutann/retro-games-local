"""One local commander can bind the existing campaign to this computer."""
import hashlib
import hmac
import secrets
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar


class LocalAccount:
    def __init__(self, profile):
        self.profile = profile
        self.signed_in = False
        self.player_request = ContextVar("authenticated_player_request", default=False)

    @contextmanager
    def authenticated_request(self):
        token = self.player_request.set(True)
        try:
            yield
        finally:
            self.player_request.reset(token)

    @property
    def locked(self):
        return bool(self.profile.get("account")) and not (self.signed_in or self.player_request.get())

    @property
    def uses_game_login(self):
        return self.profile.get("account", {}).get("loginMethod") == "game"

    def status(self):
        account = self.profile.get("account")
        signed_in = self.signed_in or self.player_request.get()
        return {"registered":bool(account), "signedIn":signed_in, "gameLogin":self.uses_game_login,
                "name":account["name"] if account and signed_in else ""}

    def update(self, action, name, password):
        account = self.profile.get("account")
        if action=="logout":
            self.signed_in=False
            return
        if not isinstance(name,str) or not isinstance(password,str):
            raise ValueError("请输入本机账号和密码")
        name=unicodedata.normalize("NFC",name.strip())
        if not 1<=len(name)<=30 or any(not c.isprintable() for c in name):
            raise ValueError("账号名称须为 1 至 30 个可见字符")
        if not 6<=len(password)<=128:
            raise ValueError("本机密码须为 6 至 128 个字符")
        if action=="register":
            if account:
                raise ValueError("此存档已经绑定本机账号")
            salt=secrets.token_bytes(16)
        elif action=="login" and account:
            salt=bytes.fromhex(account["salt"])
        else:
            raise ValueError("请先绑定本机存档")
        verifier=hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1).hex()
        if action=="register":
            self.profile["account"]={"name":name,"salt":salt.hex(),"verifier":verifier}
        elif not hmac.compare_digest(account["verifier"],verifier) or account["name"]!=name:
            raise ValueError("本机账号或密码错误")
        self.signed_in=True
