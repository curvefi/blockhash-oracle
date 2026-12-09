# pragma version 0.4.3
# pragma optimize gas

"""
@title OP Stack Block Committer

@notice Commits Ethereum block hashes to the BlockOracle from an OP Stack chain's own record of
        Ethereum.

@dev The chain's L1Block predeploy holds the number and hash of the latest Ethereum block the
     chain has seen, and nothing older. A commit starts from that block and follows block headers
     down to an older one. Anyone may call: the caller picks the block, never the hash.
     That latest block moves on every 12 seconds, so the caller may send headers of blocks the
     chain has not reached yet on top: they are passed over until the chain's own block is met.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ..modules import NativeBlockCommitter as native


interface IL1Block:
    def number() -> uint64: view
    def hash() -> bytes32: view


# Blocks a committed one must be behind the chain's latest Ethereum block, itself a few behind
# Ethereum's head: the reorg margin MainnetBlockView gives the chains fed over bridges
MIN_DEPTH: public(constant(uint256)) = 64

BLOCK_ORACLE: public(immutable(native.IBlockOracle))
L1_BLOCK: public(immutable(IL1Block))


@deploy
def __init__(_block_oracle: address, _l1_block: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _l1_block The chain's L1Block predeploy, written by the chain itself in every block
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert _l1_block != empty(address), "Invalid L1 block"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    L1_BLOCK = IL1Block(_l1_block)


@external
def commit(
    _headers: DynArray[Bytes[native.HEADER_SIZE], native.MAX_HEADERS]
) -> (uint256, bytes32):
    """
    @notice Commit an ancestor of the latest Ethereum block the chain holds
    @dev Committing a block twice is a no-op. Above the oracle's threshold 1 this is a vote: the
         block applies once enough committers agree.
    @param _headers RLP headers of consecutive Ethereum blocks, newest first, one per step. They
                    may start above the chain's latest block, wherever it is by the time this
                    runs; the walk begins at the header of that block. The block committed is the
                    parent of the last header
    @return Number and hash of the block committed or voted for
    """
    block_number: uint256 = convert(staticcall L1_BLOCK.number(), uint256)
    block_hash: bytes32 = staticcall L1_BLOCK.hash()
    assert block_hash != empty(bytes32), "Empty block hash"

    depth: uint256 = 0
    for header: Bytes[native.HEADER_SIZE] in _headers:
        # A header above the chain's latest block proves nothing and is not used: nothing is
        # read from it. Once the walk has begun every header must be the parent of the one before
        if depth == 0 and keccak256(header) != block_hash:
            continue
        block_hash = native._parent_hash(header, block_hash)
        block_number -= 1
        depth += 1

    assert depth != 0, "Header does not match"
    assert depth >= MIN_DEPTH, "Block too recent"

    native._commit(BLOCK_ORACLE, block_number, block_hash)
    return block_number, block_hash
