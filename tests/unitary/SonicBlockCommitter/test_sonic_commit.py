"""Unit tests for SonicBlockCommitter.commit against a mock StateOracle and a state tree built the
way Ethereum builds its own."""

import json
from pathlib import Path

import boa
import pytest
import rlp
from eth_utils import decode_hex, keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32
OTHER_HASH = b"\xbd" * 32

MIN_DEPTH = 64
# Block hashes Ethereum's history contract keeps
WINDOW = 8191
MAX_NODES = 24
# The latest Ethereum block the mock StateOracle reports
LATEST_BLOCK = 26_600_385
BLOCK = LATEST_BLOCK - 90
# Blocks whose hashes fill the history contract around the one committed
NEIGHBOURS = range(LATEST_BLOCK - 300, LATEST_BLOCK)
# A proof a mainnet node gave for the real history contract, and the header of the block proven
RECORDED = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "ethereum_history_proof.json").read_text()
)


def _commits(committer):
    return [e for e in committer.get_logs() if "CommitBlock" in str(e)]


@pytest.mark.parametrize("depth", [MIN_DEPTH, MIN_DEPTH + 1, 90, WINDOW])
def test_older_block_is_committed_by_anyone(committer, block_oracle, gateway_holds, depth):
    block = LATEST_BLOCK - depth
    state = gateway_holds(LATEST_BLOCK, [block, *NEIGHBOURS])

    with boa.env.prank(boa.env.generate_address()):
        assert committer.commit(*state.args(block)) == (block, state.hashes[block])

    assert block_oracle.get_block_hash(block) == state.hashes[block]
    assert block_oracle.last_confirmed_block_number() == block
    assert block_oracle.get_block_hash(LATEST_BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("depth", [MIN_DEPTH - 1, 1, 0, -1])
def test_block_too_close_to_the_gateways_latest_reverts(
    committer, block_oracle, gateway_holds, depth
):
    block = LATEST_BLOCK - depth
    state = gateway_holds(LATEST_BLOCK, [block, *NEIGHBOURS])

    with boa.reverts("Block too recent"):
        committer.commit(*state.args(block))

    assert block_oracle.last_confirmed_block_number() == 0


@pytest.mark.parametrize("newer", [1, 90])
@pytest.mark.parametrize("laps", [1, 2])
def test_block_older_than_the_history_is_not_given_a_newer_blocks_hash(
    committer, block_oracle, gateway_holds, ethereum_header, newer, laps
):
    """The history contract reuses its slots: the slot of a block too old holds the hash of the
    block 8191 after it, and the proof of that slot is a good one"""
    kept = LATEST_BLOCK - newer
    block = kept - laps * WINDOW
    state = gateway_holds(LATEST_BLOCK, [kept, *NEIGHBOURS])
    assert state.proofs(block) == state.proofs(kept)

    with boa.reverts("Block not in history"):
        committer.commit(ethereum_header(block), *state.proofs(kept))

    assert block_oracle.last_confirmed_block_number() == 0


@pytest.mark.parametrize("depth, in_history", [(0, False), (1, True), (WINDOW, True)])
def test_module_proves_only_the_blocks_the_history_holds(harness, gateway_holds, depth, in_history):
    """Without the committer's depth in front: the state's own block is not in its history yet,
    and its slot still holds the hash of the block 8191 before"""
    block = LATEST_BLOCK - depth
    state = gateway_holds(LATEST_BLOCK, [block, *NEIGHBOURS])
    proofs = state.proofs(block)

    if in_history:
        assert harness.block_hash(state.root, LATEST_BLOCK, block, *proofs) == state.hashes[block]
    else:
        with boa.reverts("Block not in history"):
            harness.block_hash(state.root, LATEST_BLOCK, block, *proofs)


@pytest.mark.parametrize(
    "block_hash",
    [
        b"\x00" + b"\x11" * 31,
        b"\x00" * 2 + b"\x11" * 30,
        b"\x00" * 31 + b"\x80",
        b"\x00" * 31 + b"\x7f",
    ],
    ids=["one zero byte", "two zero bytes", "one byte left", "one byte under 0x80"],
)
def test_stored_hash_with_leading_zero_bytes_is_read_whole(harness, gateway_holds, block_hash):
    """The storage tree drops them; a hash cut short would be another hash"""
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, hashes={BLOCK: block_hash})

    proven = harness.block_hash(state.root, LATEST_BLOCK, BLOCK, *state.proofs(BLOCK))

    assert proven == block_hash


@pytest.mark.parametrize("zero_bytes", [1, 2])
def test_block_whose_hash_starts_with_zero_bytes_is_committed(
    committer, block_oracle, gateway_holds, ethereum_header, zero_bytes
):
    """One block in 256 has such a hash"""
    header = next(
        header
        for header in (ethereum_header(BLOCK, extra=b"%d" % i) for i in range(10**6))
        if keccak(header).startswith(bytes(zero_bytes))
    )
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, headers={BLOCK: header})

    assert committer.commit(*state.args(BLOCK)) == (BLOCK, keccak(header))

    assert block_oracle.get_block_hash(BLOCK) == keccak(header)


def test_hash_in_the_blocks_slot_that_is_not_the_blocks_reverts(
    committer, block_oracle, gateway_holds, ethereum_header
):
    """Were the history contract ever to keep its hashes in another order, the slot would hold
    the hash of some other block: a true hash, but not this block's"""
    another_block = keccak(ethereum_header(BLOCK - 5))
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, hashes={BLOCK: another_block})

    with boa.reverts("Header does not match"):
        committer.commit(*state.args(BLOCK))

    assert block_oracle.last_confirmed_block_number() == 0


def test_header_given_another_number_reverts(committer, block_oracle, gateway_holds):
    """The number committed is read from the header, so the header must be the proven block's"""
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    fields = rlp.decode(state.headers[BLOCK])
    fields[8] = (BLOCK - 1).to_bytes(4, "big")
    renumbered = rlp.encode(fields)

    with boa.reverts("Header does not match"):
        committer.commit(renumbered, *state.proofs(BLOCK - 1))

    assert block_oracle.last_confirmed_block_number() == 0


def test_header_changed_in_any_other_field_reverts(committer, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    fields = rlp.decode(state.headers[BLOCK])

    for i in (0, 3, 11, 12, len(fields) - 1):
        changed = list(fields)
        changed[i] = bytes([changed[i][0] ^ 1]) + changed[i][1:] if changed[i] else b"\x01"
        with boa.reverts("Header does not match"):
            committer.commit(rlp.encode(changed), *state.proofs(BLOCK))


def test_header_of_another_block_reverts(committer, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    with boa.reverts():
        committer.commit(state.headers[BLOCK - 1], *state.proofs(BLOCK))


@pytest.mark.parametrize("header", [b"", b"\x01", b"\xf9\x02\x18\xa0" + OTHER_HASH])
def test_bytes_that_are_no_header_revert(committer, gateway_holds, header):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    with boa.reverts():
        committer.commit(header, *state.proofs(BLOCK))


def test_header_over_the_size_bound_reverts(committer, gateway_holds, ethereum_header):
    # extra data that long takes two more bytes to say its length
    header = ethereum_header(BLOCK, extra=bytes(1025 - len(ethereum_header(BLOCK)) - 2))
    assert len(header) == 1025
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, headers={BLOCK: header})

    with boa.reverts():
        committer.commit(*state.args(BLOCK))


def test_largest_header_is_committed(committer, gateway_holds, ethereum_header):
    header = ethereum_header(BLOCK, extra=bytes(1024 - len(ethereum_header(BLOCK)) - 2))
    assert len(header) == 1024
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, headers={BLOCK: header})

    assert committer.commit(*state.args(BLOCK)) == (BLOCK, keccak(header))


@pytest.mark.parametrize("blocks, accounts", [(1, 20), (2, 20), (300, 0), (1, 0), (WINDOW, 300)])
def test_trees_of_any_size_prove_the_block(committer, gateway_holds, blocks, accounts):
    """From a history contract holding one hash in a state of one account, to a full one"""
    held = range(BLOCK, BLOCK - blocks, -1)
    state = gateway_holds(LATEST_BLOCK, held, accounts=accounts)

    assert committer.commit(*state.args(BLOCK)) == (BLOCK, state.hashes[BLOCK])


def test_block_proven_by_a_mainnet_node_is_committed(committer, block_oracle, state_oracle):
    """Ethereum's own trees and header, which nothing here built"""
    block, block_hash = RECORDED["blockNumber"], decode_hex(RECORDED["blockHash"])
    state_oracle.set_state(RECORDED["stateNumber"], decode_hex(RECORDED["stateRoot"]))
    proofs = [
        [decode_hex(node) for node in RECORDED[key]] for key in ("accountProof", "storageProof")
    ]

    assert committer.commit(decode_hex(RECORDED["header"]), *proofs) == (block, block_hash)
    assert block_oracle.get_block_hash(block) == block_hash


def test_history_account_under_as_many_nodes_as_a_proof_carries_is_committed(
    committer, gateway_holds
):
    """Anyone can put nodes above the account, with accounts that share its path"""
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, accounts=0, branches=MAX_NODES - 1)
    assert len(state.proofs(BLOCK)[0]) == MAX_NODES

    assert committer.commit(*state.args(BLOCK)) == (BLOCK, state.hashes[BLOCK])


@pytest.mark.parametrize("which", [0, 1], ids=["account proof", "storage proof"])
def test_node_changed_anywhere_in_a_proof_reverts(committer, block_oracle, gateway_holds, which):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    proofs = state.proofs(BLOCK)
    assert len(proofs[which]) >= 2

    for i, node in enumerate(proofs[which]):
        changed = list(proofs)
        changed[which] = proofs[which][:i] + [node[:-1] + bytes([node[-1] ^ 1])]
        changed[which] += proofs[which][i + 1 :]
        with boa.reverts("Node does not match"):
            committer.commit(state.headers[BLOCK], *changed)

    assert block_oracle.last_confirmed_block_number() == 0


def test_proof_of_another_blocks_slot_reverts(committer, block_oracle, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    for other in (BLOCK - 1, BLOCK + 1, BLOCK - 100):
        account_proof, storage_proof = state.proofs(other)
        with boa.reverts():
            committer.commit(state.headers[BLOCK], account_proof, storage_proof)

    assert block_oracle.last_confirmed_block_number() == 0


def test_block_the_history_does_not_hold_reverts(
    committer, block_oracle, gateway_holds, ethereum_header
):
    """Its slot is empty, and the proof of that is a good one too"""
    state = gateway_holds(LATEST_BLOCK, [n for n in NEIGHBOURS if n != BLOCK])

    with boa.reverts():
        committer.commit(ethereum_header(BLOCK), *state.proofs(BLOCK))

    assert block_oracle.last_confirmed_block_number() == 0


def test_storage_of_another_account_reverts(committer, block_oracle, gateway_holds):
    """A contract anyone deployed can hold any hash at the block's slot"""
    honest = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    forged = gateway_holds(LATEST_BLOCK, NEIGHBOURS, hashes={BLOCK: OTHER_HASH})
    header, account_proof, _ = honest.args(BLOCK)
    _, forged_storage_proof = forged.proofs(BLOCK)
    gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    with boa.reverts("Node does not match"):
        committer.commit(header, account_proof, forged_storage_proof)

    assert block_oracle.last_confirmed_block_number() == 0


def test_proof_of_another_account_reverts(committer, block_oracle, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    _, storage_proof = state.proofs(BLOCK)
    another_account = [rlp.encode(node) for node in state.tree.get_proof(keccak(b"account 3"))]

    with boa.reverts():
        committer.commit(state.headers[BLOCK], another_account, storage_proof)

    assert block_oracle.last_confirmed_block_number() == 0


@pytest.mark.parametrize("which", [0, 1], ids=["account proof", "storage proof"])
def test_proof_that_stops_above_the_value_reverts(committer, gateway_holds, which):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    proofs = state.proofs(BLOCK)

    for length in range(len(proofs[which])):
        cut = list(proofs)
        cut[which] = proofs[which][:length]
        with boa.reverts("Value not reached"):
            committer.commit(state.headers[BLOCK], *cut)


@pytest.mark.parametrize("which", [0, 1], ids=["account proof", "storage proof"])
def test_node_after_the_value_reverts(committer, gateway_holds, which):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    proofs = list(state.proofs(BLOCK))
    proofs[which] = proofs[which] + [proofs[which][-1]]

    with boa.reverts("Nodes after the value"):
        committer.commit(state.headers[BLOCK], *proofs)


def test_proofs_in_each_others_place_revert(committer, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    account_proof, storage_proof = state.proofs(BLOCK)

    with boa.reverts("Node does not match"):
        committer.commit(state.headers[BLOCK], storage_proof, account_proof)


def test_proof_built_before_the_gateway_wrote_its_next_block_reverts(
    committer, block_oracle, gateway_holds
):
    """The commit is built again against the new root"""
    earlier = gateway_holds(LATEST_BLOCK, NEIGHBOURS).args(BLOCK)
    later = gateway_holds(LATEST_BLOCK + 70, [*NEIGHBOURS, LATEST_BLOCK])

    with boa.reverts("Node does not match"):
        committer.commit(*earlier)

    assert committer.commit(*later.args(BLOCK)) == (BLOCK, later.hashes[BLOCK])


def test_gateway_without_a_state_root_reverts(committer, state_oracle, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    state_oracle.set_state(LATEST_BLOCK, EMPTY_HASH)

    with boa.reverts("Empty state root"):
        committer.commit(*state.args(BLOCK))


@pytest.mark.parametrize(
    "account, reason",
    [
        (rlp.encode([1, 0, b"\x11" * 31, keccak(b"code")]), "Bad account"),
        (rlp.encode([1, 0, b"\x11" * 33, keccak(b"code")]), "Bad account"),
        (rlp.encode([1, 0]), None),
    ],
    ids=["storage root of 31 bytes", "storage root of 33 bytes", "two fields"],
)
def test_account_that_is_not_an_account_reverts(committer, gateway_holds, account, reason):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, account=account)

    with boa.reverts(reason) if reason else boa.reverts():
        committer.commit(*state.args(BLOCK))


@pytest.mark.parametrize(
    "stored, reason",
    [
        (rlp.encode(OTHER_HASH) + b"\x00", "Bad value"),
        (OTHER_HASH, "Bad value"),
        (rlp.encode(OTHER_HASH + b"\x01"), None),
        (rlp.encode([OTHER_HASH]), "Nested node"),
    ],
    ids=["bytes after the word", "word without its length", "33 bytes", "a list"],
)
def test_stored_value_that_is_not_one_word_reverts(committer, gateway_holds, stored, reason):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS, stored={BLOCK: stored})

    with boa.reverts(reason) if reason else boa.reverts():
        committer.commit(*state.args(BLOCK))


def test_committing_a_block_twice_is_a_noop(committer, block_oracle, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    committer.commit(*state.args(BLOCK))
    assert len(_commits(committer)) == 1

    assert committer.commit(*state.args(BLOCK)) == (BLOCK, state.hashes[BLOCK])

    assert _commits(committer) == []
    assert block_oracle.get_block_hash(BLOCK) == state.hashes[BLOCK]


def test_above_threshold_one_a_commit_is_one_vote_and_a_repeat_adds_nothing(
    committer, block_oracle, gateway_holds, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    committer.commit(*state.args(BLOCK))
    assert len(_commits(committer)) == 1

    committer.commit(*state.args(BLOCK))

    assert _commits(committer) == []
    assert block_oracle.committer_votes(committer.address, BLOCK) == state.hashes[BLOCK]
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("native_first", [True, False])
def test_among_four_committers_at_threshold_two_the_chain_and_one_rail_confirm(
    committer, block_oracle, gateway_holds, dev_deployer, native_first
):
    """The layout it would be deployed in: two relays, the emergency Safe and this committer, any two agree"""
    lz_relay, chainlink_relay, safe = (boa.env.generate_address() for _ in range(3))
    with boa.env.prank(dev_deployer):
        for other in (lz_relay, chainlink_relay, safe):
            block_oracle.add_committer(other)
        block_oracle.set_threshold(2)
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    def chain_votes():
        committer.commit(*state.args(BLOCK))

    def rail_votes():
        with boa.env.prank(lz_relay):
            block_oracle.commit_block(BLOCK, state.hashes[BLOCK])

    first, second = (chain_votes, rail_votes) if native_first else (rail_votes, chain_votes)
    first()
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH

    second()

    assert block_oracle.get_block_hash(BLOCK) == state.hashes[BLOCK]
    assert block_oracle.commitment_count(BLOCK, state.hashes[BLOCK]) == 2


def test_a_rail_voting_another_hash_is_not_joined_by_the_chain(
    committer, block_oracle, gateway_holds, dev_deployer
):
    rail = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(rail, True)
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    with boa.env.prank(rail):
        block_oracle.commit_block(BLOCK, OTHER_HASH)

    committer.commit(*state.args(BLOCK))

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH
    assert block_oracle.committer_votes(committer.address, BLOCK) == state.hashes[BLOCK]


def test_block_the_oracle_holds_another_hash_for_reverts(
    committer, block_oracle, gateway_holds, dev_deployer
):
    other_committer = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(other_committer)
    with boa.env.prank(other_committer):
        block_oracle.commit_block(BLOCK, OTHER_HASH)
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    with boa.reverts("Already applied"):
        committer.commit(*state.args(BLOCK))


def test_commit_reverts_until_the_oracle_lists_the_committer(
    committer, block_oracle, gateway_holds, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.remove_committer(committer.address)
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)

    with boa.reverts("Not authorized"):
        committer.commit(*state.args(BLOCK))


def test_one_node_more_than_a_proof_carries_reverts(committer, gateway_holds):
    state = gateway_holds(LATEST_BLOCK, NEIGHBOURS)
    account_proof, storage_proof = state.proofs(BLOCK)

    with boa.reverts():
        committer.commit(state.headers[BLOCK], account_proof, [storage_proof[0]] * (MAX_NODES + 1))


def test_addresses_and_depth_are_readable(committer, block_oracle, state_oracle):
    assert committer.BLOCK_ORACLE() == block_oracle.address
    assert committer.STATE_ORACLE() == state_oracle.address
    assert committer.MIN_DEPTH() == MIN_DEPTH


@pytest.mark.parametrize("missing", ["Invalid block oracle", "Invalid state oracle"])
def test_every_address_is_required(block_oracle, state_oracle, missing):
    addresses = {
        "Invalid block oracle": block_oracle.address,
        "Invalid state oracle": state_oracle.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/SonicBlockCommitter.vy", *addresses.values())


def test_state_oracle_of_another_chain_is_refused(block_oracle):
    """The gateway keeps one such oracle per chain it reads"""
    of_sonic = boa.load("tests/unitary/SonicBlockCommitter/mocks/MockStateOracle.vy", 146)

    with boa.reverts("Not Ethereum's state"):
        boa.load("contracts/native/SonicBlockCommitter.vy", block_oracle.address, of_sonic.address)
