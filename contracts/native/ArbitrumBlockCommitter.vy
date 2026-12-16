# pragma version 0.4.3
# pragma optimize gas

"""
@title Arbitrum Block Committer

@notice Commits Ethereum block hashes to the BlockOracle on an Arbitrum chain, as they arrive from
        Ethereum over the chain's own bridge.

@dev The ArbitrumBlockSender on Ethereum reads a block's hash there and sends it as a retryable
     ticket; for a chain that takes its fees in a token it is the ArbitrumTokenBlockSender. The
     chain runs the ticket as a call from that contract's alias, the sender's address plus a
     fixed offset, which nothing but a message of that contract through the bridge can call
     from. So this contract takes a hash from that one caller, and whoever redeems a ticket
     changes nothing in it.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ..modules import NativeBlockCommitter as native


# What an Arbitrum chain adds to the address of a contract on Ethereum calling through its bridge
ALIAS_OFFSET: constant(address) = 0x1111000000000000000000000000000000001111

BLOCK_ORACLE: public(immutable(native.IBlockOracle))
SENDER: public(immutable(address))
ALIASED_SENDER: public(immutable(address))


@deploy
def __init__(_block_oracle: address, _sender: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _sender ArbitrumBlockSender or ArbitrumTokenBlockSender on Ethereum, one for a committer
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert _sender != empty(address), "Invalid sender"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    SENDER = _sender
    # The sum wraps around the address range, as the chain's own does
    ALIASED_SENDER = convert(
        unsafe_add(convert(_sender, uint160), convert(ALIAS_OFFSET, uint160)), address
    )


@external
def commit(_block_number: uint256, _block_hash: bytes32) -> (uint256, bytes32):
    """
    @notice Commit an Ethereum block hash sent by the sender on Ethereum
    @dev Committing a block twice is a no-op. Above the oracle's threshold 1 this is a vote: the
         block applies once enough committers agree.
    @param _block_number The Ethereum block
    @param _block_hash Its hash, as the sender read it on Ethereum
    @return Number and hash of the block committed or voted for
    """
    assert msg.sender == ALIASED_SENDER, "Not the sender on Ethereum"
    assert _block_hash != empty(bytes32), "Empty block hash"

    native._commit(BLOCK_ORACLE, _block_number, _block_hash)
    return _block_number, _block_hash
