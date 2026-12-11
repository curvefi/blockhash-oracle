import json
import os

import boa
import pytest
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# The L1Block predeploy, at the same address on every OP Stack chain
L1_BLOCK = "0x4200000000000000000000000000000000000015"

# The OP Stack chains the oracle is deployed on: dRPC network name and a public endpoint
OP_STACK_CHAINS = {
    "optimism": "https://optimism-rpc.publicnode.com",
    "base": "https://base-rpc.publicnode.com",
    "fraxtal": "https://rpc.frax.com",
    "unichain": "https://unichain-rpc.publicnode.com",
    "ink": "https://rpc-gel.inkonchain.com",
    "mantle": "https://rpc.mantle.xyz",
    "celo": "https://forno.celo.org",
    "xlayer": "https://rpc.xlayer.tech",
}

FORK_BLOCKS_BEHIND = 30
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"

HEADER_FIELDS = [
    "parentHash",
    "sha3Uncles",
    "miner",
    "stateRoot",
    "transactionsRoot",
    "receiptsRoot",
    "logsBloom",
    "difficulty",
    "number",
    "gasLimit",
    "gasUsed",
    "timestamp",
    "extraData",
    "mixHash",
    "nonce",
]
OPTIONAL_HEADER_FIELDS = [
    "baseFeePerGas",
    "withdrawalsRoot",
    "blobGasUsed",
    "excessBlobGas",
    "parentBeaconBlockRoot",
    "requestsHash",
]


def encode_header(block):
    """RLP header of a block as a node returns it, checked against the block's hash"""
    fields = [block[key] for key in HEADER_FIELDS]
    fields += [block[key] for key in OPTIONAL_HEADER_FIELDS if block.get(key) is not None]
    fields[2] = bytes.fromhex(fields[2][2:])  # the miner comes as a string
    header = encode([field if isinstance(field, int) else bytes(field) for field in fields])
    assert keccak(header) == bytes(block["hash"]), f"header fields changed: {sorted(block)}"
    return header


def pytest_generate_tests(metafunc):
    """Every test here runs on each OP Stack chain. OP_STACK_FORK_CHAINS=base,ink narrows them."""
    if "op_stack_chain" in metafunc.fixturenames:
        only = [name for name in os.getenv("OP_STACK_FORK_CHAINS", "").split(",") if name]
        metafunc.parametrize("op_stack_chain", only or sorted(OP_STACK_CHAINS))


@pytest.fixture()
def rpc_url(op_stack_chain, drpc_api_key):
    """The chain to fork: dRPC with a key, its public endpoint without"""
    if drpc_api_key:
        return f"https://lb.drpc.org/ogrpc?network={op_stack_chain}&dkey={drpc_api_key}"
    return OP_STACK_CHAINS[op_stack_chain]


@pytest.fixture()
def forked_env(rpc_url):
    """Fork the chain a few blocks behind its head: a public endpoint spreads requests over
    several nodes, and one that has not seen the newest block yet answers "block is out of range" """
    block = Web3(Web3.HTTPProvider(rpc_url)).eth.block_number - FORK_BLOCKS_BEHIND
    with boa.swap_env(boa.Env()):
        boa.fork(url=rpc_url, block_identifier=block, cache_dir=None)
        boa.env.enable_fast_mode()
        yield


@pytest.fixture(scope="session")
def ethereum(drpc_api_key):
    """Ethereum itself, to compare against. MAINNET_FORK_RPC overrides the endpoint."""
    url = os.getenv("MAINNET_FORK_RPC") or (
        f"https://lb.drpc.org/ogrpc?network=ethereum&dkey={drpc_api_key}"
        if drpc_api_key
        else ETHEREUM_RPC
    )
    return Web3(Web3.HTTPProvider(url))


@pytest.fixture(scope="session")
def ethereum_block(ethereum):
    """An Ethereum block by number, fetched once: the chains hold nearly the same blocks"""
    blocks = {}

    def block(number):
        if number not in blocks:
            blocks[number] = ethereum.eth.get_block(number)
        return blocks[number]

    return block


@pytest.fixture()
def ethereum_headers(ethereum_block):
    """Headers of `count` Ethereum blocks from `start` downwards: they prove block start - count"""

    def headers(start, count):
        return [encode_header(ethereum_block(start - i)) for i in range(count)]

    return headers


@pytest.fixture()
def l1_block(forked_env):
    return boa.loads_abi(
        """[{"name": "number", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "uint64"}]},
        {"name": "hash", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "bytes32"}]}]"""
    ).at(L1_BLOCK)


@pytest.fixture()
def latest_block(l1_block):
    """The latest Ethereum block the chain holds"""
    return l1_block.number()


@pytest.fixture()
def committer(forked_env, block_oracle, block_headers_decoder, dev_deployer):
    """OPStackBlockCommitter as the only committer of a fresh oracle, with a header verifier set"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/OPStackBlockCommitter.vy", block_oracle.address, L1_BLOCK
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture(scope="session")
def deployments():
    """The mainnet deployment record: chain -> contract name -> address"""
    path = os.path.join(
        os.path.dirname(__file__), "../../../scripts/deployment/deployment_state.json"
    )
    with open(path) as file:
        return json.load(file)["deployments"]["mainnets"]


@pytest.fixture()
def deployed(deployments, op_stack_chain):
    """Addresses of the contracts deployed on the forked chain"""
    return deployments[op_stack_chain]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on the chain, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def deployed_committer(live_oracle, deployed):
    """The OPStackBlockCommitter deployed on the chain, as its oracle has it today"""
    return boa.load_partial("contracts/native/OPStackBlockCommitter.vy").at(
        deployed["OPStackBlockCommitter"]
    )


@pytest.fixture()
def live_committer(live_oracle, deployed_committer):
    """The deployed committer with its oracle at threshold 2: raised where it is lower (Fraxtal,
    whose second vote is to be the chain's own while Chainlink does not deliver there)"""
    if live_oracle.threshold() < 2:
        owner = live_oracle.owner()
        boa.env.set_balance(owner, 10**18)
        with boa.env.prank(owner):
            live_oracle.set_threshold(2)
    return deployed_committer
