import json
import os
from contextlib import contextmanager

import boa
import pytest
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# Gnosis's Arbitrary Message Bridge: its end on Ethereum and its end on Gnosis
FOREIGN_BRIDGE = "0x4C36d2919e407f0Cc2Ee3c993ccF8ac26d9CE64e"
HOME_BRIDGE = "0x75Df5AF045d91108662D8080fD1FEFAd6aA0bb59"
GNOSIS_RPC = "https://rpc.gnosischain.com"
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
FORK_BLOCKS_BEHIND = 30

FOREIGN_ABI = json.dumps(
    [
        {
            "type": "event",
            "name": "UserRequestForAffirmation",
            "anonymous": False,
            "inputs": [
                {"name": "messageId", "type": "bytes32", "indexed": True},
                {"name": "encodedData", "type": "bytes", "indexed": False},
            ],
        },
        {
            "type": "function",
            "name": "maxGasPerTx",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"name": "", "type": "uint256"}],
        },
    ]
)
HOME_ABI = json.dumps(
    [
        {
            "type": "function",
            "name": "executeAffirmation",
            "stateMutability": "nonpayable",
            "inputs": [{"name": "message", "type": "bytes"}],
            "outputs": [],
        },
        {
            "type": "function",
            "name": "messageCallStatus",
            "stateMutability": "view",
            "inputs": [{"name": "id", "type": "bytes32"}],
            "outputs": [{"name": "", "type": "bool"}],
        },
        {
            "type": "function",
            "name": "failedMessageSender",
            "stateMutability": "view",
            "inputs": [{"name": "id", "type": "bytes32"}],
            "outputs": [{"name": "", "type": "address"}],
        },
        {
            "type": "function",
            "name": "validatorContract",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"name": "", "type": "address"}],
        },
    ]
)
VALIDATORS_ABI = json.dumps(
    [
        {
            "type": "function",
            "name": "requiredSignatures",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"name": "", "type": "uint256"}],
        },
        {
            "type": "function",
            "name": "validatorList",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"name": "", "type": "address[]"}],
        },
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
    """Gnosis, to fork: dRPC with a key, the public endpoint without"""
    if drpc_api_key:
        return f"https://lb.drpc.org/ogrpc?network=gnosis&dkey={drpc_api_key}"
    return GNOSIS_RPC


@pytest.fixture()
def forked_env(rpc_url):
    """Fork Gnosis a few blocks behind its head: a public endpoint spreads requests over several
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
def foreign_bridge(on_ethereum):
    """The bridge's end on Ethereum, on the fork of it"""
    with on_ethereum():
        return boa.loads_abi(FOREIGN_ABI, name="ForeignBridge").at(FOREIGN_BRIDGE)


@pytest.fixture()
def sender(on_ethereum, deployments, foreign_bridge):
    """GnosisBlockSender on the fork of Ethereum, reading the deployed MainnetBlockView and
    passing messages to the real bridge"""
    with on_ethereum():
        return boa.load(
            "contracts/native/GnosisBlockSender.vy",
            deployments["ethereum"]["MainnetBlockView"],
            FOREIGN_BRIDGE,
        )


@pytest.fixture()
def strangers_sender(on_ethereum, deployments, foreign_bridge):
    """A sender anyone could deploy: the same code, passing messages to the same real bridge"""
    with on_ethereum():
        return boa.load(
            "contracts/native/GnosisBlockSender.vy",
            deployments["ethereum"]["MainnetBlockView"],
            foreign_bridge.address,
        )


@pytest.fixture()
def send(on_ethereum, sender, foreign_bridge):
    """Send a block through the real bridge on the fork of Ethereum, from the sender under test
    unless another is named. Returns the message as the bridge's validators will carry it."""

    def send_block(committer, block_number, *gas_limit, through=None):
        with on_ethereum():
            caller = boa.env.generate_address()
            boa.env.set_balance(caller, 10**18)
            contract = through or sender
            with boa.env.prank(caller):
                message_id = contract.send(committer, block_number, *gas_limit)
            logs = {type(log).__name__: log for log in contract.get_logs()}
        return {
            "id": message_id,
            "message": logs["UserRequestForAffirmation"].encodedData,
            "bridge_id": logs["UserRequestForAffirmation"].messageId,
            "sent": logs["SendBlock"],
        }

    return send_block


@pytest.fixture()
def home_bridge(forked_env):
    """The bridge's end on Gnosis"""
    return boa.loads_abi(HOME_ABI, name="HomeBridge").at(HOME_BRIDGE)


@pytest.fixture()
def validators(home_bridge):
    """(the bridge's validators today, how many of them must sign), read from the bridge"""
    contract = boa.loads_abi(VALIDATORS_ABI, name="BridgeValidators").at(
        home_bridge.validatorContract()
    )
    return contract.validatorList(), contract.requiredSignatures()


@pytest.fixture()
def deliver(home_bridge, validators):
    """Carry a message to Gnosis the way the bridge does: its validators confirm it one by one, by
    impersonation here, and the bridge runs it when enough have. `signers` cuts it short."""

    def run(message, signers=None):
        everyone, required = validators
        for validator in everyone[: required if signers is None else signers]:
            boa.env.set_balance(validator, 10**18)
            with boa.env.prank(validator):
                home_bridge.executeAffirmation(message["message"])

    return run


@pytest.fixture()
def committer(forked_env, block_oracle, block_headers_decoder, dev_deployer, sender):
    """GnosisBlockCommitter as the only committer of a fresh oracle on Gnosis, fed by the sender
    on the fork of Ethereum over the real bridge"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/GnosisBlockCommitter.vy",
            block_oracle.address,
            HOME_BRIDGE,
            sender.address,
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture()
def deployed(deployments):
    """Addresses of the contracts deployed on Gnosis"""
    return deployments["gnosis"]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on Gnosis, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_sender(on_ethereum, sender, deployments):
    """The sender the deployed committer listens to: the one the deployment record names once
    there is one, until then the fresh one on the fork of Ethereum"""
    if "GnosisBlockSender" not in deployments["ethereum"]:
        return sender
    with on_ethereum():
        return boa.load_partial("contracts/native/GnosisBlockSender.vy").at(
            deployments["ethereum"]["GnosisBlockSender"]
        )


@pytest.fixture()
def live_committer(live_oracle, deployed, live_sender):
    """GnosisBlockCommitter as a committer of the deployed oracle: the one the deployment record
    names once there is one, until then a fresh one added by the oracle's owner"""
    if "GnosisBlockCommitter" in deployed:
        return boa.load_partial("contracts/native/GnosisBlockCommitter.vy").at(
            deployed["GnosisBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/GnosisBlockCommitter.vy",
            live_oracle.address,
            HOME_BRIDGE,
            live_sender.address,
        )
        live_oracle.add_committer(committer.address)
    return committer
