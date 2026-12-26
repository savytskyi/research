"""Command line of AI Research.

python -m backend.research_ai serve --socket PATH      the service behind the web server
python -m backend.research_ai mcp                      MCP over stdio for a client on this computer
python -m backend.research_ai token create|list|revoke manage MCP access tokens
python -m backend.research_ai set NAME VALUE           change a setting, for example: set mcp_enabled true
"""

import argparse
import asyncio
import json
import sys


def stdio(channel):
    """Local clients start this process themselves, so the operating system account is the credential."""
    from mcp.server.stdio import stdio_server

    from backend.research_ai.catalog import Catalog
    from backend.research_ai.mcp_server import build
    from backend.research_ai.runner import Core, Worker
    from backend.research_ai.store import Store
    from backend.research_ai.toolbox import Toolbox

    async def run():
        store, core = Store(), Core()
        token = dict(id="stdio", name="stdio", channel=channel, scope="sql")
        server = build(store, Toolbox(Catalog(core, Worker())), lambda ctx: token)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        await core.close()

    asyncio.run(run())


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m backend.research_ai",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve").add_argument("--socket", required=True)
    commands.add_parser("mcp").add_argument(
        "--local-model",
        action="store_true",
        help="the client's model runs on this computer: do not withhold restricted providers",
    )
    token = commands.add_parser("token").add_subparsers(dest="action", required=True)
    create = token.add_parser("create")
    create.add_argument("name")
    create.add_argument("--scope", choices=("metadata", "data", "sql"), default="sql")
    create.add_argument("--channel", choices=("external", "local"), default="external")
    create.add_argument("--expires-days", type=int)
    token.add_parser("list")
    token.add_parser("revoke").add_argument("id")
    change = commands.add_parser("set")
    change.add_argument("name")
    change.add_argument("value", help="JSON, or text")
    args = parser.parse_args(argv)
    if args.command == "serve":
        from backend.research_ai.service import serve

        serve(args.socket)
    elif args.command == "mcp":
        stdio("local" if args.local_model else "external")
    elif args.command == "set":
        from backend.research_ai.service import check_settings
        from backend.research_ai.store import Settings, Store

        try:
            value = json.loads(args.value)
        except ValueError:
            value = args.value
        store = Store()
        try:
            settings = Settings.model_validate(
                store.settings().model_dump() | {args.name: value}
            )
            check_settings(settings)
        except ValueError as error:
            sys.exit(str(error))
        store.save_settings(settings)
        print(json.dumps(settings.model_dump(), indent=1))
    else:
        from backend.research_ai.store import NewToken, Store

        store = Store()
        if args.action == "create":
            made = store.create_token(
                NewToken(
                    name=args.name,
                    scope=args.scope,
                    channel=args.channel,
                    expires_days=args.expires_days,
                )
            )
            print(made["token"])
            print(
                f"Created {made['id']}. The token is not shown again.", file=sys.stderr
            )
        elif args.action == "list":
            print(json.dumps(store.tokens(), indent=1))
        elif not store.revoke(args.id):
            sys.exit("Token not found")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
