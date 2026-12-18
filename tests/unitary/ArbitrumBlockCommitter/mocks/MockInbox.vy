# pragma version 0.4.3

"""
@title Mock Inbox

@notice Stand-in for an Arbitrum chain's Inbox on Ethereum: keeps the last retryable ticket it was
asked for and the value that came with it, and numbers the tickets.
"""

struct Ticket:
    caller: address
    to: address
    l2_call_value: uint256
    max_submission_cost: uint256
    excess_fee_refund_address: address
    call_value_refund_address: address
    gas_limit: uint256
    max_fee_per_gas: uint256
    data: Bytes[1024]
    value: uint256


last: public(Ticket)
count: public(uint256)
refuses: public(bool)


@external
def set_refuses(_refuses: bool):
    self.refuses = _refuses


@payable
@external
def createRetryableTicket(
    _to: address,
    _l2_call_value: uint256,
    _max_submission_cost: uint256,
    _excess_fee_refund_address: address,
    _call_value_refund_address: address,
    _gas_limit: uint256,
    _max_fee_per_gas: uint256,
    _data: Bytes[1024],
) -> uint256:
    assert not self.refuses, "InsufficientValue"
    self.last = Ticket(
        caller=msg.sender,
        to=_to,
        l2_call_value=_l2_call_value,
        max_submission_cost=_max_submission_cost,
        excess_fee_refund_address=_excess_fee_refund_address,
        call_value_refund_address=_call_value_refund_address,
        gas_limit=_gas_limit,
        max_fee_per_gas=_max_fee_per_gas,
        data=_data,
        value=msg.value,
    )
    self.count += 1
    return self.count + 1000
