"""Command-line entry point: ``python -m jarvis <command>`` / ``jarvis``."""

from __future__ import annotations

import argparse
import logging
import sys

from . import __version__

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="Jarvis assistant")
    parser.add_argument(
        "--allow-power",
        action="store_true",
        help="Permit shutdown/restart/logout actions.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging.")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("app", help="Desktop app window (no terminal needed).")
    sub.add_parser("cli", help="Typed chat (default).")
    sub.add_parser("voice", help="Hands-free voice assistant with wake word.")
    sub.add_parser("stream", help="Continuous streaming voice with barge-in.")
    sub.add_parser("web", help="Browser chat UI (FastAPI).")
    sub.add_parser("bot", help="Messaging bot (Telegram).")
    sub.add_parser("version", help="Print version.")

    auto = sub.add_parser("autostart", help="Manage launch-at-login.")
    auto.add_argument("action", choices=["install", "uninstall", "status"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    command = args.command or "cli"

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if command == "version":
        print(f"jarvis {__version__}")
        return 0

    if command == "autostart":
        from .autostart import manager

        print(manager.run(args.action))
        return 0

    if command == "voice":
        from .interfaces.voice_app import run_voice

        run_voice(allow_power=args.allow_power)
        return 0

    if command == "app":
        from .interfaces.desktop import run_app

        run_app(allow_power=args.allow_power)
        return 0

    if command == "stream":
        from .interfaces.stream_app import run_stream

        run_stream(allow_power=args.allow_power)
        return 0

    if command == "web":
        from .interfaces.web.server import run_web

        run_web(allow_power=args.allow_power)
        return 0

    if command == "bot":
        from .interfaces.bot import run_bot

        run_bot(allow_power=args.allow_power)
        return 0

    from .interfaces.cli import run_cli

    run_cli(allow_power=args.allow_power)
    return 0


if __name__ == "__main__":
    sys.exit(main())
