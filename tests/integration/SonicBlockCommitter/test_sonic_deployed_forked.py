"""Test for SonicBlockCommitter as one more committer of the BlockOracle deployed on Sonic: the
oracle, its relays, its owner and its threshold are Sonic's own, the other committers vote by
impersonation, and every confirmed hash is compared with Ethereum's."""

import boa
import pytest

EMPTY_HASH = b"\x00" * 32
FAKE_HASH = b"\xfa" * 32
# The emergency DAO's Safe, a committer on every chain
EMERGENCY_DAO = "0x6d447e544D01a59cb0774763bf15526574CffFeD"
# About what the keeper would send: its pinned block is 70 behind Ethereum's head when the round
# opens, and the gateway's latest block passes it by 64 some tens of minutes later
KEEPER_DEPTH = 90

OTHERS = ["LZBlockRelay", "ChainlinkBlockRelay", "emergency DAO"]

# boa compares the deployed code with its own build of the source and warns; the calls run the deployed code
pytestmark = pytest.mark.filterwarnings("ignore:casted bytecode does not match")


@pytest.fixture()
def others(deployed):
    """The committers the deployed oracle already has, by name"""
    return {
        "LZBlockRelay": deployed["LZBlockRelay"],
        "ChainlinkBlockRelay": deployed["ChainlinkBlockRelay"],
        "emergency DAO": EMERGENCY_DAO,
    }


@pytest.fixture()
def round_block(latest_block, ethereum_block):
    """(number, Ethereum's hash) of the block a keeper round would name"""
    number = latest_block - KEEPER_DEPTH
    return number, bytes(ethereum_block(number)["hash"])


@pytest.fixture()
def chain_votes(live_committer, round_block, commit_args):
    """Sonic's own vote for the round's block"""
    number, _ = round_block
    return lambda: live_committer.commit(*commit_args(number))


def _vote(oracle, committer, number, block_hash):
    boa.env.set_balance(committer, 10**18)
    with boa.env.prank(committer):
        oracle.commit_block(number, block_hash)


def test_oracle_has_the_two_relays_the_emergency_dao_and_the_chain_at_threshold_two(
    live_oracle, live_committer, others
):
    """If this no longer holds the layout needs another look"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([*others.values(), live_committer.address])
    assert live_oracle.threshold() == 2
    assert live_committer.BLOCK_ORACLE() == live_oracle.address


def test_chain_alone_confirms_nothing(live_oracle, live_committer, chain_votes, round_block):
    number, block_hash = round_block
    confirmed_before = live_oracle.last_confirmed_block_number()

    assert chain_votes() == (number, block_hash)

    assert live_oracle.committer_votes(live_committer.address, number) == block_hash
    assert live_oracle.get_block_hash(number) == EMPTY_HASH
    assert live_oracle.last_confirmed_block_number() == confirmed_before


@pytest.mark.parametrize("other", OTHERS)
@pytest.mark.parametrize("chain_first", [True, False])
def test_chain_and_one_other_committer_confirm_ethereums_hash(
    live_oracle, chain_votes, round_block, others, other, chain_first
):
    number, block_hash = round_block
    confirmed_before = live_oracle.last_confirmed_block_number()
    steps = [chain_votes, lambda: _vote(live_oracle, others[other], number, block_hash)]
    first, second = steps if chain_first else steps[::-1]

    first()
    assert live_oracle.get_block_hash(number) == EMPTY_HASH
    second()

    assert live_oracle.get_block_hash(number) == block_hash
    # the pointer only moves forward, and a round may have confirmed a newer block already
    assert live_oracle.last_confirmed_block_number() == max(confirmed_before, number)


def test_two_relays_still_confirm_without_the_chain(
    live_oracle, live_committer, round_block, others
):
    number, block_hash = round_block

    _vote(live_oracle, others["LZBlockRelay"], number, block_hash)
    _vote(live_oracle, others["ChainlinkBlockRelay"], number, block_hash)

    assert live_oracle.get_block_hash(number) == block_hash


@pytest.mark.parametrize("liar", OTHERS)
def test_one_committer_with_a_wrong_hash_does_not_confirm_it_with_the_chain(
    live_oracle, chain_votes, round_block, others, liar
):
    number, block_hash = round_block
    honest = next(name for name in OTHERS if name != liar)

    _vote(live_oracle, others[liar], number, FAKE_HASH)
    chain_votes()
    assert live_oracle.get_block_hash(number) == EMPTY_HASH

    _vote(live_oracle, others[honest], number, block_hash)

    assert live_oracle.get_block_hash(number) == block_hash


def test_confirmed_block_gives_consumers_its_state_root(
    live_oracle, deployed, chain_votes, round_block, others, ethereum_block, ethereum_header
):
    number, block_hash = round_block
    chain_votes()
    _vote(live_oracle, others["LZBlockRelay"], number, block_hash)
    verifier = boa.load_partial("contracts/HeaderVerifier.vy").at(deployed["HeaderVerifier"])

    verifier.submit_block_header(live_oracle.address, ethereum_header(number))

    assert live_oracle.get_state_root(number) == bytes(ethereum_block(number)["stateRoot"])
