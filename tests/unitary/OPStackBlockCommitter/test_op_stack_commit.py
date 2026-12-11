"""Unit tests for OPStackBlockCommitter.commit against a mock L1Block."""

import boa
import pytest
from eth_utils import keccak

EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32
OTHER_HASH = b"\xbd" * 32

MIN_DEPTH = 64
MAX_HEADERS = 128
# The latest Ethereum block the mock L1Block reports
LATEST_BLOCK = 21_579_069


def header_chain(count, seed=b"block"):
    """Stand-ins for `count` linked block headers, newest first: each holds its parent's hash where
    a real header does. Returns (headers, hash of the newest block, hash of the block they prove)."""
    proven = keccak(seed)
    block_hash, headers = proven, []
    for i in range(count):
        header = b"\xf9\x02\x18\xa0" + block_hash + bytes([i % 256]) * 500
        headers.append(header)
        block_hash = keccak(header)
    return headers[::-1], block_hash, proven


@pytest.fixture()
def chain_holds(l1_block):
    """Make the chain's latest Ethereum block the top of `count` headers; returns (headers, hash they prove)"""

    def hold(count, seed=b"block"):
        headers, newest_hash, proven_hash = header_chain(count, seed)
        l1_block.set_block(LATEST_BLOCK, newest_hash)
        return headers, proven_hash

    return hold


def _commits(committer):
    return [e for e in committer.get_logs() if "CommitBlock" in str(e)]


@pytest.mark.parametrize("count", [MIN_DEPTH, MIN_DEPTH + 1, MAX_HEADERS])
def test_ancestor_is_committed_by_anyone(committer, block_oracle, chain_holds, count):
    headers, proven_hash = chain_holds(count)

    with boa.env.prank(boa.env.generate_address()):
        assert committer.commit(headers) == (LATEST_BLOCK - count, proven_hash)

    assert block_oracle.get_block_hash(LATEST_BLOCK - count) == proven_hash
    assert block_oracle.last_confirmed_block_number() == LATEST_BLOCK - count
    assert block_oracle.get_block_hash(LATEST_BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("ahead", [1, 8, MAX_HEADERS - MIN_DEPTH])
def test_headers_may_start_above_the_chains_latest_block(committer, block_oracle, l1_block, ahead):
    """The chain moves on a block every 12 seconds: the caller sends a few it has not reached yet"""
    headers, _, proven_hash = header_chain(MIN_DEPTH + ahead)
    l1_block.set_block(LATEST_BLOCK, keccak(headers[ahead]))

    assert committer.commit(headers) == (LATEST_BLOCK - MIN_DEPTH, proven_hash)

    assert block_oracle.get_block_hash(LATEST_BLOCK - MIN_DEPTH) == proven_hash


def test_depth_counts_from_the_chains_latest_block_not_from_the_first_header(
    committer, block_oracle, l1_block
):
    headers, _, _ = header_chain(MIN_DEPTH - 1 + 10)
    l1_block.set_block(LATEST_BLOCK, keccak(headers[10]))
    assert len(headers) >= MIN_DEPTH

    with boa.reverts("Block too recent"):
        committer.commit(headers)

    assert block_oracle.last_confirmed_block_number() == 0


def test_headers_above_the_chains_latest_block_are_not_read(committer, l1_block):
    """They prove nothing, so nothing is taken from them: junk there changes nothing"""
    headers, newest_hash, proven_hash = header_chain(MIN_DEPTH)
    l1_block.set_block(LATEST_BLOCK, newest_hash)
    junk = [b"\xf9\x02\x18\xa0" + OTHER_HASH + b"\x07" * 500, b"\x01"]

    assert committer.commit(junk + headers) == (LATEST_BLOCK - MIN_DEPTH, proven_hash)


def test_headers_that_never_reach_the_chains_latest_block_revert(committer, l1_block):
    headers, _, _ = header_chain(MIN_DEPTH + 5)
    l1_block.set_block(LATEST_BLOCK, OTHER_HASH)

    with boa.reverts("Header does not match"):
        committer.commit(headers)


def test_no_headers_revert(committer, chain_holds):
    chain_holds(0)

    with boa.reverts("Header does not match"):
        committer.commit([])


@pytest.mark.parametrize("count", [1, MIN_DEPTH - 1])
def test_block_too_close_to_the_chains_latest_reverts(committer, block_oracle, chain_holds, count):
    headers, _ = chain_holds(count)

    with boa.reverts("Block too recent"):
        committer.commit(headers)

    assert block_oracle.last_confirmed_block_number() == 0


def test_header_that_does_not_match_the_chains_latest_hash_reverts(committer, l1_block):
    headers, _, _ = header_chain(MIN_DEPTH)
    l1_block.set_block(LATEST_BLOCK, OTHER_HASH)

    with boa.reverts("Header does not match"):
        committer.commit(headers)


def test_headers_built_for_the_previous_latest_block_revert(committer, l1_block, chain_holds):
    """The chain moved on a block while the caller built its headers"""
    headers, _ = chain_holds(MIN_DEPTH)
    l1_block.set_block(LATEST_BLOCK + 1, keccak(b"\xf9\x02\x18\xa0" + keccak(headers[0])))

    with boa.reverts("Header does not match"):
        committer.commit(headers)


def test_header_changed_anywhere_in_the_chain_reverts(committer, chain_holds):
    headers, _ = chain_holds(MIN_DEPTH)
    headers[40] = headers[40][:4] + OTHER_HASH + headers[40][36:]

    with boa.reverts("Header does not match"):
        committer.commit(headers)


def test_last_header_naming_another_parent_reverts(committer, chain_holds):
    """The hash committed is read from the last header, so that header must be proven too"""
    headers, _ = chain_holds(MIN_DEPTH)
    headers[-1] = headers[-1][:4] + OTHER_HASH + headers[-1][36:]

    with boa.reverts("Header does not match"):
        committer.commit(headers)


@pytest.mark.parametrize("order", ["gap", "from_the_parent"])
def test_headers_that_do_not_link_revert(committer, chain_holds, order):
    headers, _ = chain_holds(MIN_DEPTH + 5)
    broken = {
        "gap": headers[:2] + headers[3:],
        "from_the_parent": headers[1:],
    }[order]

    with boa.reverts("Header does not match"):
        committer.commit(broken)


def test_headers_oldest_first_revert(committer, chain_holds):
    """Only the last of them is the chain's latest block, so the walk has one step"""
    headers, _ = chain_holds(MIN_DEPTH + 5)

    with boa.reverts("Block too recent"):
        committer.commit(headers[::-1])


def test_chain_without_a_hash_reverts(committer, l1_block):
    headers, _, _ = header_chain(MIN_DEPTH)
    l1_block.set_block(LATEST_BLOCK, EMPTY_HASH)

    with boa.reverts("Empty block hash"):
        committer.commit(headers)


def test_committing_a_block_twice_is_a_noop(committer, block_oracle, chain_holds):
    headers, proven_hash = chain_holds(MIN_DEPTH)
    committer.commit(headers)
    assert len(_commits(committer)) == 1

    assert committer.commit(headers) == (LATEST_BLOCK - MIN_DEPTH, proven_hash)

    assert _commits(committer) == []
    assert block_oracle.get_block_hash(LATEST_BLOCK - MIN_DEPTH) == proven_hash


def test_above_threshold_one_a_commit_is_one_vote_and_a_repeat_adds_nothing(
    committer, block_oracle, chain_holds, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    headers, proven_hash = chain_holds(MIN_DEPTH)
    committer.commit(headers)
    assert len(_commits(committer)) == 1

    committer.commit(headers)

    assert _commits(committer) == []
    block = LATEST_BLOCK - MIN_DEPTH
    assert block_oracle.committer_votes(committer.address, block) == proven_hash
    assert block_oracle.get_block_hash(block) == EMPTY_HASH


@pytest.mark.parametrize("native_first", [True, False])
def test_among_four_committers_at_threshold_two_the_chain_and_one_rail_confirm(
    committer, block_oracle, chain_holds, dev_deployer, native_first
):
    """The layout it is deployed in: two relays, the emergency Safe and this committer, any two agree"""
    lz_relay, chainlink_relay, safe = (boa.env.generate_address() for _ in range(3))
    with boa.env.prank(dev_deployer):
        for other in (lz_relay, chainlink_relay, safe):
            block_oracle.add_committer(other)
        block_oracle.set_threshold(2)
    headers, proven_hash = chain_holds(MIN_DEPTH + 26)
    block = LATEST_BLOCK - MIN_DEPTH - 26

    def rail_votes():
        with boa.env.prank(lz_relay):
            block_oracle.commit_block(block, proven_hash)

    first, second = (
        (committer.commit, rail_votes) if native_first else (rail_votes, committer.commit)
    )
    first(headers) if native_first else first()
    assert block_oracle.get_block_hash(block) == EMPTY_HASH

    second() if native_first else second(headers)

    assert block_oracle.get_block_hash(block) == proven_hash
    assert block_oracle.commitment_count(block, proven_hash) == 2


def test_a_rail_voting_another_hash_is_not_joined_by_the_chain(
    committer, block_oracle, chain_holds, dev_deployer
):
    rail = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(rail, True)
    headers, proven_hash = chain_holds(MIN_DEPTH)
    block = LATEST_BLOCK - MIN_DEPTH
    with boa.env.prank(rail):
        block_oracle.commit_block(block, OTHER_HASH)

    committer.commit(headers)

    assert block_oracle.get_block_hash(block) == EMPTY_HASH
    assert block_oracle.committer_votes(committer.address, block) == proven_hash


def test_one_header_more_than_a_commit_carries_reverts(committer, chain_holds):
    headers, _ = chain_holds(MAX_HEADERS + 1)

    with boa.reverts():
        committer.commit(headers)


def test_header_over_the_size_bound_reverts(committer, l1_block):
    headers, newest_hash, _ = header_chain(MIN_DEPTH)
    big = b"\xf9\x04\x01\xa0" + newest_hash + b"\x00" * 989
    assert len(big) == 1025
    l1_block.set_block(LATEST_BLOCK, keccak(big))

    with boa.reverts():
        committer.commit([big] + headers)


def test_header_too_short_to_hold_a_parent_hash_reverts(committer, l1_block):
    headers, newest_hash, _ = header_chain(MIN_DEPTH - 1)
    short = b"\xf9\x02\x18\xa0" + newest_hash[:31]
    l1_block.set_block(LATEST_BLOCK, keccak(short))

    with boa.reverts():
        committer.commit([short] + headers)


def test_block_the_oracle_holds_another_hash_for_reverts(
    committer, block_oracle, chain_holds, dev_deployer
):
    other_committer = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(other_committer)
    with boa.env.prank(other_committer):
        block_oracle.commit_block(LATEST_BLOCK - MIN_DEPTH, OTHER_HASH)
    headers, _ = chain_holds(MIN_DEPTH)

    with boa.reverts("Already applied"):
        committer.commit(headers)


def test_commit_reverts_until_the_oracle_lists_the_committer(
    committer, block_oracle, chain_holds, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.remove_committer(committer.address)
    headers, _ = chain_holds(MIN_DEPTH)

    with boa.reverts("Not authorized"):
        committer.commit(headers)


def test_addresses_and_depth_are_readable(committer, block_oracle, l1_block):
    assert committer.BLOCK_ORACLE() == block_oracle.address
    assert committer.L1_BLOCK() == l1_block.address
    assert committer.MIN_DEPTH() == MIN_DEPTH


@pytest.mark.parametrize("missing", ["Invalid block oracle", "Invalid L1 block"])
def test_every_address_is_required(block_oracle, l1_block, missing):
    addresses = {
        "Invalid block oracle": block_oracle.address,
        "Invalid L1 block": l1_block.address,
    }
    addresses[missing] = EMPTY_ADDRESS

    with boa.reverts(missing):
        boa.load("contracts/native/OPStackBlockCommitter.vy", *addresses.values())
