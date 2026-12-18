import boa
import pytest

MOCKS = "tests/unitary/ArbitrumTokenBlockSender/mocks/"
# What an Arbitrum chain adds to the address of a contract on Ethereum calling through its bridge
ALIAS_OFFSET = 0x1111000000000000000000000000000000001111


@pytest.fixture(scope="session")
def alias_of():
    """The address an Arbitrum chain runs a contract's messages from"""
    return lambda address: boa.eval(
        f"convert({(int(str(address), 16) + ALIAS_OFFSET) % 2**160}, address)"
    )


@pytest.fixture()
def block_view():
    return boa.load("tests/unitary/ArbitrumBlockCommitter/mocks/MockBlockView.vy")


@pytest.fixture()
def token():
    """The chain's fee token on Ethereum"""
    return boa.load(MOCKS + "MockFeeToken.vy")


@pytest.fixture()
def inbox(token):
    return boa.load(MOCKS + "MockTokenInbox.vy", token.address)


@pytest.fixture()
def sender(block_view):
    """ArbitrumTokenBlockSender, the contract on Ethereum"""
    return boa.load("contracts/native/ArbitrumTokenBlockSender.vy", block_view.address)


@pytest.fixture()
def committer(block_oracle, sender, dev_deployer):
    """ArbitrumBlockCommitter as the oracle's only committer, fed by the token sender"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", block_oracle.address, sender.address
        )
        block_oracle.add_committer(committer.address, True)
    return committer
