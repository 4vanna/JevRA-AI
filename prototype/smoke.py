"""Explicit live-model smoke check. Writes only responses, never environment values."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import urllib.request
from uuid import uuid4
from zoneinfo import ZoneInfo

from .agent import Agent
from .data import Catalog
from .runtime import ChatModel, JevModel, ROOT


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--question', action='append', required=True)
    parser.add_argument('--output', default=str(ROOT / 'out/prototype/live-smoke.json'))
    parser.add_argument('--url', help='Test the real local frontend proxy/API instead of calling Agent directly.')
    args = parser.parse_args()
    agent = None if args.url else Agent(Catalog(), ChatModel(), JevModel())
    conversation = 'smoke-' + uuid4().hex
    results = []
    for question in args.question:
        request = {'question': question, 'askedAt': datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat(),
                   'conversationId': conversation, 'history': []}
        if args.url:
            req = urllib.request.Request(args.url, data=json.dumps(request).encode(),
                                         headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=95) as remote:
                response = json.loads(remote.read())
        else:
            response = agent.chat(request)
        results.append({'question': question, 'response': response})
        print(json.dumps({'type': response['type'], 'message': response['message'][:650],
                          'employees': [r['employeeId'] for r in response['results']],
                          'tools': [{'name': t['tool'], 'status': t['status']} for t in response['trace']],
                          'scatter': bool(response.get('scatter'))}, ensure_ascii=False), flush=True)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    if any(r['response']['type'] == 'notice' for r in results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
