"""Direct client for Zerodha's Kite MCP server. No language model takes part in any call.

The server authenticates with OAuth and asks for approval, in the browser, of each order. This
module never opens or answers an approval by itself.
"""
import asyncio
import contextlib
import html
import json
import logging
import os
import socket
from datetime import timedelta
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from momentum.data import now_ist
from momentum.paths import home

logger = logging.getLogger(__name__)

URL = "https://mcp.kite.trade/mcp"
LOGIN_TIMEOUT = 300


class KiteError(RuntimeError):
    """The server answered, and refused."""


class KiteUnavailable(KiteError):
    """No answer arrived. If the call was an order, its outcome is unknown."""


class TokenStore:
    """OAuth tokens in a file only the current user can read."""

    def __init__(self, path=None):
        self.path = path or home() / "kite_token.json"

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, **values) -> None:
        data = {**self._read(), **values}
        temporary = self.path.with_suffix(".tmp")
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            json.dump(data, handle)
        temporary.replace(self.path)

    async def get_tokens(self) -> Optional[OAuthToken]:
        stored = self._read().get("tokens")
        return OAuthToken.model_validate(stored) if stored else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write(tokens=tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> Optional[OAuthClientInformationFull]:
        stored = self._read().get("client")
        return OAuthClientInformationFull.model_validate(stored) if stored else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write(client=client_info.model_dump(mode="json", exclude_none=True))

    def access_token(self) -> Optional[str]:
        return (self._read().get("tokens") or {}).get("access_token")

    def callback_port(self) -> Optional[int]:
        uris = (self._read().get("client") or {}).get("redirect_uris") or []
        return urlparse(uris[0]).port if uris else None

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def _free_port(preferred: Optional[int]) -> int:
    for port in (preferred, 0):
        if port is None:
            continue
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise KiteError("No local port is available for the login callback")


class KiteClient:
    label = "MCP"
    asks_approval = True        # every order is approved in the browser as well
    explains = False            # many refusals arrive without Kite's reason

    def __init__(self, open_url: Callable[[str], object], url: str = URL, store: Optional[TokenStore] = None):
        self.url, self.open_url = url, open_url
        self.store = store or TokenStore()
        self.timeout = 30.0
        self.session: Optional[ClientSession] = None
        self._runner: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._connecting = False
        self._broken = False
        self._turn = asyncio.Lock()
        self._login: Optional[asyncio.Future] = None
        self._server: Optional[asyncio.Server] = None

    @property
    def connected(self) -> bool:
        return self.session is not None and self._runner is not None and not self._runner.done()

    # -- login -------------------------------------------------------------------------------

    def login_id(self) -> Optional[str]:
        return self.store.access_token()

    def has_login(self) -> bool:
        return bool(self.store.access_token())

    def fresh_login(self) -> bool:
        """Whether the stored login is from after 6 am in India, when Kite ends all earlier ones."""
        now = now_ist()
        six = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if now < six:
            six -= timedelta(days=1)
        return self.has_login() and self.store.path.stat().st_mtime > six.timestamp()

    async def _on_redirect(self, url: str) -> None:
        if not self._connecting:
            raise KiteUnavailable("Kite session expired. Reconnect to log in again")
        self.open_url(url)

    async def _on_callback(self) -> tuple[str, Optional[str]]:
        return await asyncio.wait_for(asyncio.shield(self._login), LOGIN_TIMEOUT)

    async def _serve_callback(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            target = urlparse(line.split(" ")[1])
            query = parse_qs(target.query)
            if target.path != "/callback" or not ({"code", "error"} & query.keys()):
                status, message = "404 Not Found", "Not found"
            elif "error" in query:
                status, message = "200 OK", "Login was not completed. You can close this tab."
                if not self._login.done():
                    self._login.set_exception(KiteError(f"Login failed: {query['error'][0]}"))
            else:
                status, message = "200 OK", "Kite is connected. Return to Screeni-py."
                if not self._login.done():
                    self._login.set_result((query["code"][0], query.get("state", [None])[0]))
            body = f"<!doctype html><meta charset=utf-8><title>Screeni-py</title><p>{html.escape(message)}</p>".encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\nContent-Length: {len(body)}\r\n"
                         "Connection: close\r\n\r\n".encode() + body)
            await writer.drain()
        writer.close()

    # -- connection --------------------------------------------------------------------------

    async def connect(self, interactive: bool = True) -> None:
        """Open a session. If no valid token is stored, send the user to log in, or fail if not interactive."""
        if self.connected and not self._broken:
            return
        await self.close()
        self._stop = asyncio.Event()
        self._login = asyncio.get_running_loop().create_future()
        # Kite only accepts the exact callback registered earlier, so reuse its port when possible.
        registered = self.store.callback_port()
        port = _free_port(registered)
        if registered and port != registered:
            self.store.clear()
        self._server = await asyncio.start_server(self._serve_callback, "127.0.0.1", port)
        ready = asyncio.get_running_loop().create_future()
        self._connecting = interactive
        self._runner = asyncio.create_task(self._run(port, ready))
        try:
            await asyncio.wait({ready, self._runner}, timeout=LOGIN_TIMEOUT + 30, return_when=asyncio.FIRST_COMPLETED)
            if ready.done():
                return
            if self._runner.done() and self._runner.exception():
                raise KiteUnavailable(f"Could not connect to Kite: {_root_cause(self._runner.exception())}")
            await self.close()
            raise KiteUnavailable("Could not connect to Kite: login timed out")
        finally:
            self._connecting = False
            self._server.close()
            if self._login.done() and not self._login.cancelled():
                self._login.exception()
            else:
                self._login.cancel()

    async def _run(self, port: int, ready: asyncio.Future) -> None:
        # Entered and left by one task, as the transport's cancel scopes require.
        metadata = OAuthClientMetadata(client_name="Screeni-py", redirect_uris=[f"http://127.0.0.1:{port}/callback"],
                                       grant_types=["authorization_code"], response_types=["code"],
                                       token_endpoint_auth_method="none")
        auth = OAuthClientProvider(self.url, metadata, self.store, self._on_redirect, self._on_callback, LOGIN_TIMEOUT)
        try:
            async with create_mcp_http_client(auth=auth, timeout=httpx.Timeout(30, read=300)) as http:
                async with streamable_http_client(self.url, http_client=http) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        self.session = session
                        ready.set_result(True)
                        await self._stop.wait()
        finally:
            self.session = None

    async def close(self) -> None:
        self._stop.set()
        if self._runner is not None:
            # A broken connection cannot say goodbye politely, so do not wait for it.
            done, _ = await asyncio.wait({self._runner}, timeout=0.1 if self._broken else 5)
            if not done:
                self._runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._runner
        self._runner = None
        self._broken = False

    async def logout(self) -> None:
        with contextlib.suppress(KiteError):
            await self.call("session", mode="logout")
        await self.close()
        self.store.clear()

    # -- calls -------------------------------------------------------------------------------

    async def call(self, tool: str, **arguments) -> dict:
        """One request, never retried. Raises KiteError if refused, KiteUnavailable if unanswered.

        Calls take turns. The OAuth layer holds a lock while a request is in flight, so an unanswered
        one would block all others; the next call therefore starts on a fresh connection.
        """
        async with self._turn:
            if not self.connected:
                raise KiteUnavailable("Kite is not connected")
            if self._broken:
                await self.connect(interactive=False)
            try:
                return await self._request(tool, arguments)
            except KiteUnavailable:
                self._broken = True
                raise

    async def _request(self, tool: str, arguments: dict) -> dict:
        request = asyncio.create_task(self.session.call_tool(tool, arguments, timedelta(seconds=self.timeout)))
        try:
            await asyncio.wait({request, self._runner}, timeout=self.timeout + 5, return_when=asyncio.FIRST_COMPLETED)
            if not request.done():
                raise KiteUnavailable("Kite did not answer")
            result = request.result()
        except KiteError:
            raise
        except Exception as exc:
            raise KiteUnavailable(f"Kite did not answer: {_root_cause(exc)}") from exc
        finally:
            request.cancel()
        text = "\n".join(part.text for part in result.content if getattr(part, "text", None))
        if result.isError:
            raise KiteError(text or "Kite refused the request")
        return _payload(result.structuredContent, text)

    async def pages(self, tool: str, **arguments) -> list[dict]:
        rows, start = [], 0
        while True:
            page = await self.call(tool, **arguments, **{"from": start, "limit": 500})
            batch = page.get("data") or []
            rows += batch
            if not batch or not (page.get("pagination") or {}).get("has_more"):
                return rows
            start += len(batch)


def _payload(structured: Optional[dict], text: str) -> dict:
    if structured is not None:
        return structured
    try:
        value = json.loads(text)
    except ValueError:
        # Some failures, such as a login prompt, arrive as plain text rather than as errors.
        raise KiteError(text or "Kite sent an empty reply") from None
    return value if isinstance(value, dict) else {"data": value}


def _root_cause(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


async def _login() -> None:
    import webbrowser
    client = KiteClient(webbrowser.open)
    print("Opening Kite's login page in your browser...")
    try:
        await client.connect()
        await client.call("portfolio", mode="margins")
        print(f"Connected. The token is stored in {client.store.path}, readable only by you.")
    finally:
        await client.close()


if __name__ == "__main__":
    try:
        asyncio.run(_login())
    except KiteError as error:
        raise SystemExit(f"Kite login failed: {error}")
