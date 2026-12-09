import boa
import pytest

MOCKS = "tests/unitary/OPStackBlockCommitter/mocks/"


@pytest.fixture()
def l1_block():
    return boa.load(MOCKS + "MockL1Block.vy")


@pytest.fixture()
def committer(block_oracle, l1_block, dev_deployer):
    """OPStackBlockCommitter as the oracle's only committer"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/OPStackBlockCommitter.vy", block_oracle.address, l1_block.address
        )
        block_oracle.add_committer(committer.address, True)
    return committer
