# Jira–GitHub 연동 규칙

## 연결 기준

Jira 작업 키를 브랜치명, 커밋 메시지, Pull Request 제목에 포함하면 Jira의 Development 영역에서 개발 활동을 추적할 수 있습니다.

## 예시

- Jira 작업: `ZEV-1`
- 브랜치: `feature/ZEV-1-jira-integration`
- 커밋: `ZEV-1 docs: Jira-GitHub 연동 규칙 추가`
- PR 제목: `[ZEV-1] Jira-GitHub 연동 검증`
- PR 대상: `develop`

## 팀 규칙

1. 개발 전에 Jira 작업을 생성하거나 기존 작업을 선택합니다.
2. 작업 브랜치는 `develop`에서 생성합니다.
3. 브랜치명, 커밋 메시지, PR 제목에 동일한 Jira 작업 키를 사용합니다.
4. PR에는 목적, 변경 사항, 검증 결과를 작성합니다.
5. PR 병합만으로 Jira 작업을 완료 처리하지 않습니다.
6. 결과 검증과 문서 반영 후 Jira 상태를 완료로 변경합니다.

## 연동 확인 결과

Jira ZEV 프로젝트의 개발 화면에서 아래 3개 저장소의 PR이 모두 표시되는 것을 확인했습니다.

- AI: [ZEV-1 연동 검증 PR #9](https://github.com/4vanna/ZevRA-AI/pull/9)
- Client: [ZEV-1 연동 검증 PR #1](https://github.com/4vanna/ZevRa-Client/pull/1)
- Server: [ZEV-1 연동 검증 PR #1](https://github.com/4vanna/ZevRa-Server/pull/1)

이 PR들은 GitHub–Jira 연결 확인용 문서 변경입니다. 실제 서비스 코드의 자동 테스트는 각 저장소에 코드와 실행 환경이 준비되면 추가합니다.
## GitHub Issue 사용법

- Jira는 기능과 일정의 기준입니다. 저장소별 구현 작업이나 버그를 GitHub Issue로 나누고, 제목에 같은 Jira 키(예: `[ZEV-12]`)와 본문에 Jira 링크를 적습니다.
- Issue에는 담당자, 작업 종류 라벨(`feat`, `fix`, `docs` 등), 우선순위 라벨 하나를 지정합니다.
- PR 제목에도 Jira 키를 적고, 해당 저장소 Issue를 완료하는 PR이면 본문에 `Closes #이슈번호`를 적습니다. `develop`이 기본 브랜치이므로 이 PR이 병합되면 해당 Issue가 닫힙니다.
- 조직 공통 작업은 AI 저장소의 공통 Issue 하나를 참조합니다. 세 저장소 PR 중 하나만 병합해 공통 Issue를 닫지 않도록 `Closes` 대신 이슈 링크를 적습니다.
- GitHub Issue의 본문·상태는 Jira 티켓에 자동 복제되지 않습니다. Jira 완료는 전체 완료 기준을 확인한 뒤 담당자가 갱신합니다.
