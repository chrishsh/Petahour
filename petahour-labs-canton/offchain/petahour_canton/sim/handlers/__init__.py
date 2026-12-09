"""Executable Python models of every Daml template and choice of BUILD_SPEC section (b).

Canton/Daml concept
-------------------
A Daml template declares, for its contracts: the **signatories** (who must authorize the
create and are bound by it), the **observers** (who also see it), an ``ensure`` precondition,
and **choices**. Each choice has **controllers** (who may exercise it), is *consuming*
(archives the contract) or *non-consuming*, and runs a **body** of further creates,
exercises and fetches with the authority of the contract's signatories plus the controllers.

Here each template is a ``TemplateDef`` registered under its ``Module:Entity`` name, so both
spellings of a template id (``#package-name`` or a package id) resolve to it. The bodies of
the Labs choices call ``reference/*`` (the pure Python twin of ``Labs.Pool.Logic``,
``reference.oracle`` and ``reference.receipts``), so the simulator and the reference cannot
drift: there is one implementation of the economics.

Modules: ``mockcash`` (b.1 interfaces implemented by b.3), ``core_stub`` (b.2),
``governance`` (b.5), ``membership`` (b.6), ``oracle`` (b.7), ``receipts`` (b.8),
``pool`` (b.9, b.10), ``snapshot`` (b.9.11), ``reserve`` (b.11), ``liquidation`` (b.12).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from ...errors import TransportError
from ...ledger.templates import qualified_name

Parties = Callable[[dict], Iterable[str]]
ChoiceParties = Callable[[dict, dict], Iterable[str]]
Body = Callable[[Any, dict, dict], Any]


@dataclass
class ChoiceDef:
    name: str
    controllers: ChoiceParties
    body: Body
    consuming: bool = True
    observers: Optional[ChoiceParties] = None
    interface: Optional[str] = None


@dataclass
class TemplateDef:
    template_id: str
    signatories: Parties
    observers: Parties = lambda a: ()
    ensure: Optional[Callable[[dict], bool]] = None
    interfaces: Tuple[str, ...] = ()
    choices: Dict[str, ChoiceDef] = field(default_factory=dict)

    def choice(self, name: str, controllers: ChoiceParties, consuming: bool = True,
               observers: Optional[ChoiceParties] = None, interface: Optional[str] = None):
        """Decorator registering a choice body on this template."""
        def deco(fn: Body) -> Body:
            self.choices[name] = ChoiceDef(name, controllers, fn, consuming, observers, interface)
            return fn
        return deco


class Registry:
    """Template definitions keyed by ``Module:Entity``."""

    def __init__(self) -> None:
        self._by_name: Dict[str, TemplateDef] = {}

    def add(self, tdef: TemplateDef) -> TemplateDef:
        sigs = tdef.signatories
        # every template has the implicit consuming ``Archive`` choice, controlled by its signatories
        tdef.choices.setdefault("Archive", ChoiceDef("Archive", lambda a, c: sigs(a), lambda ctx, a, c: None, True))
        self._by_name[qualified_name(tdef.template_id)] = tdef
        return tdef

    def template(self, template_id: str) -> TemplateDef:
        tdef = self._by_name.get(qualified_name(template_id))
        if tdef is None:
            raise TransportError("TEMPLATES_OR_INTERFACES_NOT_FOUND", 404, f"unknown template {template_id}")
        return tdef

    def __contains__(self, template_id: str) -> bool:
        return qualified_name(template_id) in self._by_name

    def names(self):
        return sorted(self._by_name)


REGISTRY = Registry()


def template(template_id: str, signatories: Parties, observers: Parties = lambda a: (),
             ensure: Optional[Callable[[dict], bool]] = None, interfaces: Tuple[str, ...] = ()) -> TemplateDef:
    """Declare and register a template."""
    return REGISTRY.add(TemplateDef(template_id, signatories, observers, ensure, tuple(interfaces)))


# Register every module (import order is irrelevant: bodies look templates up at run time).
from . import mockcash, core_stub, governance, membership, oracle, receipts, pool, snapshot, reserve, liquidation  # noqa: E402,F401
