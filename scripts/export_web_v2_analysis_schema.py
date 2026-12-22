#!/usr/bin/env python3
"""Export the V2 analysis or exports contract without opening a database or fetching prices."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def export_schema(contract='analysis'):
    from fastapi import FastAPI
    from kurafolio.web_v2.analysis import install_routes
    from kurafolio.web_v2.api import ERROR_STATUSES
    from kurafolio.web_v2.schemas import Error, ExportError

    def no_service(_request):
        raise RuntimeError('The schema export does not handle requests')

    app = FastAPI(title='Kurafolio V2 identity API', version='2')
    errors = {status: {'model': Error} for status in ERROR_STATUSES}
    if contract == 'analysis':
        install_routes(app, no_service, errors)
    elif contract == 'exports':
        from kurafolio.web_v2.exports import install_export_routes
        errors = {status: {'model': ExportError} for status in ERROR_STATUSES}
        install_export_routes(app, no_service, errors)
    else:
        raise ValueError('Unknown contract: ' + str(contract))
    return app.openapi()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--contract', choices=('analysis', 'exports'), default='analysis')
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(export_schema(args.contract), indent=2, sort_keys=True) + '\n',
                           encoding='utf-8')


if __name__ == '__main__':
    main()
