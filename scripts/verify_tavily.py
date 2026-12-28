"""Run one public GWAI/Tavily conversation without DB/Zalo; output metadata only."""
import json
import os

from dotenv import load_dotenv

from app.modules.ai.service import GWAIChat
from app.core.config import Settings
from app.common.exceptions import AIError


def main():
    load_dotenv()
    if not os.getenv('GWAI_API_KEY', '').strip() or not os.getenv('TAVILY_API_KEY', '').strip():
        print(json.dumps({'status': 'not_configured', 'missing': [k for k in ('GWAI_API_KEY', 'TAVILY_API_KEY')
                                                                 if not os.getenv(k, '').strip()]}))
        return 2
    cfg = Settings('probe-admin', 'probe-group', 'ANT', '', '', '', '', 30, 512, 12000, 10, 1, 100, 7, 30,
                   gwai_api_key=os.environ['GWAI_API_KEY'].strip(),
                   tavily_api_key=os.environ['TAVILY_API_KEY'].strip(), max_job_calls=3)
    client = GWAIChat(cfg)
    usage, stages = [], []
    try:
        answer = client.chat([], 'Use web_search to find the official Python downloads page. '
                             'Read one returned page with read_web_pages, then answer briefly with citations.',
                             observe=usage.append, progress=stages.append)
        searched = any(m['provider'] == 'tavily' and m['purpose'] == 'search' and m['status'] == 'success' for m in usage)
        verified = searched and 'Nguồn tham khảo:' in answer.text
        extracted = any(m['provider'] == 'tavily' and m['purpose'] == 'extract' and m['status'] == 'success' for m in usage)
        print(json.dumps({'status': 'success' if verified else 'search_not_verified',
                          'extract_requested_successfully': extracted,
                          'provider': answer.provider, 'model': answer.model, 'stages': stages, 'usage': usage}))
        return 0 if verified else 2
    except AIError as exc:
        print(json.dumps({'status': 'error', 'error_code': exc.code, 'usage': usage}))
        return 2
    finally:
        client.close()


if __name__ == '__main__':
    raise SystemExit(main())
