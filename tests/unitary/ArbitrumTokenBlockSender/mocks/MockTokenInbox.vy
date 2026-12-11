# pragma version 0.4.3

"""
@title Mock Token Inbox

@notice Stand-in for the Inbox on Ethereum of an Arbitrum chain with a fee token of its own, and
for its Bridge, which names the token. Keeps the last retryable ticket it was asked for and numbers
the tickets. It pays for a ticket the way the real one does: out of the token it holds, taking
only what is missing from its caller, and passes the amount on to where the Bridge keeps it.
"""

from ethereum.ercs import IERC20

struct Ticket:
    caller: address
    to: address
    l2_call_value: uint256
    max_submission_cost: uint256
    excess_fee_refund_address: address
    call_value_refund_address: address
    gas_limit: uint256
    max_fee_per_gas: uint256
    token_total_fee_amount: uint256
    data: Bytes[1024]
    taken_from_caller: uint256


# Where the Bridge keeps the fees paid
VAULT: public(constant(address)) = 0x00000000000000000000000000000000000B41d6

nativeToken: public(address)
nativeTokenDecimals: public(uint8)
last: public(Ticket)
count: public(uint256)
refuses: public(bool)


@deploy
def __init__(_token: address):
    self.nativeToken = _token
    self.nativeTokenDecimals = 18


@view
@external
def bridge() -> address:
    return self


@external
def set_refuses(_refuses: bool):
    self.refuses = _refuses


@external
def set_decimals(_decimals: uint8):
    self.nativeTokenDecimals = _decimals


@external
def createRetryableTicket(
    _to: address,
    _l2_call_value: uint256,
    _max_submission_cost: uint256,
    _excess_fee_refund_address: address,
    _call_value_refund_address: address,
    _gas_limit: uint256,
    _max_fee_per_gas: uint256,
    _token_total_fee_amount: uint256,
    _data: Bytes[1024],
) -> uint256:
    assert not self.refuses, "InsufficientValue"
    assert (
        _token_total_fee_amount >= _max_submission_cost + _l2_call_value + _gas_limit * _max_fee_per_gas
    ), "InsufficientValue"
    token: IERC20 = IERC20(self.nativeToken)
    held: uint256 = staticcall token.balanceOf(self)
    taken: uint256 = 0
    if held < _token_total_fee_amount:
        taken = _token_total_fee_amount - held
        extcall token.transferFrom(msg.sender, self, taken, default_return_value=True)
    extcall token.transfer(VAULT, _token_total_fee_amount, default_return_value=True)
    self.last = Ticket(
        caller=msg.sender,
        to=_to,
        l2_call_value=_l2_call_value,
        max_submission_cost=_max_submission_cost,
        excess_fee_refund_address=_excess_fee_refund_address,
        call_value_refund_address=_call_value_refund_address,
        gas_limit=_gas_limit,
        max_fee_per_gas=_max_fee_per_gas,
        token_total_fee_amount=_token_total_fee_amount,
        data=_data,
        taken_from_caller=taken,
    )
    self.count += 1
    return self.count + 1000
