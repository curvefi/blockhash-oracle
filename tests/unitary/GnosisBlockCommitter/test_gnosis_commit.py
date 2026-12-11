"""Unit tests for GnosisBlockCommitter.commit against a mock of the bridge's end on Gnosis: a hash
is taken only inside a call of the bridge, for a message of the sender, from Ethereum."""

import boa
import pytest
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32
OTHER_HASH = b"\xbd" * 32

BLOCK = 26_601_500
BLOCK_HASH = keccak(b"block")


def _commits(bridge):
    """The oracle's logs of the last delivery: the bridge is what was called"""
    return [e for e in bridge.get_logs() if "CommitBlock" in str(e)]


def test_hash_sent_from_ethereum_over_the_bridge_is_committed(committer, block_oracle, deliver):
    deliver(BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.last_confirmed_block_number() == BLOCK


def test_commit_answers_with_the_block_it_voted_for(committer, bridge, sender):
    bridge.set_message(sender.address, (1).to_bytes(32, "big"))

    with boa.env.prank(bridge.address):
        assert committer.commit(BLOCK, BLOCK_HASH) == (BLOCK, BLOCK_HASH)


def test_nobody_calls_it_but_the_bridge(committer, block_oracle, bridge, sender, dev_deployer):
    """Not a stranger, not the oracle's owner, not the sender's own address on this chain"""
    for caller in (boa.env.generate_address(), dev_deployer, sender.address, committer.address):
        with boa.env.prank(caller):
            with boa.reverts("Not the bridge"):
                committer.commit(BLOCK, BLOCK_HASH)

    assert block_oracle.last_confirmed_block_number() == 0


def test_message_of_another_sender_is_refused(committer, block_oracle, deliver, dev_deployer):
    """Anyone on Ethereum can have the bridge call this contract; it says who did"""
    for message_sender in (boa.env.generate_address(), dev_deployer, committer.address):
        with boa.reverts("Not the sender on Ethereum"):
            deliver(BLOCK, BLOCK_HASH, message_sender=message_sender)

    assert block_oracle.last_confirmed_block_number() == 0


@pytest.mark.parametrize("chain_id", [100, 0, 2, 2**255])
def test_message_from_another_chain_is_refused(committer, block_oracle, deliver, chain_id):
    """A contract at the sender's address on another chain the bridge serves is not the sender"""
    with boa.reverts("Not from Ethereum"):
        deliver(BLOCK, BLOCK_HASH, chain_id=chain_id.to_bytes(32, "big"))

    assert block_oracle.last_confirmed_block_number() == 0


def test_empty_hash_is_refused(committer, block_oracle, deliver):
    """The sender never sends one; here it would pass for a block already held, the oracle's
    answer for an unknown block being empty too"""
    with boa.reverts("Empty block hash"):
        deliver(BLOCK, EMPTY_HASH)

    assert block_oracle.committer_votes(committer.address, BLOCK) == EMPTY_HASH


def test_what_the_sender_passes_is_what_the_committer_takes(
    sender, committer, block_oracle, block_view, foreign_bridge, bridge
):
    """The two halves joined by hand: the message the bridge took on Ethereum, delivered on Gnosis"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    sender.send(committer.address, BLOCK)
    message = foreign_bridge.last()
    assert (message.target, message.caller) == (committer.address, sender.address)

    bridge.deliver(message.target, message.data, message.caller, (1).to_bytes(32, "big"))

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_committing_a_block_twice_is_a_noop(committer, block_oracle, bridge, deliver):
    deliver(BLOCK, BLOCK_HASH)
    assert len(_commits(bridge)) == 1

    deliver(BLOCK, BLOCK_HASH)

    assert _commits(bridge) == []
    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_above_threshold_one_a_commit_is_one_vote_and_a_repeat_adds_nothing(
    committer, block_oracle, bridge, deliver, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    deliver(BLOCK, BLOCK_HASH)
    assert len(_commits(bridge)) == 1

    deliver(BLOCK, BLOCK_HASH)

    assert _commits(bridge) == []
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("native_first", [True, False])
def test_among_three_committers_at_threshold_two_the_chain_and_the_rail_confirm(
    committer, block_oracle, deliver, dev_deployer, native_first
):
    """The layout it is meant for on Gnosis: the Chainlink relay, the emergency Safe and this
    committer, any two agree"""
    chainlink_relay, safe = boa.env.generate_address(), boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        for other in (chainlink_relay, safe):
            block_oracle.add_committer(other)
        block_oracle.set_threshold(2)

    def chain_votes():
        deliver(BLOCK, BLOCK_HASH)

    def rail_votes():
        with boa.env.prank(chainlink_relay):
            block_oracle.commit_block(BLOCK, BLOCK_HASH)

    first, second = (chain_votes, rail_votes) if native_first else (rail_votes, chain_votes)
    first()
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH

    second()

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.commitment_count(BLOCK, BLOCK_HASH) == 2


def test_a_rail_voting_another_hash_is_not_joined_by_the_chain(
    committer, block_oracle, deliver, dev_deployer
):
    rail = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(rail, True)
    with boa.env.prank(rail):
        block_oracle.commit_block(BLOCK, OTHER_HASH)

    deliver(BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH


def test_block_the_oracle_holds_another_hash_for_reverts(
    committer, block_oracle, deliver, dev_deployer
):
    """The bridge records such a message as failed and does not run it again"""
    other_committer = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(other_committer)
    with boa.env.prank(other_committer):
        block_oracle.commit_block(BLOCK, OTHER_HASH)

    with boa.reverts("Already applied"):
        deliver(BLOCK, BLOCK_HASH)


def test_commit_reverts_until_the_oracle_lists_the_committer(
    committer, block_oracle, deliver, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.remove_committer(committer.address)

    with boa.reverts("Not authorized"):
        deliver(BLOCK, BLOCK_HASH)


def test_addresses_are_readable(committer, block_oracle, bridge, sender):
    assert committer.BLOCK_ORACLE() == block_oracle.address
    assert committer.BRIDGE() == bridge.address
    assert committer.SENDER() == sender.address


@pytest.mark.parametrize("missing", ["Invalid block oracle", "Invalid bridge", "Invalid sender"])
def test_every_address_is_required(block_oracle, bridge, sender, missing):
    addresses = {
        "Invalid block oracle": block_oracle.address,
        "Invalid bridge": bridge.address,
        "Invalid sender": sender.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/GnosisBlockCommitter.vy", *addresses.values())
