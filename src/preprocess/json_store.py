"""JSON 파일을 같은 디렉터리의 임시 파일로 준비한 뒤 교체한다.

여러 파일은 호출자가 잠금으로 읽기·쓰기를 보호해야 한다. 교체 실패 시 이미
교체한 파일을 복원한다. 프로세스 종료에 대한 다중 파일 트랜잭션은 제공하지 않는다.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Iterator


@contextlib.contextmanager
def _staged(path: str, content: bytes) -> Iterator[str]:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        yield temporary
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json_files(values: dict[str, object]) -> None:
    """모든 JSON 직렬화·준비가 성공한 뒤 교체. OSError 발생 시 이전 파일 복원."""
    encoded = {path: json.dumps(value, ensure_ascii=False).encode("utf-8") for path, value in values.items()}
    write_bytes_files(encoded)


def write_bytes_files(encoded: dict[str, bytes]) -> None:
    """JSONL 등 직렬화가 끝난 파일도 같은 원자적 교체를 사용한다."""
    with contextlib.ExitStack() as stack:
        staged = {path: stack.enter_context(_staged(path, content)) for path, content in encoded.items()}
        previous = {path: Path(path).read_bytes() if os.path.exists(path) else None for path in encoded}
        backups = {path: stack.enter_context(_staged(path, content))
                   for path, content in previous.items() if content is not None}
        replaced = []
        try:
            for path, temporary in staged.items():
                os.replace(temporary, path)
                replaced.append(path)
        except OSError:
            for path in reversed(replaced):
                if path in backups:
                    os.replace(backups[path], path)
                else:
                    os.unlink(path)
            raise
