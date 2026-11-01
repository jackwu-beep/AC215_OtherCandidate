import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.ebay_oauth import BuyerOAuth, BuyerAuthError


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('status', 'begin', 'complete', 'import', 'verify'))
    parser.add_argument('--root', type=Path, default=Path(os.getenv('TRACKING_ROOT', ROOT / 'data/runtime')))
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--listing-id')
    args = parser.parse_args()
    if args.command in ('complete', 'import', 'verify') and not args.listing_id:
        parser.error('buyer verification requires --listing-id; the inbox is never queried without a listing filter')
    auth = BuyerOAuth(args.root)
    try:
        if args.command == 'begin':
            print(auth.begin())
            return
        if args.command == 'complete':
            returned = getpass.getpass('eBay return URL (hidden): ')
            query = parse_qs(urlsplit(returned).query)
            auth.complete(query.get('code', [''])[0], query.get('state', [''])[0])
        if args.command == 'import':
            if not args.token_file or args.token_file.stat().st_mode & 0o077:
                raise BuyerAuthError('private_token_file_required')
            auth.import_tokens(json.loads(args.token_file.read_text()))
        result = auth.verify(reference_id=args.listing_id) if args.command in ('complete', 'import', 'verify') else auth.status()
        print(json.dumps(result, indent=2))
    except (BuyerAuthError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
