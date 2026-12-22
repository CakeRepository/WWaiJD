"""
Review prayer requests before they appear on the public wall.

    python moderate_prayers.py                 list requests that are waiting
    python moderate_prayers.py wall            list requests already on the wall
    python moderate_prayers.py approve ID...   put them on the wall
    python moderate_prayers.py delete ID...    remove them for good
"""

import sys

import database


def main(args) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if args in ([], ['wall']):
        prayers = database.get_public_prayers(limit=1000) if args else database.get_pending_prayers()
        print(f"{len(prayers)} {'on the wall' if args else 'waiting for review'}")
        for prayer in prayers:
            print(f"\n{prayer['id']}  {prayer['created_at']} UTC  {prayer['title']}\n  {prayer['request']}")
        return 0
    actions = {'approve': database.approve_prayer, 'delete': database.delete_prayer}
    if args[0] not in actions or len(args) < 2:
        print(__doc__.strip())
        return 2
    missing = 0
    for prayer_id in args[1:]:
        done = actions[args[0]](prayer_id)
        missing += not done
        print(f"{prayer_id}: {args[0] + 'd' if done else 'not found'}")
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
