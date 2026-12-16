import boa
import pytest
import rlp
from eth_utils import keccak
from trie import HexaryTrie

MOCKS = "tests/unitary/SonicBlockCommitter/mocks/"

# Ethereum's history contract (EIP-2935) and the number of block hashes it keeps
HISTORY = bytes.fromhex("0000F90827F1C53a10cb7A02335B175320002935")
WINDOW = 8191


def tree_of(entries):
    """A Merkle-Patricia tree of {key: value}, as Ethereum builds its state and storage trees"""
    tree = HexaryTrie({})
    for key, value in entries.items():
        tree[key] = value
    return tree


def proof_of(tree, key):
    """The nodes from the tree's root towards `key`, RLP encoded as eth_getProof returns them"""
    return [rlp.encode(node) for node in tree.get_proof(key)]


def slot_key(block_number):
    return keccak((block_number % WINDOW).to_bytes(32, "big"))


def neighbour_of(key, shared):
    """A key with the first `shared` nibbles of `key` and another one after them"""
    return (int.from_bytes(key, "big") ^ (1 << (4 * (63 - shared)))).to_bytes(32, "big")


def header_of(number, extra=b""):
    """A block header with every field a real one has since Prague, and nothing real in them but
    the number"""
    word = lambda name: keccak(b"%s of block %d" % (name, number))  # noqa: E731
    fields = [word(b"parent"), word(b"uncles"), word(b"miner")[:20], word(b"state")]
    fields += [word(b"transactions"), word(b"receipts"), bytes(256), 0, number, 36_000_000]
    fields += [12_345_678, 1_700_000_000 + 12 * number, extra, word(b"randao"), bytes(8)]
    fields += [7, word(b"withdrawals"), 131072, 0, word(b"beacon"), word(b"requests")]
    return rlp.encode(fields)


class EthereumState:
    """Ethereum's state at one block, cut down to what a proof passes: the history contract among
    some other accounts, holding the hashes of the headers of `blocks`.

    `headers` replaces the header of a block, `hashes` the hash the history holds for it, `stored`
    its raw storage value, `account` the history contract's raw account. `branches` puts that
    account under so many branch nodes, by accounts that share ever more of its path."""

    def __init__(
        self,
        blocks,
        headers=None,
        hashes=None,
        accounts=20,
        stored=None,
        account=None,
        branches=0,
    ):
        self.headers = {number: header_of(number) for number in blocks}
        self.headers.update(headers or {})
        self.hashes = {number: keccak(header) for number, header in self.headers.items()}
        self.hashes.update(hashes or {})
        values = {number: rlp.encode(h.lstrip(b"\x00")) for number, h in self.hashes.items()}
        values.update(stored or {})
        self.storage = tree_of({slot_key(number): value for number, value in values.items()})

        entries = {
            keccak(b"account %d" % i): rlp.encode(
                [i, 10**18, keccak(b"storage %d" % i), keccak(b"")]
            )
            for i in range(accounts)
        }
        entries[keccak(HISTORY)] = account or rlp.encode(
            [1, 0, self.storage.root_hash, keccak(b"history contract code")]
        )
        for shared in range(branches):
            entries[neighbour_of(keccak(HISTORY), shared)] = rlp.encode(
                [0, 1, keccak(b"storage"), keccak(b"")]
            )
        self.tree = tree_of(entries)
        self.root = self.tree.root_hash

    def proofs(self, block_number):
        """(account proof, storage proof) of the slot the block's hash is kept in"""
        return proof_of(self.tree, keccak(HISTORY)), proof_of(self.storage, slot_key(block_number))

    def args(self, block_number):
        """What a commit of the block is called with: its header and the two proofs"""
        return (self.headers[block_number], *self.proofs(block_number))


@pytest.fixture()
def state_oracle():
    return boa.load(MOCKS + "MockStateOracle.vy", 1)


@pytest.fixture()
def committer(block_oracle, state_oracle, dev_deployer):
    """SonicBlockCommitter as the oracle's only committer"""
    with boa.env.prank(dev_deployer):
        committer = boa.load(
            "contracts/native/SonicBlockCommitter.vy", block_oracle.address, state_oracle.address
        )
        block_oracle.add_committer(committer.address, True)
    return committer


@pytest.fixture()
def gateway_holds(state_oracle):
    """Make the gateway's latest Ethereum block `number`, with a state holding the hashes of
    `blocks`; returns that state"""

    def hold(number, blocks, **kwargs):
        state = EthereumState(blocks, **kwargs)
        state_oracle.set_state(number, state.root)
        return state

    return hold


@pytest.fixture(scope="session")
def ethereum_header():
    """A stand-in header by block number; `extra` goes into its extra data"""
    return header_of


@pytest.fixture(scope="session")
def harness():
    return boa.load(MOCKS + "StateProofHarness.vy")
