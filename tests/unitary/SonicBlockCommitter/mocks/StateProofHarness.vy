# pragma version 0.4.3

"""
@title State Proof Harness

@notice Opens the StateProof module to tests: its tree walk for trees and keys of any shape, and
its block hash proof without a committer's own checks in front.
"""

from contracts.modules import StateProof as proof


@pure
@external
def proven_value(
    _root: bytes32, _key: bytes32, _proof: DynArray[Bytes[proof.NODE_SIZE], proof.MAX_NODES]
) -> Bytes[proof.NODE_SIZE]:
    return proof._proven_value(_root, _key, _proof)


@pure
@external
def block_hash(
    _state_root: bytes32,
    _state_number: uint256,
    _block_number: uint256,
    _account_proof: DynArray[Bytes[proof.NODE_SIZE], proof.MAX_NODES],
    _storage_proof: DynArray[Bytes[proof.NODE_SIZE], proof.MAX_NODES],
) -> bytes32:
    return proof._block_hash(
        _state_root, _state_number, _block_number, _account_proof, _storage_proof
    )
