import json
import os
import time

import boa
import pytest
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# The Sonic Gateway's StateOracle of Ethereum, on Sonic
STATE_ORACLE = "0x836664B0c0CB29B7877bCcF94159CC996528F2C3"
# Ethereum's history contract (EIP-2935) and the number of block hashes it keeps
HISTORY = "0x0000F90827F1C53a10cb7A02335B175320002935"
WINDOW = 8191

SONIC_RPC = "https://rpc.soniclabs.com"
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
FORK_BLOCKS_BEHIND = 30
PROOF_ATTEMPTS = 4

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


@pytest.fixture()
def rpc_url(drpc_api_key):
    """Sonic, to fork: dRPC with a key, the public endpoint without"""
    if drpc_api_key:
        return f"https://lb.drpc.org/ogrpc?network=sonic&dkey={drpc_api_key}"
    return SONIC_RPC


@pytest.fixture()
def forked_env(rpc_url):
    """Fork Sonic a few blocks behind its head: a public endpoint spreads requests over several
    nodes, and one that has not seen the newest block yet answers "block is out of range" """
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
def proof_source(drpc_api_key):
    """An Ethereum node that answers eth_getProof some hundreds of blocks behind its head, which
    many public ones refuse. MAINNET_PROOF_RPC overrides the endpoint."""
    url = os.getenv("MAINNET_PROOF_RPC") or (
        f"https://lb.drpc.org/ogrpc?network=ethereum&dkey={drpc_api_key}"
        if drpc_api_key
        else "https://eth.drpc.org"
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


@pytest.fixture()
def state_oracle(forked_env):
    return boa.loads_abi(
        """[{"name": "lastBlockNum", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]},
        {"name": "lastState", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "bytes32"}]},
        {"name": "chainId", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}]},
        {"name": "owner", "type": "function", "stateMutability": "view", "inputs": [],
        "outputs": [{"name": "", "type": "address"}]},
        {"name": "update", "type": "function", "stateMutability": "nonpayable", "outputs": [],
        "inputs": [{"name": "blockNum", "type": "uint256"}, {"name": "stateRoot", "type": "bytes32"}]}]"""
    ).at(STATE_ORACLE)


@pytest.fixture()
def latest_block(state_oracle):
    """The latest Ethereum block the gateway wrote"""
    return state_oracle.lastBlockNum()


@pytest.fixture(scope="session")
def history_proof(proof_source):
    """eth_getProof of one slot of the history contract at a block, fetched once; a public
    endpoint refuses a burst of them, so a refusal is tried again"""
    answers = {}

    def proof(slot, at):
        for attempt in range(PROOF_ATTEMPTS):
            if (slot, at) in answers:
                break
            try:
                answers[slot, at] = proof_source.eth.get_proof(HISTORY, [slot], at)
            except Exception:
                if attempt == PROOF_ATTEMPTS - 1:
                    raise
                time.sleep(3 * (attempt + 1))
        return answers[slot, at]

    return proof


@pytest.fixture()
def ethereum_proofs(history_proof, latest_block):
    """(account proof, storage proof) of the history contract's slot for a block, taken at the
    gateway's latest block unless `at` names another"""

    def proofs(block_number, at=None):
        answer = history_proof(block_number % WINDOW, at or latest_block)
        account_proof = [bytes(node) for node in answer["accountProof"]]
        storage_proof = [bytes(node) for node in answer["storageProof"][0]["proof"]]
        return account_proof, storage_proof

    return proofs


@pytest.fixture()
def commit_args(ethereum_header, ethereum_proofs):
    """What a commit of a block is called with: its header and the two proofs"""
    return lambda block_number, at=None: (
        ethereum_header(block_number),
        *ethereum_proofs(block_number, at),
    )


@pytest.fixture()
def committer(forked_env, block_oracle, block_headers_decoder, dev_deployer):
    """SonicBlockCommitter as the only committer of a fresh oracle, with a header verifier set"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/SonicBlockCommitter.vy", block_oracle.address, STATE_ORACLE
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture(scope="session")
def deployed():
    """Addresses of the contracts deployed on Sonic, from the mainnet deployment record"""
    path = os.path.join(
        os.path.dirname(__file__), "../../../scripts/deployment/deployment_state.json"
    )
    with open(path) as file:
        return json.load(file)["deployments"]["mainnets"]["sonic"]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on Sonic, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_committer(live_oracle, deployed):
    """SonicBlockCommitter as a committer of the deployed oracle: the one the deployment record
    names once there is one, until then a fresh one added by the oracle's owner"""
    if "SonicBlockCommitter" in deployed:
        return boa.load_partial("contracts/native/SonicBlockCommitter.vy").at(
            deployed["SonicBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/SonicBlockCommitter.vy", live_oracle.address, STATE_ORACLE
        )
        live_oracle.add_committer(committer.address)
    return committer
