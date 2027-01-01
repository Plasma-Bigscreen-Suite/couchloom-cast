"""``couchloom-castd``: start the receiver, its three listeners and the mDNS advertisement."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import ssl
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from aiohttp import web

from . import __version__
from .config import Paths, ReceiverConfig
from .core import Receiver
from .fetcher import SafeFetcher
from .http import Gateway
from .registry import Registry
from .ui import UiServer
from .util import write_json_private

LOG = logging.getLogger("couchloom_receiver")
SHUTDOWN_WAIT = 3.0  # seconds for a phone to answer our goodbye


class _Redact(logging.Filter):
    """Belt and braces: drop anything that looks like a bearer token or a URL query from log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "Bearer " in message or "token=" in message or ("?" in message and "://" in message):
            record.msg, record.args = "[redacted log line]", ()
        return True


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="couchloom-castd", description="Couchloom Cast receiver")
    parser.add_argument(
        "--config", type=Path, help="receiver.json (default: ~/.config/couchloom-cast/receiver.json)"
    )
    parser.add_argument(
        "--fixture", help="load a sample snapshot from protocol/fixtures (COUCHLOOM_CAST_TEST=1 only)"
    )
    parser.add_argument(
        "--fakes", action="store_true", help="use the in-repo fake ports (COUCHLOOM_CAST_TEST=1 only)"
    )
    parser.add_argument("--native-port", type=int)
    parser.add_argument("--browser-port", type=int)
    parser.add_argument("--native-host")
    parser.add_argument("--ui-socket", type=Path)
    parser.add_argument("--no-mdns", action="store_true")
    parser.add_argument("--ready-file", type=Path, help="write the bound ports here once listening")
    parser.add_argument("--log-level", default=None)
    parser.add_argument("--version", action="version", version=f"couchloom-castd {__version__}")
    return parser.parse_args(argv)


def _launcher(config: ReceiverConfig) -> Any:
    async def launch(kind: str | None = None) -> None:
        if not config.tv_app_launch or not config.tv_app_command:
            return
        try:
            await asyncio.create_subprocess_exec(
                *config.tv_app_command,
                "--surface",
                *([kind] if kind else []),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            LOG.info("Started the TV app to show a decision")
        except OSError as error:
            LOG.warning("Could not start the TV app: %s", type(error).__name__)

    return launch


async def run(args: argparse.Namespace, stop: asyncio.Event | None = None) -> int:
    test_mode = os.environ.get("COUCHLOOM_CAST_TEST") == "1"
    if (args.fixture or args.fakes) and not test_mode:
        print("--fixture and --fakes need COUCHLOOM_CAST_TEST=1; production starts empty.", file=sys.stderr)
        return 2
    paths = Paths.from_env()
    if args.fixture and not os.environ.get("XDG_DATA_HOME"):
        scratch = Path(tempfile.mkdtemp(prefix="couchloom-cast-fixture-"))
        paths = Paths(scratch / "config", scratch / "state", scratch / "cache", paths.runtime_dir)
    paths.create()
    config = ReceiverConfig.load(args.config or paths.config_dir / "receiver.json")
    if args.native_port is not None:
        config.native_port = args.native_port
    if args.browser_port is not None:
        config.browser_port = args.browser_port
    if args.native_host:
        config.native_host = args.native_host
    if args.no_mdns or args.fixture:
        config.mdns = False
    if args.fixture or args.fakes:
        config.tv_app_launch = False
    logging.getLogger().setLevel(args.log_level or config.log_level)

    registry = Registry(SafeFetcher(), paths.config_dir, paths.state_dir, paths.cache_dir)
    fakes = None
    artwork = None
    if args.fakes or args.fixture:
        from couchloom_protocol.fixtures import artwork_dir

        from .testing import install_fakes

        artwork = artwork_dir()
        fakes = install_fakes(registry, artwork_dir=artwork)
    elif config.plugins:
        registry.load_entry_points(config.plugins_disabled)
    receiver = Receiver(paths, config, registry=registry, fixture_art_dir=artwork)
    receiver.fakes = fakes  # type: ignore[attr-defined]
    receiver.launch_tv_app = _launcher(config)
    runners: list[web.AppRunner] = []
    uis: list[UiServer] = []
    advertiser = None
    await receiver.start()
    try:
        if args.fixture:
            from couchloom_protocol.fixtures import load_fixture

            receiver.load_fixture(load_fixture(args.fixture))
        context = receiver.identity.ssl_context()

        def reload_identity() -> None:
            context.load_cert_chain(str(receiver.identity.cert_path), str(receiver.identity.key_path))
            if advertiser is not None:
                receiver._spawn(
                    advertiser.update(
                        receiver.identity.tv_id, receiver.settings["tv.name"], receiver.identity.pin
                    )
                )

        receiver.on_identity_changed = reload_identity
        bound: dict[str, Any] = {}
        for listener, host, port, ssl_context in (
            ("native", config.native_host, config.native_port, context),
            ("browser", config.browser_host, config.browser_port, None),
        ):
            runner = web.AppRunner(
                Gateway(receiver, listener).app(),
                access_log=None,
                handle_signals=False,
                shutdown_timeout=SHUTDOWN_WAIT,
            )
            await runner.setup()
            site = web.TCPSite(runner, host, port, ssl_context=ssl_context, reuse_address=True)
            await site.start()
            runners.append(runner)
            sockets = site._server.sockets if site._server else []  # type: ignore[union-attr]
            bound[listener + "_port"] = sockets[0].getsockname()[1] if sockets else port
        receiver.native_port = bound["native_port"]
        receiver.browser.loopback_port = bound["browser_port"]
        receiver.browser.lan_tls = context
        receiver.browser.make_lan_app = Gateway(receiver, "browser", lan=True).app
        await receiver.browser.apply()  # the port for a proxy on another machine, when one is set
        ui_path = args.ui_socket or Path(config.ui_socket or paths.runtime_dir / "ui.sock")
        hooks = None
        if fakes is not None:
            from .testing import ui_hooks

            hooks = ui_hooks(receiver, fakes)
        ui = UiServer(receiver, ui_path, hooks)
        uis.append(ui)
        await ui.start()
        if config.mdns:
            from .mdns import Advertiser

            advertiser = Advertiser(bound["native_port"])
            try:
                await advertiser.update(
                    receiver.identity.tv_id, receiver.settings["tv.name"], receiver.identity.pin
                )
            except Exception as error:
                LOG.warning("mDNS advertisement failed: %s", type(error).__name__)
        ready = {
            **bound,
            "ui_socket": str(ui_path),
            "pid": os.getpid(),
            "tv_id": receiver.identity.tv_id,
            "pin": receiver.identity.pin,
        }
        write_json_private(paths.runtime_dir / "ready.json", ready)
        if args.ready_file:
            write_json_private(args.ready_file, ready)
        LOG.info(
            "Listening: native %d (TLS), browser %d (loopback), local socket ready",
            bound["native_port"],
            bound["browser_port"],
        )

        stop = stop or asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(signum, stop.set)
        await stop.wait()
    finally:
        # Every exit path (signal, error while starting) stops the players' child processes.
        LOG.info("Stopping")
        if advertiser is not None:
            with contextlib.suppress(Exception):
                await advertiser.close()
        receiver.hang_up()
        for ui in uis:
            with contextlib.suppress(Exception):
                await ui.stop()
        for runner in runners:
            with contextlib.suppress(Exception):
                await runner.cleanup()
        await receiver.stop()
        with contextlib.suppress(FileNotFoundError):
            (paths.runtime_dir / "ready.json").unlink()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    handler = logging.StreamHandler()
    handler.addFilter(_Redact())
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", handlers=[handler])
    try:
        return asyncio.run(run(args))
    except (ValueError, OSError, ssl.SSLError) as error:
        print(f"couchloom-castd: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
