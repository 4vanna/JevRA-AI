# AI 서버 이미지 빌드와 자동 배포

| 워크플로 | 언제 | 하는 일 |
|---|---|---|
| `build.yaml` (AI Build and Health Check) | `develop`·`main` 대상 PR, `develop` push | linux/amd64 이미지 빌드 → 컨테이너 `/health` 검사 (이미지는 올리지 않음) |
| `deploy.yml` (Deploy AI) | 수동 실행 (`workflow_dispatch`, 아카이브 전 `main` push 자동 배포) | AWS 역할(OIDC) → ECR 로그인 → linux/amd64 빌드 → ECR push (`<ECR_REPOSITORY>:ai-<커밋 SHA>`) → EKS 클러스터의 대상 네임스페이스에 `k8s/ai.yaml` apply (`__IMAGE__`를 이미지 주소로 치환) → rollout 확인 (5분) |

운영 클러스터 종료 이후 `main` 머지 시 불필요한 실패를 막기 위해 현재 `deploy.yml`은 수동 실행(`workflow_dispatch`)으로 전환되어 있다. 재배포 시에는 저장소 Variables를 설정한 뒤 배포용 self-hosted 러너로 수동 실행한다.

배포 대상은 Dockerfile이 실행하는 `main.py`의 FastAPI 서버다 (`src`·`config` 포함). 열린 주소: `GET /health`(배포 검사, `{"status": "ok"}` 고정), `GET /api/v1/health`, `POST /api/v1/normalize`, `POST /api/v1/normalize/hr-decisions`, `POST /api/v1/standards/refresh`, `POST /api/v1/chat`. 형식은 정규화·챗봇 API 명세.

컨테이너 환경 변수 (쿠버네티스 Secret, 이미지·저장소에 넣지 않음): `TYPESAFE_API_KEY`(Jev), `CHATBOT_LLM_API_KEY`·`CHATBOT_LLM_MODEL`·`CHATBOT_LLM_URL`(챗봇 되묻는 문장, 없으면 정해 둔 문구), `CHATBOT_PARSE_MODEL`(챗봇 질문 해석 모델, 기본 gpt-4.1)·`CHATBOT_PICK_MODEL`(표준 ID 고르기 모델, 기본 gpt-4o) (같은 키·주소, 실패하면 `TEMPORARY_ERROR`), `OPENAI_API_KEY`(대체 판정 모델 OpenAI Decisions, 없으면 Jev 실패 시 바로 HR 검토).

챗봇 도구의 BE 데이터 (#141): `BE_BASE_URL`(BE 주소, `/api/v1` 앞까지. 예: 클러스터 안 BE 서비스 주소)이 있으면 사람 검색(`POST /api/v1/employees/search`)·원문 경력서(`GET /employees/{id}/profile`)·구성원 역량(`GET /employees/{id}`)·보유자(`GET /employees/holders`)를 BE에서 가져온다 (`src/chatbot/backend.py`). 없으면 가짜 데이터(개발·테스트). 토큰은 `/api/v1/chat` 요청의 `Authorization: Bearer <사용자 토큰>`을 그 요청의 BE 호출에 그대로 쓴다(저장하지 않음, 보이는 범위는 BE 권한). 사용자 토큰이 없으면 BE를 호출하지 않는다 (개발용 대체 토큰 없음, #214). 로컬에서 실제 BE로 시험할 때는 BE에 로그인해 받은 토큰을 `Authorization` 헤더로 보내고, `BE_BASE_URL`을 비우면 가짜 데이터로 동작한다. `BE_BASE_URL`은 `ai-secret`에 넣으면 `envFrom`으로 들어간다 (매니페스트 수정 없음).

표준 목록 갱신 (BE DB가 원본): `BE_STANDARDS_URL`(BE의 표준 목록 내보내기 주소), `BE_STANDARDS_TOKEN`(있으면 Bearer). AI는 시작할 때 한 번, BE가 `POST /api/v1/standards/refresh`를 부를 때마다 이 주소에서 전체 목록을 가져와 바꾼다 (`src/standards.py`). BE 주소의 응답은 `{"version": "...", "standard": {...}}`이고 `standard`는 `config/standard.yml`과 같은 표·칸 이름 (camelCase여도 됨). 주소가 없거나 가져오기에 실패하면 지금 목록(처음에는 `config/standard.yml`)을 그대로 쓴다. 표가 빠지거나 비었으면 바꾸지 않는다. 지금 쓰는 버전은 `/api/v1/health`와 정규화 응답의 `standardVersion`. 복제본을 늘리면 refresh는 한 파드에만 닿으므로, 그때는 파드마다 부르거나 주기적으로 가져오게 바꾼다. `.env`는 `.dockerignore`로 이미지에서 빠진다.

표준 갱신은 진행 중인 정규화·챗봇·HR 확정 요청이 끝난 뒤 단독으로 적용한다. 일반 요청끼리는 동시에 처리되며, 갱신을 기다리는 동안 새 요청은 잠시 대기한다. 새 표준은 실제 읽기 변환과 관계 ID 검사를 통과해야 한다. 표준·BE 별칭 파일은 모두 준비한 뒤 교체하고, 교체 중 저장 오류가 나면 이전 파일을 복원하며 `500 STANDARDS_STORE_FAILED`를 반환한다. 성공한 갱신은 평가용 고객사·도메인 관계 캐시도 초기화한다. 표준·BE 별칭·버전은 `out/standard/standard.json.snapshot.json`에도 함께 저장하며, 재시작 때 먼저 복원한 뒤 BE 갱신을 시도한다. 이 복원은 해당 파일이 남아 있는 경우에 적용되므로 파드 교체 후에도 유지하려면 `out/standard`와 `out/alias`에 영속 볼륨이 필요하다.

이 잠금은 현재 Dockerfile의 단일 Uvicorn 프로세스 기준이다. 여러 worker가 같은 출력 파일을 공유하는 구성에는 프로세스 간 동기화가 추가로 필요하다. 파일 복원은 실행 중 저장 오류를 처리하며, 프로세스 강제 종료에 대한 다중 파일 트랜잭션은 보장하지 않는다.

주의: HR 확정 별칭(`out/alias/aliases.jsonl`)과 호출 캐시(`out/cache`)는 컨테이너 안 파일이라 파드가 다시 뜨면 사라진다. 별칭 DB 저장(명세 '추가될 기능') 전까지는 볼륨을 붙이거나, 사라져도 되는 상태로 본다. 복제본을 늘리면 별칭이 파드마다 따로 쌓인다.

## GitHub Actions Variables · Secrets

배포(`deploy.yml`)는 GitHub OIDC로 AWS 역할(`${{ vars.AWS_DEPLOY_ROLE_ARN }}`)을 받아 쓰므로 배포용 장기 AWS Secret이 없다. ECR 이미지는 노드 IAM 권한으로 pull하므로 `imagePullSecrets`도 쓰지 않는다 (`k8s/ai.yaml`).

| 구분 · 이름 | 용도 |
|---|---|
| Variable `AWS_DEPLOY_ROLE_ARN`, `ECR_REGISTRY`, `ECR_REPOSITORY`, `EKS_CLUSTER`, `K8S_NAMESPACE` | OIDC 배포 대상 AWS/EKS 설정 (`deploy.yml`) |
| Variable `JIRA_BASE` / Secret `JIRA_EMAIL` · `JIRA_API_TOKEN` | 이슈 생성·종료 시 Jira 연동 (`jira-*.yml`) |

API 키(`TYPESAFE_API_KEY`, `CHATBOT_LLM_*` 등)와 `BE_*` 값은 GitHub Secret이 아니라 쿠버네티스 Secret `ai-secret`에 넣는다. 값을 코드, 문서 또는 Actions 로그에 기록하지 않는다.

## 배포 순서

1. 기능 PR을 `develop`에 반영한다 (`build.yaml`이 이미지 빌드와 `/health`를 검사).
2. `develop`을 `main`에 반영하고, 필요 시 Actions → Deploy AI를 수동 실행한다 (`workflow_dispatch`).
3. Deploy AI가 성공했는지 확인한다 (ECR push → apply → rollout).
4. 아래 확인 명령으로 파드 이미지가 `ai-<커밋 SHA>`인지, Ready인지, `/health`가 응답하는지 확인한다.

## 확인 명령

```bash
kubectl -n <namespace> rollout status deployment/ai --timeout=120s
kubectl -n <namespace> get pods -l app=ai
kubectl -n <namespace> get deployment ai \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="ai")].image}{"\n"}'
kubectl -n <namespace> logs deployment/ai --tail=100
```

Service를 통한 내부 통신 확인 (AI 이미지에 포함된 Python 사용):

```bash
kubectl -n <namespace> exec deployment/ai -- \
  python -c 'import json, urllib.request; r=urllib.request.urlopen("http://ai:8000/health", timeout=5); assert r.status == 200; body=json.load(r); assert body == {"status":"ok"}; print(body)'
```

AI는 ClusterIP로 노출하며 클러스터 내부 주소는 `http://ai:8000`이다. 외부 Ingress 경로는 추가하지 않는다. 기본 FastAPI 서버의 리소스 설정이므로 모델이나 파이프라인을 연결할 때 사용량을 측정하여 조정한다.

## 검증 범위

- PR·`develop` 자동 검사: linux/amd64 이미지 빌드와 컨테이너 `/health` 응답.
- `main` 배포: ECR push, EKS apply, rollout 완료.
- EKS 확인: SHA 이미지 일치, Ready 상태, Service `/health` 응답.
