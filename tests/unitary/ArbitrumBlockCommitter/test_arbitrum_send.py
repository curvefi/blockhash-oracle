"""Unit tests for ArbitrumBlockSender.send against a mock MainnetBlockView and a mock Inbox."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32

BLOCK = 26_601_500
BLOCK_HASH = keccak(b"block")
SUBMISSION_COST = 360_000_000_000
GAS_LIMIT = 150_000
GAS_PRICE = 10**8
VALUE = 2 * SUBMISSION_COST + GAS_LIMIT * GAS_PRICE


@pytest.fixture()
def committer_on_chain():
    """Where the ticket is addressed: a committer on the Arbitrum chain, an address only here"""
    return boa.env.generate_address()


@pytest.fixture()
def caller():
    caller = boa.env.generate_address()
    boa.env.set_balance(caller, 10**18)
    return caller


def _send(sender, inbox, committer_on_chain, block=BLOCK, value=VALUE, **kwargs):
    return sender.send(
        inbox.address,
        committer_on_chain,
        block,
        2 * SUBMISSION_COST,
        GAS_LIMIT,
        GAS_PRICE,
        value=value,
        **kwargs,
    )


def test_block_is_sent_as_a_commit_to_the_committer(
    sender, block_view, inbox, committer_on_chain, caller
):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        ticket = _send(sender, inbox, committer_on_chain)

    last = inbox.last()
    assert ticket == 1001
    assert last.caller == sender.address
    assert last.to == committer_on_chain
    assert last.data == keccak(b"commit(uint256,bytes32)")[:4] + encode(
        ["uint256", "bytes32"], [BLOCK, BLOCK_HASH]
    )
    assert (last.max_submission_cost, last.gas_limit, last.max_fee_per_gas) == (
        2 * SUBMISSION_COST,
        GAS_LIMIT,
        GAS_PRICE,
    )
    assert last.l2_call_value == 0


def test_all_the_value_goes_into_the_ticket(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    assert inbox.last().value == VALUE
    assert boa.env.get_balance(sender.address) == 0
    assert boa.env.get_balance(inbox.address) == VALUE


@pytest.mark.parametrize("value", [VALUE + 1, VALUE - 1, 0, 10 * VALUE])
def test_value_that_is_not_exactly_the_costs_named_is_refused(
    sender, block_view, inbox, committer_on_chain, caller, value
):
    """The chain refunds what it does not spend of the costs named; anything sent above them it
    would leave with the sender's alias, where nobody could take it"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts("Value is not the costs named"):
            _send(sender, inbox, committer_on_chain, value=value)

    assert inbox.count() == 0
    assert boa.env.get_balance(caller) == 10**18


def test_costs_too_large_to_add_up_revert(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts():
            sender.send(inbox.address, committer_on_chain, BLOCK, 1, 2**255, 2, value=1)

    assert inbox.count() == 0


def test_what_is_left_over_is_refunded_to_the_caller_by_default(
    sender, block_view, inbox, committer_on_chain, caller
):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    last = inbox.last()
    assert last.excess_fee_refund_address == caller
    assert last.call_value_refund_address == caller


def test_refund_goes_where_the_caller_says(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)
    refund = boa.env.generate_address()

    with boa.env.prank(caller):
        sender.send(
            inbox.address,
            committer_on_chain,
            BLOCK,
            2 * SUBMISSION_COST,
            GAS_LIMIT,
            GAS_PRICE,
            refund,
            value=VALUE,
        )

    last = inbox.last()
    assert last.excess_fee_refund_address == refund
    assert last.call_value_refund_address == refund


def test_send_logs_what_was_sent(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]
    assert (log.inbox, log.committer) == (inbox.address, committer_on_chain)
    assert (log.block_number, log.block_hash, log.ticket) == (BLOCK, BLOCK_HASH, 1001)


def test_block_number_zero_sends_the_newest_block_the_view_gives(
    sender, block_view, inbox, committer_on_chain, caller
):
    """The number sent is the one the view answered for, not the one asked"""
    block_view.set_block(BLOCK - 10, keccak(b"older"))
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain, block=0)
    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]

    assert inbox.last().data[4:] == encode(["uint256", "bytes32"], [BLOCK, BLOCK_HASH])
    assert log.block_number == BLOCK


def test_block_the_view_refuses_is_not_sent(sender, block_view, inbox, committer_on_chain, caller):
    """Too recent to be past a reorg, or out of Ethereum's history"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts("Block is too recent or too old"):
            _send(sender, inbox, committer_on_chain, block=BLOCK + 1)

    assert inbox.count() == 0
    assert boa.env.get_balance(caller) == 10**18


def test_empty_hash_is_not_sent(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, EMPTY_HASH)

    with boa.env.prank(caller):
        with boa.reverts("Empty block hash"):
            _send(sender, inbox, committer_on_chain)

    assert inbox.count() == 0


def test_inbox_that_refuses_the_ticket_reverts_the_send(
    sender, block_view, inbox, committer_on_chain, caller
):
    """The Inbox checks the value against the costs named; nothing stays in the sender"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    inbox.set_refuses(True)

    with boa.env.prank(caller):
        with boa.reverts("InsufficientValue"):
            _send(sender, inbox, committer_on_chain)

    assert boa.env.get_balance(caller) == 10**18
    assert boa.env.get_balance(sender.address) == 0


def test_address_without_code_is_no_inbox(sender, block_view, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts():
            sender.send(
                boa.env.generate_address(),
                committer_on_chain,
                BLOCK,
                2 * SUBMISSION_COST,
                GAS_LIMIT,
                GAS_PRICE,
                value=VALUE,
            )

    assert boa.env.get_balance(caller) == 10**18


def test_one_sender_serves_any_number_of_chains(sender, block_view, inbox, caller):
    """It holds no list of chains: the caller names the Inbox and the committer each time"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    other_inbox = boa.load("tests/unitary/ArbitrumBlockCommitter/mocks/MockInbox.vy")
    first, second = boa.env.generate_address(), boa.env.generate_address()

    with boa.env.prank(caller):
        _send(sender, inbox, first)
        _send(sender, other_inbox, second)

    assert (inbox.last().to, other_inbox.last().to) == (first, second)
    assert inbox.last().data == other_inbox.last().data


def test_block_view_is_readable_and_required(sender, block_view):
    assert sender.BLOCK_VIEW() == block_view.address

    with boa.reverts("Invalid block view"):
        boa.load("contracts/native/ArbitrumBlockSender.vy", EMPTY_ADDRESS)
