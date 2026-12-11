"""Test for ArbitrumTokenBlockSender on a fork of Ethereum, through Plume's real Inbox, paid in
Plume's real fee token and reading the deployed MainnetBlockView: what the Inbox and the Bridge
record is what the chain will run, and every hash sent is compared with Ethereum's.

A fork under boa has no hashes for the last 256 blocks, so the blocks sent here are older: those
the MainnetBlockView reads from Ethereum's history contract."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak
from web3 import Web3

# A retryable ticket, among the kinds of message an Inbox passes to its Bridge
RETRYABLE = 9
COMMIT = keccak(b"commit(uint256,bytes32)")[:4]
ARB_SYS = "0x0000000000000000000000000000000000000064"
ALIAS_ABI = [
    {
        "name": "mapL1SenderContractAddressToL2Alias",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [{"name": "sender", "type": "address"}, {"name": "unused", "type": "address"}],
        "outputs": [{"name": "", "type": "address"}],
    }
]
GAS_LIMIT = 150_000
GAS_PRICE = 2_000 * 10**9


@pytest.fixture()
def committer_on_chain():
    """Where the ticket is addressed: an address only, on this side"""
    return Web3.to_checksum_address("0x" + "c4" * 20)


@pytest.fixture()
def balances(on_ethereum, token, chain, sender):
    """What the fee token's holders in a send hold, read on the fork of Ethereum"""

    def read(caller):
        with on_ethereum():
            return {
                "caller": token.balanceOf(caller),
                "inbox": token.balanceOf(chain["inbox"]),
                "bridge": token.balanceOf(chain["bridge"]),
                "sender": token.balanceOf(sender.address),
            }

    return read


def test_inbox_names_the_bridge_and_the_bridge_the_fee_token(on_ethereum, chain, inbox, bridge):
    with on_ethereum():
        assert inbox.bridge() == chain["bridge"]
        assert bridge.nativeToken() == chain["token"]


def test_fee_token_has_the_18_decimals_the_sender_asks_for(on_ethereum, bridge, token):
    with on_ethereum():
        assert bridge.nativeTokenDecimals() == 18
        assert token.decimals() == 18


def test_a_chain_paid_in_a_token_asks_nothing_for_keeping_a_ticket(on_ethereum, inbox):
    """If this changes the keeper's quote of the Inbox covers it: the sender takes the cost named"""
    with on_ethereum():
        assert inbox.calculateRetryableSubmissionFee(68, 10**9) == 0


@pytest.mark.parametrize("depth", [300, 8000])
def test_ticket_carries_ethereums_hash_as_a_commit_to_the_committer(
    send, ethereum_head, ethereum_block, committer_on_chain, depth
):
    block = ethereum_head - depth
    block_hash = bytes(ethereum_block(block)["hash"])

    ticket = send(committer_on_chain, block)

    assert ticket["to"] == committer_on_chain
    assert ticket["data"] == COMMIT + encode(["uint256", "bytes32"], [block, block_hash])
    assert ticket["data_length"] == 68
    assert (ticket["sent"].block_number, ticket["sent"].block_hash) == (block, block_hash)
    assert ticket["sent"].ticket == ticket["number"]


def test_chain_will_run_the_ticket_as_the_senders_alias(
    send, sender, chain, alias_of, ethereum_head, committer_on_chain
):
    ticket = send(committer_on_chain, ethereum_head - 300)

    assert ticket["kind"] == RETRYABLE
    assert ticket["bridge_inbox"] == chain["inbox"]
    assert ticket["runs_as"] == alias_of(sender.address)


def test_alias_is_the_one_the_chain_itself_computes(sender, chain, alias_of):
    """Asked of the chain's own ArbSys, on the live chain: a fork cannot run it"""
    arb_sys = Web3(Web3.HTTPProvider(chain["rpc"])).eth.contract(address=ARB_SYS, abi=ALIAS_ABI)

    answer = arb_sys.functions.mapL1SenderContractAddressToL2Alias(
        sender.address, sender.address
    ).call()

    assert answer == alias_of(sender.address)


def test_ticket_is_paid_in_the_token_with_exactly_the_costs_named(
    send, holder, balances, ethereum_head, committer_on_chain
):
    """The chain mints the ticket what was paid: more than the costs would stay with the
    sender's alias there"""
    caller = holder()
    before = balances(caller)

    ticket = send(committer_on_chain, ethereum_head - 300, gas_limit=123_456, by=caller)

    after = balances(caller)
    fee = ticket["cost"] + 123_456 * GAS_PRICE
    assert ticket["value"] == fee
    assert ticket["call_value"] == 0
    assert (ticket["gas_limit"], ticket["gas_price"]) == (123_456, GAS_PRICE)
    assert ticket["max_submission_cost"] == ticket["cost"]
    assert before["caller"] - after["caller"] == fee
    assert after["bridge"] - before["bridge"] == fee


def test_sender_never_holds_the_token_and_approves_nobody(
    send, on_ethereum, token, sender, chain, holder, balances, ethereum_head, committer_on_chain
):
    """The token goes from the caller straight to the Inbox, which spends what it holds before
    it asks its own caller, the sender, for more"""
    caller = holder()
    before = balances(caller)

    send(committer_on_chain, ethereum_head - 300, by=caller)

    after = balances(caller)
    assert (after["sender"], after["inbox"]) == (0, before["inbox"])
    with on_ethereum():
        assert token.allowance(sender.address, chain["inbox"]) == 0
        assert token.allowance(caller, sender.address) == 0


def test_cost_named_for_keeping_the_ticket_is_paid_and_reaches_it(
    send, holder, balances, ethereum_head, committer_on_chain
):
    """Plume asks nothing for it today, so a cost is named here that it does not ask for"""
    caller = holder()
    before = balances(caller)

    ticket = send(committer_on_chain, ethereum_head - 300, by=caller, cost=10**15)

    after = balances(caller)
    assert ticket["max_submission_cost"] == 10**15
    assert ticket["call_value"] == 0
    assert ticket["value"] == 10**15 + GAS_LIMIT * GAS_PRICE
    assert before["caller"] - after["caller"] == 10**15 + GAS_LIMIT * GAS_PRICE


def test_what_is_left_over_is_refunded_to_the_caller(send, ethereum_head, committer_on_chain):
    ticket = send(committer_on_chain, ethereum_head - 300)

    assert ticket["refunds"] == [ticket["caller"], ticket["caller"]]


@pytest.mark.parametrize("left_behind", [1, 10**18])
def test_token_left_in_the_inbox_by_someone_changes_nothing_for_the_caller(
    send,
    on_ethereum,
    token,
    chain,
    holder,
    balances,
    ethereum_head,
    committer_on_chain,
    left_behind,
):
    """The Inbox spends what it holds first: the caller still pays the costs named, and what
    was there stays there"""
    careless, caller = holder(), holder()
    held_already = balances(caller)["inbox"]
    with on_ethereum():
        with boa.env.prank(careless):
            token.transfer(chain["inbox"], left_behind)
    before = balances(caller)

    ticket = send(committer_on_chain, ethereum_head - 300, by=caller)

    after = balances(caller)
    assert before["caller"] - after["caller"] == ticket["fee"]
    assert after["bridge"] - before["bridge"] == ticket["fee"]
    assert after["inbox"] == before["inbox"] == held_already + left_behind
    assert after["sender"] == 0


def test_caller_who_has_not_approved_the_sender_sends_nothing(
    send, holder, balances, ethereum_head, committer_on_chain
):
    caller = holder()
    before = balances(caller)

    with pytest.raises(boa.BoaError):
        send(committer_on_chain, ethereum_head - 300, by=caller, approve=False)

    assert balances(caller) == before


def test_caller_short_of_the_token_sends_nothing(
    send, holder, balances, ethereum_head, committer_on_chain
):
    caller = holder(GAS_LIMIT * GAS_PRICE - 1)
    before = balances(caller)

    with pytest.raises(boa.BoaError):
        send(committer_on_chain, ethereum_head - 300, by=caller)

    assert balances(caller) == before


def test_another_holders_approval_is_of_no_use_to_a_caller(
    send, on_ethereum, token, sender, holder, balances, ethereum_head, committer_on_chain
):
    rich, poor = holder(), holder(0)
    with on_ethereum():
        with boa.env.prank(rich):
            token.approve(sender.address, 2**256 - 1)
    before = balances(rich)

    with pytest.raises(boa.BoaError):
        send(committer_on_chain, ethereum_head - 300, by=poor, approve=False)

    assert balances(rich) == before


@pytest.mark.parametrize("depth", [64, 8192])
def test_block_too_recent_or_too_old_is_not_sent(send, ethereum_head, committer_on_chain, depth):
    with pytest.raises(Exception, match="Block is too recent or too old"):
        send(committer_on_chain, ethereum_head - depth)
