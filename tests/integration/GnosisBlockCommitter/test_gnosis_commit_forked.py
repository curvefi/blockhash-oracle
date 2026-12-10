"""Test for GnosisBlockSender and GnosisBlockCommitter through the real bridge, on a fork of
Ethereum and a fork of Gnosis. The sender passes its message to the bridge's own contract on
Ethereum; the bytes that contract logs are then carried to Gnosis the way the bridge does it, by
its validators confirming them one by one (impersonated here) until the bridge's own contract runs
the commit. Every committed hash is compared with Ethereum's.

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
MIN_GAS_LIMIT = 300_000
# Votes a block needs on Gnosis today. One: the Chainlink relay alone confirms a block there, and so
# would this committer once listed. To be 2 once a round has shown this committer's vote arriving.
LIVE_THRESHOLD = 1
SEND_DEPTH = 300
COMMIT = keccak(b"commit(uint256,bytes32)")[:4]

OTHERS = ["ChainlinkBlockRelay", "emergency DAO"]

# boa compares the deployed code with its own build of the source and warns; the calls run the deployed code
pytestmark = pytest.mark.filterwarnings("ignore:casted bytecode does not match")


def _vote(oracle, committer, number, block_hash):
    boa.env.set_balance(committer, 10**18)
    with boa.env.prank(committer):
        oracle.commit_block(number, block_hash)


@pytest.fixture()
def others(deployed):
    """The committers the deployed oracle has besides this one, by name. LayerZero's relay is
    deployed on Gnosis but commits nothing there: no LayerZero island reaches it."""
    return {
        "ChainlinkBlockRelay": deployed["ChainlinkBlockRelay"],
        "emergency DAO": EMERGENCY_DAO,
    }


@pytest.fixture()
def round_block(live_oracle, ethereum_head, ethereum_block):
    """(number, Ethereum's hash) of the block a message of this test carries: the newest one deep
    enough that the deployed oracle holds nothing for yet"""
    number = ethereum_head - SEND_DEPTH
    while live_oracle.get_block_hash(number) != EMPTY_HASH:
        number -= 1
    return number, bytes(ethereum_block(number)["hash"])


@pytest.fixture()
def chain_votes(live_committer, live_sender, send, deliver, round_block):
    """Gnosis's own vote for the round's block: sent on Ethereum, carried by the bridge"""
    number, _ = round_block
    return lambda: deliver(send(live_committer.address, number, through=live_sender))


@pytest.fixture()
def at_threshold_two(live_oracle):
    """The deployed oracle with its threshold raised to 2, as it is meant to be once this
    committer's vote has been seen arriving: today one rail confirms a block alone there"""
    if live_oracle.threshold() < 2:
        owner = live_oracle.owner()
        boa.env.set_balance(owner, 10**18)
        with boa.env.prank(owner):
            live_oracle.set_threshold(2)
    return live_oracle


@pytest.mark.parametrize("depth", [SEND_DEPTH, 8000])
def test_message_carries_ethereums_hash_as_a_commit(
    send, sender, ethereum_head, ethereum_block, depth
):
    block = ethereum_head - depth
    block_hash = bytes(ethereum_block(block)["hash"])
    committer_on_gnosis = boa.env.generate_address()

    message = send(committer_on_gnosis, block)

    assert (message["sent"].block_number, message["sent"].block_hash) == (block, block_hash)
    assert message["sent"].message_id == message["bridge_id"] == message["id"]
    # The bridge's message: its id, who sent it, to whom, the gas, then the call itself
    assert bytes.fromhex(sender.address[2:]) in message["message"]
    assert bytes.fromhex(committer_on_gnosis[2:]) in message["message"]
    assert message["message"].endswith(COMMIT + encode(["uint256", "bytes32"], [block, block_hash]))


def test_gas_under_the_floor_is_refused_before_the_bridge(send, ethereum_head):
    with pytest.raises(Exception, match="Gas limit too low"):
        send(boa.env.generate_address(), ethereum_head - SEND_DEPTH, MIN_GAS_LIMIT - 1)


def test_gas_over_the_bridges_ceiling_is_refused_by_the_bridge(
    send, on_ethereum, foreign_bridge, ethereum_head
):
    with on_ethereum():
        ceiling = foreign_bridge.maxGasPerTx()
    assert ceiling > MIN_GAS_LIMIT

    send(boa.env.generate_address(), ethereum_head - SEND_DEPTH, ceiling)
    with pytest.raises(boa.BoaError) as refused:
        send(boa.env.generate_address(), ethereum_head - SEND_DEPTH, ceiling + 1)
    assert "requireToPassMessage" in str(refused.value) or "ForeignBridge" in str(refused.value)


@pytest.mark.parametrize("depth", [64, 8192])
def test_block_too_recent_or_too_old_is_not_sent(send, ethereum_head, depth):
    with pytest.raises(Exception, match="Block is too recent or too old"):
        send(boa.env.generate_address(), ethereum_head - depth)


def test_message_sent_on_ethereum_commits_ethereums_hash_on_gnosis(
    committer, block_oracle, home_bridge, send, deliver, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)

    deliver(message)

    assert home_bridge.messageCallStatus(message["id"])
    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])
    assert block_oracle.last_confirmed_block_number() == block


def test_nothing_is_committed_before_enough_validators_have_confirmed(
    committer, block_oracle, home_bridge, validators, send, deliver, ethereum_head
):
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block)
    _, required = validators
    assert required > 1

    deliver(message, signers=required - 1)

    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH
    assert not home_bridge.messageCallStatus(message["id"])


def test_commit_runs_within_the_gas_floor(
    committer, block_oracle, home_bridge, send, deliver, ethereum_head, ethereum_block
):
    """The least gas the sender lets anyone name is enough for the commit as the bridge runs it"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block, MIN_GAS_LIMIT)

    deliver(message)

    assert home_bridge.messageCallStatus(message["id"])
    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_message_of_another_sender_fails_on_gnosis_and_commits_nothing(
    committer, block_oracle, home_bridge, strangers_sender, send, deliver, ethereum_head
):
    """Anyone can deploy a sender of their own and have the real bridge call the committer"""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block, through=strangers_sender)

    deliver(message)

    assert not home_bridge.messageCallStatus(message["id"])
    assert home_bridge.failedMessageSender(message["id"]) == strangers_sender.address
    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH
    assert block_oracle.last_confirmed_block_number() == 0


def test_nobody_but_the_bridge_calls_the_committer(committer, sender, home_bridge, round_block):
    number, block_hash = round_block

    for caller in (boa.env.generate_address(), sender.address):
        boa.env.set_balance(caller, 10**18)
        with boa.env.prank(caller):
            with boa.reverts("Not the bridge"):
                committer.commit(number, block_hash)


def test_bridge_does_not_run_a_failed_message_again(
    committer, block_oracle, home_bridge, validators, strangers_sender, send, deliver, ethereum_head
):
    """Why the sender has a floor for the gas. The message here fails for another reason, its
    sender; the validators who have not confirmed it yet cannot have it run a second time."""
    block = ethereum_head - SEND_DEPTH
    message = send(committer.address, block, through=strangers_sender)
    deliver(message)
    assert not home_bridge.messageCallStatus(message["id"])
    everyone, required = validators
    assert len(everyone) > required

    for validator in everyone[required:]:
        boa.env.set_balance(validator, 10**18)
        with boa.env.prank(validator):
            with boa.reverts():
                home_bridge.executeAffirmation(message["message"])

    assert not home_bridge.messageCallStatus(message["id"])
    assert block_oracle.committer_votes(committer.address, block) == EMPTY_HASH


def test_second_message_for_the_same_block_changes_nothing(
    committer, block_oracle, home_bridge, send, deliver, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    deliver(send(committer.address, block))
    second = send(committer.address, block)

    deliver(second)

    assert home_bridge.messageCallStatus(second["id"])
    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_committed_block_gives_consumers_its_state_root(
    committer,
    block_oracle,
    block_headers_decoder,
    send,
    deliver,
    ethereum_head,
    ethereum_block,
    ethereum_header,
):
    block = ethereum_head - SEND_DEPTH
    deliver(send(committer.address, block))

    block_headers_decoder.submit_block_header(block_oracle.address, ethereum_header(block))

    assert block_oracle.get_state_root(block) == bytes(ethereum_block(block)["stateRoot"])


def test_deployed_oracle_has_the_chainlink_relay_the_emergency_dao_and_the_chain(
    live_oracle, live_committer, live_sender, home_bridge, others
):
    """If this no longer holds the layout needs another look"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([*others.values(), live_committer.address])
    assert live_committer.BLOCK_ORACLE() == live_oracle.address
    assert live_committer.SENDER() == live_sender.address
    assert live_committer.BRIDGE() == home_bridge.address


def test_at_todays_threshold_one_vote_confirms_a_block(
    live_oracle, live_committer, chain_votes, round_block
):
    """The oracle as it is, nothing raised. While this holds, the bridge's validators alone can
    confirm a block on Gnosis, as the Chainlink relay alone can: listing this committer makes
    Gnosis safer only together with the threshold of 2"""
    number, block_hash = round_block
    assert live_oracle.threshold() == LIVE_THRESHOLD

    chain_votes()

    confirms = LIVE_THRESHOLD == 1
    assert live_oracle.get_block_hash(number) == (block_hash if confirms else EMPTY_HASH)


def test_at_threshold_two_the_chain_alone_confirms_nothing(
    at_threshold_two, live_committer, chain_votes, round_block
):
    number, block_hash = round_block
    confirmed_before = at_threshold_two.last_confirmed_block_number()

    chain_votes()

    assert at_threshold_two.committer_votes(live_committer.address, number) == block_hash
    assert at_threshold_two.get_block_hash(number) == EMPTY_HASH
    assert at_threshold_two.last_confirmed_block_number() == confirmed_before


@pytest.mark.parametrize("other", OTHERS)
@pytest.mark.parametrize("chain_first", [True, False])
def test_at_threshold_two_the_chain_and_one_other_committer_confirm_ethereums_hash(
    at_threshold_two, live_committer, chain_votes, round_block, others, other, chain_first
):
    number, block_hash = round_block
    steps = [chain_votes, lambda: _vote(at_threshold_two, others[other], number, block_hash)]
    first, second = steps if chain_first else steps[::-1]

    first()
    assert at_threshold_two.get_block_hash(number) == EMPTY_HASH
    second()

    assert at_threshold_two.get_block_hash(number) == block_hash


def test_at_threshold_two_the_rail_with_a_wrong_hash_does_not_confirm_it_with_the_chain(
    at_threshold_two, live_committer, chain_votes, round_block, others
):
    """What one rail alone can do today: at threshold 1 its vote is the block's hash"""
    number, block_hash = round_block

    _vote(at_threshold_two, others["ChainlinkBlockRelay"], number, FAKE_HASH)
    chain_votes()
    assert at_threshold_two.get_block_hash(number) == EMPTY_HASH

    _vote(at_threshold_two, others["emergency DAO"], number, block_hash)

    assert at_threshold_two.get_block_hash(number) == block_hash


def test_confirmed_block_gives_consumers_its_state_root(
    at_threshold_two,
    deployed,
    chain_votes,
    round_block,
    others,
    ethereum_block,
    ethereum_header,
):
    number, block_hash = round_block
    chain_votes()
    _vote(at_threshold_two, others["ChainlinkBlockRelay"], number, block_hash)
    verifier = boa.load_partial("contracts/HeaderVerifier.vy").at(deployed["HeaderVerifier"])

    verifier.submit_block_header(at_threshold_two.address, ethereum_header(number))

    assert at_threshold_two.get_state_root(number) == bytes(ethereum_block(number)["stateRoot"])
