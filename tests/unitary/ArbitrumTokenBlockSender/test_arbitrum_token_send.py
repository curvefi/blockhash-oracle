"""Unit tests for ArbitrumTokenBlockSender.send against a mock MainnetBlockView, a mock fee token
and a mock Inbox that pays for a ticket the way the real one does."""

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
GAS_PRICE = 2_000 * 10**9
FEE = SUBMISSION_COST + GAS_LIMIT * GAS_PRICE
HELD = 100 * 10**18
MOCKS = "tests/unitary/ArbitrumTokenBlockSender/mocks/"


@pytest.fixture()
def committer_on_chain():
    """Where the ticket is addressed: a committer on the Arbitrum chain, an address only here"""
    return boa.env.generate_address()


@pytest.fixture()
def caller(token, sender):
    """Holds the fee token and has approved the sender for it"""
    caller = boa.env.generate_address()
    token.mint(caller, HELD)
    with boa.env.prank(caller):
        token.approve(sender.address, 2**256 - 1)
    return caller


def _send(sender, inbox, committer_on_chain, block=BLOCK, **kwargs):
    return sender.send(
        inbox.address, committer_on_chain, block, SUBMISSION_COST, GAS_LIMIT, GAS_PRICE, **kwargs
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
        SUBMISSION_COST,
        GAS_LIMIT,
        GAS_PRICE,
    )
    assert last.l2_call_value == 0


def test_ticket_is_paid_with_exactly_the_costs_named_out_of_the_callers_token(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """More would stay with the sender's alias on the chain, where nobody could take it"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    assert inbox.last().token_total_fee_amount == FEE
    assert token.balanceOf(caller) == HELD - FEE
    assert token.balanceOf(inbox.VAULT()) == FEE


def test_sender_never_holds_the_token_and_approves_nobody(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """The token goes from the caller straight to the Inbox, which then asks its own caller,
    the sender, for nothing"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    assert inbox.last().taken_from_caller == 0
    assert token.balanceOf(sender.address) == 0
    assert token.balanceOf(inbox.address) == 0
    assert token.allowance(sender.address, inbox.address) == 0


@pytest.mark.parametrize("left_behind", [1, FEE - 1, FEE, 3 * FEE])
def test_token_left_in_the_inbox_by_someone_changes_nothing_for_the_caller(
    sender, block_view, token, inbox, committer_on_chain, caller, left_behind
):
    """The Inbox spends what it holds first: the caller still pays the costs named, no less,
    and what was there stays there"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    token.mint(inbox.address, left_behind)

    with boa.env.prank(caller):
        _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(caller) == HELD - FEE
    assert token.balanceOf(inbox.VAULT()) == FEE
    assert token.balanceOf(inbox.address) == left_behind
    assert token.balanceOf(sender.address) == 0


def test_only_the_callers_own_token_is_spent(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """Another holder's approval of the sender is of no use to a caller"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    stranger = boa.env.generate_address()

    with boa.env.prank(stranger):
        with boa.reverts():
            _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(caller) == HELD
    assert inbox.count() == 0


def test_caller_who_has_not_approved_the_sender_sends_nothing(
    sender, block_view, token, inbox, committer_on_chain
):
    block_view.set_block(BLOCK, BLOCK_HASH)
    holder = boa.env.generate_address()
    token.mint(holder, HELD)

    with boa.env.prank(holder):
        with boa.reverts():
            _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(holder) == HELD
    assert inbox.count() == 0


def test_caller_short_of_the_token_sends_nothing(
    sender, block_view, token, inbox, committer_on_chain
):
    block_view.set_block(BLOCK, BLOCK_HASH)
    holder = boa.env.generate_address()
    token.mint(holder, FEE - 1)
    with boa.env.prank(holder):
        token.approve(sender.address, 2**256 - 1)

        with boa.reverts():
            _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(holder) == FEE - 1
    assert inbox.count() == 0


def test_token_that_answers_false_is_not_taken_as_paid(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    block_view.set_block(BLOCK, BLOCK_HASH)
    token.set_fails(True)

    with boa.env.prank(caller):
        with boa.reverts("Fee not paid"):
            _send(sender, inbox, committer_on_chain)

    assert inbox.count() == 0


def test_token_that_answers_nothing_pays_as_well(sender, block_view, committer_on_chain):
    """Older tokens return nothing from transferFrom; one that fails reverts"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    silent = boa.load(MOCKS + "MockSilentFeeToken.vy")
    inbox = boa.load(MOCKS + "MockTokenInbox.vy", silent.address)
    holder = boa.env.generate_address()
    silent.mint(holder, HELD)

    with boa.env.prank(holder):
        silent.approve(sender.address, FEE)
        _send(sender, inbox, committer_on_chain)

    assert silent.balanceOf(holder) == HELD - FEE
    assert silent.balanceOf(inbox.VAULT()) == FEE
    assert inbox.count() == 1


@pytest.mark.parametrize("decimals", [6, 17, 19])
def test_chain_whose_fee_token_is_not_of_18_decimals_is_refused(
    sender, block_view, token, inbox, committer_on_chain, caller, decimals
):
    """The chain counts its fees in 18 decimals whatever the token's, so an amount of such a
    token would not be the costs named"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    inbox.set_decimals(decimals)

    with boa.env.prank(caller):
        with boa.reverts("Fee token is not of 18 decimals"):
            _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(caller) == HELD
    assert inbox.count() == 0


def test_ether_is_not_taken(sender, block_view, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)
    boa.env.set_balance(caller, 10**18)

    with boa.env.prank(caller):
        with boa.reverts():
            _send(sender, inbox, committer_on_chain, value=1)

    assert boa.env.get_balance(caller) == 10**18
    assert inbox.count() == 0


def test_costs_too_large_to_add_up_revert(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """Refused by the sender's own sum, before the token is asked for a wrapped amount"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    token.set_fails(True)

    with boa.env.prank(caller):
        for costs in ((1, 2**255, 2), (2**256 - 1, 1, 1)):
            with pytest.raises(boa.BoaError) as refused:
                sender.send(inbox.address, committer_on_chain, BLOCK, *costs)
            assert "Fee not paid" not in str(refused.value)

    assert inbox.count() == 0


def test_ticket_with_nothing_bid_takes_nothing(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """Such a ticket waits on the chain for whoever redeems it"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        sender.send(inbox.address, committer_on_chain, BLOCK, 0, 0, 0)

    assert inbox.last().token_total_fee_amount == 0
    assert token.balanceOf(caller) == HELD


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
            SUBMISSION_COST,
            GAS_LIMIT,
            GAS_PRICE,
            refund,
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


def test_block_the_view_refuses_is_not_sent(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """Too recent to be past a reorg, or out of Ethereum's history"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts("Block is too recent or too old"):
            _send(sender, inbox, committer_on_chain, block=BLOCK + 1)

    assert inbox.count() == 0
    assert token.balanceOf(caller) == HELD


def test_empty_hash_is_not_sent(sender, block_view, token, inbox, committer_on_chain, caller):
    block_view.set_block(BLOCK, EMPTY_HASH)

    with boa.env.prank(caller):
        with boa.reverts("Empty block hash"):
            _send(sender, inbox, committer_on_chain)

    assert inbox.count() == 0
    assert token.balanceOf(caller) == HELD


def test_inbox_that_refuses_the_ticket_reverts_the_send(
    sender, block_view, token, inbox, committer_on_chain, caller
):
    """The token that had gone to the Inbox goes back with the revert"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    inbox.set_refuses(True)

    with boa.env.prank(caller):
        with boa.reverts("InsufficientValue"):
            _send(sender, inbox, committer_on_chain)

    assert token.balanceOf(caller) == HELD
    assert token.balanceOf(inbox.address) == 0


def test_address_without_code_is_no_inbox(sender, block_view, token, committer_on_chain, caller):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(caller):
        with boa.reverts():
            sender.send(
                boa.env.generate_address(),
                committer_on_chain,
                BLOCK,
                SUBMISSION_COST,
                GAS_LIMIT,
                GAS_PRICE,
            )

    assert token.balanceOf(caller) == HELD


def test_one_sender_serves_any_number_of_chains(sender, block_view, inbox, caller):
    """It holds no list of chains: the caller names the Inbox and the committer each time, and
    pays each chain in its own token"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    other_token = boa.load(MOCKS + "MockFeeToken.vy")
    other_inbox = boa.load(MOCKS + "MockTokenInbox.vy", other_token.address)
    other_token.mint(caller, HELD)
    first, second = boa.env.generate_address(), boa.env.generate_address()

    with boa.env.prank(caller):
        other_token.approve(sender.address, FEE)
        _send(sender, inbox, first)
        _send(sender, other_inbox, second)

    assert (inbox.last().to, other_inbox.last().to) == (first, second)
    assert inbox.last().data == other_inbox.last().data
    assert other_token.balanceOf(caller) == HELD - FEE


def test_ticket_run_as_the_senders_alias_commits_the_block(
    sender, committer, block_oracle, block_view, inbox, caller, alias_of
):
    """The two halves joined by hand: the call the Inbox was given, made on the chain by the
    caller its bridge runs this sender's tickets as"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    with boa.env.prank(caller):
        _send(sender, inbox, committer.address)
    ticket = inbox.last()

    assert committer.ALIASED_SENDER() == alias_of(ticket.caller)
    boa.env.raw_call(to_address=ticket.to, sender=alias_of(ticket.caller), data=ticket.data)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_block_view_is_readable_and_required(sender, block_view):
    assert sender.BLOCK_VIEW() == block_view.address

    with boa.reverts("Invalid block view"):
        boa.load("contracts/native/ArbitrumTokenBlockSender.vy", EMPTY_ADDRESS)
