import boa
import pytest
from eth_abi import encode
from eth_utils import keccak

MOCKS = "tests/unitary/GnosisBlockCommitter/mocks/"
ETHEREUM = (1).to_bytes(32, "big")
COMMIT = keccak(b"commit(uint256,bytes32)")[:4]


@pytest.fixture()
def block_view():
    return boa.load(MOCKS + "MockBlockView.vy")


@pytest.fixture()
def foreign_bridge():
    """The bridge's end on Ethereum"""
    return boa.load(MOCKS + "MockBridge.vy")


@pytest.fixture()
def bridge():
    """The bridge's end on Gnosis"""
    return boa.load(MOCKS + "MockBridge.vy")


@pytest.fixture()
def sender(block_view, foreign_bridge):
    """GnosisBlockSender, the contract on Ethereum"""
    return boa.load(
        "contracts/native/GnosisBlockSender.vy", block_view.address, foreign_bridge.address
    )


@pytest.fixture()
def committer(block_oracle, bridge, sender, dev_deployer):
    """GnosisBlockCommitter as the oracle's only committer, fed by the sender over the bridge"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/GnosisBlockCommitter.vy",
            block_oracle.address,
            bridge.address,
            sender.address,
        )
        block_oracle.add_committer(committer.address, True)
    return committer


@pytest.fixture()
def deliver(bridge, committer, sender):
    """The bridge on Gnosis running a commit: from the sender on Ethereum unless told otherwise"""

    def run(block_number, block_hash, message_sender=None, chain_id=ETHEREUM):
        data = COMMIT + encode(["uint256", "bytes32"], [block_number, block_hash])
        bridge.deliver(committer.address, data, message_sender or sender.address, chain_id)

    return run
