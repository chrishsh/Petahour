"""The ``LedgerApi`` protocol and its command and result types (BUILD_SPEC d.2).

Canton/Daml concept
-------------------
Every Canton participant exposes the same Ledger API. An application:

* allocates **parties** (on-ledger identities hosted by a participant) and **users**
  (off-ledger logins with ``CanActAs`` / ``CanReadAs`` rights on parties);
* uploads **DARs** (compiled Daml packages) and *vets* them on each synchronizer it uses;
* submits **commands** (create, exercise, create-and-exercise) on behalf of the parties in
  ``actAs``; the participant interprets the Daml code, the synchronizer orders and the
  stakeholders' participants confirm the resulting **transaction**, which either commits
  as a whole or not at all;
* reads the **active contract set** (ACS) at an **offset** (a position in the participant's
  local stream of updates);
* moves a contract between synchronizers with a **reassignment** (unassign on the source,
  then assign on the target: two steps, not atomic).

The PoC has two implementations of this one interface: ``JsonLedgerClient`` (the real JSON
Ledger API v2 of a running sandbox, Tier B) and ``CantonSim`` (an in-memory model, Tier A).
Code that must run on both only uses the methods below.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Protocol, Union, runtime_checkable


# --- commands -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class CreateCommand:
    """Create a contract of ``template_id`` with the record ``args``."""

    template_id: str
    args: dict


@dataclass(frozen=True)
class ExerciseCommand:
    """Exercise ``choice`` on an existing contract; ``args`` is the choice's record."""

    template_id: str
    contract_id: str
    choice: str
    args: dict


@dataclass(frozen=True)
class CreateAndExercise:
    """Create a contract and exercise a choice on it in the same transaction.

    The created contract never appears in the ACS if the choice is consuming: a common
    pattern for one-shot "request" templates.
    """

    template_id: str
    args: dict
    choice: str
    choice_args: dict


@dataclass(frozen=True)
class Disclosed:
    """A contract the submitters cannot see but may use, passed by **explicit disclosure**.

    The ``created_event_blob`` is the contract's signed create event, obtained by a party
    that can see it (``includeCreatedEventBlob``) and handed over off-ledger. The pinned
    ``synchronizer_id`` must match the synchronizer the transaction runs on.
    """

    template_id: str
    contract_id: str
    created_event_blob: str
    synchronizer_id: Optional[str] = None


Command = Union[CreateCommand, ExerciseCommand, CreateAndExercise]


def _new_command_id() -> str:
    return uuid.uuid4().hex


@dataclass
class Submission:
    """One atomic transaction request.

    ``command_id`` is the deduplication key: resubmitting the same id within the
    deduplication period cannot commit twice (Canton answers DUPLICATE_COMMAND).
    ``synchronizer_id`` pins the synchronizer; when None the participant chooses one on
    which every stakeholder is hosted and every package is vetted.
    """

    act_as: List[str]
    commands: List[Any]
    read_as: List[str] = field(default_factory=list)
    command_id: str = field(default_factory=_new_command_id)
    disclosed: List[Disclosed] = field(default_factory=list)
    synchronizer_id: Optional[str] = None
    user_id: str = "petahour-labs-poc"


# --- results ------------------------------------------------------------------------------------
EventKind = Literal["created", "archived", "exercised"]


@dataclass
class Event:
    """One event of a transaction, or one ACS entry (then always ``kind == "created"``).

    The first seven fields are the BUILD_SPEC d.2 contract. The rest are optional extras that
    the JSON API returns and the simulator may leave at their defaults.

    ``template_id`` is normalised to the ``#package-name:Module:Entity`` form when the
    ledger reports the package name, so it compares equal to ``ledger.templates`` constants.
    ``args`` holds the create argument (created) or the choice argument (exercised) as
    Daml-LF JSON; decode fields with ``ledger.values.decode``.
    """

    kind: EventKind
    contract_id: str
    template_id: str
    args: Optional[dict] = None
    choice: Optional[str] = None
    result: Any = None
    witnesses: List[str] = field(default_factory=list)
    # extras ---------------------------------------------------------------------------------
    signatories: List[str] = field(default_factory=list)
    observers: List[str] = field(default_factory=list)
    acting_parties: List[str] = field(default_factory=list)
    consuming: bool = False
    created_event_blob: Optional[str] = None
    synchronizer_id: Optional[str] = None
    offset: Optional[int] = None
    node_id: Optional[int] = None
    package_name: Optional[str] = None
    raw_template_id: Optional[str] = None
    reassignment_counter: Optional[int] = None

    def disclosed(self) -> Disclosed:
        """This created event as an explicit disclosure (needs ``includeCreatedEventBlob``)."""
        if not self.created_event_blob:
            raise ValueError("no created_event_blob: read the ACS with includeCreatedEventBlob")
        # A disclosed contract must name its template by package id (the ledger refuses the
        # "#package-name" form there), so prefer the id exactly as the ledger reported it.
        return Disclosed(self.raw_template_id or self.template_id, self.contract_id, self.created_event_blob,
                         self.synchronizer_id)


@dataclass
class TxResult:
    """The outcome of a committed transaction.

    ``exercise_result`` is the result of the first exercised root event (the first command's
    choice), as Daml-LF JSON; None for a transaction of plain creates.
    ``bytes_estimate`` is a rough traffic proxy (request plus response bytes for the JSON
    client, the metered message size for the simulator), priced by the cost model.
    """

    update_id: str
    offset: int
    events: List[Event]
    exercise_result: Any = None
    bytes_estimate: int = 0
    # extras ---------------------------------------------------------------------------------
    command_id: Optional[str] = None
    synchronizer_id: Optional[str] = None
    record_time: Optional[str] = None
    paid_traffic_cost: int = 0

    def created(self, template_id: Optional[str] = None) -> List[Event]:
        """Created events, optionally only those of one template."""
        from .templates import same_template

        return [e for e in self.events if e.kind == "created"
                and (template_id is None or same_template(e.template_id, template_id))]

    def created_cid(self, template_id: Optional[str] = None) -> str:
        """Contract id of the single created event of ``template_id`` (error if not exactly one)."""
        found = self.created(template_id)
        if len(found) != 1:
            raise LookupError(f"expected one created {template_id or 'contract'}, found {len(found)}")
        return found[0].contract_id

    def archived_cids(self) -> List[str]:
        """Contracts this transaction archived: archived events and consuming exercises."""
        return [e.contract_id for e in self.events
                if e.kind == "archived" or (e.kind == "exercised" and e.consuming)]


# --- the protocol -------------------------------------------------------------------------------
@runtime_checkable
class LedgerApi(Protocol):
    """One interface, two implementations: ``JsonLedgerClient`` (live) and ``CantonSim``."""

    def version(self) -> dict: ...

    def synchronizers(self) -> List[str]: ...

    def allocate_party(self, hint: str, synchronizer_id: Optional[str] = None) -> str: ...

    def create_user(self, user_id: str, primary_party: str, act_as: List[str], read_as: List[str]) -> None: ...

    def upload_dar(self, path: str, synchronizer_id: Optional[str] = None) -> str: ...

    def submit(self, sub: Submission) -> TxResult: ...

    def active_contracts(self, parties: List[str], template_ids: Optional[List[str]] = None,
                         at_offset: Optional[int] = None) -> List[Event]: ...

    def ledger_end(self) -> int: ...

    def reassign(self, contract_id: str, source: str, target: str, submitter: str) -> Dict[str, Any]: ...
