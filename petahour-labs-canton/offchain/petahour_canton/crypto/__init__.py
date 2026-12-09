"""Cryptography of the PoC: Keccak-256, demo secp256k1 signers, canonical messages, EIP-712.

Canton/Daml concept: Daml verifies signatures *during interpretation* with
``DA.Crypto.Text.secp256k1``, so a template's ``ensure`` can reject an unsigned oracle print.
These modules produce exactly what those checks expect. Keys are demo keys (public seeds).
"""

from .canonical import (Keyset, attestation_message, inputs_hash, keyset_hash, methodology_hash, micros, quorum_ok,
                        show_fixed, show_numeric, tcpi_message, to_hex)
from .keccak import keccak256, keccak256_pure, keccak256_text
from .secp import Signer, verify

__all__ = [
    "Keyset", "attestation_message", "inputs_hash", "keyset_hash", "methodology_hash", "micros", "quorum_ok",
    "show_fixed", "show_numeric", "tcpi_message", "to_hex", "keccak256", "keccak256_pure", "keccak256_text",
    "Signer", "verify",
]
