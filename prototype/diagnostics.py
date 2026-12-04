"""Tiny live provider check with public synthetic text; no credentials printed."""
import json
from .runtime import JevModel


def main():
    client = JevModel()
    questions = {
        'support_0': {'type': 'choice', 'instructions': 'Java 업무 사용 여부를 판단할 근거가 있는가?',
                      'criteria': {'supported': '직접적인 업무 사용 근거가 있다.', 'insufficient_evidence': '판단할 근거가 없다.'}},
        'score_0': {'type': 'score', 'instructions': 'Java 업무 사용 경험을 평가하라.',
                    'criteria': ['업무 사용 경험이 없다.', '업무 사용 경험이 있다.']},
    }
    try:
        result = client.judge._cached('jev', 'Java를 사용해 2년 동안 업무 시스템을 개발했다.', questions, retries=0)
        print(json.dumps({'model': client.model, 'answers': result.get('answers'), 'usage': result.get('usage')}, ensure_ascii=False))
    except Exception as error:
        message = str(error)
        try:
            message = message.replace(client.judge.api_key('jev'), '[REDACTED]')
        except Exception:
            pass
        print(json.dumps({'errorType': type(error).__name__, 'error': message[:800]}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
