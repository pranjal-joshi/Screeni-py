"""Local stand-in for Zerodha's Kite MCP server, following its published tool contract."""
import asyncio
import contextlib
import json
import socket
import threading
import time
import uuid
from urllib.parse import urlencode

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route


def reply(data, error=False):
    text = data if isinstance(data, str) else json.dumps(data)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=error,
                                structuredContent=data if isinstance(data, dict) else None)


class FakeKite:
    def __init__(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.url = self.base + "/mcp"
        self.reset()

    def reset(self):
        self.price, self.cash = 100.0, 1_000_000.0
        self.orders, self.gtts, self.approvals, self.requests = [], [], {}, []
        self.tokens, self.logins = set(), 0
        self.positions, self.holdings = [], []
        self.traded = "2026-12-23"
        self.login_ended = False        # the connection stays up, but every tool asks for a login
        self.remembered = False         # "place orders without asking"
        self.hang_after_place = False   # accept the order, then never answer
        self.refuse = None              # tool error for the next placement
        self.gtt_hang = False
        self.gtt_needs_login = 0        # refuse GTTs until this many logins; everything else still works
        self.gtt_false_refusal = False  # place it, but answer that it failed
        self.rest_token = None          # the login that Kite's REST API accepts
        self.rest_hang = 0              # seconds: carry out the next write, then answer too late
        self.rest_quotes = []           # when each quote was asked for
        self.delay = 0                  # seconds before answering a placement

    def quote(self):
        """Today's figures the way Kite reports them; `traded` is the day of the last trade."""
        return {"last_price": self.price, "upper_circuit_limit": self.price * 1.2, "lower_circuit_limit": self.price * 0.8,
                "ohlc": {"open": self.price - 1, "high": self.price + 2, "low": self.price - 3, "close": self.price - 1},
                "volume": 123_456, "last_trade_time": f"{self.traded} 12:00:00"}

    # -- what the person would do in the browser

    def decide(self, approval_id, choice):
        approval = self.approvals[approval_id]
        if choice == "approve":
            order = self._place(approval["args"])
            approval.update(status="submitted", result={"content": [{"type": "text", "text": json.dumps(order)}],
                                                        "structuredContent": order})
        elif choice == "unconfirmed":       # reached the exchange, but the server lost the answer
            self._place(approval["args"])
            approval.update(status="failed", result={"isError": True, "content": [
                {"type": "text", "text": "Order submission could not be confirmed."}]})
        else:
            approval.update(status=choice, result=None)

    def fill(self, status="COMPLETE", filled=None, average=100.0):
        order = self.orders[-1]
        order.update(status=status, filled_quantity=order["quantity"] if filled is None else filled, average_price=average)
        self.positions = [{"tradingsymbol": order["tradingsymbol"], "exchange": "NSE", "product": "CNC", "view": view,
                           "quantity": order["filled_quantity"], "average_price": average} for view in ("day", "net")]

    def next_day(self):
        """Kite forgets the orders, and yesterday's purchases become unsettled holdings."""
        self.orders.clear()
        self.holdings += [{"tradingsymbol": p["tradingsymbol"], "exchange": "BSE", "quantity": 0, "realised_quantity": 0,
                           "t1_quantity": p["quantity"], "average_price": 100.0} for p in self.positions if p["view"] == "net"]
        self.positions = []

    # -- tools

    def _place(self, args):
        order = {"order_id": str(uuid.uuid4().int)[:15], "status": "TRIGGER PENDING", "filled_quantity": 0,
                 "average_price": 0, **{k: v for k, v in args.items() if k not in ("mode", "approval_method")}}
        self.orders.append(order)
        return {"order_id": order["order_id"]}

    async def orders_tool(self, args):
        mode = args["mode"]
        if mode == "place":
            missing = [k for k in ("exchange", "tradingsymbol", "transaction_type", "quantity", "product", "order_type")
                       if k not in args]
            if missing or type(args["quantity"]) is not int or args["quantity"] < 1:
                return reply(f"invalid parameters {missing}", True)
            if len(args.get("tag", "")) > 20 or not args.get("tag", "a").isalnum():
                return reply("invalid tag", True)
            await asyncio.sleep(self.delay)
            if self.refuse:
                return reply(self.refuse, True)
            if self.hang_after_place:
                self._place(args)
                await asyncio.sleep(30)
            if self.remembered:
                return reply(self._place(args))
            key = uuid.uuid4().hex
            self.approvals[key] = {"status": "approval_required", "args": args, "result": None}
            return reply({"status": "approval_required", "approval_id": key,
                          "approval_url": f"{self.base}/order-approvals/{key}"})
        if mode == "approval_status":
            found = self.approvals.get(args["approval_id"])
            if not found:
                return reply("Order approval not found for this connection.", True)
            return reply({"approval_id": args["approval_id"], "status": found["status"], "result": found["result"]})
        if mode == "list":
            start, limit = args["from"], min(args["limit"], 2)      # small pages, to exercise paging
            rows = self.orders[start:start + limit]
            return reply({"data": rows, "pagination": {"from": start, "returned": len(rows),
                                                       "has_more": start + len(rows) < len(self.orders)}})
        if mode == "history":
            rows = [o for o in self.orders if o["order_id"] == args["order_id"]]
            return reply({"data": rows}) if rows else reply("Failed to get order history", True)
        if mode == "cancel":
            return reply({"status": "approval_required", "approval_id": "c", "approval_url": f"{self.base}/order-approvals/c"})
        return reply("bad mode", True)

    async def call(self, name, args):
        self.requests.append((name, args))
        if self.login_ended:
            return reply("Please log in first using the login tool")
        if name == "portfolio" and args["mode"] in ("positions", "holdings"):
            rows = getattr(self, args["mode"])
            page = rows[args["from"]:args["from"] + 1]
            return reply({"data": page, "pagination": {"has_more": args["from"] + 1 < len(rows)}})
        if name == "orders":
            return await self.orders_tool(args)
        if name == "market":
            return reply({"data": {i: self.quote() for i in args["instruments"]}, "meta": {}})
        if name == "portfolio":
            return reply({"equity": {"net": self.cash}, "commodity": {"net": 0}})
        if name == "gtt" and args["mode"] == "list":
            return reply({"data": self.gtts, "pagination": {"has_more": False}})
        if name == "gtt" and args["mode"] == "place":
            if self.logins < self.gtt_needs_login:
                return reply("Failed to place GTT order", True)
            self.gtts.append({"id": 77, "status": "active", "args": args,
                              "condition": {"tradingsymbol": args["tradingsymbol"],
                                            "trigger_values": [args["lower_trigger_value"], args["upper_trigger_value"]]},
                              "orders": [{"transaction_type": args["transaction_type"], "quantity": args[k]}
                                         for k in ("lower_quantity", "upper_quantity")]})
            if self.gtt_hang:
                await asyncio.sleep(30)
            return reply("Failed to place GTT order", True) if self.gtt_false_refusal else reply({"trigger_id": 77})
        return reply({"status": "ok", "session_id": "x"})

    # -- the REST API behind Kite CLI, on the same account

    async def rest(self, request):
        def ok(data):
            return JSONResponse({"status": "success", "data": data})

        def no(kind, message, code=400):
            return JSONResponse({"status": "error", "error_type": kind, "message": message, "data": None}, code)

        path, method = request.path_params["path"], request.method
        form = dict(await request.form()) if method == "POST" else {}
        self.requests.append((f"{method} /{path}", form))
        if not self.rest_token or not request.headers.get("authorization", "").endswith(f":{self.rest_token}"):
            return no("TokenException", "Incorrect `api_key` or `access_token`.", 403)
        if path == "user/margins":
            return ok({"equity": {"net": self.cash}, "commodity": {"net": 0}})
        if path == "quote":
            self.rest_quotes.append(time.monotonic())
            return ok({i: self.quote() for i in request.query_params.getlist("i")})
        if path == "portfolio/positions":
            return ok({view: [{k: v for k, v in p.items() if k != "view"} for p in self.positions if p["view"] == view]
                       for view in ("net", "day")})
        if path == "portfolio/holdings":
            return ok(self.holdings)
        if path == "orders":
            return ok(self.orders)
        if path == "gtt/triggers" and method == "GET":
            return ok(self.gtts)
        if path == "gtt/triggers":
            if self.refuse:
                return no("InputException", self.refuse)
            condition, legs = json.loads(form["condition"]), json.loads(form["orders"])
            self.gtts.append({"id": 77, "type": form["type"], "status": "active", "condition": condition, "orders": legs})
            await asyncio.sleep(self.rest_hang)
            return ok({"trigger_id": 77})
        if path.startswith("orders/") and method == "GET":
            rows = [o for o in self.orders if o["order_id"] == path.split("/")[1]]
            return ok(rows) if rows else no("OrderException", "Couldn't find that `order_id`.", 404)
        if path.startswith("orders/") and method == "POST":
            if self.refuse:
                return no("InputException", self.refuse)
            order = self._place({**form, "quantity": int(form["quantity"]), "variety": path.split("/")[1]})
            await asyncio.sleep(self.rest_hang)
            return ok(order)
        if path.startswith("orders/") and method == "DELETE":
            order = next(o for o in self.orders if o["order_id"] == path.split("/")[2])
            order["status"] = "CANCELLED"
            return ok({"order_id": order["order_id"]})
        if path == "session/token":
            self.rest_token = None
            return ok(True)
        return no("GeneralException", f"no such page: {method} {path}", 404)

    # -- HTTP

    def app(self):
        server = Server("fake-kite")

        @server.list_tools()
        async def tools():
            return [types.Tool(name=n, inputSchema={"type": "object"}) for n in
                    ("orders", "market", "portfolio", "gtt", "session", "alerts", "help")]

        @server.call_tool(validate_input=False)
        async def call(name, args):
            return await self.call(name, args)

        manager = StreamableHTTPSessionManager(server, json_response=True)

        class Mcp:
            async def __call__(inner, scope, receive, send):
                header = dict(scope["headers"]).get(b"authorization", b"").decode()
                if header.removeprefix("Bearer ") not in self.tokens:
                    metadata = f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource"'
                    await PlainTextResponse("no bearer token", 401, {"WWW-Authenticate": metadata})(scope, receive, send)
                    return
                await manager.handle_request(scope, receive, send)

        async def resource(_):
            return JSONResponse({"resource": self.url, "authorization_servers": [self.base], "scopes_supported": ["default"]})

        async def issuer(_):
            return JSONResponse({"issuer": self.base, "authorization_endpoint": self.base + "/authorize",
                                 "token_endpoint": self.base + "/token", "registration_endpoint": self.base + "/register",
                                 "response_types_supported": ["code"], "grant_types_supported": ["authorization_code"],
                                 "code_challenge_methods_supported": ["S256"],
                                 "token_endpoint_auth_methods_supported": ["none"]})

        async def register(request):
            return JSONResponse({**await request.json(), "client_id": "client-1"}, 201)

        async def authorize(request):
            query = request.query_params
            assert query["code_challenge_method"] == "S256"
            return RedirectResponse(query["redirect_uri"] + "?" + urlencode({"code": "abc", "state": query["state"]}))

        async def token(request):
            form = await request.form()
            assert form["code"] == "abc" and form["code_verifier"]
            self.logins += 1
            self.tokens.add(f"token-{self.logins}")
            return JSONResponse({"access_token": f"token-{self.logins}", "token_type": "Bearer", "expires_in": 604800})

        @contextlib.asynccontextmanager
        async def lifespan(_):
            async with manager.run():
                yield

        return Starlette(lifespan=lifespan, routes=[
            Route("/mcp", Mcp()), Route("/.well-known/oauth-protected-resource", resource),
            Route("/.well-known/oauth-authorization-server", issuer), Route("/register", register, methods=["POST"]),
            Route("/authorize", authorize), Route("/token", token, methods=["POST"]),
            Route("/{path:path}", self.rest, methods=["GET", "POST", "PUT", "DELETE"])])

    @contextlib.contextmanager
    def running(self):
        server = uvicorn.Server(uvicorn.Config(self.app(), port=self.port, log_level="error", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.01)
        try:
            yield self
        finally:
            server.should_exit = True
            thread.join(5)
