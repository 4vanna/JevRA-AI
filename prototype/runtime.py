"""Server-only model adapters; existing configuration, no credentials in the UI."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
_FILE_VALUES: dict[str, str] = {}


def load_environment() -> None:
    paths = [ROOT / '.env']
    if os.getenv('PROTOTYPE_ENV_FILE'):
        paths.append(Path(os.environ['PROTOTYPE_ENV_FILE']))
    else:
        paths.append(Path('/Users/choseonjeong/Documents/GitHub/JevRA-AI/.env'))
    allowed = {'TYPESAFE_API_KEY', 'CHATBOT_LLM_API_KEY', 'CHATBOT_LLM_MODEL', 'CHATBOT_LLM_URL',
               'GENERATOR_LLM_API_KEY', 'GENERATOR_LLM_MODEL', 'GENERATOR_LLM_URL'}
    for path in paths:
        if path.is_file():
            for line in path.read_text().splitlines():
                if not line.strip() or line.lstrip().startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                if key.strip() in allowed:
                    name, cleaned = key.strip(), value.strip().strip('\"').strip("'")
                    # Refresh values originating from this file after a local key update,
                    # while preserving independently supplied process environment values.
                    if name not in os.environ or os.environ.get(name) == _FILE_VALUES.get(name):
                        os.environ[name] = cleaned
                        _FILE_VALUES[name] = cleaned


class ModelError(RuntimeError):
    """A sanitized provider/configuration error suitable for a local status UI."""


class ChatModel:
    def __init__(self):
        load_environment()
        prefix = 'CHATBOT_LLM_' if os.getenv('CHATBOT_LLM_API_KEY') else 'GENERATOR_LLM_'
        self.key = os.getenv(prefix + 'API_KEY', '')
        self.model = os.getenv(prefix + 'MODEL', 'gpt-4o-mini')
        self.url = os.getenv(prefix + 'URL', 'https://api.openai.com/v1/chat/completions')

    def __call__(self, messages: list[dict], tools: list[dict], timeout: float = 25) -> dict:
        if not self.key:
            raise ModelError('LLM 키가 설정되지 않았습니다. 서버 환경 설정을 확인하세요.')
        payload = {'model': self.model, 'messages': messages, 'tools': tools, 'tool_choice': 'auto',
                   'temperature': 0, 'max_tokens': 2200, 'response_format': {'type': 'json_object'}}
        request = urllib.request.Request(self.url, data=json.dumps(payload, ensure_ascii=False).encode(),
                                        headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=max(1, timeout)) as response:
                result = json.loads(response.read())
            message = result['choices'][0]['message']
            if not isinstance(message, dict):
                raise ValueError('Missing message')
            return {'message': message, 'usage': result.get('usage', {}),
                    'seconds': round(time.monotonic() - started, 2)}
        except urllib.error.HTTPError as error:
            raise ModelError(f'LLM 제공자 HTTP {error.code}. 도구 호출 지원·키·사용 한도를 확인하세요.') from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ModelError(f'LLM 연결 실패 ({type(error).__name__}).') from None
        except (ValueError, KeyError, IndexError):
            raise ModelError('LLM 응답을 읽을 수 없습니다.') from None


class JevModel:
    def __init__(self):
        load_environment()
        # Reuse the original pinned Jev transport and its payload-hash cache.
        for folder in ('src', 'src/preprocess', 'src/normalize'):
            sys.path.insert(0, str(ROOT / folder))
        self.judge = importlib.import_module('judge')
        self.model = self.judge.model_config('jev')['model']
        self.auth_error = False
        self._last_key = os.getenv('TYPESAFE_API_KEY', '')

    def __call__(self, state: str, questions: dict) -> dict:
        load_environment()
        current_key = os.getenv('TYPESAFE_API_KEY', '')
        if current_key != self._last_key:
            self.auth_error = False
            self._last_key = current_key
            self.judge.api_key.cache_clear()
        if self.auth_error:
            raise ModelError('Jev 키 인증 실패 상태입니다. 로컬 키를 갱신한 뒤 다시 평가하세요.')
        try:
            # Other providers' choice adapters do not necessarily preserve Score.
            # Keep Score on the configured Jev provider rather than silently falling back.
            return self.judge._cached('jev', state, questions, retries=0)
        except self.judge.JevError as error:
            if 'HTTP 401' in str(error):
                self.auth_error = True
                raise ModelError('Jev API 키 인증 실패 또는 만료입니다. 로컬 키 갱신이 필요합니다.') from None
            raise ModelError('Jev 평가 호출 실패. 키·연결·제공자 상태를 확인하세요.') from None
