# pragma version 0.4.3
# pragma optimize gas

"""
@title Gnosis Block Committer

@notice Commits Ethereum block hashes to the BlockOracle on Gnosis, as they arrive from Ethereum
        over Gnosis's own bridge for messages.

@dev The GnosisBlockSender on Ethereum reads a block's hash there and passes it to the Arbitrary
     Message Bridge. The bridge's validators run the message on Gnosis: the bridge calls this
     contract and, for the length of that call, answers who sent the message and from which
     chain. A hash is taken only in such a call, from that sender, from Ethereum.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ..modules import NativeBlockCommitter as native


interface IBridge:
    def messageSender() -> address: view
    def messageSourceChainId() -> bytes32: view


# Ethereum's chain id, as the bridge gives the chain a message came from
ETHEREUM: constant(bytes32) = 0x0000000000000000000000000000000000000000000000000000000000000001

BLOCK_ORACLE: public(immutable(native.IBlockOracle))
BRIDGE: public(immutable(IBridge))
SENDER: public(immutable(address))


@deploy
def __init__(_block_oracle: address, _bridge: address, _sender: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _bridge The Arbitrary Message Bridge on Gnosis
    @param _sender GnosisBlockSender on Ethereum
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert _bridge != empty(address), "Invalid bridge"
    assert _sender != empty(address), "Invalid sender"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    BRIDGE = IBridge(_bridge)
    SENDER = _sender


@external
def commit(_block_number: uint256, _block_hash: bytes32) -> (uint256, bytes32):
    """
    @notice Commit an Ethereum block hash sent by the GnosisBlockSender
    @dev Committing a block twice is a no-op. Above the oracle's threshold 1 this is a vote: the
         block applies once enough committers agree.
    @param _block_number The Ethereum block
    @param _block_hash Its hash, as the sender read it on Ethereum
    @return Number and hash of the block committed or voted for
    """
    assert msg.sender == BRIDGE.address, "Not the bridge"
    assert staticcall BRIDGE.messageSender() == SENDER, "Not the sender on Ethereum"
    assert staticcall BRIDGE.messageSourceChainId() == ETHEREUM, "Not from Ethereum"
    assert _block_hash != empty(bytes32), "Empty block hash"

    native._commit(BLOCK_ORACLE, _block_number, _block_hash)
    return _block_number, _block_hash
