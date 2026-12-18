import json
import os
from contextlib import contextmanager

import boa
import pytest
from eth_utils import keccak
from rlp import encode
from web3 import Web3

# Plume, the Arbitrum chain with a fee token of its own that the oracle is deployed on: a public
# endpoint, and the chain's Inbox, Bridge and fee token on Ethereum (Arbitrum's list of Orbit
# chains; the Bridge and the token are also read back from the Inbox in a test)
PLUME = {
    "name": "plumephoenix",
    "rpc": "https://rpc.plume.org",
    "inbox": "0x943fc691242291B74B105e8D19bd9E5DC2fcBa1D",
    "bridge": "0x35381f63091926750F43b2A7401B083263aDEF83",
    "token": "0x4C1746A800D224393fE2470C70A35717eD4eA5F1",
}
ETHEREUM_RPC = "https://ethereum-rpc.publicnode.com"
# What an Arbitrum chain adds to the address of a contract on Ethereum calling through its bridge
ALIAS_OFFSET = 0x1111000000000000000000000000000000001111
FORK_BLOCKS_BEHIND = 30
# What a caller of these tests holds of the fee token
HELD = 1_000 * 10**18


def _function(name, inputs, outputs, mutability="view"):
    return {
        "type": "function",
        "name": name,
        "stateMutability": mutability,
        "inputs": [{"name": f"a{i}", "type": kind} for i, kind in enumerate(inputs)],
        "outputs": [{"name": "", "type": kind} for kind in outputs],
    }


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
        _function("calculateRetryableSubmissionFee", ["uint256", "uint256"], ["uint256"]),
        _function("bridge", [], ["address"]),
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
        },
        _function("nativeToken", [], ["address"]),
        _function("nativeTokenDecimals", [], ["uint8"]),
    ]
)


def _token_event(name, first, second):
    return {
        "type": "event",
        "name": name,
        "anonymous": False,
        "inputs": [
            {"name": first, "type": "address", "indexed": True},
            {"name": second, "type": "address", "indexed": True},
            {"name": "value", "type": "uint256", "indexed": False},
        ],
    }


TOKEN_ABI = json.dumps(
    [
        _token_event("Transfer", "from", "to"),
        _token_event("Approval", "owner", "spender"),
        _function("balanceOf", ["address"], ["uint256"]),
        _function("allowance", ["address", "address"], ["uint256"]),
        _function("decimals", [], ["uint8"]),
        _function("approve", ["address", "uint256"], ["bool"], "nonpayable"),
        _function("transfer", ["address", "uint256"], ["bool"], "nonpayable"),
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
def chain():
    """Plume's endpoint and its Inbox, Bridge and fee token on Ethereum"""
    return PLUME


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
def forked_env(chain):
    """Fork Plume a few blocks behind its head: a public endpoint spreads requests over several
    nodes, and one that has not seen the newest block yet answers "block is out of range" """
    block = Web3(Web3.HTTPProvider(chain["rpc"])).eth.block_number - FORK_BLOCKS_BEHIND
    with boa.swap_env(boa.Env()):
        boa.fork(url=chain["rpc"], block_identifier=block, cache_dir=None)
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
    """ArbitrumTokenBlockSender on the fork of Ethereum, reading the deployed MainnetBlockView"""
    with on_ethereum():
        return boa.load(
            "contracts/native/ArbitrumTokenBlockSender.vy",
            deployments["ethereum"]["MainnetBlockView"],
        )


@pytest.fixture()
def inbox(on_ethereum, chain):
    """Plume's Inbox on the fork of Ethereum"""
    with on_ethereum():
        return boa.loads_abi(INBOX_ABI, name="Inbox").at(chain["inbox"])


@pytest.fixture()
def bridge(on_ethereum, chain):
    """Plume's Bridge on the fork of Ethereum, which names the fee token and keeps what is paid"""
    with on_ethereum():
        return boa.loads_abi(BRIDGE_ABI, name="Bridge").at(chain["bridge"])


@pytest.fixture()
def token(on_ethereum, chain):
    """Plume's fee token on the fork of Ethereum"""
    with on_ethereum():
        return boa.loads_abi(TOKEN_ABI, name="Token").at(chain["token"])


@pytest.fixture()
def holder(on_ethereum, chain, token):
    """Make an address that holds the fee token on the fork of Ethereum: the Bridge, where the
    token bridged to Plume is kept, hands it some"""

    def make(amount=HELD):
        with on_ethereum():
            caller = boa.env.generate_address()
            boa.env.set_balance(caller, 10**18)
            boa.env.set_balance(chain["bridge"], 10**18)
            with boa.env.prank(chain["bridge"]):
                token.transfer(caller, amount)
        return caller

    return make


@pytest.fixture()
def send(on_ethereum, sender, chain, inbox, bridge, token, holder):
    """Send a block through Plume's real Inbox on the fork of Ethereum, paid in the fee token by
    a caller who approved the sender for it. Returns what the Inbox and the Bridge logged: who
    the chain will run the ticket as, to whom, and the call."""

    def send_block(
        committer,
        block_number,
        gas_limit=150_000,
        gas_price=2_000 * 10**9,
        by=None,
        through=None,
        approve=True,
        cost=None,
    ):
        with on_ethereum():
            caller = by or holder()
            contract = through or sender
            if cost is None:
                cost = inbox.calculateRetryableSubmissionFee(68, 10**9)
            with boa.env.prank(caller):
                if approve:
                    token.approve(contract.address, cost + gas_limit * gas_price)
                number = contract.send(
                    chain["inbox"], committer, block_number, cost, gas_limit, gas_price
                )
            logs = {type(log).__name__: log for log in contract.get_logs()}
        data = logs["InboxMessageDelivered"].data
        words = [int.from_bytes(data[i : i + 32], "big") for i in range(0, 9 * 32, 32)]
        return {
            "number": number,
            "caller": caller,
            "cost": cost,
            "fee": cost + gas_limit * gas_price,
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
    """ArbitrumBlockCommitter as the only committer of a fresh oracle on Plume, fed by the token
    sender on the fork of Ethereum"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", block_oracle.address, sender.address
        )
        block_oracle.add_committer(committer.address, True)
        block_oracle.set_header_verifier(block_headers_decoder.address)
    return committer


@pytest.fixture()
def deployed(deployments, chain):
    """Addresses of the contracts deployed on Plume"""
    return deployments[chain["name"]]


@pytest.fixture()
def live_oracle(forked_env, deployed):
    """The BlockOracle deployed on Plume, with the committers and threshold it has today"""
    return boa.load_partial("contracts/BlockOracle.vy").at(deployed["BlockOracle"])


@pytest.fixture()
def live_sender(on_ethereum, sender, deployments):
    """The sender the deployed committer listens to: the one the deployment record names once
    there is one, until then the fresh one on the fork of Ethereum"""
    if "ArbitrumTokenBlockSender" not in deployments["ethereum"]:
        return sender
    with on_ethereum():
        return boa.load_partial("contracts/native/ArbitrumTokenBlockSender.vy").at(
            deployments["ethereum"]["ArbitrumTokenBlockSender"]
        )


@pytest.fixture()
def live_committer(live_oracle, deployed, deployments, live_sender):
    """ArbitrumBlockCommitter as a committer of the deployed oracle: the one the deployment
    record names once there is one, until then a fresh one added by the oracle's owner"""
    if "ArbitrumBlockCommitter" in deployed:
        assert (
            "ArbitrumTokenBlockSender" in deployments["ethereum"]
        ), "the record names Plume's committer but not the ArbitrumTokenBlockSender on Ethereum"
        return boa.load_partial("contracts/native/ArbitrumBlockCommitter.vy").at(
            deployed["ArbitrumBlockCommitter"]
        )
    owner = live_oracle.owner()
    boa.env.set_balance(owner, 10**18)
    with boa.env.prank(owner):
        committer = boa.load(
            "contracts/native/ArbitrumBlockCommitter.vy", live_oracle.address, live_sender.address
        )
        live_oracle.add_committer(committer.address)
    return committer
