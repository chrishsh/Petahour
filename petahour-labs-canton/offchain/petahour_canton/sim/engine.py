"""The Daml interpreter of the simulator: contracts, transaction trees and authorization.

Canton/Daml concept
-------------------
Submitting a command makes the participant **interpret** Daml code. The result is a
*transaction tree*: root nodes (one per command) with children. Node kinds:

* ``create``: a new contract with its signatories and observers;
* ``exercise``: a choice on a contract (``consuming`` archives the contract first);
* ``fetch``: reading a contract inside the transaction.

Daml's **authorization rules** decide whether a tree is well-formed:

* the *authorizers* of a root node are the submitting parties (``actAs``);
* a create needs every signatory of the new contract among the authorizers;
* an exercise needs every controller of the choice among the authorizers;
* inside a choice body the authorizers are the contract's signatories plus the choice's
  controllers. This is how authority *chains*: a user's intent signed by ``requester`` and
  ``ops`` lets the ``ops`` batcher create a position that needs both signatures;
* a fetch needs at least one stakeholder among the authorizers.

The interpreter works on a *staging area*: nothing touches the contract store until the
transaction commits after the confirmation protocol, so a failure leaves no trace, exactly
like a rejected Canton transaction. Interpretation is deterministic (contract ids come from a
seed), which is what lets confirming participants re-execute and compare.

Template semantics come from ``sim.handlers`` (one ``TemplateDef`` per template).
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from ..errors import LabsError, TransportError
from ..ledger.api import CreateAndExercise, CreateCommand, ExerciseCommand
from ..ledger.templates import parse_tid, qualified_name
from . import clock as C


# --- canonical JSON (payload sizes, view hashes, created-event blobs) ---------------------------

def jsonify(x: Any) -> Any:
    """Python values -> plain JSON values (tuples to lists, Decimal to text)."""
    if isinstance(x, dict):
        return {str(k): jsonify(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonify(v) for v in x]
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, (set, frozenset)):
        return sorted(jsonify(v) for v in x)
    return x


def canonical_json(x: Any) -> str:
    return json.dumps(jsonify(x), sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --- contracts and nodes ------------------------------------------------------------------------

@dataclass
class ContractRecord:
    """One contract in a synchronizer's store, with its activeness history.

    ``segments`` holds ``[start_offset, end_offset_or_None, synchronizer]``: the contract is
    active at offset ``o`` iff some segment has ``start <= o < end``. Archiving or unassigning
    closes the open segment; assigning opens a new one on the target synchronizer.
    """

    cid: str
    template_id: str
    args: dict
    signatories: Tuple[str, ...]
    observers: Tuple[str, ...]
    synchronizer: str
    counter: int = 0
    created_at_us: int = 0
    created_offset: int = 0
    segments: List[list] = field(default_factory=list)
    in_flight: Optional[str] = None
    archived_offset: Optional[int] = None

    @property
    def stakeholders(self) -> FrozenSet[str]:
        return frozenset(self.signatories) | frozenset(self.observers)

    @property
    def active(self) -> bool:
        return self.archived_offset is None and self.in_flight is None

    def active_at(self, offset: int) -> bool:
        return any(s <= offset and (e is None or offset < e) for s, e, _ in self.segments)

    def close(self, offset: int) -> None:
        for seg in self.segments:
            if seg[1] is None:
                seg[1] = offset


@dataclass
class Node:
    """One node of a transaction tree (pre-order ids)."""

    nid: int
    kind: str                                   # "create" | "exercise" | "fetch"
    cid: str
    template_id: str
    contract_args: dict
    signatories: Tuple[str, ...]
    observers: Tuple[str, ...]
    choice: Optional[str] = None
    choice_args: Optional[dict] = None
    actors: Tuple[str, ...] = ()
    choice_observers: Tuple[str, ...] = ()
    consuming: bool = False
    result: Any = None
    parent: Optional[int] = None
    children: List[int] = field(default_factory=list)
    interface_id: Optional[str] = None

    @property
    def stakeholders(self) -> FrozenSet[str]:
        return frozenset(self.signatories) | frozenset(self.observers)

    def payload(self) -> dict:
        """What a view carries for this node (args and result), used for sizes and hashes."""
        out = {"k": self.kind, "cid": self.cid, "t": self.template_id}
        if self.kind == "create":
            out["a"] = self.contract_args
        elif self.kind == "exercise":
            out.update(c=self.choice, a=self.choice_args, r=self.result, x=self.consuming)
        return out


@dataclass
class Transaction:
    """An interpreted (not yet committed) transaction."""

    nodes: List[Node]
    roots: List[int]
    created: Dict[str, ContractRecord]
    archived: List[str]
    used: Set[str]
    synchronizer: str
    ledger_time_us: int
    forged: bool = False

    def node(self, nid: int) -> Node:
        return self.nodes[nid]

    def first_exercise_result(self) -> Any:
        for nid in self.roots:
            n = self.nodes[nid]
            if n.kind == "exercise":
                return n.result
        return None


# --- the context handed to choice bodies ----------------------------------------------------------

class Ctx:
    """What a choice body may do (BUILD_SPEC d.4): create, exercise, fetch, archive, time, fail."""

    def __init__(self, interp: "Interpreter", authorizers: FrozenSet[str], self_cid: Optional[str] = None,
                 self_template: Optional[str] = None):
        self._i = interp
        self.authorizers = authorizers
        self.self_cid = self_cid
        self.self_template = self_template

    # --- ledger effects ---------------------------------------------------------------------------
    def create(self, template_id: str, args: dict) -> str:
        return self._i.do_create(self.authorizers, template_id, args)

    def exercise(self, cid: str, choice: str, args: Optional[dict] = None, template_id: Optional[str] = None) -> Any:
        return self._i.do_exercise(self.authorizers, cid, choice, args or {}, template_id)

    def fetch(self, cid: str, template_id: Optional[str] = None) -> dict:
        return self._i.do_fetch(self.authorizers, cid, template_id)

    def archive(self, cid: str, template_id: Optional[str] = None) -> None:
        self._i.do_exercise(self.authorizers, cid, "Archive", {}, template_id)

    def template_of(self, cid: str) -> str:
        return self._i.lookup(cid).template_id

    # --- time -------------------------------------------------------------------------------------
    @property
    def now_us(self) -> int:
        return self._i.ledger_time_us

    @property
    def now(self) -> int:
        """Ledger time in whole seconds (the reference pool's unit)."""
        return self._i.ledger_time_us // C.US

    def ledger_time_ge(self, t: C.TimeLike) -> bool:
        return C.ledger_time_ge(self._i.ledger_time_us, t)

    def ledger_time_gt(self, t: C.TimeLike) -> bool:
        return C.ledger_time_gt(self._i.ledger_time_us, t)

    def ledger_time_le(self, t: C.TimeLike) -> bool:
        return C.ledger_time_le(self._i.ledger_time_us, t)

    def ledger_time_lt(self, t: C.TimeLike) -> bool:
        return C.ledger_time_lt(self._i.ledger_time_us, t)

    # --- failures ---------------------------------------------------------------------------------
    @staticmethod
    def fail(error_id: str, **meta: Any) -> None:
        """``failWithStatus``: abort the whole transaction with a ``labs/*`` error."""
        raise LabsError(error_id, {k: str(v) for k, v in meta.items()})

    def require(self, cond: bool, error_id: str, **meta: Any) -> None:
        if not cond:
            self.fail(error_id, **meta)


# --- the interpreter ----------------------------------------------------------------------------

def _auth_error(msg: str) -> TransportError:
    return TransportError("DAML_AUTHORIZATION_ERROR", 400, msg)


def _not_found(cid: str, why: str) -> TransportError:
    return TransportError("CONTRACT_NOT_FOUND", 404, f"contract {cid[:16]}... {why}")


class Interpreter:
    """Interprets a list of commands against a read-only store, producing a ``Transaction``."""

    def __init__(self, store: Dict[str, ContractRecord], registry, *, synchronizer: str, ledger_time_us: int,
                 can_see: Callable[[str], bool], seed: str):
        self.store = store
        self.registry = registry
        self.sync = synchronizer
        self.ledger_time_us = ledger_time_us
        self.can_see = can_see
        self.seed = seed
        self.nodes: List[Node] = []
        self.roots: List[int] = []
        self.created: Dict[str, ContractRecord] = {}
        self.archived: List[str] = []
        self._archived: Set[str] = set()
        self.used: Set[str] = set()
        self._stack: List[int] = []
        self._n = 0

    # --- helpers ----------------------------------------------------------------------------------
    def _new_cid(self) -> str:
        self._n += 1
        return "00" + sha256_hex(f"{self.seed}:{self._n}")

    def _add(self, node: Node) -> Node:
        node.nid = len(self.nodes)
        if self._stack:
            node.parent = self._stack[-1]
            self.nodes[node.parent].children.append(node.nid)
        else:
            self.roots.append(node.nid)
        self.nodes.append(node)
        return node

    def lookup(self, cid: str) -> ContractRecord:
        """An active contract usable in this transaction, or ``CONTRACT_NOT_FOUND``."""
        if not isinstance(cid, str):
            raise TransportError("INVALID_ARGUMENT", 400, f"not a contract id: {cid!r}")
        if cid in self._archived:
            raise _not_found(cid, "was consumed earlier in this transaction")
        if cid in self.created:
            return self.created[cid]
        rec = self.store.get(cid)
        if rec is None:
            raise _not_found(cid, "is unknown")
        if rec.archived_offset is not None:
            raise _not_found(cid, "is archived")
        if rec.in_flight is not None:
            raise _not_found(cid, "is in flight between synchronizers (unassigned, not yet assigned)")
        if rec.synchronizer != self.sync:
            raise _not_found(cid, f"is on {rec.synchronizer}, not {self.sync}")
        if not self.can_see(cid):
            raise _not_found(cid, "is not known to the submitting participant (no stakeholder hosted, not disclosed)")
        self.used.add(cid)
        return rec

    def _typecheck(self, rec: ContractRecord, template_id: Optional[str]) -> Optional[str]:
        """Accept the contract's own template or an interface it implements; returns the interface id."""
        if template_id is None:
            return None
        want = qualified_name(template_id)
        if want == qualified_name(rec.template_id):
            return None
        tdef = self.registry.template(rec.template_id)
        if any(qualified_name(i) == want for i in tdef.interfaces):
            return template_id
        raise TransportError("WRONGLY_TYPED_CONTRACT", 400,
                             f"{rec.cid[:16]}... is a {qualified_name(rec.template_id)}, not a {want}")

    # --- node kinds -------------------------------------------------------------------------------
    def do_create(self, authorizers: FrozenSet[str], template_id: str, args: dict) -> str:
        tdef = self.registry.template(template_id)
        args = copy.deepcopy(args)
        sigs = tuple(sorted(set(tdef.signatories(args))))
        obs = tuple(sorted(set(tdef.observers(args)) - set(sigs)))
        if not sigs:
            raise TransportError("DAML_INTERPRETATION_ERROR", 400, f"{qualified_name(template_id)}: no signatories")
        if tdef.ensure is not None and not tdef.ensure(args):
            raise TransportError("DAML_INTERPRETATION_ERROR", 400,
                                 f"template precondition violated: {qualified_name(tdef.template_id)}")
        missing = set(sigs) - authorizers
        if missing:
            raise _auth_error(f"create {qualified_name(tdef.template_id)}: signatories {sorted(missing)} "
                              f"not among authorizers {sorted(authorizers)}")
        cid = self._new_cid()
        self.created[cid] = ContractRecord(cid, tdef.template_id, args, sigs, obs, self.sync,
                                           created_at_us=self.ledger_time_us)
        self._add(Node(0, "create", cid, tdef.template_id, args, sigs, obs))
        return cid

    def do_exercise(self, authorizers: FrozenSet[str], cid: str, choice: str, cargs: dict,
                    template_id: Optional[str] = None) -> Any:
        rec = self.lookup(cid)
        iface = self._typecheck(rec, template_id)
        tdef = self.registry.template(rec.template_id)
        cdef = tdef.choices.get(choice)
        if cdef is None:
            raise TransportError("INVALID_ARGUMENT", 400, f"{qualified_name(rec.template_id)} has no choice {choice}")
        cargs = copy.deepcopy(cargs)
        controllers = frozenset(cdef.controllers(rec.args, cargs))
        if not controllers:
            raise TransportError("DAML_INTERPRETATION_ERROR", 400, f"{choice}: no controllers")
        missing = controllers - authorizers
        if missing:
            raise _auth_error(f"exercise {choice}: controllers {sorted(missing)} not among authorizers {sorted(authorizers)}")
        cobs = tuple(sorted(set(cdef.observers(rec.args, cargs)) if cdef.observers else ()))
        node = self._add(Node(0, "exercise", cid, rec.template_id, rec.args, rec.signatories, rec.observers,
                              choice=choice, choice_args=cargs, actors=tuple(sorted(controllers)),
                              choice_observers=cobs, consuming=cdef.consuming, interface_id=iface))
        if cdef.consuming:                       # Daml archives first: the body cannot fetch ``self``
            self._archived.add(cid)
            self.archived.append(cid)
        self._stack.append(node.nid)
        try:
            ctx = Ctx(self, frozenset(rec.signatories) | controllers, cid, rec.template_id)
            result = cdef.body(ctx, copy.deepcopy(rec.args), cargs)
        finally:
            self._stack.pop()
        node.result = jsonify(result)
        return result

    def do_fetch(self, authorizers: FrozenSet[str], cid: str, template_id: Optional[str] = None) -> dict:
        rec = self.lookup(cid)
        self._typecheck(rec, template_id)
        actors = authorizers & rec.stakeholders
        if not actors:
            raise _auth_error(f"fetch {qualified_name(rec.template_id)}: no stakeholder among authorizers {sorted(authorizers)}")
        self._add(Node(0, "fetch", cid, rec.template_id, rec.args, rec.signatories, rec.observers,
                       actors=tuple(sorted(actors))))
        return copy.deepcopy(rec.args)

    # --- commands ---------------------------------------------------------------------------------
    def run(self, commands: Iterable[Any], act_as: Iterable[str]) -> Transaction:
        auth = frozenset(act_as)
        for cmd in commands:
            if isinstance(cmd, CreateCommand):
                self.do_create(auth, cmd.template_id, cmd.args)
            elif isinstance(cmd, ExerciseCommand):
                self.do_exercise(auth, cmd.contract_id, cmd.choice, cmd.args, cmd.template_id)
            elif isinstance(cmd, CreateAndExercise):
                cid = self.do_create(auth, cmd.template_id, cmd.args)
                self.do_exercise(auth, cid, cmd.choice, cmd.choice_args, cmd.template_id)
            else:
                raise TransportError("INVALID_ARGUMENT", 400, f"unknown command {type(cmd).__name__}")
        return Transaction(self.nodes, self.roots, self.created, self.archived, self.used, self.sync,
                           self.ledger_time_us)


def template_entity(template_id: str) -> str:
    return parse_tid(template_id)[2]
