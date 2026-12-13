"""Test for AuroraBlockCommitter against what is live. No fork runs Aurora's precompiles or
carries a call to NEAR, so the path is checked piece by piece:
  - the request the committer builds is offered to Aurora's real precompile as a call;
  - the light client on NEAR is asked directly, and its real answers are brought to the committer
    the way Aurora brings them, on a fork of Aurora beside the deployed oracle.
Every committed hash is compared with Ethereum's. What is left for a real transaction to show is
Aurora carrying the one to the other."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak, to_checksum_address

CROSS_CONTRACT_CALL = "0x516Cded1D16af10CAd47D6D49128E2eB7d27b372"
CURRENT_ACCOUNT_ID = "0xfeFAe79E4180Eb0284F261205E3F8CEA737afF56"
LIGHT_CLIENT = "client-eth2.bridge.near"
ENGINE = "aurora"
EMPTY_HASH = b"\x00" * 32
# The emergency DAO's Safe, a committer on every chain
EMERGENCY_DAO = "0x6d447e544D01a59cb0774763bf15526574CffFeD"
# Votes a block needs on Aurora: no rail reaches it, so one committer confirms a block alone
LIVE_THRESHOLD = 1
# How far behind Ethereum's head the light client may be: it follows finality, about 15 minutes
BEHIND_AT_MOST = 400
ERC20_ABI = '[{"name":"decimals","type":"function","stateMutability":"view","inputs":[],"outputs":[{"name":"","type":"uint8"}]},{"name":"allowance","type":"function","stateMutability":"view","inputs":[{"name":"a","type":"address"},{"name":"b","type":"address"}],"outputs":[{"name":"","type":"uint256"}]}]'

# boa compares the deployed code with its own build of the source and warns; the calls run the deployed code
pytestmark = pytest.mark.filterwarnings("ignore:casted bytecode does not match")


@pytest.fixture()
def request_bytes(live_committer):
    """What the committer hands the precompile for a block, read from the call's trace"""

    def build(number):
        boa.env.set_code(to_checksum_address(CROSS_CONTRACT_CALL), bytes([0]))  # takes any call
        live_committer.request(number)
        target = bytes.fromhex(CROSS_CONTRACT_CALL[2:])
        (call,) = [c for c in live_committer._computation.children if c.msg.to == target]
        return bytes(call.msg.data)

    return build


def _offer(aurora, sender, data):
    """Offer bytes to Aurora's real precompile as a call from `sender`; the refusal, if any"""
    try:
        aurora.eth.call(
            {"from": sender, "to": CROSS_CONTRACT_CALL, "data": "0x" + data.hex(), "gas": 3_000_000}
        )
    except Exception as error:  # noqa: BLE001
        return str(error)
    return None


def test_aurora_names_its_engine_account_as_the_committer_reads_it(aurora, live_committer):
    answer = aurora.eth.call({"to": CURRENT_ACCOUNT_ID, "data": "0x"})

    assert bytes(answer).decode() == ENGINE == live_committer.ENGINE()


def test_near_account_address_is_the_hash_of_the_committers_account_name(live_committer):
    name = live_committer.address.lower()[2:] + "." + ENGINE

    assert live_committer.NEAR_ACCOUNT_ADDRESS() == to_checksum_address(keccak(name.encode())[12:])


def test_real_precompile_reads_the_request_and_goes_on_to_take_the_deposit(
    aurora, live_committer, request_bytes, light_client_head
):
    """A fresh committer has no account on NEAR and no wNEAR on the live chain: the precompile
    reads the request, finds the deposit is due and fails taking it. A request it could not
    read it refuses before that, see the next test."""
    refusal = _offer(aurora, live_committer.address, request_bytes(light_client_head))

    assert refusal is None or "ERR_INVALID_XCC_INPUT" not in refusal
    if refusal is not None:  # None once the deployed committer has its account
        assert "transfer amount exceeds" in refusal


@pytest.mark.parametrize("change", ["a byte cut off", "a byte added", "lazy and unknown kind"])
def test_real_precompile_refuses_a_request_it_cannot_read(
    aurora, live_committer, request_bytes, light_client_head, change
):
    data = request_bytes(light_client_head)
    changed = {
        "a byte cut off": data[:-1],
        "a byte added": data + b"\x00",
        "lazy and unknown kind": b"\x01\x07" + data[2:],
    }[change]

    assert "ERR_INVALID_XCC_INPUT" in _offer(aurora, live_committer.address, changed)


def test_request_names_the_light_client_and_the_commit_of_the_same_block(
    live_committer, request_bytes, light_client_head
):
    data = request_bytes(light_client_head)

    assert data[:2] == b"\x00\x01"
    assert (len(LIGHT_CLIENT).to_bytes(4, "little") + LIGHT_CLIENT.encode()) in data
    assert b"\x0f\x00\x00\x00block_hash_safe" in data
    assert (b"\x08\x00\x00\x00" + light_client_head.to_bytes(8, "little")) in data
    commit = keccak(b"commit(uint256)")[:4] + encode(["uint256"], [light_client_head])
    assert (
        bytes.fromhex(live_committer.address[2:]) + bytes(32) + b"\x24\x00\x00\x00" + commit
    ) in data


def test_wnear_the_engine_takes_is_the_one_the_committer_approved(
    forked_env, live_committer, wnear_address
):
    wnear = boa.loads_abi(ERC20_ABI, name="wNEAR").at(wnear_address)

    assert wnear.decimals() == 24
    assert wnear.allowance(live_committer.address, CROSS_CONTRACT_CALL) in (
        live_committer.ACCOUNT_DEPOSIT(),
        0,  # once the deployed committer's first request has spent it
    )


def test_light_client_follows_ethereum_closely(light_client_head, ethereum):
    behind = ethereum.eth.block_number - light_client_head

    assert 0 < behind < BEHIND_AT_MOST


@pytest.mark.parametrize("depth", [0, 1, 32, 7_200, 100_000])
def test_light_clients_answer_is_ethereums_hash_in_the_form_the_committer_reads(
    light_client, light_client_head, ethereum_block, depth
):
    number = light_client_head - depth

    answer = light_client(number)

    assert answer == b"\x01" + bytes(ethereum_block(number)["hash"])


def test_light_client_has_nothing_for_a_block_it_has_not_seen(light_client, unseen_block):
    assert light_client(unseen_block) == b"\x00"


def test_oracle_has_the_emergency_dao_and_the_chain_at_threshold_one(live_oracle, live_committer):
    """If this no longer holds the layout needs another look"""
    committers = live_oracle.get_all_committers()

    assert sorted(committers) == sorted([EMERGENCY_DAO, live_committer.address])
    assert live_oracle.threshold() == LIVE_THRESHOLD
    assert live_committer.BLOCK_ORACLE() == live_oracle.address
    assert live_committer.LIGHT_CLIENT() == LIGHT_CLIENT


@pytest.mark.parametrize("depth", [0, 500])
def test_light_clients_answer_brought_as_aurora_brings_it_confirms_ethereums_hash(
    live_oracle, bring, light_client, fresh_block, ethereum_block, depth
):
    number = fresh_block - depth
    while live_oracle.get_block_hash(number) != EMPTY_HASH:
        number -= 1
    block_hash = bytes(ethereum_block(number)["hash"])
    confirmed_before = live_oracle.last_confirmed_block_number()

    assert bring(number, light_client(number)) == (number, block_hash)

    assert live_oracle.get_block_hash(number) == block_hash
    assert live_oracle.last_confirmed_block_number() == max(confirmed_before, number)


def test_block_the_light_client_has_not_seen_commits_nothing(
    live_oracle, bring, light_client, unseen_block
):
    with boa.reverts("No hash for the block"):
        bring(unseen_block, light_client(unseen_block))

    assert live_oracle.get_block_hash(unseen_block) == EMPTY_HASH


def test_answer_brought_by_anyone_else_commits_nothing(
    live_oracle, live_committer, bring, light_client, fresh_block
):
    """The answer is held by the precompile for whoever asks; the committer takes it from its
    own NEAR account only"""
    answer = light_client(fresh_block)
    bring(fresh_block - 1, light_client(fresh_block - 1))  # the precompile holds an answer now

    for caller in (boa.env.generate_address(), live_oracle.owner(), EMERGENCY_DAO):
        boa.env.set_balance(caller, 10**18)
        with boa.env.prank(caller):
            with boa.reverts("Not this contract's NEAR account"):
                live_committer.commit(fresh_block)

    assert answer[0] == 1 and live_oracle.get_block_hash(fresh_block) == EMPTY_HASH


def test_confirmed_block_gives_consumers_its_state_root(
    live_oracle, deployed, bring, light_client, fresh_block, ethereum_block, ethereum_header
):
    bring(fresh_block, light_client(fresh_block))
    verifier = boa.load_partial("contracts/HeaderVerifier.vy").at(deployed["HeaderVerifier"])

    verifier.submit_block_header(live_oracle.address, ethereum_header(fresh_block))

    assert live_oracle.get_state_root(fresh_block) == bytes(
        ethereum_block(fresh_block)["stateRoot"]
    )
