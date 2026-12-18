"""Unit tests for AuroraBlockCommitter against stand-ins for Aurora's precompiles: the request it
hands the cross-contract-call precompile, byte for byte, and what it takes back in the callback."""

import boa
import pytest
from eth_abi import encode
from eth_utils import keccak, to_checksum_address

CROSS_CONTRACT_CALL = "0x516Cded1D16af10CAd47D6D49128E2eB7d27b372"
LIGHT_CLIENT = "client-eth2.bridge.near"
ENGINE = "aurora"
DEPOSIT = 2 * 10**24
EMPTY_ADDRESS = boa.eval("empty(address)")
EMPTY_HASH = b"\x00" * 32

BLOCK = 26_616_282
BLOCK_HASH = keccak(b"block")
VIEW_GAS = 10 * 10**12
COMMIT_GAS = 60 * 10**12
SOME = b"\x01"
NONE = b"\x00"
FAILED, NOT_READY = 2, 0


def text(value):
    """A string or bytes the way borsh writes it: the length in four bytes, the lowest first"""
    value = value.encode() if isinstance(value, str) else value
    return len(value).to_bytes(4, "little") + value


def promise(account, method, args, gas):
    """A call on NEAR as borsh writes it: account, method, arguments, NEAR attached, gas"""
    return text(account) + text(method) + text(args) + bytes(16) + gas.to_bytes(8, "little")


def expected_request(committer, block, view_gas=VIEW_GAS, commit_gas=COMMIT_GAS):
    """What Aurora's engine reads as: run now (0), a call with a callback (1); the light
    client's block_hash_safe(block), then Aurora's own `call` of committer.commit(block)"""
    calldata = keccak(b"commit(uint256)")[:4] + encode(["uint256"], [block])
    call = b"\x00" + bytes.fromhex(committer.address[2:]) + bytes(32) + text(calldata)
    return (
        b"\x00\x01"
        + promise(LIGHT_CLIENT, "block_hash_safe", block.to_bytes(8, "little"), view_gas)
        + promise(ENGINE, "call", call, commit_gas)
    )


def test_request_is_the_light_clients_hash_of_the_block_with_a_commit_as_its_callback(
    committer, requested
):
    assert requested(BLOCK) == expected_request(committer, BLOCK)


@pytest.fixture(params=[1, 255, 256, 65_535, 2**32, BLOCK, 2**64 - 1])
def any_block(request):
    return request.param


def test_block_number_is_written_lowest_byte_first_for_near_and_as_a_word_for_the_commit(
    committer, requested, any_block
):
    sent = requested(any_block)

    assert sent == expected_request(committer, any_block)
    assert any_block.to_bytes(8, "little") in sent
    assert sent.count(encode(["uint256"], [any_block])) == 1


@pytest.mark.parametrize("block", [2**64, 2**64 + BLOCK, 2**256 - 1])
def test_block_number_near_cannot_hold_is_refused(committer, cross_contract_call, block):
    with boa.reverts():
        committer.request(block)

    assert cross_contract_call.calls() == 0


@pytest.mark.parametrize(
    "gas", [(1, 1), (5 * 10**12, 100 * 10**12), (2**64 - 1, 2**64 - 1), (0, 0)]
)
def test_caller_may_name_the_near_gas(committer, requested, gas):
    assert requested(BLOCK, *gas) == expected_request(committer, BLOCK, *gas)


def test_request_logs_the_block(committer):
    committer.request(BLOCK)

    (log,) = [e for e in committer.get_logs() if "RequestBlock" in str(e)]
    assert log.block_number == BLOCK


def test_first_request_pays_for_the_near_account_out_of_the_committers_own_wnear(
    committer, wnear, cross_contract_call
):
    committer.request(BLOCK)

    assert wnear.balanceOf(committer.address) == 0
    assert wnear.balanceOf(cross_contract_call.ENGINE_ADDRESS()) == DEPOSIT
    assert wnear.allowance(committer.address, cross_contract_call.address) == 0


def test_requests_pay_nothing_once_aurora_knows_of_the_account(
    committer, wnear, cross_contract_call
):
    committer.request(BLOCK)
    cross_contract_call.set_has_account(committer.address, True)
    wnear.mint(committer.address, 5 * DEPOSIT)

    committer.request(BLOCK + 1)
    committer.request(BLOCK + 2)

    assert wnear.balanceOf(committer.address) == 5 * DEPOSIT
    assert cross_contract_call.calls() == 3


def test_second_request_before_aurora_knows_of_the_account_reverts_and_takes_nothing(
    committer, wnear, cross_contract_call
):
    """Aurora would take the deposit again; the precompile was approved for one"""
    committer.request(BLOCK)
    wnear.mint(committer.address, 5 * DEPOSIT)

    with boa.reverts():
        committer.request(BLOCK + 1)

    assert wnear.balanceOf(committer.address) == 5 * DEPOSIT
    assert cross_contract_call.calls() == 1


def test_wnear_never_taken_stays_with_the_committer(committer, wnear, cross_contract_call):
    """As when someone else paid for the account on NEAR: nobody can take it out"""
    cross_contract_call.set_has_account(committer.address, True)

    committer.request(BLOCK)

    assert wnear.balanceOf(committer.address) == DEPOSIT
    assert wnear.allowance(committer.address, cross_contract_call.address) == DEPOSIT


def test_block_the_oracle_holds_is_not_asked_for_again(
    committer, cross_contract_call, near_account, light_client_gives
):
    light_client_gives(SOME + BLOCK_HASH)
    with boa.env.prank(near_account):
        committer.commit(BLOCK)

    with boa.reverts("Block already confirmed"):
        committer.request(BLOCK)

    assert cross_contract_call.calls() == 0


def test_block_voted_for_is_not_asked_for_again(
    committer, block_oracle, cross_contract_call, near_account, light_client_gives, dev_deployer
):
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(boa.env.generate_address(), True)
    light_client_gives(SOME + BLOCK_HASH)
    with boa.env.prank(near_account):
        committer.commit(BLOCK)

    with boa.reverts("Block already voted for"):
        committer.request(BLOCK)

    committer.request(BLOCK + 1)
    assert cross_contract_call.calls() == 1


def test_caller_pays_nothing_and_needs_no_wnear(committer, wnear):
    caller = boa.env.generate_address()
    wnear.mint(caller, DEPOSIT)

    with boa.env.prank(caller):
        committer.request(BLOCK)

    assert wnear.balanceOf(caller) == DEPOSIT


def test_first_request_without_the_wnear_reverts(committer, wnear, cross_contract_call):
    with boa.env.prank(committer.address):
        wnear.transfer(boa.env.generate_address(), 1)

    with boa.reverts():
        committer.request(BLOCK)

    assert cross_contract_call.calls() == 0
    assert wnear.balanceOf(committer.address) == DEPOSIT - 1


def test_request_the_precompile_refuses_reverts(committer, cross_contract_call):
    cross_contract_call.set_refuses(True)

    with boa.reverts():
        committer.request(BLOCK)


def test_ether_is_not_taken(committer):
    caller = boa.env.generate_address()
    boa.env.set_balance(caller, 10**18)

    with boa.env.prank(caller):
        with boa.reverts():
            committer.request(BLOCK, value=1)


def test_answer_brought_by_the_near_account_is_committed(
    committer, block_oracle, near_account, light_client_gives
):
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(near_account):
        assert committer.commit(BLOCK) == (BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH
    assert block_oracle.last_confirmed_block_number() == BLOCK


def test_block_committed_is_the_one_the_callback_names(
    committer, block_oracle, near_account, light_client_gives, any_block
):
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(near_account):
        committer.commit(any_block)

    assert block_oracle.get_block_hash(any_block) == BLOCK_HASH


def test_nobody_but_the_near_account_brings_an_answer(
    committer, block_oracle, light_client_gives, dev_deployer
):
    """An answer is there for anyone to read while a callback runs; who calls is what counts"""
    light_client_gives(SOME + BLOCK_HASH)
    stranger = boa.env.generate_address()
    engine = to_checksum_address(keccak(ENGINE.encode())[12:])
    light_client = to_checksum_address(keccak(LIGHT_CLIENT.encode())[12:])
    callers = [stranger, committer.address, CROSS_CONTRACT_CALL, dev_deployer, engine, light_client]

    for caller in callers:
        with boa.env.prank(caller):
            with boa.reverts("Not this contract's NEAR account"):
                committer.commit(BLOCK)

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


def test_near_account_of_another_committer_is_refused(
    committer, block_oracle, wnear, light_client_gives
):
    other = boa.load(
        "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, LIGHT_CLIENT, wnear
    )
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(other.NEAR_ACCOUNT_ADDRESS()):
        with boa.reverts("Not this contract's NEAR account"):
            committer.commit(BLOCK)


@pytest.mark.parametrize(
    "results",
    [
        pytest.param((NONE,), id="the light client has no such block"),
        pytest.param((FAILED,), id="the light client's call failed"),
        pytest.param((NOT_READY,), id="not ready"),
        pytest.param((), id="no result at all"),
        pytest.param((SOME + BLOCK_HASH, SOME + BLOCK_HASH), id="two results"),
        pytest.param((NONE, SOME + BLOCK_HASH), id="a second result with a hash"),
        pytest.param((b"\x02" + BLOCK_HASH,), id="neither none nor some"),
        pytest.param((NONE + BLOCK_HASH,), id="none with a hash after it"),
        pytest.param((SOME + BLOCK_HASH[:31],), id="a hash a byte short"),
        pytest.param((SOME + BLOCK_HASH + b"\x00",), id="a hash a byte long"),
        pytest.param((BLOCK_HASH,), id="a bare hash"),
        pytest.param((SOME + BLOCK_HASH + bytes(40),), id="longer than is read"),
        pytest.param((b"",), id="an empty success"),
    ],
)
def test_anything_but_one_hash_commits_nothing(
    committer, block_oracle, near_account, light_client_gives, results
):
    light_client_gives(*results)

    with boa.env.prank(near_account):
        with boa.reverts("No hash for the block"):
            committer.commit(BLOCK)

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


@pytest.mark.parametrize("extra", [b"\x00", b"\x01", bytes(22), bytes(23), bytes(100)])
def test_bytes_after_the_one_hash_commit_nothing(
    committer, block_oracle, near_account, precompile_holds, answer_of, extra
):
    """Not what the precompile writes for one result; nothing is cut off to make it fit"""
    precompile_holds(answer_of(SOME + BLOCK_HASH) + extra)

    with boa.env.prank(near_account):
        with boa.reverts("No hash for the block"):
            committer.commit(BLOCK)

    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH


def test_precompile_that_returns_nothing_commits_nothing(committer, near_account):
    """As outside a callback on a chain that has no such precompile"""
    with boa.env.prank(near_account):
        with boa.reverts("No hash for the block"):
            committer.commit(BLOCK)


def test_empty_hash_is_not_committed(committer, near_account, light_client_gives):
    light_client_gives(SOME + EMPTY_HASH)

    with boa.env.prank(near_account):
        with boa.reverts("Empty block hash"):
            committer.commit(BLOCK)


def test_answer_is_read_as_the_precompile_writes_it(answer_of):
    """The form checked against: one result, a success, 33 bytes, some"""
    assert answer_of(SOME + BLOCK_HASH) == bytes.fromhex("01000000012100000001") + BLOCK_HASH


def test_committing_a_block_again_changes_nothing(
    committer, block_oracle, near_account, light_client_gives
):
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(near_account):
        committer.commit(BLOCK)
        assert committer.commit(BLOCK) == (BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_another_hash_for_a_committed_block_reverts(
    committer, block_oracle, near_account, light_client_gives
):
    light_client_gives(SOME + BLOCK_HASH)
    with boa.env.prank(near_account):
        committer.commit(BLOCK)
    light_client_gives(SOME + keccak(b"another"))

    with boa.env.prank(near_account):
        with boa.reverts():
            committer.commit(BLOCK)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_above_threshold_one_the_answer_is_a_vote(
    committer, block_oracle, near_account, light_client_gives, dev_deployer
):
    other = boa.env.generate_address()
    with boa.env.prank(dev_deployer):
        block_oracle.add_committer(other, True)
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(near_account):
        committer.commit(BLOCK)
    assert block_oracle.get_block_hash(BLOCK) == EMPTY_HASH
    assert block_oracle.committer_votes(committer.address, BLOCK) == BLOCK_HASH
    with boa.env.prank(other):
        block_oracle.commit_block(BLOCK, BLOCK_HASH)

    assert block_oracle.get_block_hash(BLOCK) == BLOCK_HASH


def test_committer_that_is_not_listed_commits_nothing(
    block_oracle, engine_is, wnear, light_client_gives
):
    unlisted = boa.load(
        "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, LIGHT_CLIENT, wnear
    )
    light_client_gives(SOME + BLOCK_HASH)

    with boa.env.prank(unlisted.NEAR_ACCOUNT_ADDRESS()):
        with boa.reverts():
            unlisted.commit(BLOCK)


def test_near_account_is_the_committers_address_in_hex_under_the_engines(committer, near_account):
    assert committer.NEAR_ACCOUNT_ADDRESS() == near_account
    assert (committer.ENGINE(), committer.LIGHT_CLIENT()) == (ENGINE, LIGHT_CLIENT)


@pytest.mark.parametrize("engine", ["aurora", "a", "engine.testnet", "x" * 64])
def test_engine_account_is_read_from_the_chain(block_oracle, engine_is, wnear, engine):
    engine_is(engine)

    committer = boa.load(
        "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, LIGHT_CLIENT, wnear
    )

    name = committer.address.lower()[2:] + "." + engine
    assert committer.ENGINE() == engine
    assert committer.NEAR_ACCOUNT_ADDRESS() == to_checksum_address(keccak(name.encode())[12:])


def test_other_accounts_are_named_in_the_request(
    block_oracle, engine_is, wnear, cross_contract_call
):
    """On a testnet the engine and the light client have other names, of other lengths"""
    engine_is("engine.testnet")
    committer = boa.load(
        "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, "client.sepolia", wnear
    )
    wnear.mint(committer.address, DEPOSIT)

    committer.request(BLOCK)
    target = bytes.fromhex(CROSS_CONTRACT_CALL[2:])
    (call,) = [c for c in committer._computation.children if c.msg.to == target]

    calldata = keccak(b"commit(uint256)")[:4] + encode(["uint256"], [BLOCK])
    inner = b"\x00" + bytes.fromhex(committer.address[2:]) + bytes(32) + text(calldata)
    assert bytes(call.msg.data) == (
        b"\x00\x01"
        + promise("client.sepolia", "block_hash_safe", BLOCK.to_bytes(8, "little"), VIEW_GAS)
        + promise("engine.testnet", "call", inner, COMMIT_GAS)
    )


def test_chain_without_the_precompile_is_refused(block_oracle, wnear):
    """Anywhere but on Aurora the address holds no code and answers nothing"""
    with boa.reverts("No engine account"):
        boa.load(
            "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, LIGHT_CLIENT, wnear
        )


def test_precompile_is_approved_for_exactly_the_deposit(committer, wnear, cross_contract_call):
    fresh = boa.load(
        "contracts/native/AuroraBlockCommitter.vy", committer.BLOCK_ORACLE(), LIGHT_CLIENT, wnear
    )

    assert wnear.allowance(fresh.address, cross_contract_call.address) == DEPOSIT
    assert fresh.ACCOUNT_DEPOSIT() == DEPOSIT


def test_constructor_arguments_are_required(block_oracle, engine_is, wnear):
    path = "contracts/native/AuroraBlockCommitter.vy"

    with boa.reverts("Invalid block oracle"):
        boa.load(path, EMPTY_ADDRESS, LIGHT_CLIENT, wnear)
    with boa.reverts("Invalid light client"):
        boa.load(path, block_oracle.address, "", wnear)
    with boa.reverts("Invalid wNEAR"):
        boa.load(path, block_oracle.address, LIGHT_CLIENT, EMPTY_ADDRESS)
