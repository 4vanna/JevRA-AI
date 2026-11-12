# JevRA AI

<<<<<<< Updated upstream
## 실행 방식
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python src/preprocess/run.py <프로필.md> --out out
```

## 폴더 구조
```text
JevRA-AI/
├─ .github/                   # PR·이슈 템플릿, Jira 연동 워크플로
├─ README.md
├─ requirements.txt
├─ .env.example               # API 키 이름만 (값은 비움)
├─ .gitignore
├─ docs/
│  └─ normalization_policy.md # 정규화 기준
├─ config/                    # 시스템이 읽는 것
│  └─ standard.yml            # 표준 목록
├─ generator/                 # 가상 데이터 생성 전용 (시스템은 안 읽음)
│  ├─ variant_rules.yml       # 표기 변형 규칙
│  ├─ variant_seeds.yml       # 별칭 파일
│  └─ generate.py             # 가상 프로필 생성 스크립트
├─ src/                       # 시스템 코드
│  └─ preprocess/
│     ├─ parser.py            # P1 파싱: 프로필 Markdown → 표 행
│     ├─ preprocess.py        # P2·P3 전처리: 정리값·비교용 키·mention
│     └─ run.py               # 실행 진입점
└─ data/
   ├─ generated/              # 가상 프로필 V001.md ~ V200.md
   └─ gold/                   # 정답지 gold_normalize.jsonl
```

## 주의 사항
- API 키는 .env에만, 저장소에 올리지 않음
- 샘플 프로필(P01~P10)은 올리지 않음
- 정답지(data/gold/)는 평가에만 사용
=======
프로필 데이터 전처리와 AI API 서버를 관리하는 저장소입니다.

현재 API 서버는 상태 확인용 `/health`를 제공하며,
전처리 기능과 API 서버의 연결은 이후 작업에서 진행합니다.

## 실행 환경

- Python 3.12 기준
- FastAPI
- Uvicorn
- Docker

## 로컬 환경 준비

저장소 최상위 폴더에서 실행합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## API 서버 실행

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

### 상태 확인

접속 주소: http://localhost:8000/health

```bash
curl http://localhost:8000/health
```

정상 응답:

```json
{"status":"ok"}
```

현재 `/health`는 HTTP 서버 응답 여부만 확인합니다.
모델 실행, DB 연결, 외부 LLM API 호출 상태는 검사하지 않습니다.

## 프로필 전처리 실행

전처리 코드인 `preprocess/run.py`가 준비된 환경에서 실행합니다.
아래 파일 경로는 처리할 프로필의 경로로 바꿉니다.

```bash
python preprocess/run.py "경로/프로필.md" --out out
```

## Docker 실행

아래 명령은 저장소 최상위 폴더에서 실행합니다.

### 이미지 빌드

```bash
docker build -t jevra-ai:local .
```

### 컨테이너 생성 및 실행

```bash
docker run -d \
  --name jevra-ai-local \
  -p 8001:8000 \
  jevra-ai:local
```

- 컴퓨터에서 접속하는 포트: 8001
- 컨테이너 내부 서버 포트: 8000

### 상태 확인

```bash
curl http://localhost:8001/health
```

정상 응답:

```json
{"status":"ok"}
```

### 실행 로그 확인

```bash
docker logs jevra-ai-local
```

### 컨테이너 중지 및 재시작

```bash
docker stop jevra-ai-local
docker start jevra-ai-local
```

현재 Docker 이미지는 기본 API 서버를 실행하는 구성입니다.
전처리 실행 코드와 관련 파일은 이후 연동 시 이미지에 추가합니다.

## 폴더 및 파일 구성

### API 서버

- `main.py`: FastAPI 서버와 상태 확인 API
- `requirements.txt`: Python 의존성
- `Dockerfile`: API 서버 이미지 빌드 및 실행 설정
- `.dockerignore`: Docker 빌드에서 제외할 파일 설정

### 전처리 관련 구성

- `docs/`: 정규화 기준
- `config/`: 표준 목록
- `generator/`: 가상 데이터 생성 전용
- `preprocess/`: 파싱·전처리

전처리 관련 폴더는 해당 기능 코드의 반영 여부에 따라 존재합니다.

## 환경변수 및 주의 사항

- 현재 기본 API 서버 실행에는 별도 환경변수가 필요하지 않습니다.
- API 키는 `.env`에서 관리하고 저장소에 올리지 않습니다.
- 필요한 변수 이름과 예시 값은 `.env.example`에 작성합니다.
- `.venv/`와 `__pycache__/`는 저장소에 올리지 않습니다.
- 샘플 프로필(P01~P10)은 저장소에 올리지 않습니다.
- 정답지(`data/gold/`)는 평가에만 사용합니다.

## 검증 결과

- 로컬 API 서버 실행 및 `/health` 정상 응답 확인
- Docker 이미지 빌드 성공
- Docker 컨테이너 실행 및 `/health` 정상 응답 확인
>>>>>>> Stashed changes
