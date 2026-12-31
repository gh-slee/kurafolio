"""Explicit opt-in V2 operator and API entry; help needs no Web/PG extras."""
import argparse
import json
import sys
from pathlib import Path

HANDOFF_FLAGS = ('url', 'peer-dns', 'instance-id', 'ca-file', 'cert-file', 'key-file')


def parser():
    root=argparse.ArgumentParser(description=__doc__)
    commands=root.add_subparsers(dest='action',required=True)
    key=commands.add_parser('instance-key').add_subparsers(dest='operation',required=True).add_parser('create')
    key.add_argument('--output',required=True,type=Path)
    serve=commands.add_parser('serve')
    for name in ['identity-file','financial-file','key-file']:
        serve.add_argument('--'+name,required=True,type=Path)
    serve.add_argument('--origin',required=True)
    serve.add_argument('--host',required=True)
    serve.add_argument('--port',required=True,type=int)
    serve.add_argument('--tls-cert-file',type=Path)
    serve.add_argument('--tls-key-file',type=Path)
    serve.add_argument('--schema-profile',choices=['identity','sources','ingestion'],default='identity')
    serve.add_argument('--source-catalog-file',type=Path)
    serve.add_argument('--worker-role')
    serve.add_argument('--market-role')
    serve.add_argument('--no-reference-fetch', action='store_true')
    for name in HANDOFF_FLAGS:
        serve.add_argument('--handoff-' + name, type=Path if name.endswith('-file') else str)
    for action,operations in [('operator',['migrate-identity','migrate-sources','migrate-ingestion','activate-ingestion','migrate-invite-status','migrate-preferences','migrate-account-closures','migrate-bounded-validators','migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx','backup-ingestion','restore-ingestion']),('identity',['status','finalize-restore']),
                               ('sources',['status','catalog-apply','finalize-restore']),
                               ('setup',['arm','revoke']),('invite',['issue','revoke']),
                               ('account',['reset-password','disable','enable'])]:
        group=commands.add_parser(action).add_subparsers(dest='operation',required=True)
        for operation in operations:
            item=group.add_parser(operation)
            item.add_argument('--secret-file',required=True,type=Path)
            if operation in {'migrate-identity','migrate-sources','migrate-ingestion','activate-ingestion','migrate-invite-status','migrate-preferences','migrate-account-closures','migrate-bounded-validators','migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx','finalize-restore'} or action=='sources':
                item.add_argument('--runtime-role',required=True)
                item.add_argument('--identity-role',required=True)
                item.add_argument('--key-file',required=True,type=Path)
            if action in {'setup','invite','account'} or action=='identity' and operation=='status':
                item.add_argument('--schema-profile',choices=['identity','sources','ingestion'],default='identity')
            if operation in {'migrate-ingestion','activate-ingestion','migrate-invite-status','migrate-preferences','migrate-account-closures','migrate-bounded-validators','migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx','backup-ingestion','restore-ingestion'}:
                item.add_argument('--worker-role',required=True)
            if operation in {'migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx','activate-ingestion'}:
                item.add_argument('--market-role',required=True)
            if operation in {'backup-ingestion','restore-ingestion'}:
                item.add_argument('--market-role')
            if operation == 'activate-ingestion':
                for name in ('wrapper-profiles-file', 'native-readiness-file'):
                    item.add_argument('--'+name, required=True, type=Path)
                for name in ('instance-id', 'worker-id', 'credential-epoch'):
                    item.add_argument('--'+name, required=True)
            if operation in {'backup-ingestion','restore-ingestion'}:
                item.add_argument('--runtime-role',required=True)
                item.add_argument('--identity-role',required=True)
                item.add_argument('--backup-directory',required=True,type=Path)
            if operation=='restore-ingestion':
                item.add_argument('--manifest-sha256',required=True)
                item.add_argument('--resume-loaded',action='store_true')
            if action=='sources' or operation in {'migrate-sources','migrate-ingestion','migrate-invite-status','migrate-preferences','migrate-account-closures','migrate-bounded-validators','migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx'}:
                item.add_argument('--source-catalog-file',required=True,type=Path)
                if operation not in {'status','migrate-ingestion','migrate-invite-status','migrate-preferences','migrate-account-closures','migrate-bounded-validators','migrate-market','migrate-import-scale','migrate-competing-streams','migrate-market-fx'}:item.add_argument('--source-proof-file',type=Path)
            if action=='sources' and operation=='catalog-apply':
                item.add_argument('--expected-catalog-revision',required=True)
            if operation=='finalize-restore':
                item.add_argument('--replace-missing-key',action='store_true',help='Only for an isolated restored copy: rebind a newly created private key and quarantine all credentials')
            if operation in {'arm','issue'}:item.add_argument('--output',required=True,type=Path)
            if operation=='revoke':item.add_argument('--record-id',required=True)
            if action=='account':item.add_argument('--user-id',required=True)
            if operation=='reset-password':item.add_argument('--password-stdin',action='store_true')
    refresh=commands.add_parser('refresh-market')
    refresh.add_argument('--market-file',required=True,type=Path)
    refresh.add_argument('--market-config',required=True,type=Path)
    refresh.add_argument('--refresh-config',type=Path)
    refresh.add_argument('--once',action='store_true')
    return root


def _refresh_market(args):
    import os
    import signal
    import threading
    from kurafolio.market.config import MarketSettings, build_quote_service
    from kurafolio.market.contract import DelayClass
    from kurafolio.market.refresh import RefreshRunner
    from kurafolio.market.refresh_config import RefreshSettings
    from kurafolio.market.store import MarketStore
    from kurafolio.persistence.config import PostgresConfig
    from kurafolio.persistence.fx_migration import verify_market_runtime
    from kurafolio.projection.references import _download

    if any(name.startswith('PG') and value for name, value in os.environ.items()):
        raise ValueError('Private configuration only')
    market_settings = MarketSettings.from_file(args.market_config)
    service = build_quote_service(market_settings)
    provider = service.provider
    delay_class = (getattr(provider, 'delay_class', DelayClass.REAL_TIME)
                   if provider is not None else DelayClass.REAL_TIME)
    if args.refresh_config is not None:
        refresh_settings = RefreshSettings.from_file(args.refresh_config, delay_class=delay_class)
    else:
        refresh_settings = RefreshSettings.from_mapping({}, delay_class=delay_class)
    config = PostgresConfig.from_secret_file(args.market_file)
    store = MarketStore.from_config(config, lease_seconds=refresh_settings.lease_seconds)
    try:
        with store.engine.begin() as conn:
            verify_market_runtime(conn)
        from kurafolio.market.fx_sources import default_fx_sources
        runner = RefreshRunner(store, service, refresh_settings, btc_fetch=_download,
                               fx_sources=default_fx_sources(),
                               request_budget=market_settings.max_requests_per_minute)
        if args.once:
            result = runner.tick()
            print(json.dumps(result))
            return 0 if result.get('leader') else 3
        stop = threading.Event()

        def handle(*_):
            stop.set()

        signal.signal(signal.SIGTERM, handle)
        signal.signal(signal.SIGINT, handle)
        runner.run(stop)
        return 0
    finally:
        store.close()


def main(argv=None):
    arguments=parser()
    args=arguments.parse_args(argv)
    if args.action == 'serve':
        if args.no_reference_fetch and args.schema_profile != 'ingestion':
            arguments.error('--no-reference-fetch requires --schema-profile ingestion')
        handoff_values = tuple(getattr(args, 'handoff_' + name.replace('-', '_')) for name in HANDOFF_FLAGS)
        has_handoff = any(value is not None for value in handoff_values)
        if has_handoff and (None in handoff_values or args.schema_profile != 'ingestion'):
            arguments.error('All six --handoff flags and --schema-profile ingestion are required for uploads')
    try:
        if args.action=='refresh-market':
            return _refresh_market(args)
        if args.action=='serve':
            if not 1<=args.port<=65535:raise ValueError()
            from .config import HandoffSettings, Settings
            from .api import create_app
            import uvicorn
            handoff = HandoffSettings(*handoff_values) if has_handoff else None
            settings=Settings.from_files(args.identity_file,args.financial_file,args.key_file,args.origin,schema_profile=args.schema_profile,source_catalog_file=args.source_catalog_file,worker_role=args.worker_role,handoff=handoff,market_role=args.market_role)
            import ipaddress
            import ssl
            bind='127.0.0.1' if args.host=='localhost' else args.host
            try:loopback=ipaddress.ip_address(bind).is_loopback
            except ValueError:loopback=False
            tls=args.tls_cert_file is not None or args.tls_key_file is not None
            if (not bind or any(c.isspace() for c in bind) or
                    tls and (not settings.secure or args.tls_cert_file is None or args.tls_key_file is None)
                    or not loopback and not tls):
                raise ValueError()
            options={}
            if tls:
                from .config import private_bytes
                private_bytes(args.tls_key_file,65536)
                private_bytes(args.tls_cert_file,65536)
                context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(args.tls_cert_file,args.tls_key_file)
                options.update(ssl_certfile=str(args.tls_cert_file),ssl_keyfile=str(args.tls_key_file))
            references = None
            if args.no_reference_fetch:
                from kurafolio.projection.references import NoReferences
                references = NoReferences()
            app=create_app(settings, references=references)
            uvicorn.run(app,host=bind,port=args.port,proxy_headers=False,access_log=False,log_level='warning',**options)
            return 0
        from .operator import execute_command
        print(json.dumps(execute_command(args)))
        return 0
    except Exception as error:
        from .operator import OperatorError
        # Diagnostics intentionally exclude exception strings/DSNs/paths/passwords.
        code=getattr(error,'code','operation_failed')
        permitted={'operation_failed','invalid_config','invalid_input','private_export_failed',
                   'password_input_required','password_confirmation_failed','migration_target_invalid',
                   'migration_role_required','schema_unsupported','restore_required','counter_exhausted',
                   'stale_generation','setup_closed','setup_already_armed','setup_not_active','operator_not_found',
                   'invite_not_active','setup_required','instance_not_ready','native_readiness_failed','market_lease_lost'}
        result={'error':code if code in permitted else 'operation_failed'}
        for name in ('refused_stages','refused_accepted_inputs','stale_plans','expired_plans','validated_plans'):
            value=getattr(error,name,None)
            if isinstance(value,int):result[name]=value
        if isinstance(error,OperatorError) and error.record_id:
            result.update(record_id=error.record_id,revoked=error.resolved,needs_reconciliation=not error.resolved)
        print(json.dumps(result),file=sys.stderr)
        return 2


if __name__=='__main__':raise SystemExit(main())
