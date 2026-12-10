"""Test for ArbitrumBlockSender on a fork of Ethereum, through the real Inbox of each Arbitrum chain
and reading the deployed MainnetBlockView: what the Inbox and the Bridge record is what the chain
will run, and every hash sent is compared with Ethereum's.

A fork under boa has no hashes for the last 256 blocks, so the blocks sent here are older: those
the MainnetBlockView reads from Ethereum's history contract."""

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


@pytest.fixture()
def committer_on_chain():
    """Where the ticket is addressed: an address only, on this side"""
    return Web3.to_checksum_address("0x" + "c4" * 20)


def test_inbox_belongs_to_the_bridge_named_for_the_chain(on_ethereum, chain, inbox):
    with on_ethereum():
        assert inbox.bridge() == chain["bridge"]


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


def test_value_and_bids_reach_the_ticket_and_the_caller_is_refunded(
    send, ethereum_head, committer_on_chain
):
    ticket = send(committer_on_chain, ethereum_head - 300, gas_limit=123_456)

    assert ticket["value"] == ticket["cost"] + 123_456 * 10**8
    assert ticket["call_value"] == 0
    assert (ticket["gas_limit"], ticket["gas_price"]) == (123_456, 10**8)
    assert ticket["max_submission_cost"] == ticket["cost"]
    assert ticket["refunds"] == [ticket["caller"], ticket["caller"]]


@pytest.mark.parametrize("extra_value", [1, -1])
def test_value_that_is_not_exactly_the_costs_named_is_refused(
    send, ethereum_head, committer_on_chain, extra_value
):
    """More would stay with the sender's alias on the chain, less the Inbox would refuse"""
    with pytest.raises(Exception, match="Value is not the costs named"):
        send(committer_on_chain, ethereum_head - 300, extra_value=extra_value)


@pytest.mark.parametrize("depth", [64, 8192])
def test_block_too_recent_or_too_old_is_not_sent(send, ethereum_head, committer_on_chain, depth):
    with pytest.raises(Exception, match="Block is too recent or too old"):
        send(committer_on_chain, ethereum_head - depth)
