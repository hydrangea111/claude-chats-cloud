import sys
import time
sys.path.insert(0, r"C:\Users\nick3\chat-cloud")
import fbtoken

P = "dh-claude-chats"
r = fbtoken.call("POST", "https://serviceusage.googleapis.com/v1/projects/%s/services/firestore.googleapis.com:enable" % P, {})
print("enable:", r.get("name", r)[:80] if isinstance(r.get("name", ""), str) else r)
for _ in range(20):
    time.sleep(3)
    s = fbtoken.call("GET", "https://serviceusage.googleapis.com/v1/projects/%s/services/firestore.googleapis.com" % P)
    print(s.get("state"))
    if s.get("state") == "ENABLED":
        break
