"""The mock off-chain network around the ledger (BUILD_SPEC d.5).

Canton/Daml concept
-------------------
A Daml ledger only checks what is *in* a transaction: signatures it can verify, parties that
authorised it, contracts it references. Everything that happens in the physical world (a GPU's
firmware, a trade being delivered, a person's identity, capacity held in a warehouse) reaches the
ledger through an off-chain party that signs a contract about it. These mocks play those parties:

==========================  ==================================================================
``silicon_data``            vendor GPU price index (schema ASSUMED), the TCPI's reference band
``tcpi_federation``         TCPI engine (winsorized VWAP) and the 2-of-3 secp256k1 federation
``pod_nras``                NRAS-style ES384 EATs, TEE-bound nonces, 2-of-3 attestation records
``kyc``                     sanctions / investor-class screening; only ``caseRef`` goes on-ledger
``warehouse``               the custodian's ``BailmentRecord`` (location TPE-DC1)
``liquidator``              a liquidator bot that sees only opportunities and its own holdings
``http_server``             optional JSON-over-HTTP facade on 127.0.0.1
==========================  ==================================================================

All keys are **demo only** (derived from public seeds). :class:`Mocks` bundles one of each for
``World``; it is plain data, so ``copy.deepcopy`` forks it together with a simulated ledger.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..config import SEED
from .kyc import MockKyc, ScreeningResult, case_ref, issue_preflight
from .liquidator import LiquidationPlan, LiquidatorBot, Opportunity
from .pod_nras import AttestationError, AttestationRecord, AttestationService, MockNras, TeeHost, verify_eat
from .silicon_data import SiliconDataFeed
from .tcpi_federation import (Federation, FederationSigner, SignedRound, TcpiDesk, TcpiEngine, TcpiPrint, Trade,
                              create_feed_command, publish, publish_command)
from .warehouse import Bailment, MockCustodian


@dataclass
class Mocks:
    """One instance of every mock service, wired together (the ``World.mocks`` field)."""

    feed: SiliconDataFeed
    tcpi: TcpiDesk
    attestation: AttestationService
    kyc: MockKyc
    custodian: MockCustodian
    liquidators: dict = field(default_factory=dict)     # party -> LiquidatorBot (added by World)

    @property
    def federation(self) -> Federation:
        return self.tcpi.federation

    @property
    def nras(self) -> MockNras:
        return self.attestation.nras

    @classmethod
    def default(cls, seed: int = SEED, *, index_id: str = "TCPI-B200", universe_id: str = "petahour-poc",
                clock=None, kyc_provider: Optional[str] = None, custodian: Optional[str] = None) -> "Mocks":
        feed = SiliconDataFeed(seed)
        engine = TcpiEngine(index_id, universe_id, reference=feed)
        return cls(feed=feed, tcpi=TcpiDesk(engine, Federation()),
                   attestation=AttestationService(MockNras(seed), Federation.for_attestation(),
                                                  universe_id=universe_id, seed=seed),
                   kyc=MockKyc(provider=kyc_provider, clock=clock), custodian=MockCustodian(party=custodian))


__all__ = [
    "Mocks", "SiliconDataFeed", "TcpiEngine", "TcpiPrint", "TcpiDesk", "Trade", "Federation", "FederationSigner",
    "SignedRound", "create_feed_command", "publish", "publish_command", "MockNras", "AttestationService",
    "AttestationRecord", "AttestationError", "TeeHost", "verify_eat", "MockKyc", "ScreeningResult", "case_ref",
    "issue_preflight", "MockCustodian", "Bailment", "LiquidatorBot", "LiquidationPlan", "Opportunity",
]
