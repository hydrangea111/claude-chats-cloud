"""Claude Code 대화(~/.claude/projects/*/*.jsonl)를 내 Firebase(dh-claude-chats) Firestore 로 올린다.

  python -X utf8 sync.py            한 번 훑어서 새 내용만 올리고 끝낸다(처음 실행하면 전부 올린다)
  python -X utf8 sync.py --watch    계속 지켜보다가 새 글이 생기면 몇 초 안에 올린다(실시간)
  python -X utf8 sync.py --reset    올린 위치 기록을 지운다(다음 실행 때 처음부터 다시 올린다)

올리는 것: 내 말과 Claude의 답, 생각, 시스템 안내 글, 도구 호출의 한 줄 요약(명령·파일 경로).
올리지 않는 것: 도구 실행 결과(파일 내용·명령 출력), 이미지, 도구 입력의 긴 본문. 키·토큰처럼 보이는 글은 [숨김]으로 바꾼다.
Firestore 규칙이 브라우저의 쓰기를 모두 막으므로 올리는 일은 이 프로그램만 한다(이 PC의 Firebase CLI 로그인 사용).
"""
import json
import os
import re
import sys
import time
import hashlib
import socket
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core  # noqa: E402
import fbtoken  # noqa: E402

PROJECT = "dh-claude-chats"
DOCS = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents" % PROJECT
STATE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ClaudeChatsSync" / "state.json"
LOCK = STATE.with_name("sync.lock")
CHUNK_BYTES = 350_000     # 문서 하나(최대 1MiB)에 넉넉히 들어가도록 글자 수를 제한
PART_LIMIT = 60_000       # 글 한 덩어리 최대 길이
BATCH_LINES = 4000        # 한 번에 읽는 줄 수(메모리 제한)
FLUSH_EVERY = 8           # 같은 대화를 최대 이 초마다 한 번만 올린다(쓰기 한도 아끼기)

SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[숨김:개인키]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"), "[숨김]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{32,}"), "[숨김]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "[숨김]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"), "[숨김]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[숨김]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[숨김]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "[숨김]"),
    (re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}"), "[숨김]"),
    (re.compile(r"\b1//[A-Za-z0-9_\-]{30,}"), "[숨김]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[숨김:JWT]"),
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1[숨김]"),
    (re.compile(r"(?i)((?:password|passwd|secret|token|api[_-]?key|client_secret)[\"']?\s*[=:]\s*[\"']?)[^\s\"',;]{8,}"), r"\1[숨김]"),
]


def redact(s):
    for rx, rep in SECRETS:
        s = rx.sub(rep, s)
    return s


def clip(s, n=PART_LIMIT):
    s = redact(s)
    return s if len(s) <= n else s[:n] + "\n…(이하 %d자 생략)" % (len(s) - n)


# ---------- Firestore 값 변환 ----------
def enc(v):
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [enc(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: enc(x) for k, x in v.items()}}}
    raise TypeError(type(v))


def doc_write(path, data):
    return {"update": {"name": "projects/%s/databases/(default)/documents/%s" % (PROJECT, path),
                       "fields": {k: enc(v) for k, v in data.items()}}}


def commit(writes):
    for i in range(0, len(writes), 8):   # 한 요청이 너무 커지지 않게 나눠서
        part = writes[i:i + 8]
        for attempt in range(4):
            try:
                fbtoken.call("POST", DOCS + ":commit", {"writes": part}, timeout=120)
                break
            except RuntimeError as e:
                if attempt == 3 or ("HTTP 4" in str(e) and "HTTP 429" not in str(e)):
                    raise
                time.sleep(2 * (attempt + 1))


# ---------- 상태 ----------
def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": {}}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE)


# ---------- 파싱 ----------
def strip_record(r):
    """도구 실행 결과·이미지는 올리지 않는다. 남길 내용이 없으면 None."""
    t = r.get("type")
    m = r.get("message")
    if t not in ("user", "assistant") or not isinstance(m, dict):
        return r
    c = m.get("content")
    if isinstance(c, list):
        c2 = [b for b in c if isinstance(b, dict) and b.get("type") not in ("tool_result", "image")]
        if not c2:
            return None
        r = dict(r)
        r["message"] = dict(m, content=c2)
    return r


def tool_part(tool):
    name = tool["name"]
    i = tool["input"] if isinstance(tool["input"], dict) else {}
    if name in core.FILE_TOOLS:
        s = str(i.get("file_path") or i.get("notebook_path") or "")
    elif name in core.CMD_TOOLS:
        s = str(i.get("command") or "")
    else:
        s = core.tool_summary(tool)
    s = clip(s, 600)
    return {"k": "tool", "n": name, "s": s}


def to_msgs(records):
    """레코드 묶음 -> [{r,t,p:[...]}] (core.parse 와 같은 기준으로 내 말/Claude/안내를 가른다)."""
    orig = core.read_lines
    core.read_lines = lambda _p: iter(records)
    try:
        res = core.parse("x")
    finally:
        core.read_lines = orig
    out = []
    for role, ts, parts in res["msgs"]:
        p = []
        for k, x in parts:
            if k == "tool":
                p.append(tool_part(x))
            elif x and str(x).strip():
                p.append({"k": k, "x": clip(str(x))})
        if p:
            out.append({"r": role, "t": ts, "p": p})
    return out


def size_of(m):
    return len(json.dumps(m, ensure_ascii=False).encode("utf-8"))


def label_of(cwd, dirname):
    if cwd:
        home = str(Path.home())
        if os.path.normcase(cwd.rstrip("\\/")) == os.path.normcase(home):
            return "홈"
        return os.path.basename(cwd.rstrip("\\/")) or cwd
    return dirname


class Session:
    def __init__(self, path, st):
        self.path = path
        self.s = st   # state dict (파일마다)

    def process(self, flush=True):
        """파일의 새 줄을 읽어 상태에 쌓는다. 새 내용이 있었으면 True."""
        s, p = self.s, self.path
        size = p.stat().st_size
        if size < s["off"]:   # 파일이 줄었다(새로 만들어짐) -> 처음부터 다시
            s.update(off=0, i=0, msgs=[], bytes=0, n=0, title="", first="", cwd="", started="", last_ts="", last_txt="")
        if size == s["off"]:
            return False
        changed = False
        with open(p, "rb") as f:
            f.seek(s["off"])
            while True:
                recs, consumed = [], 0
                for _ in range(BATCH_LINES):
                    line = f.readline()
                    if not line:
                        break
                    if not line.endswith(b"\n"):   # 아직 덜 써진 줄은 다음에
                        f.seek(f.tell() - len(line))
                        break
                    consumed += len(line)
                    try:
                        r = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    t = r.get("type")
                    if t == "ai-title" and r.get("aiTitle"):
                        s["title"] = r["aiTitle"]
                    if not s["cwd"] and r.get("cwd"):
                        s["cwd"] = r["cwd"]
                    if t in ("user", "assistant") and r.get("timestamp") and not s["started"]:
                        s["started"] = r["timestamp"]
                    if t == "user" and not s["first"] and not r.get("isMeta"):
                        m = r.get("message") or {}
                        x = core.REMINDER_RE.sub("", core.text_of(m.get("content"))).strip()
                        if x and not core.injected(x):
                            s["first"] = x[:60].replace("\n", " ")
                    r2 = strip_record(r)
                    if r2 is not None:
                        recs.append(r2)
                if not consumed:
                    break
                s["off"] += consumed
                for m in to_msgs(recs):
                    self.add(m)
                    changed = True
        return changed

    def add(self, m):
        s = self.s
        msgs = s["msgs"]
        if msgs and msgs[-1]["r"] == m["r"]:   # 같은 화자 연속은 한 메시지로
            msgs[-1]["p"].extend(m["p"])
            s["bytes"] += size_of(m)
        else:
            msgs.append(m)
            s["bytes"] += size_of(m)
            s["n"] += 1
        s["last_ts"] = m["t"]
        for part in reversed(m["p"]):
            if part["k"] == "text":
                s["last_txt"] = part["x"][:160].replace("\n", " ")
                break
        if s["bytes"] > CHUNK_BYTES and len(msgs) > 1:   # 마지막 메시지를 새 덩어리로 넘긴다
            last = msgs.pop()
            s["done"].append(self.chunk_doc(s["i"], msgs))
            s["i"] += 1
            s["msgs"] = [last]
            s["bytes"] = size_of(last)

    def chunk_doc(self, i, msgs):
        return doc_write("sessions/%s/chunks/%06d" % (self.sid(), i), {"i": i, "msgs": msgs})

    def sid(self):
        return self.s["sid"]

    def writes(self):
        """올릴 문서들(끝난 덩어리 + 진행 중 덩어리 + 대화 요약)."""
        s = self.s
        w = list(s["done"])
        w.append(self.chunk_doc(s["i"], s["msgs"]))
        try:
            upd = datetime.fromisoformat(s["last_ts"]).timestamp() if s["last_ts"] else self.path.stat().st_mtime
        except ValueError:
            upd = self.path.stat().st_mtime
        w.append(doc_write("sessions/%s" % self.sid(), {
            "title": s["title"] or s["first"] or self.sid()[:8],
            "label": label_of(s["cwd"], self.path.parent.name),
            "cwd": s["cwd"], "started": s["started"], "updated": s["last_ts"],
            "updatedMs": int(upd * 1000), "n": s["n"], "chunks": s["i"] + 1,
            "last": s["last_txt"],
        }))
        return w


def new_file_state(path):
    return {"sid": path.stem, "off": 0, "i": 0, "msgs": [], "bytes": 0, "n": 0, "title": "", "first": "", "cwd": "",
            "started": "", "last_ts": "", "last_txt": "", "done": [], "dirty": False, "flushed": 0.0}


def scan(st, watch):
    now = time.time()
    files = sorted(core.PROJECTS.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)
    did = 0
    for p in files:
        key = str(p)
        fs = st["files"].setdefault(key, new_file_state(p))
        sess = Session(p, fs)
        try:
            if sess.process():
                fs["dirty"] = True
        except OSError:
            continue
        if fs["dirty"] and (not watch or now - fs["flushed"] >= FLUSH_EVERY):
            commit(sess.writes())
            fs["done"] = []
            fs["dirty"] = False
            fs["flushed"] = now
            did += 1
            print("%s  %-8s 올림 (%d개 메시지)  %s" % (datetime.now().strftime("%H:%M:%S"), sess.sid()[:8], fs["n"],
                                                  (fs["title"] or fs["first"])[:30]), flush=True)
    return did


def heartbeat():
    try:
        commit([doc_write("meta/sync", {"atMs": int(time.time() * 1000), "host": socket.gethostname()})])
    except Exception as e:   # noqa: BLE001
        print("심박 실패:", str(e)[:120], flush=True)


def lock():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    try:
        pid = int(LOCK.read_text())
        if pid != os.getpid():
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                print("이미 동기화가 실행 중입니다(PID %d)." % pid)
                sys.exit(0)
    except (OSError, ValueError):
        pass
    LOCK.write_text(str(os.getpid()))


def main():
    if "--reset" in sys.argv:
        try:
            STATE.unlink()
        except OSError:
            pass
        print("기록을 지웠습니다.")
        return
    watch = "--watch" in sys.argv
    lock()
    st = load_state()
    last_beat = 0.0
    last_save = 0.0
    try:
        while True:
            n = scan(st, watch)
            now = time.time()
            if n or now - last_save > 30:
                save_state(st)
                last_save = now
            if not watch:
                heartbeat()
                break
            if now - last_beat > 60:
                heartbeat()
                last_beat = now
            time.sleep(3)
    except KeyboardInterrupt:
        pass
    finally:
        save_state(st)
        try:
            if LOCK.read_text() == str(os.getpid()):
                LOCK.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
