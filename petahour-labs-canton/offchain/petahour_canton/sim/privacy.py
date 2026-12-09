"""Sub-transaction privacy: informees, witnesses, views and projections (BUILD_SPEC d.4 "Privacy").

Canton/Daml concept
-------------------
Canton never broadcasts a whole transaction. Each node has **informees**, the parties
entitled to see it:

==========================  ==========================================================
node                        informees
==========================  ==========================================================
create                      signatories and observers of the new contract
consuming exercise          stakeholders of the contract, actors, choice observers
non-consuming exercise      signatories of the contract, actors, choice observers
fetch                       signatories of the contract, actors
==========================  ==========================================================

A party that is an informee of a node also sees everything *below* that node (the
consequences of an action it saw), so a node's **witnesses** are its own informees plus those
of all its ancestors. A participant receives exactly the parts of the tree witnessed by a
party it hosts: its **projection**. The transaction is cut into **views** (a new view starts
wherever the informee set changes); each view is encrypted for the participants of its
witnesses, so the sequencer only ever handles ciphertext plus routing metadata.

Two consequences matter for Petahour Labs (ADR SC-09):

* a borrower's ``LoanPosition`` is seen by ``labs-ops`` and that borrower only, never by
  another borrower, a lender, Petahour or a liquidator;
* the ACS a party can query holds only contracts it is a **stakeholder** of; seeing a
  contract as a witness (for example, being fetched in someone else's transaction) does not
  put it in your ACS.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set

from .engine import Node, Transaction, canonical_json


def node_informees(node: Node) -> FrozenSet[str]:
    """The informee table above."""
    sigs, obs = frozenset(node.signatories), frozenset(node.observers)
    actors, cobs = frozenset(node.actors), frozenset(node.choice_observers)
    if node.kind == "create":
        return sigs | obs
    if node.kind == "exercise":
        return (sigs | obs | actors | cobs) if node.consuming else (sigs | actors | cobs)
    if node.kind == "fetch":
        return sigs | actors
    raise ValueError(f"unknown node kind {node.kind}")


def witnesses(tx: Transaction) -> Dict[int, FrozenSet[str]]:
    """node id -> informees of the node and of all its ancestors."""
    out: Dict[int, FrozenSet[str]] = {}
    for n in tx.nodes:                       # pre-order: a parent always precedes its children
        inherited = out[n.parent] if n.parent is not None else frozenset()
        out[n.nid] = inherited | node_informees(n)
    return out


def project(tx: Transaction, parties: Iterable[str], wit: Optional[Dict[int, FrozenSet[str]]] = None) -> List[Node]:
    """The nodes (pre-order) witnessed by at least one of ``parties``."""
    ps = frozenset(parties)
    wit = wit or witnesses(tx)
    return [n for n in tx.nodes if wit[n.nid] & ps]


def projection_hash(nodes: List[Node]) -> str:
    """What a confirming participant compares after re-executing its views."""
    import hashlib
    return hashlib.sha256(canonical_json([n.payload() for n in nodes]).encode()).hexdigest()


@dataclass
class View:
    """A view: a subtree root plus the nodes that share its informees (sub-views excluded)."""

    root: int
    nodes: List[int]
    informees: FrozenSet[str]
    witnesses: FrozenSet[str]

    def payload_bytes(self, tx: Transaction) -> int:
        """Length of the canonical JSON of this view's args and results (the traffic model's input)."""
        return len(canonical_json([tx.nodes[i].payload() for i in self.nodes]).encode())


def views(tx: Transaction) -> List[View]:
    """Cut the tree into views: a node starts a new view when its informees differ from its parent's."""
    wit = witnesses(tx)
    owner: Dict[int, int] = {}
    out: Dict[int, View] = {}
    for n in tx.nodes:
        inf = node_informees(n)
        if n.parent is None or inf != node_informees(tx.nodes[n.parent]):
            out[n.nid] = View(n.nid, [n.nid], inf, wit[n.nid])
            owner[n.nid] = n.nid
        else:
            owner[n.nid] = owner[n.parent]
            out[owner[n.nid]].nodes.append(n.nid)
    return list(out.values())


def recipients(parties: Iterable[str], hosts_of: Callable[[str], Iterable[str]]) -> Set[str]:
    """Participants hosting at least one of ``parties``."""
    out: Set[str] = set()
    for p in parties:
        out.update(hosts_of(p))
    return out


def privacy_matrix(sim, parties: Mapping[str, str], templates: Mapping[str, str]) -> Dict[str, Dict[str, int]]:
    """Notebook N39: for each party (label -> id) and template (label -> id), how many active
    contracts the party's ACS returns. Backed by ``active_contracts``, i.e. stakeholder-only."""
    return {label: {t_label: len(sim.active_contracts([party], [tid])) for t_label, tid in templates.items()}
            for label, party in parties.items()}
