import boa
import pytest

MOCKS = "tests/unitary/ArbitrumBlockCommitter/mocks/"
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
    return boa.load(MOCKS + "MockBlockView.vy")


@pytest.fixture()
def inbox():
    return boa.load(MOCKS + "MockInbox.vy")


@pytest.fixture()
def sender(block_view):
    """ArbitrumBlockSender, the contract on Ethereum"""
    return boa.load("contracts/native/ArbitrumBlockSender.vy", block_view.address)


@pytest.fixture()
def committer(block_oracle, sender, dev_deployer):
    """ArbitrumBlockCommitter as the oracle's only committer, fed by the sender"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", block_oracle.address, sender.address
        )
        block_oracle.add_committer(committer.address, True)
    return committer


@pytest.fixture()
def bridge(sender, alias_of):
    """The caller a ticket of the sender runs as on the chain"""
    return alias_of(sender.address)
