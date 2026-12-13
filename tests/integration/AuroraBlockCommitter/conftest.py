import base64
import json
import os

import boa
import pytest
import requests
from eth_utils import keccak, to_checksum_address
from rlp import encode
from web3 import Web3

AURORA_RPC = "https://mainnet.aurora.dev"
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
# Public endpoints of NEAR, asked in turn
NEAR_RPCS = [
    "https://free.rpc.fastnear.com",
    "https://rpc.mainnet.near.org",
    "https://rpc.mainnet.fastnear.com",
]
# Aurora's precompiles: schedule a call on NEAR, read what the call before a callback gave, name
# the NEAR account Aurora itself runs as
CROSS_CONTRACT_CALL = "0x516Cded1D16af10CAd47D6D49128E2eB7d27b372"
PROMISE_RESULT = "0x0A3540F79BE10EF14890e87c1A0040A68Cc6AF71"
CURRENT_ACCOUNT_ID = "0xfeFAe79E4180Eb0284F261205E3F8CEA737afF56"
# The Rainbow Bridge's light client of Ethereum on NEAR, and the NEAR account Aurora runs as
LIGHT_CLIENT = "client-eth2.bridge.near"
ENGINE = "aurora"
FORK_BLOCKS_BEHIND = 30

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


def returns(data):
    """Code that returns `data` whatever it is called with"""
    assert len(data) < 256
    head = [0x60, len(data), 0x60, 0x0C, 0x60, 0x00, 0x39, 0x60, len(data), 0x60, 0x00, 0xF3]
    return bytes(head) + data


@pytest.fixture(scope="session")
def near_view():
    """Call a view method of a contract on NEAR and return its raw answer"""

    def view(account, method, args=b""):
        query = {
            "request_type": "call_function",
            "finality": "final",
            "account_id": account,
            "method_name": method,
            "args_base64": base64.b64encode(args).decode(),
        }
        body = {"jsonrpc": "2.0", "id": 1, "method": "query", "params": query}
        last = None
        for rpc in NEAR_RPCS:
            try:
                answer = requests.post(rpc, json=body, timeout=30).json()
            except requests.RequestException as error:
                last = type(error).__name__
                continue
            if "result" in answer.get("result", {}):
                return bytes(answer["result"]["result"])
            last = json.dumps(answer.get("error") or answer.get("result"))[:200]
        raise RuntimeError(f"no NEAR endpoint answered {account}.{method}: {last}")

    return view


@pytest.fixture(scope="session")
def light_client(near_view):
    """What the light client on NEAR gives for an Ethereum block, as it gives it: borsh"""
    return lambda number: near_view(LIGHT_CLIENT, "block_hash_safe", number.to_bytes(8, "little"))


@pytest.fixture(scope="session")
def light_client_head(near_view):
    """The newest Ethereum block the light client has"""
    return int.from_bytes(near_view(LIGHT_CLIENT, "last_block_number")[:8], "little")


@pytest.fixture()
def unseen_block(light_client_head):
    """An Ethereum block the light client will not have for a day"""
    return light_client_head + 10_000


@pytest.fixture()
def fresh_block(live_oracle, light_client_head):
    """The newest block the light client has that the deployed oracle holds nothing for: once
    a keeper feeds the committer the newest one may be there already"""
    number = light_client_head
    while live_oracle.get_block_hash(number) != bytes(32):
        number -= 1
    return number


@pytest.fixture(scope="session")
def aurora():
    """Aurora itself, for calls of its real precompiles"""
    return Web3(Web3.HTTPProvider(os.getenv("AURORA_FORK_RPC") or AURORA_RPC))


@pytest.fixture(scope="session")
def ethereum(drpc_api_key):
    """Ethereum itself, to compare against"""
    url = os.getenv("MAINNET_FORK_RPC") or (
        f"https://lb.drpc.org/ogrpc?network=ethereum&dkey={drpc_api_key}"
        if drpc_api_key
        else ETHEREUM_RPC
    )
    return Web3(Web3.HTTPProvider(url))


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


@pytest.fixture(scope="session")
def deployments():
    """The mainnet deployment record: chain -> contract name -> address"""
    path = os.path.join(
        os.path.dirname(__file__), "../../../scripts/deployment/deployment_state.json"
    )
    with open(path) as file:
        return json.load(file)["deployments"]["mainnets"]


@pytest.fixture()
def deployed(deployments):
    """Addresses of the contracts deployed on Aurora"""
    return deployments["aurora"]


@pytest.fixture(scope="session")
def wnear_address(near_view):
    """The wNEAR token Aurora's engine takes deposits in, as the engine itself names it"""
    return to_checksum_address(near_view(ENGINE, "factory_get_wnear_address"))


@pytest.fixture()
def forked_env(aurora):
    """Fork Aurora a few blocks behind its head. A fork under boa has none of Aurora's
    precompiles: the one that names the engine's account is stood in for here, the others by
    the tests that need them."""
    block = aurora.eth.block_number - FORK_BLOCKS_BEHIND
    with boa.swap_env(boa.Env()):
        boa.fork(url=aurora.provider.endpoint_uri, block_identifier=block, cache_dir=None)
        boa.env.enable_fast_mode()
        boa.env.set_code(to_checksum_address(CURRENT_ACCOUNT_ID), returns(ENGINE.encode()))
        yield


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on Aurora, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_committer(live_oracle, deployed, wnear_address):
    """AuroraBlockCommitter as a committer of the deployed oracle: the one the deployment record
    names once there is one, until then a fresh one added by the oracle's owner"""
    if "AuroraBlockCommitter" in deployed:
        return boa.load_partial("contracts/native/AuroraBlockCommitter.vy").at(
            deployed["AuroraBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/AuroraBlockCommitter.vy",
            live_oracle.address,
            LIGHT_CLIENT,
            wnear_address,
        )
        live_oracle.add_committer(committer.address)
    return committer


@pytest.fixture()
def bring(live_committer):
    """Bring the committer an answer of the light client the way Aurora does: the answer held
    by the promise result precompile (one result, a success, its bytes), and `commit` called
    from the address the committer's own NEAR account stands for"""

    def callback(number, answer):
        held = (1).to_bytes(4, "little") + b"\x01" + len(answer).to_bytes(4, "little") + answer
        boa.env.set_code(to_checksum_address(PROMISE_RESULT), returns(held))
        account = live_committer.NEAR_ACCOUNT_ADDRESS()
        boa.env.set_balance(account, 10**18)
        with boa.env.prank(account):
            return live_committer.commit(number)

    return callback
