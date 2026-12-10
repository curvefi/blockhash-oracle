# pragma version 0.4.3
# pragma optimize gas

"""
@title Sonic Block Committer

@notice Commits Ethereum block hashes to the BlockOracle from Sonic's own record of Ethereum.

@dev The Sonic Gateway's StateOracle holds the number and state root of the latest Ethereum block
     the gateway's validators signed, and nothing older: a root, not a hash. A commit proves the
     hash of an older block from that root, through the history contract Ethereum keeps its last
     8191 block hashes in. Anyone may call: the caller picks the block, never the hash.
     The caller sends the block's header too, and the proven hash must be that header's. The
     block number is then the one the block itself carries, whatever slot the hash was read from.
     A proof is built against one root; when the gateway has written the next one by the time
     the commit runs, it reverts and is built again.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ..modules import BlockHeaderRLPDecoder as decoder
from ..modules import NativeBlockCommitter as native
from ..modules import StateProof as proof


interface IStateOracle:
    def lastBlockNum() -> uint256: view
    def lastState() -> bytes32: view
    def chainId() -> uint256: view


# Blocks a committed one must be behind the latest Ethereum block the gateway wrote: the reorg
# margin MainnetBlockView gives the chains fed over bridges
MIN_DEPTH: public(constant(uint256)) = 64

BLOCK_ORACLE: public(immutable(native.IBlockOracle))
STATE_ORACLE: public(immutable(IStateOracle))


@deploy
def __init__(_block_oracle: address, _state_oracle: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _state_oracle The Sonic Gateway's StateOracle of Ethereum
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert _state_oracle != empty(address), "Invalid state oracle"
    assert staticcall IStateOracle(_state_oracle).chainId() == 1, "Not Ethereum's state"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    STATE_ORACLE = IStateOracle(_state_oracle)


@external
def commit(
    _header: Bytes[decoder.BLOCK_HEADER_SIZE],
    _account_proof: DynArray[Bytes[proof.NODE_SIZE], proof.MAX_NODES],
    _storage_proof: DynArray[Bytes[proof.NODE_SIZE], proof.MAX_NODES],
) -> (uint256, bytes32):
    """
    @notice Commit an Ethereum block 64 to 8191 blocks before the latest one the gateway wrote
    @dev Committing a block twice is a no-op. Above the oracle's threshold 1 this is a vote: the
         block applies once enough committers agree.
    @param _header RLP header of the Ethereum block to commit
    @param _account_proof `eth_getProof` account proof of Ethereum's history contract, taken at
                          the block the gateway wrote
    @param _storage_proof Its storage proof of slot `block number % 8191`
    @return Number and hash of the block committed or voted for
    """
    state_number: uint256 = staticcall STATE_ORACLE.lastBlockNum()
    state_root: bytes32 = staticcall STATE_ORACLE.lastState()
    assert state_root != empty(bytes32), "Empty state root"

    header: decoder.BlockHeader = decoder._decode_block_header(_header)
    assert header.block_number + MIN_DEPTH <= state_number, "Block too recent"

    block_hash: bytes32 = proof._block_hash(
        state_root, state_number, header.block_number, _account_proof, _storage_proof
    )
    assert block_hash == header.block_hash, "Header does not match"

    native._commit(BLOCK_ORACLE, header.block_number, block_hash)
    return header.block_number, block_hash
