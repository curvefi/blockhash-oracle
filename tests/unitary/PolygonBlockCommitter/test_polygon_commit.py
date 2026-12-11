"""Unit tests for PolygonBlockCommitter.processMessageFromRoot against a mock of FxChild: a hash is
taken only in a call of FxChild, for a message of the sender on Ethereum."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32
OTHER_HASH = b"\xbd" * 32

BLOCK = 26_607_500
BLOCK_HASH = keccak(b"block")
STATE_ID = 3_224_855
DATA = encode(["uint256", "bytes32"], [BLOCK, BLOCK_HASH])


def _commits(fx_child):
    """The oracle's logs of the last delivery: FxChild is what was called"""
    return [e for e in fx_child.get_logs() if "CommitBlock" in str(e)]


def test_hash_sent_from_ethereum_over_the_state_sync_is_committed(committer, block_oracle, deliver):
    deliver(BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.last_confirmed_block_number() == BLOCK


def test_nobody_calls_it_but_fx_child(committer, block_oracle, sender, dev_deployer):
    """Not a stranger, not the oracle's owner, not the sender's own address on this chain, and
    not Polygon's StateReceiver itself, which only ever calls FxChild"""
    state_receiver = "0x0000000000000000000000000000000000001001"
    callers = (boa.env.generate_address(), dev_deployer, sender.address, state_receiver)
    for caller in (*callers, committer.address):
        with boa.env.prank(caller):
            with boa.reverts("Not FxChild"):
                committer.processMessageFromRoot(STATE_ID, sender.address, DATA)

    assert block_oracle.last_confirmed_block_number() == 0


def test_message_of_another_sender_is_refused(committer, block_oracle, deliver, dev_deployer):
    """Anyone on Ethereum can have FxChild call this contract; FxChild says who did"""
    for root_sender in (boa.env.generate_address(), dev_deployer, committer.address, EMPTY_ADDRESS):
        with boa.reverts("Not the sender on Ethereum"):
            deliver(BLOCK, BLOCK_HASH, root_sender=root_sender)

    assert block_oracle.last_confirmed_block_number() == 0


def test_empty_hash_is_refused(committer, block_oracle, deliver):
    """The sender never sends one; here it would pass for a block already held, the oracle's
    answer for an unknown block being empty too"""
    with boa.reverts("Empty block hash"):
        deliver(BLOCK, EMPTY_HASH)

    assert block_oracle.committer_votes(committer.address, BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("data", [b"", DATA[:32], DATA[:63], DATA + b"\x00", DATA + DATA])
def test_data_that_is_not_a_number_and_a_hash_is_refused(committer, block_oracle, deliver, data):
    with boa.reverts():
        deliver(BLOCK, BLOCK_HASH, data=data)

    assert block_oracle.committer_votes(committer.address, BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("state_id", [0, 1, 2**256 - 1])
def test_the_state_syncs_id_changes_nothing(committer, block_oracle, fx_child, sender, state_id):
    fx_child.deliver(committer.address, state_id, sender.address, DATA)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_what_the_sender_passes_is_what_the_committer_takes(
    sender, committer, block_oracle, block_view, fx_root, fx_child
):
    """The two halves joined by hand: the message FxRoot took on Ethereum, handed over by FxChild"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    state_id = sender.send(committer.address, BLOCK)
    message = fx_root.last()
    assert (message.receiver, message.caller) == (committer.address, sender.address)

    fx_child.deliver(message.receiver, state_id, message.caller, message.data)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_committing_a_block_twice_is_a_noop(committer, block_oracle, fx_child, deliver):
    deliver(BLOCK, BLOCK_HASH)
    assert len(_commits(fx_child)) == 1

    deliver(BLOCK, BLOCK_HASH)

    assert _commits(fx_child) == []
    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_above_threshold_one_a_commit_is_one_vote_and_a_repeat_adds_nothing(
    committer, block_oracle, fx_child, deliver, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    deliver(BLOCK, BLOCK_HASH)
    assert len(_commits(fx_child)) == 1

    deliver(BLOCK, BLOCK_HASH)

    assert _commits(fx_child) == []
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("native_first", [True, False])
def test_among_four_committers_at_threshold_two_the_chain_and_a_rail_confirm(
    committer, block_oracle, deliver, dev_deployer, native_first
):
    """The layout it is meant for on Polygon: the two relays, the emergency Safe and this
    committer, any two agree"""
    rails = [boa.env.generate_address() for _ in range(3)]
    with boa.env.prank(dev_deployer):
        for other in rails:
            block_oracle.add_committer(other)
        block_oracle.set_threshold(2)

    def chain_votes():
        deliver(BLOCK, BLOCK_HASH)

    def rail_votes():
        with boa.env.prank(rails[0]):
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
    """Polygon keeps such a message as failed; run again it fails the same way"""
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


def test_addresses_are_readable(committer, block_oracle, fx_child, sender):
    assert committer.BLOCK_ORACLE() == block_oracle.address
    assert committer.FX_CHILD() == fx_child.address
    assert committer.SENDER() == sender.address


@pytest.mark.parametrize("missing", ["Invalid block oracle", "Invalid FxChild", "Invalid sender"])
def test_every_address_is_required(block_oracle, fx_child, sender, missing):
    addresses = {
        "Invalid block oracle": block_oracle.address,
        "Invalid FxChild": fx_child.address,
        "Invalid sender": sender.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/PolygonBlockCommitter.vy", *addresses.values())
