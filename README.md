# claude-chats-cloud

내 Claude Code 대화(`~/.claude/projects/*/*.jsonl`)를 Firebase Firestore에 올려 두고, 어디서든 실시간으로 열람하는 개인용 웹 보관함입니다.

- `sync.py` — PC에서 돌리는 동기화 프로그램. 파일 끝만 읽어 새 글만 올립니다(`--watch` 상시 실행, `--reset` 처음부터). 도구 결과·이미지는 올리지 않고, 키·토큰 모양의 글자는 `[숨김]`으로 바꿉니다.
- `web/index.html` — 열람 페이지. 구글 로그인, 본인 계정만 읽기 가능(`firestore.rules`). 브라우저에서는 쓰기 불가.
- `fbtoken.py` — Firebase CLI 로그인 토큰으로 REST를 호출하는 도우미.

본인 사용을 위한 코드이므로 프로젝트 ID, 이메일은 자기 것으로 바꿔 쓰십시오. 라이선스: MIT.
