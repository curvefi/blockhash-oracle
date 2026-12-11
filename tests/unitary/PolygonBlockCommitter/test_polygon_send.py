"""Unit tests for PolygonBlockSender.send against a mock MainnetBlockView and a mock FxRoot."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32

BLOCK = 26_607_500
BLOCK_HASH = keccak(b"block")
# The mock numbers its messages from here
FIRST_STATE_ID = 1001


@pytest.fixture()
def committer_on_polygon():
    """Where the message is addressed: a committer on Polygon, an address only here"""
    return boa.env.generate_address()


def test_block_is_passed_to_fx_root_for_the_committer(
    sender, block_view, fx_root, committer_on_polygon
):
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.env.prank(boa.env.generate_address()):
        state_id = sender.send(committer_on_polygon, BLOCK)

    last = fx_root.last()
    assert state_id == FIRST_STATE_ID
    assert last.caller == sender.address
    assert last.receiver == committer_on_polygon
    assert last.data == encode(["uint256", "bytes32"], [BLOCK, BLOCK_HASH])


def test_each_send_answers_with_its_own_state_id(sender, block_view, fx_root, committer_on_polygon):
    """Read from the state sender after the message is in: the id of this message, not the last"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    stranger = boa.env.generate_address()

    first = sender.send(committer_on_polygon, BLOCK)
    with boa.env.prank(stranger):
        fx_root.sendMessageToChild(stranger, b"another contract's message")
    second = sender.send(committer_on_polygon, BLOCK)

    assert (first, second) == (FIRST_STATE_ID, FIRST_STATE_ID + 2)


def test_send_logs_what_was_sent(sender, block_view, fx_root, committer_on_polygon):
    block_view.set_block(BLOCK, BLOCK_HASH)

    sender.send(committer_on_polygon, BLOCK)

    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]
    assert (log.committer, log.block_number) == (committer_on_polygon, BLOCK)
    assert (log.block_hash, log.state_id) == (BLOCK_HASH, FIRST_STATE_ID)


def test_block_number_zero_sends_the_newest_block_the_view_gives(
    sender, block_view, fx_root, committer_on_polygon
):
    """The number sent is the one the view answered for, not the one asked"""
    block_view.set_block(BLOCK - 10, keccak(b"older"))
    block_view.set_block(BLOCK, BLOCK_HASH)

    sender.send(committer_on_polygon, 0)
    (log,) = [e for e in sender.get_logs() if "SendBlock" in str(e)]

    assert fx_root.last().data == encode(["uint256", "bytes32"], [BLOCK, BLOCK_HASH])
    assert log.block_number == BLOCK


def test_block_the_view_refuses_is_not_sent(sender, block_view, fx_root, committer_on_polygon):
    """Too recent to be past a reorg, or out of Ethereum's history"""
    block_view.set_block(BLOCK, BLOCK_HASH)

    with boa.reverts("Block is too recent or too old"):
        sender.send(committer_on_polygon, BLOCK + 1)

    assert fx_root.counter() == FIRST_STATE_ID - 1


def test_empty_hash_is_not_sent(sender, block_view, fx_root, committer_on_polygon):
    block_view.set_block(BLOCK, EMPTY_HASH)

    with boa.reverts("Empty block hash"):
        sender.send(committer_on_polygon, BLOCK)

    assert fx_root.counter() == FIRST_STATE_ID - 1


def test_fx_root_that_refuses_the_message_reverts_the_send(
    sender, block_view, fx_root, committer_on_polygon
):
    """As the state sender would refuse FxRoot, were it no longer the one registered for FxChild"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    fx_root.set_refuses(True)

    with boa.reverts("Invalid sender"):
        sender.send(committer_on_polygon, BLOCK)


def test_send_takes_no_ether(sender, block_view, committer_on_polygon):
    """The state sync charges nothing, so there is nothing to forward and nothing to strand"""
    block_view.set_block(BLOCK, BLOCK_HASH)
    caller = boa.env.generate_address()
    boa.env.set_balance(caller, 10**18)

    with boa.env.prank(caller):
        with boa.reverts():
            sender.send(committer_on_polygon, BLOCK, value=1)

    assert boa.env.get_balance(sender.address) == 0


def test_addresses_are_readable(sender, block_view, fx_root):
    """The state sender is read from FxRoot once, when the sender is deployed"""
    assert sender.BLOCK_VIEW() == block_view.address
    assert sender.FX_ROOT() == fx_root.address
    assert sender.STATE_SENDER() == fx_root.stateSender()


@pytest.mark.parametrize("missing", ["Invalid block view", "Invalid FxRoot"])
def test_every_address_is_required(block_view, fx_root, missing):
    addresses = {
        "Invalid block view": block_view.address,
        "Invalid FxRoot": fx_root.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/PolygonBlockSender.vy", *addresses.values())
