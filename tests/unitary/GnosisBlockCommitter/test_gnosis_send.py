"""Unit tests for GnosisBlockSender.send against a mock MainnetBlockView and a mock bridge."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32

BLOCK = 26_601_500
BLOCK_HASH = keccak(b"block")
MIN_GAS_LIMIT = 300_000


@pytest.fixture()
def committer_on_gnosis():
    """Where the message is addressed: a committer on Gnosis, an address only here"""
    return boa.env.generate_address()


def test_block_is_passed_to_the_bridge_as_a_commit_to_the_committer(
    sender, block_view, foreign_bridge, committer_on_gnosis
):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(boa.env.generate_address()):
        message_id = sender.send(committer_on_gnosis, BLOCK)

    last = foreign_bridge.last()
    assert message_id == (1001).to_bytes(32, "big")
    assert last.caller == sender.address
    assert last.target == committer_on_gnosis
    assert last.data == keccak(b"commit(uint256,bytes32)")[:4] + encode(
        ["uint256", "bytes32"], [BLOCK, BLOCK_HASH]
    )
    assert last.gas == MIN_GAS_LIMIT


@pytest.mark.parametrize("gas_limit", [MIN_GAS_LIMIT, MIN_GAS_LIMIT + 1, 2_000_000])
def test_gas_named_by_the_caller_reaches_the_bridge(
    sender, block_view, foreign_bridge, committer_on_gnosis, gas_limit
):
    block_view.set_block(BLOCK, BLOCK_HASH)

    sender.send(committer_on_gnosis, BLOCK, gas_limit)

    assert foreign_bridge.last().gas == gas_limit


@pytest.mark.parametrize("gas_limit", [MIN_GAS_LIMIT - 1, 21_000, 0])
def test_gas_under_the_floor_is_refused(
    sender, block_view, foreign_bridge, committer_on_gnosis, gas_limit
):
    """The bridge runs a message once: with too little gas the commit fails there for good, and
    anyone could send such a message for the round's block ahead of the keeper"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.reverts("Gas limit too low"):
        sender.send(committer_on_gnosis, BLOCK, gas_limit)

    assert foreign_bridge.count() == 0


def test_send_logs_what_was_sent(sender, block_view, foreign_bridge, committer_on_gnosis):
    block_view.set_block(BLOCK, BLOCK_HASH)

    sender.send(committer_on_gnosis, BLOCK)

    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]
    assert (log.committer, log.block_number) == (committer_on_gnosis, BLOCK)
    assert (log.block_hash, log.message_id) == (BLOCK_HASH, (1001).to_bytes(32, "big"))


def test_block_number_zero_sends_the_newest_block_the_view_gives(
    sender, block_view, foreign_bridge, committer_on_gnosis
):
    """The number sent is the one the view answered for, not the one asked"""
    block_view.set_block(BLOCK - 10, keccak(b"older"))
    block_view.set_block(BLOCK, BLOCK_HASH)

    sender.send(committer_on_gnosis, 0)
    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]

    assert foreign_bridge.last().data[4:] == encode(["uint256", "bytes32"], [BLOCK, BLOCK_HASH])
    assert log.block_number == BLOCK


def test_block_the_view_refuses_is_not_sent(
    sender, block_view, foreign_bridge, committer_on_gnosis
):
    """Too recent to be past a reorg, or out of Ethereum's history"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.reverts("Block is too recent or too old"):
        sender.send(committer_on_gnosis, BLOCK + 1)

    assert foreign_bridge.count() == 0


def test_empty_hash_is_not_sent(sender, block_view, foreign_bridge, committer_on_gnosis):
    block_view.set_block(BLOCK, EMPTY_HASH)

    with boa.reverts("Empty block hash"):
        sender.send(committer_on_gnosis, BLOCK)

    assert foreign_bridge.count() == 0


def test_bridge_that_refuses_the_message_reverts_the_send(
    sender, block_view, foreign_bridge, committer_on_gnosis
):
    """The bridge has a ceiling of its own for a message's gas"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    foreign_bridge.set_refuses(True)

    with boa.reverts("Gas limit over the bridge's"):
        sender.send(committer_on_gnosis, BLOCK, 5_000_000)


def test_send_takes_no_ether(sender, block_view, committer_on_gnosis):
    """The bridge charges nothing, so there is nothing to forward and nothing to strand"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    caller = boa.env.generate_address()
    boa.env.set_balance(caller, 10**18)

    with boa.env.prank(caller):
        with boa.reverts():
            sender.send(committer_on_gnosis, BLOCK, value=1)

    assert boa.env.get_balance(sender.address) == 0


def test_addresses_and_floor_are_readable(sender, block_view, foreign_bridge):
    assert sender.BLOCK_VIEW() == block_view.address
    assert sender.BRIDGE() == foreign_bridge.address
    assert sender.MIN_GAS_LIMIT() == MIN_GAS_LIMIT


@pytest.mark.parametrize("missing", ["Invalid block view", "Invalid bridge"])
def test_every_address_is_required(block_view, foreign_bridge, missing):
    addresses = {
        "Invalid block view": block_view.address,
        "Invalid bridge": foreign_bridge.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/GnosisBlockSender.vy", *addresses.values())
