"""EIP-712 digest of an EVM ``TCPIOracle.publish`` call, for the cross-chain signature check.

Canton/Daml concept
-------------------
The EVM oracle accepts a print when a quorum signed the EIP-712 digest
``keccak256(0x1901 || domainSeparator || structHash)``. Daml can check the *same* signature
with ``secp256k1WithEcdsaOnly sig digestHex pk``, which skips the SHA-256 step and verifies
a precomputed digest. ``quorumOkKeccak`` in ``Petahour.Crypto`` uses that, so a federation
signature made for the EVM venue could also be checked on Canton.

The domain matches the Solidity ``EIP712("Petahour TCPI Oracle", "1")``. The chain id
(31337, a local Anvil chain) and the verifying contract address are illustrative constants
of the PoC, recorded in ``tests/vectors/eip712_vector.json``.
"""

from __future__ import annotations

from typing import Dict

from .keccak import keccak256, keccak256_text

DOMAIN_TYPE = "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
PUBLISH_TYPE = ("TCPIPublish(bytes32 indexId,uint64 day,int256 answer,uint128 volumeGpuHours,"
                "bytes32 methodologyHash,bytes32 inputsHash,bool emergency)")

DEFAULT_DOMAIN = {
    "name": "Petahour TCPI Oracle",
    "version": "1",
    "chainId": 31337,
    "verifyingContract": "0x5fbdb2315678afecb367f032d93f642f64180aa3",  # illustrative only
}


def _word(value: int) -> bytes:
    """ABI-encode an integer as a 32-byte big-endian word (two's complement for negatives)."""
    return (value % (1 << 256)).to_bytes(32, "big")


def _b32(hex_text: str) -> bytes:
    raw = bytes.fromhex(hex_text[2:] if hex_text.startswith("0x") else hex_text)
    if len(raw) != 32:
        raise ValueError("bytes32 field must be 32 bytes")
    return raw


def domain_separator(domain: Dict = DEFAULT_DOMAIN) -> str:
    addr = bytes.fromhex(domain["verifyingContract"][2:]).rjust(32, b"\0")
    enc = (_b32(keccak256_text(DOMAIN_TYPE)) + _b32(keccak256_text(domain["name"]))
           + _b32(keccak256_text(domain["version"])) + _word(domain["chainId"]) + addr)
    return keccak256(enc)


def publish_struct_hash(msg: Dict) -> str:
    """``keccak256(abi.encode(PUBLISH_TYPEHASH, indexId, day, answer, vol, meth, inputs, emergency))``."""
    enc = (_b32(keccak256_text(PUBLISH_TYPE)) + _b32(msg["indexId"]) + _word(int(msg["day"]))
           + _word(int(msg["answer"])) + _word(int(msg["volumeGpuHours"]))
           + _b32(msg["methodologyHash"]) + _b32(msg["inputsHash"]) + _word(1 if msg["emergency"] else 0))
    return keccak256(enc)


def typed_data_bytes(msg: Dict, domain: Dict = DEFAULT_DOMAIN) -> bytes:
    """``0x1901 || domainSeparator || structHash`` (the bytes that are Keccak-hashed)."""
    return b"\x19\x01" + bytes.fromhex(domain_separator(domain)) + bytes.fromhex(publish_struct_hash(msg))


def publish_digest(msg: Dict, domain: Dict = DEFAULT_DOMAIN) -> str:
    """The 32-byte EIP-712 digest, hex."""
    return keccak256(typed_data_bytes(msg, domain))
