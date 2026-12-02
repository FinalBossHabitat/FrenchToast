# 🍞 FrenchToast

Python(discord.py) 디스코드 봇 · 접두사 `ㅍ` · Render 배포 지원

## 기능

| 명령어 | 설명 | 권한 |
|---|---|---|
| `ㅍ움짤` + 이미지 | 이미지를 GIF 로 변환해 요청자 프로필·닉네임과 함께 임베드로 출력 | 누구나 |
| `ㅍ거울 <위|아래|왼쪽|오른쪽>` + 이미지 | 원본 이미지를 선택한 방향으로 반사해 붙여 출력 | 누구나 |
| `ㅍ입장설정 #채널 [메시지]` | 입장 메시지 채널/문구 설정 | 서버 관리 |
| `ㅍ퇴장설정 #채널 [메시지]` | 퇴장 메시지 채널/문구 설정 | 서버 관리 |
| `ㅍ입장끄기` / `ㅍ퇴장끄기` | 끄기 | 서버 관리 |
| `ㅍ입장테스트` / `ㅍ퇴장테스트` | 본인으로 미리 보내보기 | 서버 관리 |
| `ㅍ설정확인` | 현재 서버 설정 보기 | 서버 관리 |
| `ㅍ타임아웃 @유저 <시간> [사유]` | 지정 시간 타임아웃 (`30초` `10분` `2시간` `3일` `1시간30분`, 최대 28일), 시간이 지나면 자동 해제 | 멤버 타임아웃 |
| `ㅍ타임아웃해제 @유저` | 타임아웃 즉시 해제 | 멤버 타임아웃 |
| `ㅍ로그설정 #채널` / `ㅍ로그끄기` | 모든 채널의 메시지 작성·수정·삭제를 지정 채널에 기록 | 서버 관리 |
| `ㅍ안드로어 <글>` (`ㅍ안`) / `ㅍ역안드로어 <글>` (`ㅍ역안`) | 안: 영문 자판→한글 (dkssud → 안녕) / 역안: 한글→영문 자판 (안녕 → dkssud), 답장으로도 사용 가능 | 누구나 |
| `ㅍ역할메뉴 [단일\|다중] @역할... [제목]` | 드롭다운으로 역할을 받는 메시지 생성 (단일: 하나만, 다중: 여러 개 토글) | 역할 관리 |
| `ㅍ끝말잇기` | 버튼으로 참가자를 모아 끝말잇기 (혼자 시작하면 봇과 대결) | 누구나 |
| `ㅍ타자` / `ㅍ타자취소` | 한국어 문장 타자 연습 / 취소 | 누구나 |
| `ㅍ참가` / `ㅍ재생 <검색어 또는 YouTube 링크>` | 음성 채널 참가 및 음악 재생 (검색 결과는 드롭다운에서 선택) | 누구나 |
| `ㅍ일시정지` / `ㅍ계속` / `ㅍ배속 <0.5~2>` / `ㅍ스킵` | 재생 제어 | 누구나 |
| `ㅍ반복 [끄기\|곡\|목록]` / `ㅍ목록` / `ㅍ퇴장` | 반복 설정, 재생 목록 확인, 음성 채널 퇴장 | 누구나 |
| `ㅍ도움` / `ㅍ핑` | 도움말 / 지연시간 | 누구나 |

**`ㅍ움짤` 입력 방법**: 이미지 첨부, 이미지 URL, 커스텀 이모지, 또는 이미지가 있는 메시지에 답장하면서 `ㅍ움짤`.
뒤에 텍스트를 붙이면 캡션이 됩니다 (`ㅍ움짤 오늘 점심`). PNG/JPG/WEBP/GIF/APNG/BMP 지원 (움직이는 WEBP·APNG 도 애니메이션 유지).
서버 업로드 한도(기본 10MB)를 넘으면 자동으로 크기를 줄입니다. 봇에 **메시지 관리** 권한이 있으면 원본 명령 메시지는 지워집니다.

**`ㅍ거울` 입력 방법**: `ㅍ거울 위`, `ㅍ거울 아래`, `ㅍ거울 왼쪽`, `ㅍ거울 오른쪽` 중 하나를 입력하고 이미지를 첨부하거나 URL을 붙이세요. 이미지 메시지에 답장하며 사용해도 됩니다. GIF는 첫 프레임을 PNG로 처리합니다.

**메시지 치환자**: `{user}` 멘션 · `{name}` 닉네임 · `{username}` 아이디 · `{server}` 서버 이름 · `{count}` 인원 수
예) `ㅍ입장설정 #환영 {user}님 어서오세요! {server}의 {count}번째 멤버입니다 🎉`

## 1. 디스코드 봇 만들기

1. https://discord.com/developers/applications → **New Application** → 이름 `FrenchToast`
2. **Bot** 탭 → **Reset Token** 으로 토큰 복사 (= `DISCORD_TOKEN`)
3. 같은 Bot 탭의 **Privileged Gateway Intents** 에서 아래 두 개 **반드시 켜기**
   - `SERVER MEMBERS INTENT` (입장/퇴장 감지)
   - `MESSAGE CONTENT INTENT` (`ㅍ` 명령어 인식)
4. **OAuth2 → URL Generator**: scope `bot`, 권한 `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`, `View Channels`, `Connect`, `Speak`, `Manage Messages` → 생성된 URL 로 서버에 초대. `Manage Messages`는 끝말잇기 입력 메시지를 지우는 데 필요합니다.

음악 기능은 `discord.py[voice]`, Wavelink, 별도 Lavalink 오디오 노드와 Lavalink YouTube 소스 플러그인을 사용합니다. Render Blueprint는 봇과 Lavalink 서비스를 함께 구성하고, YouTube 여러 클라이언트와 OAuth 지원을 켭니다. YouTube가 데이터센터 요청을 계속 차단하면 OAuth 인증이 필요할 수 있습니다. 이 경우 주 계정 대신 전용 계정을 사용하고, Lavalink 로그의 기기 인증 안내에 따라 인증한 뒤 발급된 refresh token을 Lavalink 서비스의 `YOUTUBE_OAUTH_REFRESH_TOKEN` 비밀 환경 변수로 등록하세요. OAuth가 차단을 항상 해결해 주는 것은 아닙니다. [YouTube 소스 플러그인 안내](https://github.com/lavalink-devs/youtube-source#using-oauth-tokens)

## 2. 설정 저장용 MongoDB (무료)

Render 무료 플랜은 디스크가 휘발성이라 재시작마다 파일이 사라집니다. 서버별 설정을 유지하려면:

1. https://www.mongodb.com/atlas 에서 무료(M0) 클러스터 생성
2. Database Access 에서 사용자 생성, Network Access 에 `0.0.0.0/0` 추가
3. Connect → Drivers → 연결 문자열 복사 (= `MONGODB_URI`, `<password>` 부분 교체)

## 3. Render 배포

1. 이 폴더를 GitHub 저장소로 push
2. Render 대시보드 → **New → Blueprint** → 저장소 선택 (`render.yaml` 자동 인식). Blueprint는 `frenchtoast` 봇과 `frenchtoast-lavalink` 오디오 서비스를 만듭니다. 배포 후 두 서비스의 공개 주소가 `render.yaml`의 `LAVALINK_URI`와 일치하는지 확인하세요. 이름이 이미 사용 중이라 주소를 바꿨다면 봇 서비스의 `LAVALINK_URI`도 바꾸세요.
3. `DISCORD_TOKEN`, `MONGODB_URI` 입력 → 배포
4. YouTube 차단이 계속되면 Lavalink 로그의 OAuth 기기 인증 절차를 완료하고 발급된 refresh token을 Lavalink 서비스의 `YOUTUBE_OAUTH_REFRESH_TOKEN` 비밀 환경 변수로 등록한 뒤 재배포하세요. OAuth 계정 차단 가능성에 대비해 전용 Google 계정을 권장하며, OAuth가 항상 문제를 해결하지는 않습니다.

### 24시간 깨어 있게 하기

Render 무료 Web Service 는 **15분간 HTTP 요청이 없으면 슬립**합니다. 봇과 Lavalink를 각각 무료로 만들면 두 서비스 모두 슬립할 수 있고, 무료 인스턴스 시간도 두 서비스가 함께 사용합니다. 음악 명령을 처음 실행할 때 Lavalink가 깨어나는 동안 지연될 수 있습니다.

Render 무료 인스턴스 시간은 워크스페이스 단위로 계산됩니다. 두 서비스를 한 달 내내 켜 두려면 무료 시간 한도를 넘기므로 유료 플랜이 필요합니다. Uptime 모니터로 무료 서비스의 슬립을 막을 수는 없습니다.

## 로컬 실행

로그는 콘솔에 출력되며 Render 대시보드의 봇 및 Lavalink 서비스 로그에서 확인할 수 있습니다. YouTube OAuth 인증이 필요하면 Lavalink 로그의 안내를 확인하세요. 기본 레벨은 `INFO`이고, 봇 상세 로그가 필요하면 `LOG_LEVEL=DEBUG`로 설정하세요. Render 무료 서비스의 로컬 파일은 재시작·재배포 후 보존되지 않으므로 로그 파일은 생성하지 않습니다.

```bash
python -m venv .venv
```
```bash
.venv\Scripts\activate
```
```bash
pip install -r requirements.txt
```
```bash
copy .env.example .env
```
`.env` 에 토큰을 넣고:
```bash
python main.py
```
로컬 음악 재생에는 별도로 Lavalink 서버도 실행해야 합니다. Lavalink의 접속 주소와 비밀번호를 `LAVALINK_URI` 및 `LAVALINK_SERVER_PASSWORD` 환경 변수에 설정하세요. 로컬 Lavalink 설정은 `lavalink/application.yml`을 참고하세요.

## 구조

```
main.py            봇 진입점, 에러 처리
keep_alive.py      Render 용 HTTP 서버 (/ , /health)
cogs/welcome.py    입장/퇴장 메시지
cogs/gif.py        ㅍ움짤 GIF 변환
cogs/general.py    도움말, 핑
cogs/games.py      끝말잇기, 타자 연습
cogs/music.py      서버별 음악 재생 및 제어 (Wavelink/Lavalink)
lavalink/          Lavalink Docker 및 YouTube 플러그인 설정
utils/storage.py   MongoDB / JSON 저장소
```
