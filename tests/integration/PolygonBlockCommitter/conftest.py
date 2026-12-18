import json
import os
from contextlib import contextmanager

import boa
import pytest
from eth_abi import decode
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# Polygon's state sync for any contract: its end on Ethereum and its end on Polygon
FX_ROOT = "0xfe5e5D361b2ad62c541bAb87C45a0B9B018389a2"
FX_CHILD = "0x8397259c983751DAf40400790063935a11afa28a"
# Polygon's own contract that takes every state sync, and the address the chain calls it from
STATE_RECEIVER = "0x0000000000000000000000000000000000001001"
SYSTEM = "0xffffFFFfFFffffffffffffffFfFFFfffFFFfFFfE"
POLYGON_RPC = "https://polygon-bor-rpc.publicnode.com"
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
FORK_BLOCKS_BEHIND = 30


def _function(name, inputs, outputs=(), mutability="view"):
    return {
        "type": "function",
        "name": name,
        "stateMutability": mutability,
        "inputs": [{"name": f"arg{i}", "type": kind} for i, kind in enumerate(inputs)],
        "outputs": [{"name": "", "type": kind} for kind in outputs],
    }


def _event(name, inputs):
    return {
        "type": "event",
        "name": name,
        "anonymous": False,
        "inputs": [{"name": n, "type": kind, "indexed": indexed} for n, kind, indexed in inputs],
    }


FX_ROOT_ABI = json.dumps(
    [_function("fxChild", [], ["address"]), _function("stateSender", [], ["address"])]
)
STATE_SENDER_ABI = json.dumps(
    [
        _function("counter", [], ["uint256"]),
        _function("registrations", ["address"], ["address"]),
        _event(
            "StateSynced",
            [
                ("id", "uint256", True),
                ("contractAddress", "address", True),
                ("data", "bytes", False),
            ],
        ),
    ]
)
FX_CHILD_ABI = json.dumps(
    [
        _function("fxRoot", [], ["address"]),
        _function("onStateReceive", ["uint256", "bytes"], mutability="nonpayable"),
    ]
)
STATE_RECEIVER_ABI = json.dumps(
    [
        _function("lastStateId", [], ["uint256"]),
        _function("gasOracle", [], ["address"]),
        _function("failedStateSyncsRoot", [], ["bytes32"]),
        _function("failedStateSyncHashes", ["uint256"], ["bytes32"]),
        _function("receiverGas", ["uint256", "address", "bytes"], ["uint256"]),
        _function("commitState", ["uint256", "bytes"], ["bool"], "nonpayable"),
        _function(
            "replayFailedStateSyncWithData",
            ["uint256", "address", "bytes"],
            mutability="nonpayable",
        ),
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
def rpc_url(drpc_api_key):
    """Polygon, to fork: dRPC with a key, a public endpoint without"""
    if drpc_api_key:
        return f"https://lb.drpc.org/ogrpc?network=polygon&dkey={drpc_api_key}"
    return POLYGON_RPC


@pytest.fixture()
def forked_env(rpc_url):
    """Fork Polygon a few blocks behind its head: a public endpoint spreads requests over several
    nodes, and one that has not seen the newest block yet answers "block is out of range" """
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
def fx_root(on_ethereum):
    """FxRoot, on the fork of Ethereum"""
    with on_ethereum():
        return boa.loads_abi(FX_ROOT_ABI, name="FxRoot").at(FX_ROOT)


@pytest.fixture()
def state_sender(on_ethereum, fx_root):
    """Polygon's StateSender on Ethereum, which FxRoot hands its messages to"""
    with on_ethereum():
        return boa.loads_abi(STATE_SENDER_ABI, name="StateSender").at(fx_root.stateSender())


@pytest.fixture()
def sender(on_ethereum, deployments, state_sender):
    """PolygonBlockSender on the fork of Ethereum, reading the deployed MainnetBlockView and
    passing messages to the real FxRoot"""
    with on_ethereum():
        return boa.load(
            "contracts/native/PolygonBlockSender.vy",
            deployments["ethereum"]["MainnetBlockView"],
            FX_ROOT,
        )


@pytest.fixture()
def strangers_sender(on_ethereum, deployments, state_sender):
    """A sender anyone could deploy: the same code, passing messages to the same real FxRoot"""
    with on_ethereum():
        return boa.load(
            "contracts/native/PolygonBlockSender.vy",
            deployments["ethereum"]["MainnetBlockView"],
            FX_ROOT,
        )


@pytest.fixture()
def send(on_ethereum, sender, state_sender):
    """Send a block through the real FxRoot on the fork of Ethereum, from the sender under test
    unless another is named. Returns the state sync as Polygon's validators will carry it."""

    def send_block(committer, block_number, through=None):
        with on_ethereum():
            caller = boa.env.generate_address()
            boa.env.set_balance(caller, 10**18)
            contract = through or sender
            with boa.env.prank(caller):
                state_id = contract.send(committer, block_number)
            logs = {type(log).__name__: log for log in contract.get_logs()}
        synced = logs["StateSynced"]
        root_sender, receiver, inner = decode(["address", "address", "bytes"], synced.data)
        return {
            "id": state_id,
            "synced_id": synced.id,
            "to": synced.contractAddress,
            "data": synced.data,
            "root_sender": Web3.to_checksum_address(root_sender),
            "receiver": Web3.to_checksum_address(receiver),
            "inner": inner,
            "sent": logs["SendBlock"],
        }

    return send_block


@pytest.fixture()
def fx_child(forked_env):
    """FxChild on Polygon"""
    return boa.loads_abi(FX_CHILD_ABI, name="FxChild").at(FX_CHILD)


@pytest.fixture()
def state_receiver(forked_env):
    """Polygon's StateReceiver, the contract the chain itself hands every state sync to"""
    return boa.loads_abi(STATE_RECEIVER_ABI, name="StateReceiver").at(STATE_RECEIVER)


@pytest.fixture()
def carry(state_receiver, fx_child):
    """Carry a state sync to Polygon the way the chain does: a call of the StateReceiver from the
    system address, which gives FxChild the gas Polygon gives any receiver. The receiver takes
    states in order, so the fork's is first told it has seen every state before this one.
    Returns whether the message ran."""

    def run(message):
        boa.env.set_storage(STATE_RECEIVER, 0, message["id"] - 1)
        assert state_receiver.lastStateId() == message["id"] - 1
        record = encode([message["id"], bytes.fromhex(message["to"][2:]), message["data"]])
        with boa.env.prank(SYSTEM):
            return state_receiver.commitState(0, record)

    return run


@pytest.fixture()
def committer(forked_env, block_oracle, block_headers_decoder, dev_deployer, sender):
    """PolygonBlockCommitter as the only committer of a fresh oracle on Polygon, fed by the sender
    on the fork of Ethereum over the real state sync"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/PolygonBlockCommitter.vy",
            block_oracle.address,
            FX_CHILD,
            sender.address,
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture()
def deployed(deployments):
    """Addresses of the contracts deployed on Polygon"""
    return deployments["polygon"]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on Polygon, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_sender(on_ethereum, sender, deployments):
    """The sender the deployed committer listens to: the one the deployment record names once
    there is one, until then the fresh one on the fork of Ethereum"""
    if "PolygonBlockSender" not in deployments["ethereum"]:
        return sender
    with on_ethereum():
        return boa.load_partial("contracts/native/PolygonBlockSender.vy").at(
            deployments["ethereum"]["PolygonBlockSender"]
        )


@pytest.fixture()
def live_committer(live_oracle, deployed, live_sender):
    """PolygonBlockCommitter as a committer of the deployed oracle: the one the deployment record
    names once there is one, until then a fresh one added by the oracle's owner"""
    if "PolygonBlockCommitter" in deployed:
        return boa.load_partial("contracts/native/PolygonBlockCommitter.vy").at(
            deployed["PolygonBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/PolygonBlockCommitter.vy",
            live_oracle.address,
            FX_CHILD,
            live_sender.address,
        )
        live_oracle.add_committer(committer.address)
    return committer
