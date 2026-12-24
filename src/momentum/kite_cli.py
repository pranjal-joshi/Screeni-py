"""Zerodha's own command-line client (github.com/zerodha/kite-cli) as the connection to Kite.

It answers the same questions as `momentum.kite.KiteClient`. Two differences matter: it passes on Kite's real
reason when something is refused, and it has NO approval page, so what this terminal sends is placed at once.
The password and 2FA code are typed into Kite's program and never pass through this one.
"""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import platform
import subprocess
import tarfile
import time
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

import requests

from momentum.kite import KiteClient, KiteError, KiteUnavailable
from momentum.paths import home

# One tested version, checked against the checksums Zerodha published with it. It is never upgraded by itself.
VERSION = "0.2.11"
SOURCE = f"https://github.com/zerodha/kite-cli/releases/download/v{VERSION}/"
ARCHIVES = {
    ("Darwin", "arm64"): ("aarch64-apple-darwin.tar.gz", "c088ce508314da0c93ec1b97f85cdee0134560eb1b375b3215b970c70db1bd9d"),
    ("Darwin", "x86_64"): ("x86_64-apple-darwin.tar.gz", "ac7ea66fee2b5a5c011b19fb53504f25e6d8d6cf8d92af880500f761e424eebb"),
    ("Linux", "aarch64"): ("aarch64-unknown-linux-musl.tar.gz", "9fac7085f9929a4f80c3ebd85a74fe5162d423de625e6a4e1ec07f97a7973096"),
    ("Linux", "x86_64"): ("x86_64-unknown-linux-musl.tar.gz", "4dbbee359da2383a7515d9d4fe4e1ae0deb3a72c3440f495fba4cf13cfa50374"),
    ("Windows", "AMD64"): ("x86_64-pc-windows-msvc.zip", "18305cbec0601e94958d5934066016b61b10b8d1989de5e97be77109263bbb45"),
}
READ_TIMEOUT, WRITE_TIMEOUT = 30, 90
QUOTE_GAP = 1.1         # Kite allows one quote request per second


def supported() -> bool:
    return (platform.system(), platform.machine()) in ARCHIVES


def binary() -> Path:
    # The version is in the name, so a newer Screeni-py never runs an older copy.
    return home() / "bin" / f"kite-{VERSION}{'.exe' if os.name == 'nt' else ''}"


def installed() -> bool:
    return binary().is_file()


def install() -> Path:
    """Download Kite CLI from Zerodha's release page, and keep it only if the checksum is right."""
    if not supported():
        raise KiteError("Zerodha publishes no Kite CLI for this computer")
    name, digest = ARCHIVES[platform.system(), platform.machine()]
    try:
        reply = requests.get(f"{SOURCE}kite-{VERSION}-{name}", timeout=60)
        reply.raise_for_status()
    except requests.RequestException as exc:
        raise KiteError(f"Kite CLI could not be downloaded: {exc}") from exc
    if hashlib.sha256(reply.content).hexdigest() != digest:
        raise KiteError("The Kite CLI download does not match Zerodha's checksum, so it was discarded")
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
            program = archive.read(next(n for n in archive.namelist() if n.split("/")[-1] == "kite.exe"))
    else:
        with tarfile.open(fileobj=io.BytesIO(reply.content)) as archive:
            program = archive.extractfile(next(m for m in archive if m.isfile() and m.name.split("/")[-1] == "kite")).read()
    target = binary()
    target.parent.mkdir(exist_ok=True, mode=0o700)
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(program)
    temporary.chmod(0o700)
    temporary.replace(target)
    return target


def _number(value) -> str:
    return format(Decimal(str(value)), "f")


class LoginEnded(KiteUnavailable):
    """Kite CLI has no valid login. Only this is a reason to ask for the password."""


class CliClient:
    """The part of KiteClient the terminal uses, answered by Kite's program. One request at a time, never retried."""
    label = "CLI"
    asks_approval = False
    explains = True             # refusals carry Kite's reason

    def __init__(self, sign_in: Optional[Callable[[list[str]], bool]] = None):
        self.sign_in = sign_in          # runs an interactive command in the person's terminal
        self.connected = False
        self._turn = asyncio.Lock()
        self._quoted = 0.0
        self._config: Optional[Path] = None

    # -- login -------------------------------------------------------------------------------

    def _config_path(self) -> Optional[Path]:
        if self._config is None and installed():
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                shown = subprocess.run([str(binary()), "config", "path"], capture_output=True, text=True, timeout=10,
                                       stdin=subprocess.DEVNULL)
                self._config = Path(shown.stdout.strip()) if shown.returncode == 0 and shown.stdout.strip() else None
        return self._config

    def login_id(self) -> Optional[str]:
        """Changes with every login. The token itself is not read."""
        path = self._config_path()
        with contextlib.suppress(OSError):
            return str(path.stat().st_mtime_ns) if path else None
        return None

    def has_login(self) -> bool:
        return self.login_id() is not None

    async def connect(self, interactive: bool = True) -> None:
        if self.connected:
            return
        if not installed():
            raise KiteUnavailable("Kite CLI is not installed")
        try:
            await self.call("portfolio", mode="margins")        # proves that the stored login works
        except LoginEnded:
            if not interactive:
                raise
            if not (self.sign_in and self.sign_in([str(binary()), "auth", "login"])):
                raise KiteError("Kite CLI login was not completed") from None
            await self.call("portfolio", mode="margins")
        self.connected = True

    async def logout(self) -> None:
        with contextlib.suppress(KiteError):
            await self._ask(["auth", "logout"])
        self.connected = False

    async def close(self) -> None:
        self.connected = False

    # -- requests ----------------------------------------------------------------------------

    async def pages(self, tool: str, **arguments) -> list[dict]:
        mode = arguments["mode"]
        if tool == "portfolio" and mode == "positions":
            found = await self._ask(["portfolio", "positions"])
            return [{**row, "view": view} for view in ("net", "day") for row in found.get(view) or []]
        command = {("portfolio", "holdings"): ["portfolio", "holdings"], ("orders", "list"): ["orders", "list"],
                   ("gtt", "list"): ["gtt", "list"]}[tool, mode]
        return await self._ask(command) or []

    async def call(self, tool: str, **arguments) -> dict:
        mode = arguments["mode"]
        if (tool, mode) == ("market", "quote"):
            return {"data": await self._ask(["market", "quote", *arguments["instruments"]], quote=True)}
        if (tool, mode) == ("portfolio", "margins"):
            return await self._ask(["user", "margins"])
        if (tool, mode) == ("orders", "history"):
            return {"data": await self._ask(["orders", "get", str(arguments["order_id"])])}
        if (tool, mode) == ("orders", "approval_status"):
            raise KiteError("This order was sent for approval in the browser, which Kite CLI cannot look up")
        if (tool, mode) == ("orders", "place"):
            return await self._ask(["orders", "place", *self._order(arguments), "--confirm"], write=True)
        if (tool, mode) == ("orders", "cancel"):
            return await self._ask(["orders", "cancel", "--variety", arguments["variety"], "--order-id",
                                    str(arguments["order_id"]), "--confirm"], write=True)
        if (tool, mode) == ("gtt", "place"):
            return await self._ask(["gtt", "place", *self._gtt(arguments), "--confirm"], write=True)
        raise KiteError(f"Kite CLI has no {tool} {mode} here")

    @staticmethod
    def _order(order: dict) -> list[str]:
        words = []
        for name in ("variety", "exchange", "tradingsymbol", "transaction_type", "order_type", "quantity", "product", "price",
                     "trigger_price", "validity", "tag"):
            if order.get(name) is not None:
                value = order[name]
                words += ["--" + name.replace("_", "-"), value if isinstance(value, str) else _number(value)]
        return words

    @staticmethod
    def _gtt(order: dict) -> list[str]:
        if order["trigger_type"] != "two-leg":
            raise KiteError("Only a stop with a target can be placed")
        condition = {"exchange": order["exchange"], "tradingsymbol": order["tradingsymbol"], "last_price": order["last_price"],
                     "trigger_values": [order["lower_trigger_value"], order["upper_trigger_value"]]}
        legs = [{"exchange": order["exchange"], "tradingsymbol": order["tradingsymbol"], "order_type": "LIMIT",
                 "transaction_type": order["transaction_type"], "product": order["product"],
                 "quantity": order[f"{leg}_quantity"], "price": order[f"{leg}_limit_price"]} for leg in ("lower", "upper")]
        return ["--type", "two-leg", "--condition-json", json.dumps(condition), "--orders-json", json.dumps(legs)]

    async def _ask(self, command: list[str], write: bool = False, quote: bool = False):
        async with self._turn:
            if quote:
                await asyncio.sleep(max(0.0, self._quoted + QUOTE_GAP - time.monotonic()))
            try:
                # In a thread: closing the terminal then waits for an order under way instead of killing it.
                return await asyncio.to_thread(self._run, command, write)
            finally:
                if quote:
                    self._quoted = time.monotonic()

    def _run(self, command: list[str], write: bool):
        try:
            done = subprocess.run([str(binary()), "--json", *command], capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=WRITE_TIMEOUT if write else READ_TIMEOUT, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise KiteUnavailable("Kite did not answer") from exc
        except OSError as exc:
            raise KiteError(f"Kite CLI could not be started: {exc}") from exc       # nothing was sent
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            answer = None
        if done.returncode == 0 and answer is not None:
            if write and isinstance(answer, dict) and answer.get("dry_run"):
                raise KiteError("Kite CLI only previewed the request. Nothing was sent")
            return answer
        if done.returncode == 2:        # it did not understand the command, so it sent nothing
            raise KiteError(f"Kite CLI refused the request: {done.stderr.strip()[:200]}")
        error = answer.get("error") if isinstance(answer, dict) else None
        kind, message = (error.get("type") or "", error.get("message") or "") if isinstance(error, dict) else ("", "")
        if kind in ("MissingSession", "TokenException") or "kite auth login" in message:
            self.connected = False
            raise LoginEnded("The Kite login has ended. Press k to log in again")
        if kind.endswith("Exception"):          # Kite itself answered
            raise KiteError(message)
        raise KiteUnavailable(f"Kite did not answer: {message or done.stderr.strip()[:200] or 'no reason given'}")


class Connection:
    """Kite CLI when it is set up, otherwise Kite's MCP server.

    The choice is made only when connecting. A request that failed on one is never repeated on the other,
    because the first may still have reached Kite.
    """

    def __init__(self, mcp: KiteClient, cli: CliClient):
        self.mcp, self.cli = mcp, cli
        self.active = mcp

    label = property(lambda self: self.active.label)
    connected = property(lambda self: self.active.connected)
    asks_approval = property(lambda self: self.active.asks_approval)
    explains = property(lambda self: self.active.explains)
    url = property(lambda self: self.mcp.url)       # where approval links must point

    def login_id(self) -> tuple:
        return self.active.label, self.active.login_id()

    def has_login(self) -> bool:
        return self.mcp.has_login() or self.cli.has_login()

    async def connect(self, interactive: bool = True, use=None) -> None:
        if interactive:
            chosen = use or self.active
            await chosen.connect()
            self.active = chosen
            return
        failure = KiteUnavailable("Not logged in to Kite")
        # An MCP login from before 6 am can look alive and still refuse a stop, so it is no stand-in for the CLI.
        ready = [self.cli] if self.cli.has_login() else []
        if self.mcp.has_login() and (not ready or self.mcp.fresh_login()):
            ready.append(self.mcp)
        for client in ready:
            try:
                await client.connect(interactive=False)
            except KiteError as exc:
                failure = exc
            else:
                self.active = client
                return
        raise failure

    async def logout(self) -> None:
        await self.active.logout()

    async def close(self) -> None:
        await self.cli.close()
        await self.mcp.close()

    async def call(self, tool: str, **arguments) -> dict:
        return await self.active.call(tool, **arguments)

    async def pages(self, tool: str, **arguments) -> list[dict]:
        return await self.active.pages(tool, **arguments)
