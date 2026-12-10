import json
import os
from contextlib import contextmanager

import boa
import pytest
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# The Arbitrum chains the oracle is deployed on: a public endpoint, and the chain's Inbox and Bridge
# on Ethereum (Robinhood's from docs.robinhood.com/chain/protocol-contracts)
ARBITRUM_CHAINS = {
    "arbitrum": {
        "rpc": "https://arbitrum-one-rpc.publicnode.com",
        "inbox": "0x4Dbd4fc535Ac27206064B68FfCf827b0A60BAB3f",
        "bridge": "0x8315177aB297bA92A06054cE80a67Ed4DBd7ed3a",
    },
    "robinhood": {
        "rpc": "https://rpc.mainnet.chain.robinhood.com",
        "inbox": "0x1A07cc4BD17E0118BdB54D70990D2158AbAD7a2D",
        "bridge": "0xDf8755334ce7A73cCF6b581C02eA649AE3E864b3",
    },
}
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
# What an Arbitrum chain adds to the address of a contract on Ethereum calling through its bridge
ALIAS_OFFSET = 0x1111000000000000000000000000000000001111
FORK_BLOCKS_BEHIND = 30

INBOX_ABI = json.dumps(
    [
        {
            "type": "event",
            "name": "InboxMessageDelivered",
            "anonymous": False,
            "inputs": [
                {"name": "messageNum", "type": "uint256", "indexed": True},
                {"name": "data", "type": "bytes", "indexed": False},
            ],
        },
        {
            "type": "function",
            "name": "calculateRetryableSubmissionFee",
            "stateMutability": "view",
            "inputs": [
                {"name": "dataLength", "type": "uint256"},
                {"name": "baseFee", "type": "uint256"},
            ],
            "outputs": [{"name": "", "type": "uint256"}],
        },
        {
            "type": "function",
            "name": "bridge",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"name": "", "type": "address"}],
        },
    ]
)
BRIDGE_ABI = json.dumps(
    [
        {
            "type": "event",
            "name": "MessageDelivered",
            "anonymous": False,
            "inputs": [
                {"name": "messageIndex", "type": "uint256", "indexed": True},
                {"name": "beforeInboxAcc", "type": "bytes32", "indexed": True},
                {"name": "inbox", "type": "address", "indexed": False},
                {"name": "kind", "type": "uint8", "indexed": False},
                {"name": "sender", "type": "address", "indexed": False},
                {"name": "messageDataHash", "type": "bytes32", "indexed": False},
                {"name": "baseFeeL1", "type": "uint256", "indexed": False},
                {"name": "timestamp", "type": "uint64", "indexed": False},
            ],
        }
    ]
)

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
    """Every test here that names a chain runs on each. ARBITRUM_FORK_CHAINS=arbitrum narrows them."""
    if "arbitrum_chain" in metafunc.fixturenames:
        only = [name for name in os.getenv("ARBITRUM_FORK_CHAINS", "").split(",") if name]
        metafunc.parametrize("arbitrum_chain", only or sorted(ARBITRUM_CHAINS))


@pytest.fixture(scope="session")
def alias_of():
    """The address an Arbitrum chain runs a contract's messages from"""
    return lambda address: Web3.to_checksum_address(
        "0x%040x" % ((int(str(address), 16) + ALIAS_OFFSET) % 2**160)
    )


@pytest.fixture(scope="session")
def ethereum_rpc(drpc_api_key):
    """Ethereum's endpoint: MAINNET_FORK_RPC, dRPC with a key, else a public one"""
    return os.getenv("MAINNET_FORK_RPC") or (
        f"https://lb.drpc.org/ogrpc?network=ethereum&dkey={drpc_api_key}"
        if drpc_api_key
        else ETHEREUM_RPC
    )


@pytest.fixture(scope="session")
def ethereum(ethereum_rpc):
    """Ethereum itself, to compare against"""
    return Web3(Web3.HTTPProvider(ethereum_rpc))


@pytest.fixture(scope="session")
def ethereum_block(ethereum):
    """An Ethereum block by number, fetched once"""
    blocks = {}

    def block(number):
        if number not in blocks:
            blocks[number] = ethereum.eth.get_block(number)
        return blocks[number]

    return block


@pytest.fixture()
def ethereum_header(ethereum_block):
    """RLP header of an Ethereum block by number"""
    return lambda number: encode_header(ethereum_block(number))


@pytest.fixture()
def chain(arbitrum_chain):
    """The chain's endpoint and its Inbox and Bridge on Ethereum"""
    return ARBITRUM_CHAINS[arbitrum_chain]


@pytest.fixture()
def rpc_url(arbitrum_chain, chain, drpc_api_key):
    """The chain to fork: dRPC with a key where it serves the chain, its public endpoint without"""
    if drpc_api_key and arbitrum_chain == "arbitrum":
        return f"https://lb.drpc.org/ogrpc?network=arbitrum&dkey={drpc_api_key}"
    return chain["rpc"]


@pytest.fixture()
def ethereum_head(ethereum):
    """The Ethereum block the forks of Ethereum are taken at, a few behind the head"""
    return ethereum.eth.block_number - 5


@pytest.fixture()
def on_ethereum(ethereum_rpc, ethereum_head):
    """A fork of Ethereum of its own, entered with `with on_ethereum():`"""
    with boa.swap_env(boa.Env()):
        boa.fork(url=ethereum_rpc, block_identifier=ethereum_head, cache_dir=None)
        boa.env.enable_fast_mode()
        env = boa.env  # the fork is an environment of its own, not the one swapped in above

    @contextmanager
    def enter():
        with boa.swap_env(env):
            yield

    return enter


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
def deployments():
    """The mainnet deployment record: chain -> contract name -> address"""
    path = os.path.join(
        os.path.dirname(__file__), "../../../scripts/deployment/deployment_state.json"
    )
    with open(path) as file:
        return json.load(file)["deployments"]["mainnets"]


@pytest.fixture()
def sender(on_ethereum, deployments):
    """ArbitrumBlockSender on the fork of Ethereum, reading the deployed MainnetBlockView"""
    with on_ethereum():
        return boa.load(
            "contracts/native/ArbitrumBlockSender.vy", deployments["ethereum"]["MainnetBlockView"]
        )


@pytest.fixture()
def inbox(on_ethereum, chain):
    """The chain's Inbox on the fork of Ethereum; its Bridge is made known for the logs"""
    with on_ethereum():
        boa.loads_abi(BRIDGE_ABI, name="Bridge").at(chain["bridge"])
        return boa.loads_abi(INBOX_ABI, name="Inbox").at(chain["inbox"])


@pytest.fixture()
def send(on_ethereum, sender, chain, inbox):
    """Send a block through the chain's real Inbox on the fork of Ethereum. Returns what the
    Inbox and the Bridge logged: who the chain will run the ticket as, to whom, and the call."""

    def send_block(committer, block_number, value=10**15, gas_limit=150_000, gas_price=10**8):
        with on_ethereum():
            caller = boa.env.generate_address()
            boa.env.set_balance(caller, 10**18)
            cost = 50 * inbox.calculateRetryableSubmissionFee(68, 10**9)
            with boa.env.prank(caller):
                number = sender.send(
                    chain["inbox"], committer, block_number, cost, gas_limit, gas_price, value=value
                )
            logs = {type(log).__name__: log for log in sender.get_logs()}
        data = logs["InboxMessageDelivered"].data
        words = [int.from_bytes(data[i : i + 32], "big") for i in range(0, 9 * 32, 32)]
        return {
            "number": number,
            "caller": caller,
            "cost": cost,
            "bridge_inbox": logs["MessageDelivered"].inbox,
            "kind": logs["MessageDelivered"].kind,
            "runs_as": logs["MessageDelivered"].sender,
            "to": Web3.to_checksum_address("0x%040x" % words[0]),
            "call_value": words[1],
            "value": words[2],
            "max_submission_cost": words[3],
            "refunds": [Web3.to_checksum_address("0x%040x" % word) for word in words[4:6]],
            "gas_limit": words[6],
            "gas_price": words[7],
            "data": data[9 * 32 :],
            "data_length": words[8],
            "sent": logs["SendBlock"],
        }

    return send_block


@pytest.fixture()
def committer(forked_env, block_oracle, block_headers_decoder, dev_deployer, sender):
    """ArbitrumBlockCommitter as the only committer of a fresh oracle on the chain, fed by the
    sender on the fork of Ethereum"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", block_oracle.address, sender.address
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture()
def deployed(deployments, arbitrum_chain):
    """Addresses of the contracts deployed on the forked chain"""
    return deployments[arbitrum_chain]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on the chain, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_committer(live_oracle, deployed, sender):
    """ArbitrumBlockCommitter as a committer of the deployed oracle: the one the deployment record
    names once there is one, until then a fresh one added by the oracle's owner"""
    if "ArbitrumBlockCommitter" in deployed:
        return boa.load_partial("contracts/native/ArbitrumBlockCommitter.vy").at(
            deployed["ArbitrumBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", live_oracle.address, sender.address
        )
        live_oracle.add_committer(committer.address)
    return committer
