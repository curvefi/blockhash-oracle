# pragma version 0.4.3
# pragma optimize gas

"""
@title Gnosis Block Sender

@notice Sends Ethereum block hashes from Ethereum to the committer on Gnosis, over Gnosis's own
        bridge for messages.

@dev Gnosis keeps no record of Ethereum's blocks, but its Arbitrary Message Bridge carries a call
     from a contract on Ethereum and tells the callee which contract sent it. This contract reads
     a block's hash from the MainnetBlockView and passes it to the bridge; the
     GnosisBlockCommitter there takes it from this contract alone.
     Anyone may call: the caller picks the block and the committer, never the hash. Nothing is
     stored, nothing is paid to the bridge and nobody owns this contract.
     The bridge's validators run the message on Gnosis once, with the gas named here. A message
     that fails there is not run again, so the gas has a floor: a message of anyone's is then as
     good as any other for the same block.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

interface IBlockView:
    def get_blockhash(_block_number: uint256, _avoid_failure: bool) -> (uint256, bytes32): view

interface IBridge:
    def requireToPassMessage(_contract: address, _data: Bytes[68], _gas: uint256) -> bytes32: nonpayable


event SendBlock:
    committer: indexed(address)
    block_number: indexed(uint256)
    block_hash: bytes32
    message_id: bytes32


# The least gas a commit is given on Gnosis. The oracle counts every committer's vote, so a commit
# costs more the more committers there are: about 76k as the vote that confirms a block next to
# two others, about 110k with the 32 an oracle can have
MIN_GAS_LIMIT: public(constant(uint256)) = 300_000

BLOCK_VIEW: public(immutable(IBlockView))
BRIDGE: public(immutable(IBridge))


@deploy
def __init__(_block_view: address, _bridge: address):
    """
    @param _block_view MainnetBlockView: it gives only blocks old enough to be past a reorg
    @param _bridge The Arbitrary Message Bridge on Ethereum, towards Gnosis
    """
    assert _block_view != empty(address), "Invalid block view"
    assert _bridge != empty(address), "Invalid bridge"
    BLOCK_VIEW = IBlockView(_block_view)
    BRIDGE = IBridge(_bridge)


@external
def send(
    _committer: address, _block_number: uint256, _gas_limit: uint256 = MIN_GAS_LIMIT
) -> bytes32:
    """
    @notice Send the hash of an Ethereum block to a committer on Gnosis
    @param _committer GnosisBlockCommitter on Gnosis
    @param _block_number The Ethereum block, 65 to 8191 blocks old; 0 for the newest allowed
    @param _gas_limit Gas for the commit on Gnosis, at least MIN_GAS_LIMIT and at most what the
                      bridge allows a message
    @return The bridge's id of the message
    """
    assert _gas_limit >= MIN_GAS_LIMIT, "Gas limit too low"

    block_number: uint256 = 0
    block_hash: bytes32 = empty(bytes32)
    block_number, block_hash = staticcall BLOCK_VIEW.get_blockhash(_block_number, False)
    assert block_hash != empty(bytes32), "Empty block hash"

    message_id: bytes32 = extcall BRIDGE.requireToPassMessage(
        _committer,
        abi_encode(block_number, block_hash, method_id=method_id("commit(uint256,bytes32)")),
        _gas_limit,
    )
    log SendBlock(
        committer=_committer,
        block_number=block_number,
        block_hash=block_hash,
        message_id=message_id,
    )
    return message_id
