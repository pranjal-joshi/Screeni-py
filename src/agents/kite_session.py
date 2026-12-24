"""
KiteMCPSession — persistent Kite MCP session manager.

Uses the OAuth token stored by `./screenipy kite-login` (or by the TUI), and gives
agents read-only tools. A background thread + event loop keeps the MCP server
connected across multiple agent invocations.
"""
import asyncio
import logging
import threading
from typing import Optional

logger = logging.getLogger(__name__)

READ_ONLY_TOOLS = ("portfolio", "market", "mutual_funds", "help")

_SESSION_LOCK = threading.Lock()
_SESSION: Optional["KiteMCPSession"] = None


class KiteMCPSession:
    """
    Persistent holder for a connected MCPServerStreamableHttp instance.
    Runs its own daemon thread + event loop so the session stays alive
    across multiple synchronous call sites (e.g., Streamlit reruns).
    """

    def __init__(self, url: str):
        self.url = url
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._server = None          # MCPServerStreamableHttp instance
        self._connected = False
        self._login_url: Optional[str] = None
        self._ready_event = threading.Event()
        self._error: Optional[Exception] = None

    # ── lifecycle ──────────────────────────────────────────────────────────────

    def start(self):
        """Spin up the background event loop and connect to MCP."""
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="kite-mcp-loop")
        self._thread.start()
        # Wait up to 15 s for the connect to complete
        if not self._ready_event.wait(timeout=15):
            raise TimeoutError("Kite MCP connect timed out")
        if self._error:
            raise self._error

    def stop(self):
        """Disconnect and shut down the background loop."""
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._cleanup(), self._loop).result(timeout=10)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._connect())
            # Keep the loop running (servicing keep-alive pings etc.)
            self._loop.run_forever()
        finally:
            self._loop.close()

    async def _connect(self):
        try:
            # Import lazily — avoids breaking if openai-agents absent.
            # First try the real agents reference cached by screeni_agent.py;
            # fall back to the site-packages import dance.
            import sys as _sys, importlib as _il
            _real = _sys.modules.get('_screenipy_openai_agents_real')
            if _real is not None:
                _mcp_mod = _il.import_module('agents.mcp')
                _mcp_mod = _real.mcp
            else:
                import site as _site
                _sp = [p for p in _site.getsitepackages() if __import__('os').path.exists(p)]
                _our = _sys.modules.pop('agents', None)
                _our_mcp = _sys.modules.pop('agents.mcp', None)
                for p in _sp:
                    _sys.path.insert(0, p)
                try:
                    _il.import_module('agents')
                    _mcp_mod = _il.import_module('agents.mcp')
                finally:
                    for p in _sp:
                        try: _sys.path.remove(p)
                        except ValueError: pass
                    if _our is not None:
                        _sys.modules['agents'] = _our
                    else:
                        _sys.modules.pop('agents', None)
                    if _our_mcp is not None:
                        _sys.modules['agents.mcp'] = _our_mcp
            MCPServerStreamableHttp = _mcp_mod.MCPServerStreamableHttp
            MCPServerStreamableHttpParams = _mcp_mod.MCPServerStreamableHttpParams

            # Kite requires OAuth. The login happens once, in momentum.kite, and is shared.
            from momentum.kite import TokenStore
            token = TokenStore().access_token()
            if not token:
                raise RuntimeError("Not logged in to Kite. Run ./screenipy kite-login, then connect again.")
            self._server = MCPServerStreamableHttp(
                MCPServerStreamableHttpParams({'url': self.url, 'headers': {'Authorization': f'Bearer {token}'}}),
                # A language model must never reach orders, GTTs or alert-triggered baskets.
                tool_filter=_mcp_mod.create_static_tool_filter(allowed_tool_names=list(READ_ONLY_TOOLS)),
            )
            await self._server.connect()
            self._connected = True
            logger.info(f"Kite MCP session connected: {self.url}")
        except Exception as e:
            self._error = e
            logger.error(f"Kite MCP connect failed: {e}")
        finally:
            self._ready_event.set()

    async def _cleanup(self):
        if self._server:
            try:
                await self._server.cleanup()
            except Exception:
                pass
        self._connected = False
        if self._loop and self._loop.is_running():
            self._loop.stop()

    # ── public API ─────────────────────────────────────────────────────────────

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def server(self):
        """The live MCPServerStreamableHttp instance (for passing to Agent)."""
        return self._server

    def run_agent_query(self, agent, query: str, sql_session=None) -> str:
        """
        Run an openai-agents Agent query inside this session's event loop
        so it shares the already-authenticated MCP server connection.
        Pass a SQLiteSession for multi-turn conversation history.
        """
        if not self._connected or not self._loop:
            raise RuntimeError("Session not connected.")
        future = asyncio.run_coroutine_threadsafe(
            self._run_agent(agent, query, sql_session=sql_session), self._loop
        )
        return future.result(timeout=300)

    async def _run_agent(self, agent, query: str, sql_session=None) -> str:
        try:
            import sys as _sys, importlib as _il, site as _site
            _sp = [p for p in _site.getsitepackages() if __import__('os').path.exists(p)]
            _our = _sys.modules.pop('agents', None)
            for p in _sp:
                _sys.path.insert(0, p)
            try:
                _agents = _il.import_module('agents')
                Runner = _agents.Runner
            finally:
                for p in _sp:
                    try: _sys.path.remove(p)
                    except ValueError: pass
                if _our is not None:
                    _sys.modules['agents'] = _our
                else:
                    _sys.modules.pop('agents', None)

            run_kwargs = {}
            if sql_session is not None:
                run_kwargs['session'] = sql_session
            result = await Runner.run(agent, query, **run_kwargs)
            return result.final_output
        except Exception as e:
            logger.error(f"Agent run in Kite session failed: {e}")
            return f"Error: {e}"


# ── module-level singleton helpers ─────────────────────────────────────────────

def get_or_create_session(url: str = "https://mcp.kite.trade/mcp") -> "KiteMCPSession":
    """Return the existing live session or create a new one."""
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None or not _SESSION.is_connected:
            if _SESSION is not None:
                try:
                    _SESSION.stop()
                except Exception:
                    pass
            _SESSION = KiteMCPSession(url)
            _SESSION.start()
        return _SESSION


def clear_session():
    """Tear down the singleton session (e.g., on logout)."""
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is not None:
            try:
                _SESSION.stop()
            except Exception:
                pass
            _SESSION = None
