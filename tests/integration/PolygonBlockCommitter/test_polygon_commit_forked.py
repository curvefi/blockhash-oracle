"""Test for PolygonBlockSender and PolygonBlockCommitter through the real state sync, on a fork of
Ethereum and a fork of Polygon. The sender passes its message to FxRoot on Ethereum; the state the
StateSender logs there is then carried to Polygon the way the chain does it, by a call of its
StateReceiver from the system address, which has FxChild run the commit with the gas Polygon gives
a receiver. Every committed hash is compared with Ethereum's.

A fork under boa has no hashes for the last 256 blocks, so the blocks sent here are older: those
the MainnetBlockView reads from Ethereum's history contract."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

EMPTY_HASH = b"\x00" * 32
FAKE_HASH = b"\xfa" * 32
# The emergency DAO's Safe, a committer on every chain
EMERGENCY_DAO = "0x6d447e544D01a59cb0774763bf15526574CffFeD"
# Votes a block needs on Polygon: no committer confirms a block alone there
LIVE_THRESHOLD = 2
SEND_DEPTH = 300
# What Polygon gives the call of FxChild, whoever the receiver is
POLYGON_GAS = 160_000

OTHERS = ["LZBlockRelay", "ChainlinkBlockRelay", "emergency DAO"]

# boa compares the deployed code with its own build of the source and warns; the calls run the deployed code
pytestmark = pytest.mark.filterwarnings("ignore:casted bytecode does not match")


def _vote(oracle, committer, number, block_hash):
    boa.env.set_balance(committer, 10**18)
    with boa.env.prank(committer):
        oracle.commit_block(number, block_hash)


@pytest.fixture()
def others(deployed):
    """The committers the deployed oracle already has, by name"""
    return {
        "LZBlockRelay": deployed["LZBlockRelay"],
        "ChainlinkBlockRelay": deployed["ChainlinkBlockRelay"],
        "emergency DAO": EMERGENCY_DAO,
    }


@pytest.fixture()
def round_block(live_oracle, ethereum_head, ethereum_block):
    """(number, Ethereum's hash) of the block a message of this test carries: the newest one deep
    enough that the deployed oracle holds nothing for yet"""
    assert live_oracle.threshold() == LIVE_THRESHOLD
    number = ethereum_head - SEND_DEPTH
    while live_oracle.get_block_hash(number) != EMPTY_HASH:
        number -= 1
    return number, bytes(ethereum_block(number)["hash"])


@pytest.fixture()
def chain_votes(live_committer, live_sender, send, carry, round_block):
    """Polygon's own vote for the round's block: sent on Ethereum, carried by the state sync"""
    number, _ = round_block
    return lambda: carry(send(live_committer.address, number, through=live_sender))


@pytest.fixture()
def polygon_gives(state_receiver):
    """Have Polygon give a receiver another amount of gas: a stand-in for its gas oracle, placed
    at the oracle's address"""

    def set_gas(gas):
        mock = boa.load("tests/unitary/PolygonBlockCommitter/mocks/MockGasOracle.vy", gas)
        boa.env.set_code(state_receiver.gasOracle(), boa.env.get_code(mock.address))

    return set_gas


@pytest.mark.parametrize("depth", [SEND_DEPTH, 8000])
def test_message_carries_ethereums_hash_to_the_committer(
    send, sender, fx_child, ethereum_head, ethereum_block, depth
):
    block = ethereum_head - depth
    block_hash = bytes(ethereum_block(block)["hash"])
    committer_on_polygon = boa.env.generate_address()

    message = send(committer_on_polygon, block)

    assert (message["sent"].block_number, message["sent"].block_hash) == (block, block_hash)
    # The state sync is addressed to FxChild; FxRoot wrote into it who sent it and for whom
    assert message["to"] == fx_child.address
    assert (message["root_sender"], message["receiver"]) == (sender.address, committer_on_polygon)
    assert message["inner"] == encode(["uint256", "bytes32"], [block, block_hash])


def test_send_answers_with_the_state_syncs_own_id(send, on_ethereum, state_sender, ethereum_head):
    with on_ethereum():
        before = state_sender.counter()

    first = send(boa.env.generate_address(), ethereum_head - SEND_DEPTH)
    second = send(boa.env.generate_address(), ethereum_head - SEND_DEPTH)

    assert first["id"] == first["synced_id"] == first["sent"].state_id == before + 1
    assert second["id"] == second["synced_id"] == second["sent"].state_id == before + 2


def test_state_sync_is_wired_the_way_the_committer_relies_on(
    on_ethereum, fx_root, state_sender, fx_child, state_receiver, sender
):
    """FxRoot alone may address FxChild and the two name each other. The StateReceiver's list of
    old failed messages, which anyone may run again, was fixed once and holds none of the sender's.
    If this no longer holds the committer's trust needs another look"""
    with on_ethereum():
        assert fx_root.fxChild() == fx_child.address
        assert state_sender.registrations(fx_child.address) == fx_root.address
        assert sender.STATE_SENDER() == state_sender.address
    assert fx_child.fxRoot() == fx_root.address
    assert state_receiver.failedStateSyncsRoot() != EMPTY_HASH


def test_fx_child_takes_a_message_from_the_state_receiver_alone(
    committer, block_oracle, fx_child, state_receiver, send, ethereum_head, ethereum_block
):
    """The message is the sender's own and would commit: only who hands it to FxChild differs"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)

    for caller in (boa.env.generate_address(), committer.address, fx_child.address):
        boa.env.set_balance(caller, 10**18)
        with boa.env.prank(caller):
            with boa.reverts("Invalid sender"):
                fx_child.onStateReceive(message["id"], message["data"])
    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH

    boa.env.set_balance(state_receiver.address, 10**18)
    with boa.env.prank(state_receiver.address):
        fx_child.onStateReceive(message["id"], message["data"])
    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


@pytest.mark.parametrize("depth", [64, 8192])
def test_block_too_recent_or_too_old_is_not_sent(send, ethereum_head, depth):
    with pytest.raises(Exception, match="Block is too recent or too old"):
        send(boa.env.generate_address(), ethereum_head - depth)


def test_message_sent_on_ethereum_commits_ethereums_hash_on_polygon(
    committer, block_oracle, send, carry, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)

    assert carry(message)

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])
    assert block_oracle.last_confirmed_block_number() == block


def test_polygon_gives_a_receiver_the_gas_the_commit_was_measured_against(
    state_receiver, fx_child, send, ethereum_head
):
    """A commit that confirms a block among four committers needs about 133,000 of it on a real
    node, and about 11,500 more with each further committer. boa counts less than Polygon does
    for storage read the first time, so the tests here passing says little about the margin:
    curve-audit-tools deploy-2026-12/measure_polygon_gas.py asks a node."""
    message = send(boa.env.generate_address(), ethereum_head - SEND_DEPTH)

    assert (
        state_receiver.receiverGas(message["id"], fx_child.address, message["data"]) == POLYGON_GAS
    )


def test_message_of_another_sender_fails_on_polygon_and_commits_nothing(
    committer, block_oracle, state_receiver, fx_child, strangers_sender, send, carry, ethereum_head
):
    """Anyone can deploy a sender of their own and have the real state sync call the committer"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block, through=strangers_sender)

    assert not carry(message)

    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH
    assert block_oracle.last_confirmed_block_number() == 0
    # Kept as failed, and failing the same way for whoever has it run again
    assert state_receiver.failedStateSyncHashes(message["id"]) == keccak(
        encode(["address", "bytes"], [fx_child.address, message["data"]])
    )
    with boa.reverts():
        state_receiver.replayFailedStateSyncWithData(
            message["id"], fx_child.address, message["data"]
        )


def test_nobody_but_fx_child_calls_the_committer(
    committer, sender, state_receiver, send, ethereum_head
):
    message = send(committer.address, ethereum_head - SEND_DEPTH)

    for caller in (boa.env.generate_address(), sender.address, state_receiver.address):
        boa.env.set_balance(caller, 10**18)
        with boa.env.prank(caller):
            with boa.reverts("Not FxChild"):
                committer.processMessageFromRoot(message["id"], sender.address, message["inner"])


def test_message_that_runs_out_of_polygons_gas_is_kept_and_anyone_runs_it_again(
    committer,
    block_oracle,
    state_receiver,
    fx_child,
    polygon_gives,
    send,
    carry,
    ethereum_head,
    ethereum_block,
):
    """Why the sender names no gas and has no floor for it: Polygon decides, and a message that
    got too little is not lost"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)
    polygon_gives(40_000)

    assert not carry(message)
    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH

    stranger = boa.env.generate_address()
    boa.env.set_balance(stranger, 10**18)
    with boa.env.prank(stranger):
        state_receiver.replayFailedStateSyncWithData(
            message["id"], fx_child.address, message["data"]
        )

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_failed_message_runs_again_only_once_and_only_as_it_was_sent(
    committer,
    block_oracle,
    state_receiver,
    fx_child,
    sender,
    polygon_gives,
    send,
    carry,
    ethereum_head,
    ethereum_block,
):
    """What is kept of a failed message is the hash of what the validators carried, so whoever
    runs it again cannot change the block or its hash"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)
    polygon_gives(40_000)
    assert not carry(message)
    forged = encode(
        ["address", "address", "bytes"],
        [sender.address, committer.address, encode(["uint256", "bytes32"], [block, FAKE_HASH])],
    )

    with boa.reverts():
        state_receiver.replayFailedStateSyncWithData(message["id"], fx_child.address, forged)
    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH

    state_receiver.replayFailedStateSyncWithData(message["id"], fx_child.address, message["data"])
    with boa.reverts():
        state_receiver.replayFailedStateSyncWithData(
            message["id"], fx_child.address, message["data"]
        )

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_message_that_ran_cannot_be_run_again(
    committer, state_receiver, fx_child, send, carry, ethereum_head
):
    message = send(committer.address, ethereum_head - SEND_DEPTH)
    assert carry(message)

    assert state_receiver.failedStateSyncHashes(message["id"]) == EMPTY_HASH
    with boa.reverts():
        state_receiver.replayFailedStateSyncWithData(
            message["id"], fx_child.address, message["data"]
        )


def test_second_message_for_the_same_block_changes_nothing(
    committer, block_oracle, send, carry, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    assert carry(send(committer.address, block))

    assert carry(send(committer.address, block))

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_committed_block_gives_consumers_its_state_root(
    committer,
    block_oracle,
    block_headers_decoder,
    send,
    carry,
    ethereum_head,
    ethereum_block,
    ethereum_header,
):
    block = ethereum_head - SEND_DEPTH
    assert carry(send(committer.address, block))

    block_headers_decoder.submit_block_header(block_oracle.address, ethereum_header(block))

    assert block_oracle.get_state_root(block) == bytes(ethereum_block(block)["stateRoot"])


def test_deployed_oracle_has_both_relays_the_emergency_dao_and_the_chain(
    live_oracle, live_committer, live_sender, fx_child, others
):
    """If this no longer holds the layout needs another look, and so does the gas a commit needs:
    every committer the oracle lists adds to it"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([*others.values(), live_committer.address])
    assert live_oracle.threshold() == LIVE_THRESHOLD
    assert live_committer.BLOCK_ORACLE() == live_oracle.address
    assert live_committer.SENDER() == live_sender.address
    assert live_committer.FX_CHILD() == fx_child.address


def test_chain_alone_confirms_nothing(live_oracle, live_committer, chain_votes, round_block):
    number, block_hash = round_block
    confirmed_before = live_oracle.last_confirmed_block_number()

    assert chain_votes()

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
    assert live_oracle.last_confirmed_block_number() == max(confirmed_before, number)


@pytest.mark.parametrize("liar", OTHERS)
def test_one_committer_with_a_wrong_hash_does_not_confirm_it_with_the_chain(
    live_oracle, chain_votes, round_block, others, liar
):
    number, block_hash = round_block
    honest = next(name for name in OTHERS if name != liar)

    _vote(live_oracle, others[liar], number, FAKE_HASH)
    assert chain_votes()
    assert live_oracle.get_block_hash(number) == EMPTY_HASH

    _vote(live_oracle, others[honest], number, block_hash)

    assert live_oracle.get_block_hash(number) == block_hash


def test_block_the_chain_helped_confirm_gives_consumers_its_state_root(
    live_oracle, deployed, chain_votes, round_block, others, ethereum_block, ethereum_header
):
    """Through the HeaderVerifier deployed on Polygon, which the deployed oracle takes headers from"""
    number, block_hash = round_block
    assert chain_votes()
    _vote(live_oracle, others["ChainlinkBlockRelay"], number, block_hash)
    verifier = boa.load_partial("contracts/HeaderVerifier.vy").at(deployed["HeaderVerifier"])

    verifier.submit_block_header(live_oracle.address, ethereum_header(number))

    assert live_oracle.get_state_root(number) == bytes(ethereum_block(number)["stateRoot"])


def test_chains_vote_after_the_block_is_confirmed_still_runs(
    live_oracle, chain_votes, round_block, others
):
    """The usual order: the rails are faster than the 20 minutes the state sync takes"""
    number, block_hash = round_block
    for other in ("LZBlockRelay", "ChainlinkBlockRelay"):
        _vote(live_oracle, others[other], number, block_hash)
    assert live_oracle.get_block_hash(number) == block_hash

    assert chain_votes()

    assert live_oracle.get_block_hash(number) == block_hash
