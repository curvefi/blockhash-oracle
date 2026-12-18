# pragma version 0.4.3
# pragma optimize gas

"""
@title Polygon Block Committer

@notice Commits Ethereum block hashes to the BlockOracle on Polygon, as they arrive from Ethereum
        over Polygon's own state sync.

@dev The PolygonBlockSender on Ethereum reads a block's hash there and passes it to FxRoot.
     Polygon's validators carry the message: the chain's StateReceiver calls FxChild, which calls
     this contract and names the contract on Ethereum that sent the message. A hash is taken only
     in such a call, for a message of that sender.
     Polygon gives the whole call an amount of gas of its own choosing, 160,000 when this was
     written. A vote that confirms a block takes about 133,000 of it with four committers on the
     oracle and about 11,500 more with each further one, Polygon charging more than Ethereum for
     storage read the first time. A message that runs out of gas is kept by the StateReceiver,
     where anyone can have it run again with gas of their own.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ..modules import NativeBlockCommitter as native


BLOCK_ORACLE: public(immutable(native.IBlockOracle))
FX_CHILD: public(immutable(address))
SENDER: public(immutable(address))


@deploy
def __init__(_block_oracle: address, _fx_child: address, _sender: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _fx_child FxChild on Polygon, which only the chain's StateReceiver can call
    @param _sender PolygonBlockSender on Ethereum
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert _fx_child != empty(address), "Invalid FxChild"
    assert _sender != empty(address), "Invalid sender"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    FX_CHILD = _fx_child
    SENDER = _sender


@external
def processMessageFromRoot(_state_id: uint256, _root_sender: address, _data: Bytes[64]):
    """
    @notice Commit an Ethereum block hash sent by the PolygonBlockSender
    @dev Committing a block twice is a no-op. Above the oracle's threshold 1 this is a vote: the
         block applies once enough committers agree.
    @param _state_id The state sync's id of the message, not used
    @param _root_sender The contract on Ethereum that sent the message, as FxChild names it
    @param _data The block's number and its hash, as the sender read them on Ethereum
    """
    assert msg.sender == FX_CHILD, "Not FxChild"
    assert _root_sender == SENDER, "Not the sender on Ethereum"

    block_number: uint256 = 0
    block_hash: bytes32 = empty(bytes32)
    block_number, block_hash = abi_decode(_data, (uint256, bytes32))
    assert block_hash != empty(bytes32), "Empty block hash"

    native._commit(BLOCK_ORACLE, block_number, block_hash)
