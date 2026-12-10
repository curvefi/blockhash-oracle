"""Test for the OPStackBlockCommitter deployed on each OP Stack chain beside the other committers of
its BlockOracle: the committer, the oracle, its relays and its owner are the chain's own, the other
committers vote by impersonation, and every confirmed hash is compared with Ethereum's."""

import boa
import pytest

EMPTY_HASH = b"\x00" * 32
FAKE_HASH = b"\xfa" * 32
# The emergency DAO's Safe, a committer on every chain
EMERGENCY_DAO = "0x6d447e544D01a59cb0774763bf15526574CffFeD"
# About what the keeper sends: its pinned block is 70 behind Ethereum's head when the round opens
# and the commit follows some minutes later
KEEPER_DEPTH = 90

OTHERS = ["LZBlockRelay", "ChainlinkBlockRelay", "emergency DAO"]
L1_BLOCK = "0x4200000000000000000000000000000000000015"

# Votes a block needs today. Fraxtal stays at 1 on purpose until a round has shown the chain's own
# vote beside LayerZero's: Chainlink does not deliver there, so at 2 nothing would confirm before
LIVE_THRESHOLD = {"fraxtal": 1}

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
def chain_votes(live_committer, latest_block, ethereum_headers):
    """The chain's own vote for the round's block"""
    return lambda: live_committer.commit(ethereum_headers(latest_block, KEEPER_DEPTH))


def _vote(oracle, committer, number, block_hash):
    boa.env.set_balance(committer, 10**18)
    with boa.env.prank(committer):
        oracle.commit_block(number, block_hash)


def test_deployed_oracle_has_the_two_relays_the_emergency_dao_and_the_chain(
    live_oracle, deployed_committer, others
):
    """A chain where this no longer holds needs another look"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([*others.values(), deployed_committer.address])


def test_deployed_committer_reads_this_oracle_and_the_chains_own_record(
    live_oracle, deployed_committer
):
    assert deployed_committer.BLOCK_ORACLE() == live_oracle.address
    assert deployed_committer.L1_BLOCK() == L1_BLOCK


def test_threshold_is_two_everywhere_but_fraxtal(live_oracle, op_stack_chain):
    assert live_oracle.threshold() == LIVE_THRESHOLD.get(op_stack_chain, 2)


def test_at_todays_threshold_the_chain_alone_confirms_only_on_fraxtal(
    live_oracle, deployed_committer, latest_block, ethereum_headers, round_block, op_stack_chain
):
    """The oracle as it is, nothing raised: one vote is enough only where the threshold is 1"""
    number, block_hash = round_block

    deployed_committer.commit(ethereum_headers(latest_block, KEEPER_DEPTH))

    confirms = LIVE_THRESHOLD.get(op_stack_chain, 2) == 1
    assert live_oracle.get_block_hash(number) == (block_hash if confirms else EMPTY_HASH)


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
    live_oracle, deployed, chain_votes, round_block, others, ethereum_block, ethereum_headers
):
    number, block_hash = round_block
    chain_votes()
    _vote(live_oracle, others["LZBlockRelay"], number, block_hash)
    verifier = boa.load_partial("contracts/HeaderVerifier.vy").at(deployed["HeaderVerifier"])

    verifier.submit_block_header(live_oracle.address, ethereum_headers(number, 1)[0])

    assert live_oracle.get_state_root(number) == bytes(ethereum_block(number)["stateRoot"])
