"""Test for OPStackBlockCommitter on a fork of each OP Stack chain: the starting block is the
chain's own, and every committed hash is compared with Ethereum's."""

import boa
import pytest
from eth_utils import keccak

EMPTY_HASH = b"\x00" * 32
FAKE_HASH = b"\xfa" * 32
L1_BLOCK = "0x4200000000000000000000000000000000000015"
MIN_DEPTH = 64
# About what the keeper sends: its pinned block is 70 behind Ethereum's head when the round opens
# and the commit follows some minutes later
KEEPER_DEPTH = 90

# Every way an L1Block has been written since Bedrock; a chain knows some of them
SETTERS = [
    "setL1BlockValues(uint64,uint64,uint256,bytes32,uint64,bytes32,uint256,uint256)",
    "setL1BlockValuesEcotone()",
    "setL1BlockValuesIsthmus()",
    "setL1BlockValuesJovian()",
]


def _write_l1_block(sender, signature, block_number):
    """Try to write the chain's Ethereum block as `sender`; True if the call went through"""
    data = keccak(text=signature)[:4]
    if signature.endswith(
        "()"
    ):  # the packed form: fee scalars, sequence number, timestamp, number, ...
        data += bytes(12) + bytes(8) + block_number.to_bytes(8, "big") + bytes(32) * 2
        data += FAKE_HASH + bytes(32) * 2
    else:
        data += block_number.to_bytes(32, "big") + bytes(64) + FAKE_HASH + bytes(32) * 4
    boa.env.set_balance(sender, 10**18)
    try:
        return not boa.env.raw_call(to_address=L1_BLOCK, sender=sender, data=data).is_error
    except Exception:
        return False


def test_chains_latest_block_has_ethereums_hash(l1_block, latest_block, ethereum_block):
    assert l1_block.hash() == bytes(ethereum_block(latest_block)["hash"])


@pytest.mark.parametrize("depth", [MIN_DEPTH, KEEPER_DEPTH])
def test_older_block_is_committed_through_headers(
    committer, block_oracle, latest_block, ethereum_block, ethereum_headers, depth
):
    target = latest_block - depth
    block_hash = bytes(ethereum_block(target)["hash"])

    with boa.env.prank(boa.env.generate_address()):
        assert committer.commit(ethereum_headers(latest_block, depth)) == (target, block_hash)

    assert block_oracle.get_block_hash(target) == block_hash
    assert block_oracle.last_confirmed_block_number() == target


def test_headers_from_ethereums_head_down_are_accepted(
    committer, block_oracle, latest_block, ethereum, ethereum_block, ethereum_headers
):
    """What the keeper sends: it cannot know which block the chain will hold when its commit lands"""
    head = ethereum.eth.block_number
    ahead = min(head - latest_block, 10)
    target = latest_block - KEEPER_DEPTH
    block_hash = bytes(ethereum_block(target)["hash"])
    assert ahead > 0, "the chain holds Ethereum's head itself"

    headers = ethereum_headers(latest_block + ahead, KEEPER_DEPTH + ahead)

    assert committer.commit(headers) == (target, block_hash)
    assert block_oracle.get_block_hash(target) == block_hash


def test_committed_block_gives_consumers_its_state_root(
    committer, block_oracle, block_headers_decoder, latest_block, ethereum_block, ethereum_headers
):
    target = latest_block - MIN_DEPTH
    block = ethereum_block(target)
    committer.commit(ethereum_headers(latest_block, MIN_DEPTH))

    block_headers_decoder.submit_block_header(block_oracle.address, ethereum_headers(target, 1)[0])

    assert block_oracle.get_state_root(target) == bytes(block["stateRoot"])


def test_one_header_short_of_the_depth_reverts(committer, latest_block, ethereum_headers):
    with boa.reverts("Block too recent"):
        committer.commit(ethereum_headers(latest_block, MIN_DEPTH - 1))


def test_header_that_was_changed_reverts(committer, block_oracle, latest_block, ethereum_headers):
    headers = ethereum_headers(latest_block, MIN_DEPTH)
    headers[10] = headers[10][:50] + bytes([headers[10][50] ^ 1]) + headers[10][51:]

    with boa.reverts("Header does not match"):
        committer.commit(headers)

    assert block_oracle.last_confirmed_block_number() == 0


def test_headers_of_the_block_before_the_chains_latest_revert(
    committer, latest_block, ethereum_headers
):
    with boa.reverts("Header does not match"):
        committer.commit(ethereum_headers(latest_block - 1, MIN_DEPTH))


def test_nobody_but_the_chain_writes_its_ethereum_block(l1_block, latest_block):
    """The committer is as trustworthy as whoever writes L1Block: the chain's own first
    transaction of every block, nobody else."""
    block_hash = l1_block.hash()

    for signature in SETTERS:
        assert not _write_l1_block(boa.env.generate_address(), signature, latest_block + 1)

    assert (l1_block.number(), l1_block.hash()) == (latest_block, block_hash)
