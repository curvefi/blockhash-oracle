"""Test for SonicBlockCommitter on a fork of Sonic: the state root is the gateway's own, the proofs
are Ethereum's own, and every committed hash is compared with Ethereum's."""

import boa
import pytest

EMPTY_HASH = b"\x00" * 32
FAKE_ROOT = b"\xfa" * 32
MIN_DEPTH = 64
WINDOW = 8191
# About what the keeper would send: its pinned block is 70 behind Ethereum's head when the round
# opens, and the gateway's latest block passes it by 64 some tens of minutes later
KEEPER_DEPTH = 90


def test_gateways_latest_block_has_ethereums_state_root(state_oracle, latest_block, ethereum_block):
    assert state_oracle.chainId() == 1
    assert state_oracle.lastState() == bytes(ethereum_block(latest_block)["stateRoot"])


@pytest.mark.parametrize("depth", [MIN_DEPTH, KEEPER_DEPTH, 1000, WINDOW])
def test_older_block_is_committed_through_the_history(
    committer, block_oracle, latest_block, ethereum_block, commit_args, depth
):
    target = latest_block - depth
    block_hash = bytes(ethereum_block(target)["hash"])

    with boa.env.prank(boa.env.generate_address()):
        assert committer.commit(*commit_args(target)) == (target, block_hash)

    assert block_oracle.get_block_hash(target) == block_hash
    assert block_oracle.last_confirmed_block_number() == target


def test_block_one_past_the_history_is_not_given_the_hash_in_its_slot(
    committer, block_oracle, latest_block, ethereum_block, commit_args
):
    """Its slot holds the hash of the block 8191 after it by now, with a good proof"""
    target = latest_block - WINDOW - 1
    assert bytes(ethereum_block(target)["hash"]) != bytes(ethereum_block(latest_block - 1)["hash"])

    with boa.reverts("Block not in history"):
        committer.commit(*commit_args(target))

    assert block_oracle.last_confirmed_block_number() == 0


def test_committed_block_gives_consumers_its_state_root(
    committer,
    block_oracle,
    block_headers_decoder,
    latest_block,
    ethereum_block,
    ethereum_header,
    commit_args,
):
    target = latest_block - MIN_DEPTH
    committer.commit(*commit_args(target))

    block_headers_decoder.submit_block_header(block_oracle.address, ethereum_header(target))

    assert block_oracle.get_state_root(target) == bytes(ethereum_block(target)["stateRoot"])


def test_one_block_short_of_the_depth_reverts(committer, latest_block, commit_args):
    target = latest_block - MIN_DEPTH + 1

    with boa.reverts("Block too recent"):
        committer.commit(*commit_args(target))


@pytest.mark.parametrize("which", [0, 1], ids=["account proof", "storage proof"])
def test_proof_that_was_changed_reverts(
    committer, block_oracle, latest_block, ethereum_header, ethereum_proofs, which
):
    target = latest_block - KEEPER_DEPTH
    proofs = list(ethereum_proofs(target))
    node = proofs[which][2]
    proofs[which][2] = node[:50] + bytes([node[50] ^ 1]) + node[51:]

    with boa.reverts("Node does not match"):
        committer.commit(ethereum_header(target), *proofs)

    assert block_oracle.last_confirmed_block_number() == 0


def test_proof_taken_at_another_block_reverts(committer, latest_block, commit_args):
    """What the keeper meets when the gateway writes its next block first"""
    target = latest_block - KEEPER_DEPTH

    with boa.reverts("Node does not match"):
        committer.commit(*commit_args(target, at=latest_block - 1))


def test_proof_of_another_blocks_slot_reverts(
    committer, latest_block, ethereum_header, ethereum_proofs
):
    target = latest_block - KEEPER_DEPTH

    with boa.reverts():
        committer.commit(ethereum_header(target), *ethereum_proofs(target - 1))


def test_header_of_another_block_reverts(
    committer, block_oracle, latest_block, ethereum_header, ethereum_proofs
):
    """The slot read is the one of the header's number, and this proof is of another"""
    target = latest_block - KEEPER_DEPTH

    with boa.reverts():
        committer.commit(ethereum_header(target + 1), *ethereum_proofs(target))

    assert block_oracle.last_confirmed_block_number() == 0


def test_only_its_owner_writes_the_gateways_state(state_oracle, latest_block):
    """The committer is as trustworthy as whoever writes the StateOracle: its owner, the gateway's
    own contract that checks its validators' signatures"""
    root = state_oracle.lastState()
    stranger = boa.env.generate_address()
    boa.env.set_balance(stranger, 10**18)

    with boa.env.prank(stranger), boa.reverts():
        state_oracle.update(latest_block + 70, FAKE_ROOT)
    assert (state_oracle.lastBlockNum(), state_oracle.lastState()) == (latest_block, root)

    owner = state_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        state_oracle.update(latest_block + 70, FAKE_ROOT)
    assert (state_oracle.lastBlockNum(), state_oracle.lastState()) == (latest_block + 70, FAKE_ROOT)
