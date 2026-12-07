"""이 PC에 이미 로그인된 Firebase CLI 계정의 토큰으로 Firestore REST 를 부르기 위한 도구.
새 비밀키를 만들지 않고, CLI 가 저장해 둔 갱신 토큰(refresh token)으로 짧게 쓰는 접근 토큰만 받는다. 토큰은 화면에 찍지 않는다."""
import json
import os
import time
import urllib.parse
import urllib.request

CFG = os.path.join(os.path.expanduser("~"), ".config", "configstore", "firebase-tools.json")
# firebase-tools 가 공개 배포하는 OAuth 클라이언트(비밀이 아니라 CLI 소스에 그대로 들어 있는 값)
CLIENT_ID = "563584335869-fgrhgmd47bqnekij5i8b5pr03ho849e6.apps.googleusercontent.com"
CLIENT_SECRET = "j9iVZfS8kkCEFUPaAeJV0sAi"
_cache = {"tok": "", "exp": 0.0}


def access_token():
    if _cache["tok"] and time.time() < _cache["exp"] - 120:
        return _cache["tok"]
    with open(CFG, encoding="utf-8") as f:
        rt = json.load(f)["tokens"]["refresh_token"]
    body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt,
                                   "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}).encode()
    with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=body), timeout=30) as r:
        d = json.load(r)
    _cache["tok"], _cache["exp"] = d["access_token"], time.time() + int(d.get("expires_in", 3000))
    return _cache["tok"]


def call(method, url, payload=None, timeout=60):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + access_token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %d %s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
