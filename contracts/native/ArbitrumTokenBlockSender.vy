# pragma version 0.4.3
# pragma optimize gas

"""
@title Arbitrum Token Block Sender

@notice Sends Ethereum block hashes from Ethereum to the committers on Arbitrum chains that take
        their fees in a token of their own, over each chain's own bridge.

@dev The ArbitrumBlockSender's twin for a chain whose fees are not ETH. It reads a block's hash
     from the MainnetBlockView and sends it as a retryable ticket through the chain's Inbox; the
     ArbitrumBlockCommitter there takes it from this contract alone.
     The ticket is paid in the chain's fee token, taken from the caller, who approves this
     contract for it first. The token goes from the caller straight to the Inbox, which spends
     what it holds before it asks its own caller for more: this contract never holds a token
     and approves nobody.
     Anyone may call, for any such chain whose Bridge says its fee token has 18 decimals (the
     first Bridges of this kind say nothing, and are refused): the caller picks the block, the
     chain and what to pay, never the hash. Nothing is stored and nobody owns this contract.
     A ticket the chain does not run at the gas price offered is not lost: anyone can redeem it
     there for seven days.
     The caller names the Inbox, and this contract knows none: a SendBlock event tells of a
     ticket only where its inbox is the chain's own.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ethereum.ercs import IERC20

interface IBlockView:
    def get_blockhash(_block_number: uint256, _avoid_failure: bool) -> (uint256, bytes32): view

interface IInbox:
    def bridge() -> address: view
    def createRetryableTicket(
        _to: address,
        _l2_call_value: uint256,
        _max_submission_cost: uint256,
        _excess_fee_refund_address: address,
        _call_value_refund_address: address,
        _gas_limit: uint256,
        _max_fee_per_gas: uint256,
        _token_total_fee_amount: uint256,
        _data: Bytes[68],
    ) -> uint256: nonpayable

interface IBridge:
    def nativeToken() -> address: view
    def nativeTokenDecimals() -> uint8: view


event SendBlock:
    inbox: indexed(address)
    committer: indexed(address)
    block_number: indexed(uint256)
    block_hash: bytes32
    ticket: uint256


BLOCK_VIEW: public(immutable(IBlockView))


@deploy
def __init__(_block_view: address):
    """
    @param _block_view MainnetBlockView: it gives only blocks old enough to be past a reorg
    """
    assert _block_view != empty(address), "Invalid block view"
    BLOCK_VIEW = IBlockView(_block_view)


@external
def send(
    _inbox: address,
    _committer: address,
    _block_number: uint256,
    _max_submission_cost: uint256,
    _gas_limit: uint256,
    _max_fee_per_gas: uint256,
    _refund: address = msg.sender,
) -> uint256:
    """
    @notice Send the hash of an Ethereum block to a committer on an Arbitrum chain
    @dev Takes exactly `_max_submission_cost + _gas_limit * _max_fee_per_gas` of the chain's fee
         token from the caller. What the chain does not spend of those two it credits to
         `_refund` there. Anything paid above them it would leave with this contract's alias,
         out of anyone's reach, so no more is ever taken.
    @param _inbox The chain's Inbox on Ethereum
    @param _committer ArbitrumBlockCommitter on that chain
    @param _block_number The Ethereum block, 65 to 8191 blocks old; 0 for the newest allowed
    @param _max_submission_cost The most to pay for keeping the ticket, see the Inbox's
                                calculateRetryableSubmissionFee for 68 bytes
    @param _gas_limit Gas for the commit on the chain
    @param _max_fee_per_gas Gas price bid for it on the chain
    @param _refund Who is credited on the chain with what is left over, the caller by default;
                   a contract's address is taken as its alias there
    @return Number of the ticket in the Inbox
    """
    block_number: uint256 = 0
    block_hash: bytes32 = empty(bytes32)
    block_number, block_hash = staticcall BLOCK_VIEW.get_blockhash(_block_number, False)
    assert block_hash != empty(bytes32), "Empty block hash"

    # The chain counts its fees in 18 decimals whatever the token's: only then is the amount
    # of the token the costs named
    bridge: IBridge = IBridge(staticcall IInbox(_inbox).bridge())
    assert staticcall bridge.nativeTokenDecimals() == 18, "Fee token is not of 18 decimals"
    fee: uint256 = _max_submission_cost + _gas_limit * _max_fee_per_gas
    assert extcall IERC20(staticcall bridge.nativeToken()).transferFrom(
        msg.sender, _inbox, fee, default_return_value=True
    ), "Fee not paid"

    ticket: uint256 = extcall IInbox(_inbox).createRetryableTicket(
        _committer,
        0,
        _max_submission_cost,
        _refund,
        _refund,
        _gas_limit,
        _max_fee_per_gas,
        fee,
        abi_encode(block_number, block_hash, method_id=method_id("commit(uint256,bytes32)")),
    )
    log SendBlock(
        inbox=_inbox,
        committer=_committer,
        block_number=block_number,
        block_hash=block_hash,
        ticket=ticket,
    )
    return ticket
