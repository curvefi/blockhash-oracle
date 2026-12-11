"""Unit tests for ArbitrumBlockCommitter.commit: the bridge is the address a ticket of the sender
runs from, and nothing else."""

import boa
import pytest
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32
OTHER_HASH = b"\xbd" * 32

BLOCK = 26_601_500
BLOCK_HASH = keccak(b"block")


def _commits(committer):
    return [e for e in committer.get_logs() if "CommitBlock" in str(e)]


def test_hash_from_the_sender_on_ethereum_is_committed(committer, block_oracle, bridge):
    with boa.env.prank(bridge):
        assert committer.commit(BLOCK, BLOCK_HASH) == (BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.last_confirmed_block_number() == BLOCK


def test_nobody_else_commits(committer, block_oracle, sender, dev_deployer):
    """Not a stranger, not the oracle's owner, and not the sender's own address: on the chain that
    address is anyone's to hold, only its alias is the bridge's"""
    for caller in (boa.env.generate_address(), dev_deployer, sender.address, committer.address):
        with boa.env.prank(caller):
            with boa.reverts("Not the sender on Ethereum"):
                committer.commit(BLOCK, BLOCK_HASH)

    assert block_oracle.last_confirmed_block_number() == 0


@pytest.mark.parametrize(
    "sender_address, alias",
    [
        (
            "0x94630a56519c00Be339BBd8BD26f342Bf4bd7eE0",
            "0xA5740a56519C00BE339bbd8bD26f342BF4Bd8Ff1",
        ),
        (
            "0xFFfFfFffFFfffFFfFFfFFFFFffFFFffffFfFFFfF",
            "0x1111000000000000000000000000000000001110",
        ),
        (
            "0xeeeeFFFFffffFFFFffffFFFFffffFFFFffffeEEf",
            "0x0000000000000000000000000000000000000000",
        ),
        (
            "0x0000000000000000000000000000000000000001",
            "0x1111000000000000000000000000000000001112",
        ),
    ],
    ids=["curve's broadcaster", "the last address", "a sum of exactly zero", "the first address"],
)
def test_alias_is_the_senders_address_plus_the_offset_wrapping_around(
    block_oracle, sender_address, alias
):
    """As the chain itself computes it, past the end of the address range too"""
    committer = boa.load(
        "contracts/native/ArbitrumBlockCommitter.vy", block_oracle.address, sender_address
    )

    assert committer.SENDER().lower() == sender_address.lower()
    assert committer.ALIASED_SENDER().lower() == alias.lower()


def test_committing_a_block_twice_is_a_noop(committer, block_oracle, bridge):
    with boa.env.prank(bridge):
        committer.commit(BLOCK, BLOCK_HASH)
        assert len(_commits(committer)) == 1

        assert committer.commit(BLOCK, BLOCK_HASH) == (BLOCK, BLOCK_HASH)

    assert _commits(committer) == []
    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_above_threshold_one_a_commit_is_one_vote_and_a_repeat_adds_nothing(
    committer, block_oracle, bridge, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    with boa.env.prank(bridge):
        committer.commit(BLOCK, BLOCK_HASH)
        assert len(_commits(committer)) == 1

        committer.commit(BLOCK, BLOCK_HASH)

    assert _commits(committer) == []
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("native_first", [True, False])
def test_among_four_committers_at_threshold_two_the_chain_and_one_rail_confirm(
    committer, block_oracle, bridge, dev_deployer, native_first
):
    """The layout it would be deployed in: two relays, the emergency Safe and this committer, any two agree"""
    lz_relay, chainlink_relay, safe = (boa.env.generate_address() for _ in range(3))
    with boa.env.prank(dev_deployer):
        for other in (lz_relay, chainlink_relay, safe):
            block_oracle.add_committer(other)
        block_oracle.set_threshold(2)

    def chain_votes():
        with boa.env.prank(bridge):
            committer.commit(BLOCK, BLOCK_HASH)

    def rail_votes():
        with boa.env.prank(lz_relay):
            block_oracle.commit_block(BLOCK, BLOCK_HASH)

    first, second = (chain_votes, rail_votes) if native_first else (rail_votes, chain_votes)
    first()
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH

    second()

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.commitment_count(BLOCK, BLOCK_HASH) == 2


def test_a_rail_voting_another_hash_is_not_joined_by_the_chain(
    committer, block_oracle, bridge, dev_deployer
):
    rail = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(rail, True)
    with boa.env.prank(rail):
        block_oracle.commit_block(BLOCK, OTHER_HASH)

    with boa.env.prank(bridge):
        committer.commit(BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH


def test_block_the_oracle_holds_another_hash_for_reverts(
    committer, block_oracle, bridge, dev_deployer
):
    """The ticket stays redeemable and would fail the same way again: the oracle does not change a block"""
    other_committer = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(other_committer)
    with boa.env.prank(other_committer):
        block_oracle.commit_block(BLOCK, OTHER_HASH)

    with boa.env.prank(bridge):
        with boa.reverts("Already applied"):
            committer.commit(BLOCK, BLOCK_HASH)


def test_empty_hash_is_refused(committer, block_oracle, bridge):
    """The sender never sends one; here it would pass for a block already held, the oracle's
    answer for an unknown block being empty too"""
    with boa.env.prank(bridge):
        with boa.reverts("Empty block hash"):
            committer.commit(BLOCK, EMPTY_HASH)

    assert block_oracle.committer_votes(committer.address, BLOCK) == EMPTY_HASH


def test_commit_reverts_until_the_oracle_lists_the_committer(
    committer, block_oracle, bridge, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.remove_committer(committer.address)

    with boa.env.prank(bridge):
        with boa.reverts("Not authorized"):
            committer.commit(BLOCK, BLOCK_HASH)


def test_what_the_sender_sends_is_what_the_committer_takes(
    sender, committer, block_oracle, block_view, inbox, bridge
):
    """The two halves joined by hand: the ticket's call, run on the chain from the sender's alias"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    boa.env.set_balance(boa.env.eoa, 10**18)
    sender.send(
        inbox.address, committer.address, BLOCK, 1, 150_000, 10**8, value=1 + 150_000 * 10**8
    )
    ticket = inbox.last()
    assert ticket.to == committer.address

    boa.env.raw_call(to_address=ticket.to, sender=bridge, data=ticket.data)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_addresses_are_readable(committer, block_oracle, sender, bridge):
    assert committer.BLOCK_ORACLE() == block_oracle.address
    assert committer.SENDER() == sender.address
    assert committer.ALIASED_SENDER() == bridge


@pytest.mark.parametrize("missing", ["Invalid block oracle", "Invalid sender"])
def test_every_address_is_required(block_oracle, sender, missing):
    addresses = {
        "Invalid block oracle": block_oracle.address,
        "Invalid sender": sender.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/ArbitrumBlockCommitter.vy", *addresses.values())
