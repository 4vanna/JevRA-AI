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
