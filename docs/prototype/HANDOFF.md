> **현재 브랜치 상태 (2026-12-04, JEV-181 / #117)**
> 사용자 테스트를 위해 12/3 17:29 로컬 저장본의 통합 `agent.py`와 데이터·평가·모델 연결 코드를 복원했다. 검색·평가·대화·API 회귀 테스트 75개가 통과했다. 게시용 이슈 브랜치(develop 기반)에서도 전체 테스트 161개를 실행해 실패 0개, skip 1개를 확인했다. 복원 후 실모델 품질은 재검증하지 않았다.
> 아래 12/4 리팩터링·의미 해석 계약·모델 전환 기록은 보관한 실험 이력이며 현재 코드에는 적용되지 않았다. `execution.py`, `presentation.py`, `tool_contract.py`, `interpretation.py`, `model_eval.py`, `build_graph.py`, `qa_run.py`는 이 브랜치에 포함하지 않는다.
> 실행 절차는 [RUN.md](RUN.md), 모델 비교 기록은 [model-eval/summary.md](model-eval/summary.md)를 기준으로 한다. 복제본·백업·전체 평가 산출물의 로컬 절대 경로는 작성 당시 환경에만 해당한다.

# 다음 에이전트를 위한 인계

최종 갱신: 2026-12-04 코드 리뷰 수정 완료. 개발 중 작업 단위가 끝날 때 이 문서의 상태·다음 작업·검증을 갱신한다.
사용자는 한도/문맥 종료 시 갑자기 중단하지 말고 다음 에이전트가 이어받을 수 있게 인계를 요구했다.
실행·검증 명령은 RUN.md, 프론트 계약은 /private/tmp/jevra-agent-prototype/docs/prototype/FRONTEND.md.

## 12/4 Claude 작업 (진행 중) — 정규화 그래프 + 실사용 질문 검증 + 아침 보고서

사용자 요청(Claude 세션): 정규화 결과(jev_all3.jsonl)로 그래프 생성, 이번 세션 Jev 사용 허용, 병렬 가능한 건 herdr 패인 서브에이전트로, 검증 질문을 실제 테스트, 아침 보고서(문제·원인·개선). 한도 시 초기화 후 이어서.

- 아래 Codex 절의 기존 코드·문서는 건드리지 않고 새 파일만 추가: prototype/build_graph.py, prototype/qa_run.py, out/prototype/overnight/*.
- 버전 맞춤: AI 저장소 out/preprocessed(11/17)는 옛 MD 기준이라 jev_all3(11/30)와 행 번호 불일치 → src/preprocess/run.py를 현재 MD로 다시 돌려 out/prototype/overnight/pre/ 에 저장(원본 out/ 무변경). 43,025 mention 전부 ID·원문 일치.
- 그래프: out/prototype/overnight/graph-normalized.json. 참여 3,946(목업 3,535), 프로젝트 2,171(미해결 623 별도 노드), 기술 미해결 500/12,562. Java 프로젝트 수 200명 전원 MD와 일치(목업 25명 불일치).
  Kafka 54명 차이는 "Kafka Connect"(S157)≠"Apache Kafka"(S443) 표준 분리 때문(정규화는 gold와 일치) → 기술 계층 문제. 정규화 정확도 decision=gold 97.8%, HR_REVIEW 1,176.
- 실행 중 화면·서버는 아직 목업 그래프(교체 미실행). 교체: 서버 PROTOTYPE_GRAPH_PATH=out/prototype/overnight/graph-normalized.json 재시작 + FE web/public/prototype/graph-export.json 교체(목업 백업).
- 결정 충돌 발견: Codex 절 "검색의 숨은 프로젝트 건수 산점도 제거"는 decisions.md "복잡한 검색에도 산점도"(사용자 결정)와 반대. 되돌리지 않고 보고서에 올림.
- herdr 패인 에이전트(Claude, auto): normq(w4:pA → normalization-quality.md), qa1(w4:pB, 추천·실제 Jev ≤300회 → qa-recommend.md), qa2(w4:pC, Jev 차단 → qa-search.md). 공통 규칙 out/prototype/overnight/COMMON.md.
- 완료: 세 보고서(out/prototype/overnight/normalization-quality.md·qa-recommend.md·qa-search.md) → 종합 docs/prototype/REPORT-2026-12-04.md.
  normq가 찾은 build_graph 기술 이름 버그 수정·재생성(tests/test_prototype_build_graph.py 3개 통과). 패인 에이전트 3개는 작업 완료(idle).
- 다음: REPORT 5장 사용자 결정 대기(검색 산점도 충돌, 기술 계열, 측면 분할, 해석 모델). 화면 그래프 교체는 미실행.
- 12/4 오전 추가: 해석 모델 7종 비교(REPORT 8장, model-eval/summary.md). gpt-4.1·gpt-6.2-sol·o3·gpt-5.4가 86%로 동률, gpt-4.1이 가장 빠르고 저렴. 기본 모델은 아직 gpt-4o-mini(.env) — 바꾸려면 CHATBOT_LLM_MODEL=gpt-4.1.
  runtime.py(gpt-5/o 인자, gpt-6 Responses API), tool_contract.py(report_interpretation 도구), agent.py(해석 누락 시 1회 강제 호출), data.py·execution.py(빈 값=조건 없음) 수정. 테스트 124개.

## 최신 인계 — 12/4 코드 리뷰 수정·문제 원인 정리

사용자 요청: 원본/main 변경 없이 복제본의 앞선 코드 리뷰를 수정하고, 제시한 세 실패 화면을 포함하여 문제와 원인을 정리한다. 원본 AI/FE/BE, MD·제공 graph·정규화 산출물은 변경하지 않았다. 커밋·푸시·main 반영 없음. AI 복제본 `/private/tmp/jevra-ai-prototype`, 브랜치 `prototype/agent-chat`. 변경 파일은 기존부터 untracked이므로 `git diff`만으로 전체 변경을 확인할 수 없다.

### 이번에 수정한 것

- 역할 대안 OR. AA/TA/SA/DA 중 하나를 수행한 후보가 남는다. skills 등 다른 목록과 필드 사이는 AND. 같은 프로젝트는 `filters.sameProject=true`로 한 participation에서 검증한다. `project_count`와 존재 확인도 역할 OR로 맞췄다.
- 검색의 숨은 프로젝트 건수 평가·산점도·순위를 제거했다. 단순 조건 검색은 검색 결과만 반환한다. 별도 평가가 실행됐을 때만 평가 순위·산점도를 생성한다.
- `candidate_scope=all/current_search/previous_results`를 도입했다. legacy `use_previous_results=true`는 이번 검색이 있으면 이번 검색 결과, 없으면 이전 표시 후보로 연결한다. 빈 범위가 전체로 확장되지 않는다.
- Noul/count 모드별 지침·도구 설명을 실행 모드와 일치시켰다. 도구 필터 스키마와 실제 지원 필터 목록을 검사한다. 도구 인자의 객체·배열·필수·알 수 없는 키·enum·범위를 실행 전에 검증한다.
- `우리 팀`의 팀 정보가 없으면 전사 검색·평가를 차단한다. 재질문 중 정보 없는 위임 응답은 서버에서 제어하며 두 번 뒤 보류한다. 동일 프로젝트 요구가 오류 복구 중 빠지면 실행을 차단한다. 이 가드는 특정 명시 표현에 대한 보호이며 모든 자연어의 의미 검증을 대체하지 않는다.
- 평가에 monotonic deadline을 전달한다. 남은 시간으로 HTTP timeout을 제한하고 미완료 작업은 failed/null로 반환, queued 작업을 취소한다. 진행 중인 Python 스레드/HTTP를 강제로 없애는 구현은 아니다.
- JSON 배열·null 등 비객체 최종 응답과 잘못된 도구 호출 형식을 notice로 처리한다.
- Agent(세션/모델 루프), ToolExecutor(범위/실행/평가 연결), ResponseRenderer(서버 안내/표/FE 응답), tool_contract(스키마/지침/검증)로 분리했다. turn dict 공유는 남는다.
- 성공적으로 평가한 단일 후보를 “평가 완료자가 없음”으로 잘못 안내하던 문구도 고쳤다.
- 잘못된 집계 필터를 성공한 0명 집계로 취급하지 않는다. 검색 0명 안내는 제공 그래프에서 미확인임을 명시하고 실제 경험 부재로 단정하지 않는다. 빈 집계도 분포를 만들지 못했다고 안내한다.

### 검증

- AI: data/evaluation/agent/api/review **105개 통과**.
- FE: `npm test` **78개 통과**(prototype 19개 포함), `tsc -b`, prototype Vite build 통과. FE 소스는 이번 작업에서 수정하지 않았다.
- 실제 LLM으로 세 사례 재검증. 초기 실제 검증에서 스텁이 놓친 잘못된 sameProject 위치·오류 뒤 조건 삭제·백엔드 필터 오해를 발견하고 보강했다.
- 최종 실제 LLM 결과: 우리팀 재질문 → 정보 없는 답변 두 번 뒤 보류; 같은 금융 프로젝트 Java+Kafka는 올바른 필터로 조회하여 제공 그래프 0명; 백엔드 역할 56명의 기술 분포만 집계. 0명은 MD까지 대조한 경험 부재의 확정이 아니다.
- 실제 LLM 검증에서 Jev는 차단 대역을 사용했다. **이번 작업 실제 Jev API 호출 0회**. Noul 제공자 품질을 실제 호출로 재검증한 것은 아니다.
- 산출물 `out/prototype/review-live-smoke.json`(gitignored). 이 파일의 0명 모델 원문은 마지막 서버 표현 보강 전 기록이며, 해당 표현 보강은 회귀 테스트로 검증했다.
- 실행 명령: `PYTHONDONTWRITEBYTECODE=1 /Users/choseonjeong/Documents/GitHub/JevRA-AI/.venv/bin/python -m unittest tests.test_prototype_data tests.test_prototype_evaluation tests.test_prototype_agent tests.test_prototype_api tests.test_prototype_review`.

### 미해결·다음 작업

1. **Noul 근거 부족 별도 판별은 미구현이다.** 현재 Noul false에 근거 없음/미충족이 섞이고 정상 확률이면 evaluated다. 별도 support 판별/근거 인용 계약부터 설계·검증해야 한다. 기존 상태/UI가 있다고 완료된 것으로 말하지 않는다.
2. 그래프와 MD 누락·불일치, 과거 judge와 현행 preprocess 버전 불일치. 전체 재정규화부터 실행하지 말고 MD·표준·전처리·판정 입력 출처를 맞춰 재사용 범위를 정한다. 상세 근거·수치는 ISSUES_AND_CAUSES.md 참조.
3. ID순 Jev 최대60명 정책, 지목 비교의 이전 검색 범위 제한은 이번에 유지했다. 제품 정책 합의가 필요하다.
4. 기준의 의미적 원문 근거 검증, 복합 조건 분해의 관계 보존, 두 축만으로 순위 결정 시 다른 필수 판단 항목 처리, 임시 상관관계 임계값은 남아 있다.
5. FE 빈 차트 안내·관계형 라벨 밀도는 팀원 화면에서 추가 검토. 이번에 FE 소스·팀원 그래프 교체는 하지 않았다.
6. 플로우차트는 이전 작업 v3이며 이번 코드 수정(검색의 자동 건수 산점도 제거 등)에 맞춘 추가 외부 편집은 하지 않았다. 코드와 문서가 최신이다.

전체 문제/원인/영향/상태 보고서: `ISSUES_AND_CAUSES.md`. 인계를 읽을 다음 에이전트는 과거의 “모두 동작”·Score 설명·검색 자동 산점도 기록보다 이 최신 절과 현행 코드를 우선한다.

## 과거 상태·실행 기록 (2026-12-03, 아래의 최신 수정 기준이 우선)

당시 프로토타입 검증 기록이다. 모든 자유 질문이 올바르게 동작한다는 뜻이 아니다. 최신 문제·미구현 범위는 위 최신 인계와 ISSUES_AND_CAUSES.md를 기준으로 한다.

- AI: prototype/{runtime,data,evaluation,agent,server,smoke,diagnostics}.py. 기존 main.py·정규화는 무변경.
- FE: web/prototype.html 별도 진입점. 기존 앱 파일 무변경(.gitignore 1줄 수정만).
- 회귀: AI 82개 통과(data/evaluation/agent/api), FE 19개 + tsc + build 통과.
- 척도 prototype-score-v0.2(12/3 저녁). 흐름도: 구글 드라이브 플로우차트.drawio "페이지-6"(v2). 분기가 아니라 "LLM 판단 → 도구 실행 → 더 필요하면 반복" 루프 + 골라 쓰는 도구 상자 + 실제 조합 예시. 다른 페이지 무변경 확인.
- Jev 키: 사용자가 12/3 갱신. diagnostics 1건 정상(jev-1.13.0).

### 실제 호출로 확인한 것 (12/3)

| 검증 | 결과 | 저장 |
|---|---|---|
| 1. Java·Kafka·금융 3명 추천 (프록시 5174→8001→LLM→Jev) | 20명 Jev 평가, 축 Kafka×금융, 산점도 ready, 3명 표시 | out/prototype/jev-e2e.json |
| 2. 그중 앞 두 사람 비교 | compare_people, V026·V022 비교표 | 같은 파일 |
| 3. 전사 기술·도메인 분포 | aggregate 2회, 표 응답 | out/prototype/q3-aggregate.json |
| 4. V113 역할·기술 | get_career_evidence, V113 카드+MD | out/prototype/q4-employee.json |
| 5. 기준 없는 성장정체 → "알아서"/"대충" | 되묻기 2회 후 notice, Jev 호출 없음 | out/prototype/q5-clarify.json |
| Chrome 브라우저 QA | 질문 입력(한글 정상)·답변·카드·산점도 표시·산점도 버튼→카드 선택·관계형 노드 클릭→카드 선택, 콘솔 에러 없음 | - |

Jev 사용량(12/3): 추천 1회 20건 입력 189,862/출력 3,158 토큰, Q5 수정 전 오동작 20건 입력 81,111/출력 1,118,
브라우저 QA 추천 1회 최대 20건(일부 캐시). 같은 payload는 원본 Jev transport 캐시로 재호출하지 않는다.

### 12/3 수정

- 검색 pool이 잘렸을 때 같은 안내가 두 번 나오던 문제: agent.py의 중복 note 제거(data.py note만 사용). 회귀 추가.
- 직원 단독 조회(get_career_evidence)에서 카드가 비던 문제: 검색·비교 없이 조회한 직원을 카드로 반환. 회귀 추가.
- Q5 오동작: 되묻기에 "알아서"라고 답하자 모델이 "경력이 정체된 사람" 기준을 지어내 20명 Jev 평가·순위 제시.
  시스템 지침에 "기준 없는 답이면 기준을 지어내 평가하지 않는다" 추가 → 재실행 시 되묻기2회 후 notice. 서버 강제는 아님(LLM 지침).

### 12/3 저녁 — 척도 v0.2 + 서비스 목표대로 산점도 (사용자 결정: 제안 A·B·C 모두 적용)

- 원인(사용자 지적 "모두 백점이면 척도 잘못"): ①검색으로 거른 존재 조건(Kafka) 재평가 → 전원 100 ②2단계 존재 척도의 소수 점수(Java 84)는 사실상 "있을 확률" ③풍부함 최상단(2개 이상 프로젝트)이 24~35년차에겐 전원 도달.
- A·B: 있음/없음(experience_exists)은 점수·축이 아님. match 있으면 데이터로, 없으면 Jev choice로 충족 확인 → 미충족 제외(evaluation.check_requirements).
- C: 풍부함+match는 코드로 서로 다른 프로젝트 수를 세어 0·1·2·3~4·5~7·8건+ → 0·20·40·60·80·100점(Jev 0회). 근거: Java·Kafka·금융 48명 금융 프로젝트 수 사분위 1/2/3, 전체 공공 2/4/7. match 없으면 같은 6단계로 Jev.
- 서비스 목표: 조건에 맞는 전원을 검색·평가해 산점도에 흐린 점, 상위 10명(요청 시 N명) 강조. 검색 pool 20명 제한 제거. Jev 필요한 항목만 최대 60명(PROTOTYPE_JEV_LIMIT).
- 실호출(Jev 0회): Java·Kafka·금융 3명 → 금융 풍부함 1항목, 9·11·5건 → 100·100·80점, 관계형만(항목1 규칙). "금융·공공 모두 풍부한 Java 개발자" → 86~87명 산점도, 10명 강조. Chrome 확인.
- 그 외: 카드에 "60.0점 · 3건" 표시, health 척도 버전 동기화, agent.py 일본어 안내문을 한국어로 수정.

### 12/3 밤 7 — 코드 리뷰 반영 (사용자 "ㅇㅇ")

- 반영: ①평가 전원 실패면 notice·"순위를 매기지 못했습니다", 일부 실패면 "N명 중 평가를 마친 M명" ②해석 조건은 질문마다 새로(이전 질문 조건이 남지 않음)
  ④LLM 지침·도구 설명·HANDOFF·FRONTEND의 "확률 아님"을 Noul %로 수정 ⑤응답에 matchedCount, 카드 제목 "조건에 맞는 N명 중 M명 표시"(resultHeading.ts)
  ⑦성공한 데이터 도구가 없으면 notice ⑨주의 문구 전부 + 응답 notes 필드 ⑩표시 1명이어도 점이 2개 이상이면 산점도 전송. 경력 조건 중복 표시 수정.
- 미반영(사용자 결정 필요): ③Jev 60명 한도의 ID 순 편향(되묻기/전원 평가/안내만) ⑥검색 뒤 이름 지목 비교가 막힘(지목하면 범위 무시로 바꿀지)
  ⑧목록 중복·단어 자르기 불일치 ⑪Jev 시간 제한 없음. 흐름도 페이지-6 Noul 반영 갱신도 남음.

### 12/3 밤 6 — 필터 조건은 Jev 제외, 판단 조건은 측면별로 나눔, 코드 리뷰

- 데이터로 확인되는 있음/없음(match 있음)은 Noul 모드에서도 코드로 거르기만 함. Jev는 판단 조건만.
- 판단 조건의 match에 종류가 2개 이상이면 서버가 측면별 Noul 항목으로 나눔(예: Java 경험 / 결제 업무 경험). LLM 지침·aspects 필드만으로는 안 나눠짐(실측).
  실측: LLM 1회 3천 토큰, Jev 29회 입력 337,534·출력 1,218, 축 Java 경험 × 결제 업무 경험, 29명 중 10명 강조.
  한계: match에 없는 측면(이번엔 "설계")은 따로 나뉘지 않고 원래 조건 문장 맥락으로만 들어감.
- 이번 대화의 Jev 실호출 합계(대략): 비교 2회 58, 화면 2회 최대 58, 측면 분리 검증 4회 중 3회 87(1회 캐시) → 약 200회.
- 코드 리뷰(서브에이전트) 결과 미반영 항목: ①평가 전원 실패에도 "정렬했습니다" ②앞 질문 해석 조건이 다음 질문에 남음 ③Noul 60명 한도가 ID 순 편향
  ④지침·문서에 "확률 아님" 잔존 ⑤카드 제목 인원이 표시 인원 ⑥검색 뒤 이름 지목 비교가 막힘 ⑦도구 전부 실패해도 answer ⑧목록 중복·단어 자르기 불일치
  ⑨주의 문구 5개 제한 ⑩표시 1명이면 산점도 전체 생략 ⑪Jev 시간 제한 없음. 사용자에게 반영 범위 확인 중.

### 12/3 밤 5 — 화면 평가 Noul 적용, 그래프 재구성 검토

- 추천 평가 기본값 Noul(PROTOTYPE_SCORING=noul, count로 되돌릴 수 있음): evaluation.evaluate_noul. 요구조건마다 Jev Noul → 0~100%.
  있음/없음 거르기·검색조건별 프로젝트 수 축은 Noul 모드에서 쓰지 않음(요구조건 = 축 후보). 산점도 metric=fit_probability, 표·카드·축 %.
- 버그 수정: LLM이 requirement를 "있음"·"풍부한 경험"처럼 짧게 넣어 Noul이 전원 87~92%로 나옴 → 질문에 항목 이름을 함께 넣음 + 도구 설명에 "조건 문장 전체".
  수정 후 화면 값이 비교 스크립트와 일치(V026 49%·97%, V013 38%·94%).
- Chrome 확인: 29명 % 산점도, 상위 10명 강조. 브라우저 실행 2회(1회차 버그 상태)로 Jev 최대 58회(2회차는 비교 실행과 같은 요청이라 캐시 가능).
- 그래프 재구성 검토: 완전 정규화 결과는 V072뿐. preprocessed 200명 + 별칭표만으로는 기술 언급 74% 연결, Kafka 재구성>그래프 51명·<그래프 43명 → 해결 아님.
  근본 해결은 200명 정규화(LLM/Jev) 후 그래프 생성. 사용자 결정 대기.
- 흐름도(drawio 페이지-6)의 "깊이=Jev 5단계·풍부함=프로젝트 수"는 Noul 적용 전 내용. 갱신 필요.

### 12/3 밤 4 — Jev 컨텍스트 순서 (보유기술 → 프로젝트), 그래프 데이터 누락 발견

- 원인: Jev 컨텍스트(catalog.evidence)가 질문 단어 겹침 순으로 MD 34줄 + 그래프 기록 12개를 골랐음. "경험·사용·Java" 같은 흔한 말이 자리를 채워
  V148·V162의 보유기술표 "Kafka | 상/중" 행이 빠짐 → Noul Kafka 3~4%.
- 수정(사용자 제안 "보유기술 다음이 플젝내역"): 섹션 고정 순서 — 기본정보 → 보유역량 및 기술(보유기술표 전체) → 프로젝트 수행이력(원문, 넘치면 조건 이름이 든 행 먼저) → 프로필 → 경력 및 이력 → 그래프 기록(남는 자리). 16,000자. MD 16,000자 초과 16명.
- Noul 재실행(Jev 29회, 입력 336,287·출력 1,218): V148 Kafka 4→89%, V162 3→72%. 결과 out/prototype/noul-compare.md, 이전은 noul-compare-v1.md.
- 발견(결정 필요): 그래프(graph-export)의 프로젝트 기술(skillIds)이 MD보다 적음. Kafka 57명, Java 25명이 MD 프로젝트 행에 더 있음(반대 0명).
  코드 프로젝트 수 셈은 그래프 기준이라 과소. 예 V181 그래프 Kafka 프로젝트 0건, MD 행에는 있음.
  선택지: MD 프로젝트 행을 표준 별칭으로 셈 / AI 정규화(그래프 생성) 수정 요청 / 해당 항목은 Jev로.

### 12/3 밤 3 — 문자열 의존 제거, 그래프 초점·분포 막대, Noul 1차 결과

- 문자열 의존 제거(사용자 요청): agent.py에서 정규식 전부 삭제. 답변 문장 주체는 실행한 도구로 결정(_answer_text 한 곳).
  "N명" 정규식 대신 도구 display_limit 사용, "N년" 정규식 가드 삭제 → minCareerYears를 쓰면 화면 조건에 "경력 N년 이상" 표시.
  표(순위·비교·분포)는 항상 서버(_ranked_table/_comparison_table/_aggregate_table).
- 비교 응답에 focusEmployeeIds → 그래프에 비교 대상만. 분포 응답에 distributions → 막대 그래프 화면(분포 막대 버튼, 자동 전환). Chrome 확인.
- 남은 점: 분포 질문에서 gpt-4o-mini가 묻지 않은 차원(도메인·고객사)도 집계함. 지침으로 못 막음.
- Noul 1차(Jev 29회, 입력 242,222·출력 1,218 토큰): out/prototype/noul-compare.md. Kafka 3~98%(평균 85), Java 결제 설계 6~52%(평균 24).
  Noul 상위5 V026·V013·V181·V113·V023, 프로젝트 수 상위5 V192·V113·V121·V023·V026 → 3명 겹침.
  V181은 그래프상 Kafka 프로젝트 0건인데 Noul Kafka 92%(MD 서술에서 읽음). V148·V162는 Kafka 보유 기술이지만 Noul 3~4%(근거 서술 없음).
- 리뷰(다른 창) 항목 중 문자열 의존만 반영. agent.py 분리·turn dataclass·projectCount 이름 겹침·MATCH_FIELDS 중복·테스트 대역 통합은 미반영.
- 사용자 질문 대기: "많이 검색되면 전체 명단에서 찾기"의 의미 설명 후 필요 여부.

### 12/3 밤 2 — 숫자는 코드로, 계획은 한 번에, 파싱 프롬프트

- 사용자: "숫자정도는 코드로 계산해서 쓰라고". 추천·검색·분포 답변 문장과 표는 서버가 만든다(LLM 문장 미사용, 비교 서술만 유지).
  열 이름도 실제로 센 조건으로 서버가 만든다(예: "Java·결제 프로젝트 수"). 이전 V107 "Java 기반 결제 9건"은 LLM이 결제를 빼고 Java만 센 것에 LLM 이름표가 붙은 것.
  V107 MD와 그래프의 "결제" 프로젝트는 둘 다 2건으로 일치(사용자가 본 3번째는 카카오페이 거래 이상 탐지로 추정, 이름에 결제 없음).
- 계획 한 번에: LLM이 search+evaluate를 한 응답에 호출 → 서버가 순서대로 실행 → 평가가 포함된 라운드면 추가 LLM 호출 없이 종료. 분포만이면 역시 1회.
  실측(Jev 차단 대역): 추천 LLM 1회 2.7k토큰, 분포 1회 2.5k, 단순 검색 2회 6k.
- 파싱 프롬프트: 기술/도메인/고객사/업무 키워드/역할/경력 연수/인원/정도(풍부=프로젝트 수, 깊이=Jev) 표와 예시. 설계 → roles AA·TA·SA·DA. match·검색에 roles 지원.
- 검색 조건 하나하나도 자동으로 "프로젝트 수" 항목이 되어 조건이 여러 개면 산점도가 생긴다. 전원 0건인 항목은 답변에 명시.
- Noul 비교: prototype/noul_compare.py 작성(원래 기획: 항목별 적합 확률 %). 실제 Jev 실행은 권한 거부로 미실행 → 사용자가 실행. 명령은 RUN.md.
- decisions.md 미기록 사실 확인: 이번 대화의 결정은 사용자 확인 후 기록 예정(planning-products 규칙: 쓰기 전에 보여주기).

### 12/3 밤 — 사용자 테스트 실패 수정

- "Java 결제 설계 풍부 + Kafka" 추천이 "후보 없음": ①"결제"는 표준 기술·도메인이 아니라 프로젝트 이름에만 있음 → match/검색 필터에 keywords(프로젝트 이름) 추가, 표준에 없는 말은 이름에서 찾음 ②있음/없음 확인이 프로젝트 기록만 봐서 Kafka 보유자 29명을 잘못 제외 → 검색과 같은 기준(보유 기술+프로젝트)으로 ③LLM이 minCareerYears 0을 넣어 거부되며 단계 소진 → 0은 조건 없음 처리 ④평가 실패를 "후보 없음"이라 말하지 않게 지침·안내 추가.
- 조건 2개 이상 검색은 Jev 없이 조건별 프로젝트 수를 축으로 산점도·정렬(search_people 안에서). 있음/없음 조건도 거르기 + "(프로젝트 수)" 축으로 함께 사용.
- LLM이 답변에 직원별 숫자를 틀리게 쓰고 순서도 바꿈(V113 "결제 25건" 실제 0) → 순위·점수·건수 표는 서버가 붙이고, 표가 있으면 LLM 문단 중 직원ID가 든 문단은 제거(비교 서술은 유지).
- LLM 반복 상한 8 → 4. 실측: 질문당 LLM 1~3회, 입력 2천~2만2천 토큰. 최대 비용 요인은 Jev(1명당 입력 약 9,500토큰)이며 개수 기반 항목은 Jev 0회.
- 실호출 QA는 Jev를 막은 대역으로 실행(시도 0회 확인). "설계" 깊이는 아직 측정 안 함(Jev 필요, 비용 승인 대기).
- 미해결(사용자 확인 대기): 화면 2~4번 지적 "보기도 힘들고 검색도 안 됨" — 비교 시 그래프가 비교 2명이 아닌 검색 10명 표시, 분포 질문에 전체 그래프 그대로, 137명 검색에 10명만 표시.

### 관찰했지만 고치지 않은 것 (판단 필요)

- 풍부함 점수가 20점 단위라 산점도에서 여러 명이 같은 점에 겹친다(87명 → 약 25개 위치). 겹친 인원 수 표시나 약간 흩뿌리기 검토.
- 같은 구간(예: 9건·11건 → 100점)은 동점이라 직원 ID 순. 건수로 동점 정렬할지 결정 필요.
- 깊이(Jev) 항목이 있는 질문은 조건 맞는 인원만큼 Jev 호출(최대 60). 아직 실호출 안 함 — 비용 확인 후 실행.
- 카드 본문(LLM 문장) 금융 99.2점 vs 점수표 99.3점: 원값 99.25의 반올림 차이.
- 해석 조건 표시가 "금융 프로젝트 경험(선호)"로만 나와 "풍부함"이 빠짐. 실제로는 금융 경험 존재는 필수로 검색, 풍부함은 평가. LLM 문구 문제.
- 관계형 그래프는 응답 직후 레이아웃이 조금 더 움직여 직후 좌표 클릭이 빗나갈 수 있음(자동화 시 주의).

## 남은 작업

1. 위 "판단 필요" 항목을 사용자에게 보여주고 고칠지 결정.
2. 사용자 체험: http://127.0.0.1:5174/prototype.html 에서 직접 질문해 보기.
3. 보존: 두 복제본이 /private/tmp라 재부팅 시 사라질 수 있다. 이동/커밋 위치는 사용자 결정. 원본·main 반영은 미승인.

## 실행 중인 서버 (12/3 16시 확인)

- AI 8001: reloader PID 32111 + worker(reload마다 바뀜, 확인 시 38424). 두 PID가 8001에 보이는 것은 정상(부모·자식).
- FE 5174: node PID 17323.
- 재개 시 lsof -nP -iTCP:8001 -iTCP:5174 -sTCP:LISTEN 으로 먼저 확인, 무조건 중복 실행하지 말 것.

## 위치

| 대상 | 경로 / 상태 |
|---|---|
| AI 작업 복제본 | /private/tmp/jevra-ai-prototype, branch prototype/agent-chat, base 74c23e3 |
| FE 작업 복제본 | /private/tmp/jevra-agent-prototype, branch prototype/agent-chat, base 5c61508 |
| 원본 AI | /Users/choseonjeong/Documents/GitHub/JevRA-AI — 변경 금지 |
| 원본 FE | /Users/choseonjeong/Documents/GitHub/JevRa-Client — 변경 금지 |
| 원본 BE 참고 | /Users/choseonjeong/Documents/GitHub/JevRA-Server, base 118ad59 — 변경 금지 |
| 제공 그래프 데이터 | /Users/choseonjeong/Downloads/graph-export.json |
| 화면 영상 | /Users/choseonjeong/Downloads/화면 기록 2026-12-02 오전 9.25.35.mov |
| 영상 프레임 | /private/tmp/jevra-video-reference/frame-01.jpg ~ frame-03.jpg |

원본 변경·원격 push·commit·main 병합 없음. 두 복제본 모두 신규 파일은 untracked 상태.
FE .DS_Store untracked 존재. 커밋에 포함하지 말 것.

## 목적

완성형 운영 시스템이 아니라 챗봇 기획 검증용 로컬 프로토타입.
실제 LLM의 도구 선택·조합 + 기존 AI 파트 제공 데이터 + 실제 Jev 항목별 Score를 사용한다.
자유로운 복합·후속 질문에서 응답·관계형 그래프·산점도가 일관되게 연결되는지 본다.
프론트는 팀원 영상의 화면을 참고하는 테스트 harness이며 UI 재기획을 주목적으로 삼지 않는다.
사용자는 일일이 승인을 묻는 진행을 원하지 않는다. 확정 방향 내 구현 세부는 명시적 기본값으로 진행할 수 있다.
가짜 도구 선택·고정 추천·임의 점수로 실제 실행을 대체하지 않는다.

## 반드시 유지할 확정 사항

1. LLM이 도구·작업을 선택하고 실행 결과를 받아 후속 도구 또는 응답을 결정한다. 고정 intent 하나로 모든 복합질문을 강제 분류하지 않는다.
2. LLM이 필수/선호 조건을 문맥으로 구분한다. 해석 조건은 화면에 표시하고 수정 요청 가능.
3. 항목마다 사용자 승인을 요구하지 않는다. 해석이 어려울 때만 최대 2회 되묻는다.
4. Jev는 판단 조건마다 Noul 적합 확률(%)로 평가(12/3 결정, Score·프로젝트 수 방식을 대체). 데이터로 확인되는 있음/없음은 필터만.
5. 질문에서 동적으로 추출한 요구조건을 재사용하고 후보별로 동일한 척도를 사용한다.
6. 경력 근거 중심이며 근거 부족은 null/insufficient_evidence, 모델 실패는 null/failed. 0점과 구분한다.
7. 전체 종합 점수 없음. 항목별 0~100%(Noul 적합 확률). count 모드만 0~100점. 거리값은 노출하지 않는다.
8. 유효 평가값의 표준편차 상위 두 항목으로 축을 고르고 (100,100) 이상점 거리 오름차순. 거리값은 UI에 노출하지 않는다.
9. 후보0 없음 안내, 후보1/평가항목1 관계형만, 항목2 두축, 항목>=3 표준편차 상위2, 모든 항목 std0 동일결과 안내.
10. 관계형/산점도 전환, 동일 점 크기, 직원 ID로 그래프-채팅 카드 선택 연결, 경력 MD는 카드 토글. 별도 노드 상세 UI 없음.
11. 집계·프로젝트 조회에 추천 평가·산점도를 강제하지 않는다.

## 임시 척도 (사용자가 에이전트에게 초안 작성 위임함)

- config/prototype_rubrics.json: prototype-score-v0.2 (v0.1 → v0.2 변경 내용은 위 12/3 저녁 항목).
- 경험 존재 = 충족 확인(점수 아님), 수행 깊이 5단계(Jev), 경험 풍부함 = 프로젝트 수 6구간(코드) 또는 6단계(Jev).
- Jev raw Score=0..K-1, 표시점수=100*raw/(K-1). 보간값 가능. 0,25,50,75,100은 5단계의 기준점.
- 단순 ID 존재/기간/횟수 등 명확한 사실은 코드 계산, 서술 의미·역할 깊이 등은 Jev.
- 단계는 실증 검증된 인사 척도가 아니라 명시적 임시 휴리스틱. 사용자가 추후 항목별로 바꿀 수 있어야 한다.
- SCORE_DESIGN.md에 상세 기준·사용자 예시 적용이 있다. 예시 점수는 실제 Jev 응답이 아니다.

## 임시 정책 — 확정 제품 규칙으로 오인 금지

- 상관관계 .9 이상·완전평가 5명 이상일 때 차순위 축 검토(임시). 사용자 강조 항목 축 우선 지정은 미확정·비활성.
- 동률은 ID 안정정렬, 평가1항목은 점수순, 불완전 평가는 축·거리 순위에서 빼고 뒤에 표시.
- 조건에 맞는 전원이 평가·통계 대상. 표시(강조) 인원은 기본 10명, 평가·통계 뒤 적용. Jev 항목만 직원 ID 순 최대 60명, 넘으면 안내.
- 가용성 실제 일정 데이터 없음. 참여 기간 기반 추정을 확정 가용성과 혼동하지 말 것. 시작/종료 누락은 미상.

## 데이터와 기존 코드에서 주의할 점

- graph-export: nodes 2073(Employee200,Project1631,Skill162,Client80), links9042, dangling0.
- links: PARTICIPATED_IN3535, HAS_SKILL3876, FOR_CLIENT1631. 참여 속성 startDate/endDate/roles/skillIds. ongoing 없음. 날짜 누락 존재.
- 원본 AI data/generated MD200, out/parsed200, out/preprocessed200.
- out/ 및 .env는 gitignored라 clone에 없을 수 있다. 원본은 읽기전용 사용. 원본 결과파일 수정 금지.
- JSON Employee.employeeId로 AI MD person_id와 교차검증. graph node id와 employeeId는 다른 키다.
- 표준명 해석은 AI config/standard.yml 활용.
- 기존 AI main.py /api/v1/chat은 Jev+규칙으로 query/clarify/notice만 반환. 기존 src/pipeline.py는 프로필 정규화이며 추천 pipeline 아님.
- 기존 BE는 /api/v1/chat/rank를 호출하지만 원본 AI에는 라우트 없음. 운영 랭킹이 구현됐다고 가정 금지.

## 자격 증명과 모델

- 원본 AI .env(CHATBOT_LLM_*, TYPESAFE_API_KEY)를 서버 메모리로만 읽는다. LLM gpt-4o-mini, Jev jev-1.13.0.
- 값을 출력·문서화·FE 전송·commit하지 말 것. 브라우저에서 우연히 보인 다른 문서의 자격증명도 사용하지 않는다.
- Jev는 팀이 함께 쓰는 유료 키. 사용자가 맡긴 경우에만 실행하고 호출 수·토큰을 보고한다.
- 브라우저 자동입력: 12/3 Claude in Chrome의 type은 한글을 정상 입력함. 이전 CUA.typeText는 한글 누락 → paste 사용.

공식 문서: https://docs.typesafe.ai/primitives/score , https://docs.typesafe.ai/primitives
LLM tool-calling: https://developers.openai.com/api/docs/guides/function-calling

중단 시 성공 여부를 과장하지 말고 마지막 성공 작업과 실패한 정확한 단계/재실행 명령을 남긴다.
