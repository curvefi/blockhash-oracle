# pragma version 0.4.3
# pragma optimize gas

"""
@title Polygon Block Sender

@notice Sends Ethereum block hashes from Ethereum to the committer on Polygon, over Polygon's own
        state sync.

@dev Polygon keeps no record of Ethereum's blocks, but its validators carry messages from
     Ethereum: FxRoot hands a message to Polygon's StateSender here, and on Polygon FxChild calls
     the receiver and tells it which contract on Ethereum sent it. This contract reads a block's
     hash from the MainnetBlockView and passes it to FxRoot; the PolygonBlockCommitter there
     takes it from this contract alone.
     Anyone may call: the caller picks the block and the committer, never the hash. Nothing is
     stored, nothing is paid to the bridge and nobody owns this contract.
     Polygon runs the message with an amount of gas of its own choosing, so none is named here.
     A message that fails there is kept, and anyone can have it run again.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

interface IBlockView:
    def get_blockhash(_block_number: uint256, _avoid_failure: bool) -> (uint256, bytes32): view

interface IFxRoot:
    def sendMessageToChild(_receiver: address, _data: Bytes[64]): nonpayable
    def stateSender() -> address: view

interface IStateSender:
    def counter() -> uint256: view


event SendBlock:
    committer: indexed(address)
    block_number: indexed(uint256)
    block_hash: bytes32
    state_id: uint256


BLOCK_VIEW: public(immutable(IBlockView))
FX_ROOT: public(immutable(IFxRoot))
STATE_SENDER: public(immutable(IStateSender))


@deploy
def __init__(_block_view: address, _fx_root: address):
    """
    @param _block_view MainnetBlockView: it gives only blocks old enough to be past a reorg
    @param _fx_root FxRoot on Ethereum, the way into Polygon's state sync for any contract
    """
    assert _block_view != empty(address), "Invalid block view"
    assert _fx_root != empty(address), "Invalid FxRoot"
    BLOCK_VIEW = IBlockView(_block_view)
    FX_ROOT = IFxRoot(_fx_root)
    # FxRoot's state sender is set once, when FxRoot is deployed
    STATE_SENDER = IStateSender(staticcall IFxRoot(_fx_root).stateSender())


@external
def send(_committer: address, _block_number: uint256) -> uint256:
    """
    @notice Send the hash of an Ethereum block to a committer on Polygon
    @param _committer PolygonBlockCommitter on Polygon
    @param _block_number The Ethereum block, 65 to 8191 blocks old; 0 for the newest allowed
    @return The state sync's id of the message, under which Polygon runs it
    """
    block_number: uint256 = 0
    block_hash: bytes32 = empty(bytes32)
    block_number, block_hash = staticcall BLOCK_VIEW.get_blockhash(_block_number, False)
    assert block_hash != empty(bytes32), "Empty block hash"

    extcall FX_ROOT.sendMessageToChild(_committer, abi_encode(block_number, block_hash))
    # The state sender numbers its messages one by one; the last is the one just sent
    state_id: uint256 = staticcall STATE_SENDER.counter()
    log SendBlock(
        committer=_committer,
        block_number=block_number,
        block_hash=block_hash,
        state_id=state_id,
    )
    return state_id
