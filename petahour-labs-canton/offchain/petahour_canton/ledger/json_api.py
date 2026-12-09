"""``JsonLedgerClient``: the ``LedgerApi`` over the real JSON Ledger API v2 (BUILD_SPEC d.3).

Canton/Daml concept
-------------------
Every Canton participant serves the Ledger API twice: as gRPC and as plain HTTP+JSON
("JSON Ledger API v2"). This client speaks the JSON flavour with ``requests`` only, so the PoC
needs no generated stubs. It talks to one participant (default: the local sandbox on 7575);
to act through another participant, create a second client on its port.

What the calls mean on Canton:

* ``allocate_party``: a party is hosted per synchronizer. Allocating the same hint once per
  synchronizer hosts the *same* party id on each (the second call returns the same id); a
  repeated call on a synchronizer where it already exists is an error we treat as success.
* ``upload_dar``: a package must be uploaded *and vetted* on every synchronizer where a
  transaction using it runs. ``vetAllPackages=true&synchronizerId=...`` does both.
* ``submit``: ``submit-and-wait-for-transaction`` blocks until the transaction committed (or
  failed) and returns it with ``TRANSACTION_SHAPE_LEDGER_EFFECTS``: every create, exercise and
  nested exercise the submitting parties witnessed, in execution order.
* ``reassign``: unassign on the source synchronizer, then assign on the target. The contract
  keeps its id; its reassignment counter grows by one. The two steps are separate commits.

Errors. A Daml ``failWithStatus`` (all PoC business rules) arrives as HTTP 400 with code
``DAML_FAILURE`` and ``context.error_id = "labs/..."`` plus the failure's metadata in
``context``: that becomes ``LabsError``. Everything else (bad request, unknown contract, auth,
contention, back-pressure) becomes ``TransportError`` with the Canton error code, and the
retryable ones (b.4: HTTP 429/503, sequencer overload, locked contracts) are retried with
exponential backoff and full jitter before the error surfaces.
"""

from __future__ import annotations

import json
import random
import re
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import requests

from ..errors import LabsError, TransportError
from . import values
from .api import CreateAndExercise, CreateCommand, Disclosed, Event, ExerciseCommand, Submission, TxResult
from .templates import normalize

ROOT = Path(__file__).resolve().parents[3]          # project root (offchain/petahour_canton/ledger/..)
MANIFEST = ROOT / "build" / "dars" / "manifest.json"

#: ``labs/<Name>`` anywhere in an error body (BUILD_SPEC d.3).
LABS_RE = re.compile(r"labs/[A-Za-z]+")

#: Keys Canton itself puts into an error's ``context``; the rest is the Daml failure's meta.
CANTON_CONTEXT_KEYS = frozenset({
    "participant", "error_id", "exercise_trace", "category", "tid", "definite_answer", "commands",
    "submissionId", "throwable", "test", "parties", "entries", "location", "ledger_time",
    "ledger_time_record_time_tolerance", "correlationId", "traceId", "cause",
})

#: The code used when an error body carries none (plain-text 4xx/5xx from the HTTP layer).
DEFAULT_CODES = {
    400: "INVALID_ARGUMENT",
    401: "UNAUTHENTICATED",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ALREADY_EXISTS",
    429: "HTTP_429",
    503: "HTTP_503",
}


def _unquote(v: Any) -> str:
    """Canton renders some context values as ``'text'``; strip one pair of single quotes."""
    s = str(v)
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == "'" else s


def error_from_response(status: int, text: str) -> Exception:
    """Map an HTTP error answer to ``LabsError`` (a ``labs/*`` id is present) or ``TransportError``."""
    try:
        body = json.loads(text) if text else None
    except ValueError:
        body = None
    ctx = body.get("context") if isinstance(body, dict) and isinstance(body.get("context"), dict) else {}
    error_id = _unquote(ctx.get("error_id", ""))
    if not error_id.startswith("labs/"):
        m = LABS_RE.search(text or "")
        error_id = m.group(0) if m else ""
    code = body.get("code") if isinstance(body, dict) and isinstance(body.get("code"), str) else None
    if error_id:
        meta = {k: _unquote(v) for k, v in ctx.items() if k not in CANTON_CONTEXT_KEYS}
        err = LabsError(error_id, meta)
        err.http_status = status            # extras for diagnostics; the d.2 contract is (error_id, meta)
        err.canton_code = code
        err.body = text
        return err
    return TransportError(code or DEFAULT_CODES.get(status, f"HTTP_{status}"), status, text)


def main_package_id(dar_path: Path) -> str:
    """The main package id of a DAR: ``build/dars/manifest.json`` first, else the DAR's own manifest.

    The DAR's ``META-INF/MANIFEST.MF`` names the main DALF ``<name>-<version>-<package id>.dalf``
    (JAR manifest lines wrap at 72 bytes; continuation lines start with one space).
    """
    dar_path = Path(dar_path)
    manifest = dar_path.parent / "manifest.json"
    for mf in (manifest, MANIFEST):
        if mf.exists():
            for entry in json.loads(mf.read_text()).values():
                if entry.get("file") == dar_path.name and entry.get("packageId"):
                    return entry["packageId"]
    with zipfile.ZipFile(dar_path) as z:
        raw = z.read("META-INF/MANIFEST.MF").decode()
    unwrapped = re.sub(r"\r?\n ", "", raw)
    main = re.search(r"^Main-Dalf: (.+)$", unwrapped, re.M)
    pid = re.search(r"([0-9a-f]{64})\.dalf$", main.group(1).strip()) if main else None
    if not pid:
        raise ValueError(f"cannot read the main package id of {dar_path.name}")
    return pid.group(1)


def _event_format(parties: Iterable[str], template_ids: Optional[List[str]] = None, *,
                  blob: bool = False, verbose: bool = True) -> dict:
    """An ``eventFormat``: per party, a wildcard or one TemplateFilter per template."""
    if template_ids:
        cumulative = [{"identifierFilter": {"TemplateFilter": {"value": {
            "templateId": t, "includeCreatedEventBlob": blob}}}} for t in template_ids]
    else:
        cumulative = [{"identifierFilter": {"WildcardFilter": {"value": {"includeCreatedEventBlob": blob}}}}]
    return {"filtersByParty": {p: {"cumulative": cumulative} for p in dict.fromkeys(parties)}, "verbose": verbose}


def command_json(cmd: Any) -> dict:
    """One command in JSON API form; values are encoded with ``values.encode``."""
    if isinstance(cmd, CreateCommand):
        return {"CreateCommand": {"templateId": cmd.template_id, "createArguments": values.encode(cmd.args)}}
    if isinstance(cmd, ExerciseCommand):
        return {"ExerciseCommand": {"templateId": cmd.template_id, "contractId": cmd.contract_id,
                                    "choice": cmd.choice, "choiceArgument": values.encode(cmd.args)}}
    if isinstance(cmd, CreateAndExercise):
        return {"CreateAndExerciseCommand": {"templateId": cmd.template_id,
                                             "createArguments": values.encode(cmd.args),
                                             "choice": cmd.choice, "choiceArgument": values.encode(cmd.choice_args)}}
    if isinstance(cmd, dict):          # already in JSON API form
        return cmd
    raise TypeError(f"not a ledger command: {cmd!r}")


def disclosed_json(d: Disclosed) -> dict:
    out = {"templateId": d.template_id, "contractId": d.contract_id, "createdEventBlob": d.created_event_blob}
    if d.synchronizer_id:
        out["synchronizerId"] = d.synchronizer_id
    return out


def submission_body(sub: Submission) -> dict:
    """The ``submit-and-wait-for-transaction`` request body (golden-tested)."""
    commands = {
        "commands": [command_json(c) for c in sub.commands],
        "commandId": sub.command_id,
        "userId": sub.user_id,
        "actAs": list(sub.act_as),
        "readAs": list(sub.read_as),
        "disclosedContracts": [disclosed_json(d) for d in sub.disclosed],
    }
    if sub.synchronizer_id:
        commands["synchronizerId"] = sub.synchronizer_id
    return {"commands": commands,
            "transactionFormat": {"eventFormat": _event_format(list(sub.act_as) + list(sub.read_as)),
                                  "transactionShape": "TRANSACTION_SHAPE_LEDGER_EFFECTS"}}


def _unwrap(v: Any) -> Any:
    """Some JSON API oneOf members wrap their payload in ``{"value": ...}``."""
    return v["value"] if isinstance(v, dict) and set(v) == {"value"} else v


def _int(v: Any) -> Optional[int]:
    return None if v is None else int(v)


def parse_event(wrapper: dict, synchronizer_id: Optional[str] = None) -> Optional[Event]:
    """``{"CreatedEvent": {...}}`` / ``ArchivedEvent`` / ``ExercisedEvent`` to an ``Event``."""
    (kind_key, raw), = wrapper.items()
    v = _unwrap(raw)
    raw_tid = v.get("templateId", "")
    pkg = v.get("packageName")
    common = dict(contract_id=v.get("contractId", ""), template_id=normalize(raw_tid, pkg) if raw_tid else "",
                  witnesses=list(v.get("witnessParties") or []), synchronizer_id=synchronizer_id,
                  offset=_int(v.get("offset")), node_id=_int(v.get("nodeId")), package_name=pkg,
                  raw_template_id=raw_tid or None)
    if kind_key == "CreatedEvent":
        return Event("created", args=v.get("createArgument"), signatories=list(v.get("signatories") or []),
                     observers=list(v.get("observers") or []),
                     created_event_blob=v.get("createdEventBlob") or None, **common)
    if kind_key == "ExercisedEvent":
        return Event("exercised", args=v.get("choiceArgument"), choice=v.get("choice"),
                     result=v.get("exerciseResult"), acting_parties=list(v.get("actingParties") or []),
                     consuming=bool(v.get("consuming")), **common)
    if kind_key == "ArchivedEvent":
        return Event("archived", **common)
    return None


def parse_transaction(tx: dict) -> Tuple[List[Event], Any]:
    """The events of a transaction and the first exercised event's result."""
    sid = tx.get("synchronizerId")
    events = [e for e in (parse_event(w, sid) for w in tx.get("events") or []) if e is not None]
    first_ex = next((e for e in events if e.kind == "exercised"), None)
    return events, (first_ex.result if first_ex else None)


class JsonLedgerClient:
    """``LedgerApi`` over HTTP+JSON for one participant.

    Arguments beyond the BUILD_SPEC d.3 signature (all keyword, all optional):
    ``user_id`` (default for reassignments), ``synchronizer_ids`` (fallback when
    ``/v2/state/connected-synchronizers`` is unavailable), ``max_tries`` (cap on attempts for
    retryable errors, default the b.4 value 8), ``retry`` (False disables retries),
    ``sleep`` and ``rng`` (injectable for tests).
    """

    def __init__(self, base_url: str = "http://localhost:7575", token: Optional[str] = None, timeout: float = 30,
                 session: Optional[requests.Session] = None, *, user_id: str = "petahour-labs-poc",
                 synchronizer_ids: Optional[List[str]] = None, max_tries: Optional[int] = None, retry: bool = True,
                 sleep: Callable[[float], None] = time.sleep, rng: Optional[random.Random] = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.session = session or requests.Session()
        self.user_id = user_id
        self._known_sync = list(synchronizer_ids or [])
        self._sync_cache: Optional[Dict[str, str]] = None
        self.max_tries = max_tries
        self.retry = retry
        self._sleep = sleep
        self._rng = rng or random.Random()
        self.stats = {"requests": 0, "retries": 0, "bytes_out": 0, "bytes_in": 0}

    # --- transport ------------------------------------------------------------------------------
    def _headers(self, content_type: Optional[str]) -> dict:
        h = {"Accept": "application/json"}
        if content_type:
            h["Content-Type"] = content_type
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _request(self, method: str, path: str, *, body: Any = None, data: Optional[bytes] = None,
                 params: Optional[dict] = None, content_type: Optional[str] = None) -> requests.Response:
        """One logical request, with the b.4 retry policy for retryable transport errors."""
        if body is not None:
            data, content_type = json.dumps(body, separators=(",", ":")).encode(), "application/json"
        attempt = 0
        while True:
            attempt += 1
            self.stats["requests"] += 1
            self.stats["bytes_out"] += len(data or b"")
            try:
                r = self.session.request(method, self.base_url + path, data=data, params=params,
                                         headers=self._headers(content_type), timeout=self.timeout)
            except requests.RequestException as e:
                err: Exception = TransportError("UNAVAILABLE", None, f"{type(e).__name__}: {e}")
            else:
                self.stats["bytes_in"] += len(r.content or b"")
                if r.status_code < 400:
                    return r
                err = error_from_response(r.status_code, r.text)
            if isinstance(err, TransportError) and self.retry:
                rule = err.action
                limit = min(rule.max_tries, self.max_tries or rule.max_tries)
                if rule.action == "backoff" and attempt < limit:
                    ceiling_ms = min(rule.cap_ms, rule.base_ms * rule.factor ** (attempt - 1))
                    self.stats["retries"] += 1
                    self._sleep(self._rng.uniform(0, ceiling_ms) / 1000.0)      # full jitter
                    continue
            raise err

    def _json(self, method: str, path: str, **kw) -> Any:
        r = self._request(method, path, **kw)
        return r.json() if r.content else {}

    # --- liveness and topology ------------------------------------------------------------------
    def livez(self) -> bool:
        """True when ``GET /livez`` answers 2xx (never raises, never retries)."""
        try:
            r = self.session.get(self.base_url + "/livez", timeout=min(self.timeout, 3))
            return 200 <= r.status_code < 300
        except requests.RequestException:
            return False

    def version(self) -> dict:
        return self._json("GET", "/v2/version")

    def synchronizer_aliases(self, refresh: bool = False) -> Dict[str, str]:
        """``{alias: synchronizerId}`` of the synchronizers this participant is connected to."""
        if self._sync_cache is None or refresh:
            try:
                resp = self._json("GET", "/v2/state/connected-synchronizers")
                found = {c["synchronizerAlias"]: c["synchronizerId"] for c in resp.get("connectedSynchronizers", [])}
            except TransportError:
                if not self._known_sync:
                    raise
                found = {s.split("::", 1)[0]: s for s in self._known_sync}
            self._sync_cache = dict(sorted(found.items()))
        return dict(self._sync_cache)

    def synchronizers(self) -> List[str]:
        """Connected synchronizer ids, ordered by alias (synchronizer-1 before synchronizer-2)."""
        return list(self.synchronizer_aliases().values())

    def synchronizer(self, alias: str) -> str:
        """The id of the synchronizer called ``alias`` (for example "synchronizer-1")."""
        aliases = self.synchronizer_aliases()
        if alias not in aliases:
            raise KeyError(f"participant is not connected to {alias!r}; known: {sorted(aliases)}")
        return aliases[alias]

    # --- parties and users ----------------------------------------------------------------------
    @staticmethod
    def _already_exists(err: TransportError) -> bool:
        text = (err.body or "").lower()
        return err.code in ("ALREADY_EXISTS", "PARTY_ALREADY_EXISTS") or err.http_status == 409 \
            or "already exists" in text or "already allocated" in text

    def find_party(self, hint: str) -> Optional[str]:
        """The local party whose id is ``<hint>::<namespace>``, or None."""
        token = ""
        while True:
            params = {"filter-party": hint}
            if token:
                params["pageToken"] = token
            resp = self._json("GET", "/v2/parties", params=params)
            for d in resp.get("partyDetails", []):
                if d.get("party", "").split("::", 1)[0] == hint:
                    return d["party"]
            token = resp.get("nextPageToken") or ""
            if not token:
                return None

    def allocate_party(self, hint: str, synchronizer_id: Optional[str] = None) -> str:
        """Allocate ``hint`` on one synchronizer, or (None) on every connected one; returns the party id."""
        sids = [synchronizer_id] if synchronizer_id else self.synchronizers()
        party: Optional[str] = None
        for sid in sids:
            try:
                resp = self._json("POST", "/v2/parties",
                                  body={"partyIdHint": hint, "identityProviderId": "", "synchronizerId": sid})
                p = resp["partyDetails"]["party"]
            except TransportError as e:
                if not self._already_exists(e):
                    raise
                p = self.find_party(hint)
                if p is None:
                    raise
            if party is not None and p != party:
                raise TransportError("PARTY_ID_MISMATCH", None, f"{hint}: {party} vs {p}")
            party = p
        if party is None:
            raise TransportError("NO_SYNCHRONIZER", None, "participant is connected to no synchronizer")
        return party

    @staticmethod
    def _rights(act_as: List[str], read_as: List[str]) -> List[dict]:
        return ([{"kind": {"CanActAs": {"value": {"party": p}}}} for p in act_as]
                + [{"kind": {"CanReadAs": {"value": {"party": p}}}} for p in read_as])

    def create_user(self, user_id: str, primary_party: str, act_as: List[str], read_as: List[str]) -> None:
        """Create a user with act/read rights; if it exists, grant the rights (idempotent)."""
        rights = self._rights(act_as, read_as)
        body = {"user": {"id": user_id, "primaryParty": primary_party, "isDeactivated": False,
                         "identityProviderId": ""}, "rights": rights}
        try:
            self._json("POST", "/v2/users", body=body)
        except TransportError as e:
            if e.code != "USER_ALREADY_EXISTS" and e.http_status != 409:
                raise
            self._json("POST", f"/v2/users/{user_id}/rights",
                       body={"userId": user_id, "rights": rights, "identityProviderId": ""})

    def user_rights(self, user_id: str) -> List[dict]:
        return self._json("GET", f"/v2/users/{user_id}/rights").get("rights", [])

    # --- packages -------------------------------------------------------------------------------
    def upload_dar(self, path: str, synchronizer_id: Optional[str] = None) -> str:
        """Upload and vet a DAR on one synchronizer, or (None) on every connected one.

        Re-uploading an identical DAR is a no-op on Canton, so this is idempotent. Returns
        the main package id (from ``build/dars/manifest.json``, else from the DAR itself).
        """
        p = Path(path)
        data = p.read_bytes()
        for sid in ([synchronizer_id] if synchronizer_id else self.synchronizers()):
            self._request("POST", "/v2/dars", data=data, content_type="application/octet-stream",
                          params={"vetAllPackages": "true", "synchronizerId": sid})
        return main_package_id(p)

    # --- commands -------------------------------------------------------------------------------
    def submit(self, sub: Submission) -> TxResult:
        """Submit and wait for the committed transaction (raises LabsError / TransportError)."""
        body = submission_body(sub)
        payload = json.dumps(body, separators=(",", ":")).encode()
        r = self._request("POST", "/v2/commands/submit-and-wait-for-transaction", data=payload,
                          content_type="application/json")
        tx = r.json()["transaction"]
        events, result = parse_transaction(tx)
        return TxResult(update_id=tx.get("updateId", ""), offset=int(tx.get("offset", 0)), events=events,
                        exercise_result=result, bytes_estimate=len(payload) + len(r.content or b""),
                        command_id=tx.get("commandId", sub.command_id), synchronizer_id=tx.get("synchronizerId"),
                        record_time=tx.get("recordTime"), paid_traffic_cost=int(tx.get("paidTrafficCost") or 0))

    # --- reading state --------------------------------------------------------------------------
    def ledger_end(self) -> int:
        return int(self._json("GET", "/v2/state/ledger-end").get("offset", 0))

    def active_contracts(self, parties: List[str], template_ids: Optional[List[str]] = None,
                         at_offset: Optional[int] = None) -> List[Event]:
        """The active contracts visible to ``parties`` at an offset (default: the ledger end).

        Every entry carries its ``created_event_blob`` (for explicit disclosure) and the
        synchronizer it currently lives on.
        """
        offset = self.ledger_end() if at_offset is None else at_offset
        body = {"activeAtOffset": offset,
                "eventFormat": _event_format(parties, template_ids, blob=True, verbose=False)}
        out: Dict[str, Event] = {}
        for item in self._json("POST", "/v2/state/active-contracts", body=body) or []:
            ac = _unwrap((item.get("contractEntry") or {}).get("JsActiveContract"))
            if not ac:
                continue                 # JsEmpty / incomplete (un)assignments are not active here
            ev = parse_event({"CreatedEvent": ac["createdEvent"]}, ac.get("synchronizerId"))
            if ev is not None:
                ev.reassignment_counter = _int(ac.get("reassignmentCounter"))
                out.setdefault(ev.contract_id, ev)
        return list(out.values())

    # --- reassignment ---------------------------------------------------------------------------
    def _reassignment(self, submitter: str, command: dict) -> dict:
        body = {"reassignmentCommands": {"userId": self.user_id, "commandId": uuid.uuid4().hex,
                                         "submitter": submitter, "commands": [{"command": command}]},
                "eventFormat": _event_format([submitter])}
        resp = self._json("POST", "/v2/commands/submit-and-wait-for-reassignment", body=body)
        reassignment = resp.get("reassignment") or {}
        if not reassignment.get("events"):
            raise TransportError("REASSIGNMENT_WITHOUT_EVENTS", None, json.dumps(resp)[:2000])
        return reassignment

    def reassign(self, contract_id: str, source: str, target: str, submitter: str) -> Dict[str, Any]:
        """Unassign ``contract_id`` from ``source`` and assign it to ``target``.

        Returns ``{unassignMs, assignMs, counter, reassignmentId, contractId, source, target,
        offset, paidTrafficCost}``; ``counter`` is the contract's new reassignment counter.
        """
        t0 = time.perf_counter()
        un = self._reassignment(submitter, {"UnassignCommand": {"value": {
            "contractId": contract_id, "source": source, "target": target}}})
        t1 = time.perf_counter()
        unassigned = _unwrap(un["events"][0].get("JsUnassignedEvent"))
        if not unassigned:
            raise TransportError("UNEXPECTED_REASSIGNMENT_EVENT", None, json.dumps(un["events"][0])[:2000])
        rid = unassigned["reassignmentId"]
        asg = self._reassignment(submitter, {"AssignCommand": {"value": {
            "reassignmentId": rid, "source": source, "target": target}}})
        t2 = time.perf_counter()
        assigned = _unwrap(asg["events"][0].get("JsAssignmentEvent")) or {}
        return {"unassignMs": round((t1 - t0) * 1000, 3), "assignMs": round((t2 - t1) * 1000, 3),
                "counter": int(assigned.get("reassignmentCounter", unassigned.get("reassignmentCounter", 0))),
                "reassignmentId": rid, "contractId": contract_id, "source": source, "target": target,
                "offset": _int(asg.get("offset")),
                "paidTrafficCost": int(un.get("paidTrafficCost") or 0) + int(asg.get("paidTrafficCost") or 0)}
