import boa
import pytest
from eth_abi import encode

MOCKS = "tests/unitary/PolygonBlockCommitter/mocks/"
STATE_ID = 3_224_855


@pytest.fixture()
def block_view():
    return boa.load(MOCKS + "MockBlockView.vy")


@pytest.fixture()
def fx_root():
    """The state sync's end on Ethereum"""
    return boa.load(MOCKS + "MockFxPortal.vy")


@pytest.fixture()
def fx_child():
    """The state sync's end on Polygon"""
    return boa.load(MOCKS + "MockFxPortal.vy")


@pytest.fixture()
def sender(block_view, fx_root):
    """PolygonBlockSender, the contract on Ethereum"""
    return boa.load("contracts/native/PolygonBlockSender.vy", block_view.address, fx_root.address)


@pytest.fixture()
def committer(block_oracle, fx_child, sender, dev_deployer):
    """PolygonBlockCommitter as the oracle's only committer, fed by the sender over the state sync"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/PolygonBlockCommitter.vy",
            block_oracle.address,
            fx_child.address,
            sender.address,
        )
        block_oracle.add_committer(committer.address, True)
    return committer


@pytest.fixture()
def deliver(fx_child, committer, sender):
    """FxChild on Polygon handing over a message: of the sender on Ethereum unless told otherwise"""

    def run(block_number, block_hash, root_sender=None, data=None):
        if data is None:
            data = encode(["uint256", "bytes32"], [block_number, block_hash])
        fx_child.deliver(committer.address, STATE_ID, root_sender or sender.address, data)

    return run
