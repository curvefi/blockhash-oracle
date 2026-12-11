"""Test for ArbitrumBlockCommitter on a fork of Plume, fed by the ArbitrumTokenBlockSender. No
fork carries a message between two chains, so the two halves are joined by hand: the ticket
Plume's real Inbox recorded on a fork of Ethereum is run on the fork of Plume, as the caller the
Bridge recorded for it.
Then the committer beside the committers of Plume's deployed oracle, the other ones voting by
impersonation. Every confirmed hash is compared with Ethereum's."""

import boa
import pytest
from web3 import Web3

EMPTY_HASH = b"\x00" * 32
FAKE_HASH = b"\xfa" * 32
# The emergency DAO's Safe, a committer on every chain
EMERGENCY_DAO = "0x6d447e544D01a59cb0774763bf15526574CffFeD"
# Votes a block needs on Plume: no committer confirms a block alone there
LIVE_THRESHOLD = 2
# A fork of Ethereum under boa has hashes only for blocks older than this, see the sender's test
SEND_DEPTH = 300

OTHERS = ["LZBlockRelay", "ChainlinkBlockRelay", "emergency DAO"]

# The chain's own word on the alias of a contract on Ethereum
ARB_SYS = "0x0000000000000000000000000000000000000064"
ALIAS_ABI = [
    {
        "name": "mapL1SenderContractAddressToL2Alias",
        "type": "function",
        "stateMutability": "pure",
        "inputs": [{"name": "sender", "type": "address"}, {"name": "unused", "type": "address"}],
        "outputs": [{"name": "", "type": "address"}],
    }
]

# boa compares the deployed code with its own build of the source and warns; the calls run the deployed code
pytestmark = pytest.mark.filterwarnings("ignore:casted bytecode does not match")


def _run(ticket):
    """Run a ticket on the chain the way its bridge will"""
    boa.env.set_balance(ticket["runs_as"], 10**18)
    boa.env.raw_call(to_address=ticket["to"], sender=ticket["runs_as"], data=ticket["data"])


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
    """(number, Ethereum's hash) of the block a ticket of this test carries: the newest one deep
    enough that the deployed oracle holds nothing for yet"""
    assert live_oracle.threshold() == LIVE_THRESHOLD
    number = ethereum_head - SEND_DEPTH
    while live_oracle.get_block_hash(number) != EMPTY_HASH:
        number -= 1
    return number, bytes(ethereum_block(number)["hash"])


@pytest.fixture()
def chain_votes(live_committer, live_sender, send, round_block):
    """Plume's own vote for the round's block: sent on Ethereum through the real Inbox by the
    sender the deployed committer listens to, and run on Plume as the Bridge recorded it"""
    number, _ = round_block

    def vote():
        _run(send(live_committer.address, number, through=live_sender))

    return vote


def test_ticket_sent_on_ethereum_commits_ethereums_hash_on_the_chain(
    committer, block_oracle, send, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    ticket = send(committer.address, block)

    _run(ticket)

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])
    assert block_oracle.last_confirmed_block_number() == block


def test_redeeming_the_ticket_again_changes_nothing(
    committer, block_oracle, send, ethereum_head, ethereum_block
):
    block = ethereum_head - SEND_DEPTH
    ticket = send(committer.address, block)

    _run(ticket)
    _run(ticket)

    assert block_oracle.get_block_hash(block) == bytes(ethereum_block(block)["hash"])


def test_ticket_of_another_sender_is_refused(
    committer, block_oracle, send, sender, deployments, alias_of, ethereum_head
):
    """Anyone can put a ticket into the Inbox; the chain runs it as its sender's own alias. The
    sender for the chains paid in ETH is another sender too."""
    ticket = send(committer.address, ethereum_head - SEND_DEPTH)
    stranger = boa.env.generate_address()
    eth_sender = deployments["ethereum"]["ArbitrumBlockSender"]

    for caller in (
        alias_of(stranger),
        alias_of(eth_sender),
        stranger,
        sender.address,
        ticket["caller"],
    ):
        boa.env.set_balance(caller, 10**18)
        with pytest.raises(Exception) as refused:
            boa.env.raw_call(to_address=ticket["to"], sender=caller, data=ticket["data"])
        assert b"Not the sender on Ethereum" in bytes(refused.value.args[0])

    assert block_oracle.last_confirmed_block_number() == 0


def test_committed_block_gives_consumers_its_state_root(
    committer,
    block_oracle,
    block_headers_decoder,
    send,
    ethereum_head,
    ethereum_block,
    ethereum_header,
):
    block = ethereum_head - SEND_DEPTH
    _run(send(committer.address, block))

    block_headers_decoder.submit_block_header(block_oracle.address, ethereum_header(block))

    assert block_oracle.get_state_root(block) == bytes(ethereum_block(block)["stateRoot"])


def test_deployed_committer_is_fed_by_the_token_sender_on_ethereum(
    live_committer, live_sender, on_ethereum, deployments, chain, alias_of
):
    """A committer built with another sender's address would take no ticket"""
    arb_sys = Web3(Web3.HTTPProvider(chain["rpc"])).eth.contract(address=ARB_SYS, abi=ALIAS_ABI)

    assert live_committer.SENDER() == live_sender.address
    assert live_committer.SENDER() != deployments["ethereum"]["ArbitrumBlockSender"]
    assert live_committer.ALIASED_SENDER() == alias_of(live_sender.address)
    assert (
        arb_sys.functions.mapL1SenderContractAddressToL2Alias(
            live_sender.address, live_sender.address
        ).call()
        == live_committer.ALIASED_SENDER()
    )
    with on_ethereum():
        assert live_sender.BLOCK_VIEW() == deployments["ethereum"]["MainnetBlockView"]


def test_oracle_has_the_two_relays_the_emergency_dao_and_the_chain_at_threshold_two(
    live_oracle, live_committer, others
):
    """If this no longer holds the layout needs another look"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([*others.values(), live_committer.address])
    assert live_oracle.threshold() == LIVE_THRESHOLD
    assert live_committer.BLOCK_ORACLE() == live_oracle.address


def test_chain_alone_confirms_nothing(live_oracle, live_committer, chain_votes, round_block):
    number, block_hash = round_block
    confirmed_before = live_oracle.last_confirmed_block_number()

    chain_votes()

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
