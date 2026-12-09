"""Optional HTTP facade over the mocks (``http.server`` in a background thread, 127.0.0.1 only).

The notebook and ``World`` call the mock objects directly; this facade exists so the off-chain
network can also be exercised the way real integrations would be: JSON over HTTP, with the vendor
API key on the market-data endpoint. It binds the loopback interface only and uses no framework
(no FastAPI or pydantic in this environment), so it starts in milliseconds.

Endpoints (JSON only)
---------------------
* ``GET  /silicon-data/v1/prices?ticker=SDB200RT`` needs ``X-API-Key`` (401 otherwise); schema ASSUMED.
* ``POST /tcpi/v1/trades`` ``{"day", "trades": [[id, hours, price], ...], "close": true, "asOf"?,
  "emergency"?, "answer"?}`` records trades and, when ``close``, has the federation sign the day's round.
* ``GET  /tcpi/v1/rounds/latest`` the last signed round (404 before the first).
* ``POST /nras/v1/attest`` ``{"passportId", "measurement", "nonce", "iat"?}`` returns an ES384 EAT.
* ``GET  /nras/v1/jwks`` the NRAS public key (extra, for verifiers).
* ``POST /kyc/v1/screen`` ``{"name", "party", "country", "investorClass"}`` returns the ledger-safe
  fields only (the name is never echoed).
* ``POST /warehouse/v1/bailments`` ``{"passportId", "host", "gpuHours", "expiry"}`` (expiry in seconds).

Errors are JSON ``{"error": ..., "message": ...}``: 400 bad input, 401 missing key, 404 unknown,
405 wrong method, 415 not JSON, 422 a ``labs/*`` refusal (with ``meta``).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from ..config import DAY, START
from ..errors import LabsError
from .kyc import MockKyc
from .pod_nras import ALG, KID, AttestationError, MockNras
from .silicon_data import MockHttpError, SiliconDataFeed, check_api_key
from .tcpi_federation import TcpiDesk
from .warehouse import MockCustodian

LOOPBACK = "127.0.0.1"


class _Handler(BaseHTTPRequestHandler):
    server_version = "PetahourMocks/0.1"
    protocol_version = "HTTP/1.1"

    # -- plumbing -------------------------------------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:     # keep test output quiet
        return

    @property
    def mock(self) -> "MockServer":
        return self.server.mock  # type: ignore[attr-defined]

    def _send(self, status: int, body: Any) -> None:
        data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, error: str, message: str = "", meta: Optional[dict] = None) -> None:
        body = {"error": error, "message": message}
        if meta is not None:
            body["meta"] = meta
        self._send(status, body)

    def _json_body(self) -> dict:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if ctype != "application/json":
            raise MockHttpError(415, "Content-Type must be application/json")
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as e:
            raise MockHttpError(400, f"invalid JSON: {e.msg}") from e
        if not isinstance(body, dict):
            raise MockHttpError(400, "JSON object expected")
        return body

    def _dispatch(self, method: str) -> None:
        url = urlparse(self.path)
        route = self.mock.routes.get(url.path)
        if route is None:
            # drain a body we will not read, so the connection stays usable
            if method == "POST" and self.headers.get("Content-Length"):
                self.rfile.read(int(self.headers["Content-Length"]))
            return self._error(404, "not_found", url.path)
        want, fn = route
        if method != want:
            if method == "POST" and self.headers.get("Content-Length"):
                self.rfile.read(int(self.headers["Content-Length"]))
            return self._error(405, "method_not_allowed", f"use {want}")
        try:
            status, body = fn(self, parse_qs(url.query))
            self._send(status, body)
        except MockHttpError as e:
            self._error(e.status, {400: "bad_request", 401: "unauthorized", 404: "not_found",
                                   415: "unsupported_media_type"}.get(e.status, "error"), e.reason)
        except LabsError as e:
            self._error(422, e.error_id, str(e), e.meta)
        except AttestationError as e:
            self._error(400, "attestation_failed", str(e))
        except (ValueError, KeyError, TypeError) as e:
            self._error(400, "bad_request", f"{type(e).__name__}: {e}")

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")


class MockServer:
    """``MockServer(port=0)``: start with ``.start()``, stop with ``.stop()`` (or use ``with``)."""

    def __init__(self, port: int = 0, *, host: str = LOOPBACK, feed: Optional[SiliconDataFeed] = None,
                 desk: Optional[TcpiDesk] = None, nras: Optional[MockNras] = None, kyc: Optional[MockKyc] = None,
                 custodian: Optional[MockCustodian] = None, clock: Optional[Callable[[], int]] = None):
        if host not in (LOOPBACK, "localhost"):
            raise ValueError("the mock server binds 127.0.0.1 only")
        self.host, self.port = LOOPBACK, port
        self.feed = feed or SiliconDataFeed()
        self.desk = desk or TcpiDesk()
        self.nras = nras or MockNras()
        self.kyc = kyc or MockKyc()
        self.custodian = custodian or MockCustodian()
        self.clock = clock
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()          # mocks are not thread-safe; serialise handler bodies
        self.routes = {
            "/silicon-data/v1/prices": ("GET", self._prices),
            "/tcpi/v1/trades": ("POST", self._trades),
            "/tcpi/v1/rounds/latest": ("GET", self._latest_round),
            "/nras/v1/attest": ("POST", self._attest),
            "/nras/v1/jwks": ("GET", self._jwks),
            "/kyc/v1/screen": ("POST", self._screen),
            "/warehouse/v1/bailments": ("POST", self._bailment),
        }

    # -- lifecycle ------------------------------------------------------------------------------------
    def start(self) -> "MockServer":
        if self._httpd is not None:
            return self
        httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        httpd.daemon_threads = True
        httpd.mock = self  # type: ignore[attr-defined]
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="petahour-mock-server", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._httpd, self._thread = None, None

    def __enter__(self) -> "MockServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    @property
    def address(self) -> Tuple[str, int]:
        if self._httpd is None:
            raise RuntimeError("server not started")
        return self._httpd.server_address[:2]  # type: ignore[return-value]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _now(self) -> int:
        return int(self.clock()) if self.clock else START

    # -- endpoints ------------------------------------------------------------------------------------
    def _prices(self, h: _Handler, q: dict):
        check_api_key(dict(h.headers.items()))
        ticker = (q.get("ticker") or [""])[0]
        if not ticker:
            raise MockHttpError(400, "ticker query parameter required")
        with self._lock:
            try:
                return 200, self.feed.latest(ticker)
            except KeyError:
                raise MockHttpError(404, f"unknown ticker {ticker}") from None

    def _trades(self, h: _Handler, q: dict):
        body = h._json_body()
        day = int(body["day"])
        with self._lock:
            n = self.desk.engine.add_trades(day, body.get("trades", []))
            out = {"accepted": n, "day": day, "trailingVolume": str(self.desk.engine.trailing_volume(day))}
            if body.get("close", True):
                as_of = int(body.get("asOf", START + day * DAY))
                signed = self.desk.close_day(day, as_of, emergency=bool(body.get("emergency", False)),
                                             answer=body.get("answer"), commit=True)
                out["round"] = signed.to_json()
        return 200, out

    def _latest_round(self, h: _Handler, q: dict):
        with self._lock:
            latest = self.desk.latest
            if latest is None:
                raise MockHttpError(404, "no round yet")
            return 200, latest.to_json()

    def _attest(self, h: _Handler, q: dict):
        body = h._json_body()
        with self._lock:
            token = self.nras.attest(body, now=int(body.get("iat", self._now())))
        return 200, {"eat": token, "kid": KID, "alg": ALG}

    def _jwks(self, h: _Handler, q: dict):
        return 200, self.nras.jwks()

    def _screen(self, h: _Handler, q: dict):
        body = h._json_body()
        with self._lock:
            res = self.kyc.screen(str(body["name"]), str(body["party"]), str(body["country"]),
                                  str(body.get("investorClass", "institutional")))
        return 200, res.to_json()

    def _bailment(self, h: _Handler, q: dict):
        body = h._json_body()
        with self._lock:
            b = self.custodian.bail(str(body["passportId"]), str(body["host"]), int(body["gpuHours"]),
                                    int(body["expiry"]), now=self._now())
        return 200, b.to_json()
