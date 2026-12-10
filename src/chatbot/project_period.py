"""프로젝트의 월 단위 상태. 종료월까지 진행 중이며 시작일이 없으면 상태를 확정하지 않는다."""
from __future__ import annotations


def project_status(project: dict, asked_at: str) -> str | None:
    now = asked_at[:7]
    start, end = project.get("start"), project.get("end")
    if not start or start[:7] > now:
        return None
    return "ended" if end and end[:7] < now else "ongoing"
