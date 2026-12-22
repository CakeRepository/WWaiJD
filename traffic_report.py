"""
Summarize logs/traffic.jsonl: who visited, what they opened, and what made the AI work.

    python traffic_report.py                 the last 24 hours
    python traffic_report.py --hours 168     the last week
    python traffic_report.py --ai            every AI job, with the page or tool that started it
    python traffic_report.py --id CODE       everything about one request (the X-Request-ID header)
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta

import tracing


def read_events(since=None):
    """Yield events oldest first, from the rotated files as well as the current one."""
    files = sorted(tracing.LOG_DIR.glob(tracing.LOG_NAME + '*'),
                   key=lambda p: int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0, reverse=True)
    for path in files:
        with open(path, encoding='utf-8') as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                    if since is None or datetime.fromisoformat(event['time']) >= since:
                        yield event
                except (ValueError, KeyError, TypeError):
                    continue  # A line cut short by a crash


def top(title, counter, count=10):
    print(f"\n{title}")
    for name, n in counter.most_common(count):
        print(f"  {n:>7,}  {name}")
    if not counter:
        print("  none")


def describe_job(job, requests):
    page = requests.get(job.get('id'), {})
    result = 'ok' if job.get('ok') else f"FAILED: {job.get('error')}"
    source = f"{page['method']} {page['path']} by {page['agent']}" if page else job.get('id') or 'unknown'
    return (f"{job['time'][:19]}  {job['kind']:<10} waited {job.get('waited_ms', 0) / 1000:>5.1f}s "
            f"ran {job.get('ms', 0) / 1000:>5.1f}s  {result}  <- {source}")


def main(argv=None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--hours', type=float, default=24)
    parser.add_argument('--ai', action='store_true')
    parser.add_argument('--id')
    args = parser.parse_args(argv)

    if args.id:
        found = [e for e in read_events() if e.get('id') == args.id]
        print('\n'.join(json.dumps(e, ensure_ascii=False) for e in found) or 'No such request.')
        return 0 if found else 1

    events = list(read_events(datetime.now().astimezone() - timedelta(hours=args.hours)))
    pages = [e for e in events if e['event'] == 'request']
    jobs = [e for e in events if e['event'] == 'ai']
    if args.ai:
        requests = {p['id']: p for p in pages}
        print('\n'.join(describe_job(j, requests) for j in jobs) or 'No AI jobs.')
        return 0

    people = [p for p in pages if p['agent'] == 'browser']
    print(f"Last {args.hours:g} hours: {len(pages):,} requests")
    print(f"  {len(people):,} from browsers, about {len({p['visitor'] for p in people}):,} visitors "
          "(counted fresh each day; some bots pretend to be browsers)")
    print(f"  {len(pages) - len(people):,} from known bots")
    print(f"AI jobs: {len(jobs):,}, failed: {sum(not j['ok'] for j in jobs):,}")
    top('Pages opened by browsers', Counter(p['path'] for p in people if p['method'] == 'GET' and p['status'] < 400
                                            and not p['path'].startswith('/api/')))
    top('Bots', Counter(p['agent'] for p in pages if p['agent'] != 'browser'))
    top('Came from', Counter(p['referrer'] for p in people if p.get('referrer')))
    top('Problems', Counter(f"{p['status']} {p['path']}" for p in pages if p['status'] >= 400))
    top('AI jobs by kind', Counter(j['kind'] for j in jobs))
    top('AI failures', Counter(str(j.get('error')) for j in jobs if not j['ok']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
