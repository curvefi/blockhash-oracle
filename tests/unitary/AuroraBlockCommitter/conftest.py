import boa
import pytest
from eth_utils import keccak, to_checksum_address

MOCKS = "tests/unitary/AuroraBlockCommitter/mocks/"
# Aurora's precompiles: schedule a call on NEAR, read what the call before a callback gave, name
# the NEAR account Aurora itself runs as
CROSS_CONTRACT_CALL = "0x516Cded1D16af10CAd47D6D49128E2eB7d27b372"
PROMISE_RESULT = "0x0A3540F79BE10EF14890e87c1A0040A68Cc6AF71"
CURRENT_ACCOUNT_ID = "0xfeFAe79E4180Eb0284F261205E3F8CEA737afF56"
LIGHT_CLIENT = "client-eth2.bridge.near"
ENGINE = "aurora"
DEPOSIT = 2 * 10**24


def returns(data):
    """Code that returns `data` whatever it is called with"""
    assert len(data) < 256
    head = [0x60, len(data), 0x60, 0x0C, 0x60, 0x00, 0x39, 0x60, len(data), 0x60, 0x00, 0xF3]
    return bytes(head) + data


def _answer_of(*results):
    """What the promise result precompile returns, in borsh: how many results, then each one:
    1 and its bytes with their length for a success, 2 for a failure, 0 for one not ready"""
    out = len(results).to_bytes(4, "little")
    for result in results:
        if isinstance(result, bytes):
            out += b"\x01" + len(result).to_bytes(4, "little") + result
        else:
            out += bytes([result])
    return out


@pytest.fixture(scope="session")
def answer_of():
    return _answer_of


@pytest.fixture()
def engine_is():
    """Have the precompile name the NEAR account Aurora runs as"""

    def name(account):
        boa.env.set_code(to_checksum_address(CURRENT_ACCOUNT_ID), returns(account.encode()))

    name(ENGINE)
    return name


@pytest.fixture()
def wnear():
    return boa.load("tests/unitary/ArbitrumTokenBlockSender/mocks/MockFeeToken.vy")


@pytest.fixture()
def cross_contract_call(wnear):
    """The stand-in for the precompile, at the precompile's own address"""
    return boa.load(
        MOCKS + "MockCrossContractCall.vy", wnear.address, override_address=CROSS_CONTRACT_CALL
    )


@pytest.fixture()
def committer(block_oracle, engine_is, wnear, cross_contract_call, dev_deployer):
    """AuroraBlockCommitter as the oracle's only committer, holding the wNEAR its NEAR account
    costs"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/AuroraBlockCommitter.vy", block_oracle.address, LIGHT_CLIENT, wnear
        )
        block_oracle.add_committer(committer.address, True)
    wnear.mint(committer.address, DEPOSIT)
    return committer


@pytest.fixture()
def near_account(committer):
    """The address a call from the committer's own NEAR account comes from"""
    name = committer.address.lower()[2:] + "." + ENGINE
    return to_checksum_address(keccak(name.encode())[12:])


@pytest.fixture()
def light_client_gives():
    """Have the promise result precompile hold an answer: by default one success with the
    light client's `Some(hash)`, else the results named"""

    def give(*results):
        boa.env.set_code(to_checksum_address(PROMISE_RESULT), returns(_answer_of(*results)))

    return give


@pytest.fixture()
def precompile_holds():
    """Have the promise result precompile return these very bytes"""
    return lambda raw: boa.env.set_code(to_checksum_address(PROMISE_RESULT), returns(raw))


@pytest.fixture()
def requested(committer):
    """Request a block and return the bytes the precompile was called with"""

    def request(*args, **kwargs):
        committer.request(*args, **kwargs)
        target = bytes.fromhex(CROSS_CONTRACT_CALL[2:])
        (call,) = [c for c in committer._computation.children if c.msg.to == target]
        assert call.msg.value == 0
        return bytes(call.msg.data)

    return request
