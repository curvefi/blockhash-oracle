"""Unit tests for the StateProof module's walk down a Merkle-Patricia tree, against trees built by
py-trie the way Ethereum builds its own."""

import random

import boa
import pytest
import rlp
from eth_utils import keccak
from trie import HexaryTrie

NODE_SIZE = 532
MAX_NODES = 24
HASH = b"\xab" * 32


def tree_of(entries):
    tree = HexaryTrie({})
    for key, value in entries.items():
        tree[key] = value
    return tree


def proof_of(tree, key):
    return [rlp.encode(node) for node in tree.get_proof(key)]


def random_entries(count, seed):
    rng = random.Random(seed)
    return {rng.randbytes(32): rng.randbytes(rng.randint(33, 110)) for _ in range(count)}


def one_node(node):
    """(root, proof) of a tree that is this one node, whatever it holds"""
    return keccak(node), [node]


def leaf(path, value):
    return rlp.encode([path, value])


@pytest.mark.parametrize("count", [1, 2, 3, 17, 300, 3000])
def test_every_key_of_a_tree_proves_its_value(harness, count):
    entries = random_entries(count, seed=count)
    tree = tree_of(entries)

    for key in random.Random(0).sample(sorted(entries), min(count, 12)):
        assert harness.proven_value(tree.root_hash, key, proof_of(tree, key)) == entries[key]


@pytest.mark.parametrize("shared_nibbles", [2, 3, 4, 5, 31, 62, 63])
def test_keys_with_a_common_stretch_of_path_prove_their_values(harness, shared_nibbles):
    """Such keys hang under an extension node, of an odd or an even number of nibbles"""
    base = int.from_bytes(keccak(b"key"), "big")
    other = base ^ (1 << (4 * (63 - shared_nibbles)))
    entries = {key.to_bytes(32, "big"): bytes([i]) * 40 for i, key in enumerate([base, other])}
    entries.update(random_entries(5, seed=shared_nibbles))
    tree = tree_of(entries)

    for key in list(entries)[:2]:
        proof = proof_of(tree, key)
        assert any(len(rlp.decode(node)) == 2 for node in proof[:-1]), "no extension node"
        assert harness.proven_value(tree.root_hash, key, proof) == entries[key]


def test_key_under_as_many_nodes_as_a_proof_carries_proves_its_value(harness):
    """A branch node for every nibble of its path another key shares up to there"""
    base = int.from_bytes(keccak(b"key"), "big")
    entries = {
        (base ^ (1 << (4 * (63 - shared)))).to_bytes(32, "big"): bytes([shared]) * 40
        for shared in range(MAX_NODES - 1)
    }
    key = base.to_bytes(32, "big")
    entries[key] = b"\xff" * 40
    tree = tree_of(entries)
    proof = proof_of(tree, key)
    assert len(proof) == MAX_NODES

    assert harness.proven_value(tree.root_hash, key, proof) == entries[key]


@pytest.mark.parametrize("count", [1, 2, 17, 300])
def test_key_not_in_the_tree_reverts(harness, count):
    entries = random_entries(count, seed=count)
    tree = tree_of(entries)

    for i in range(8):
        absent = keccak(b"absent %d" % i)
        with boa.reverts():
            harness.proven_value(tree.root_hash, absent, proof_of(tree, absent))


def test_proof_of_one_key_does_not_prove_another(harness):
    entries = random_entries(300, seed=7)
    tree = tree_of(entries)
    keys = sorted(entries)

    for key, other in zip(keys[:8], keys[8:16]):
        with boa.reverts():
            harness.proven_value(tree.root_hash, key, proof_of(tree, other))


def test_proof_against_another_root_reverts(harness):
    entries = random_entries(50, seed=1)
    tree = tree_of(entries)
    key = sorted(entries)[0]

    with boa.reverts("Node does not match"):
        harness.proven_value(keccak(b"another root"), key, proof_of(tree, key))


def test_node_changed_anywhere_reverts(harness):
    entries = random_entries(300, seed=2)
    tree = tree_of(entries)
    key = sorted(entries)[0]
    proof = proof_of(tree, key)
    assert len(proof) >= 3

    for i, node in enumerate(proof):
        changed = proof[:i] + [node[:-1] + bytes([node[-1] ^ 1])] + proof[i + 1 :]
        with boa.reverts("Node does not match"):
            harness.proven_value(tree.root_hash, key, changed)


def test_proof_that_stops_above_the_value_reverts(harness):
    entries = random_entries(300, seed=3)
    tree = tree_of(entries)
    key = sorted(entries)[0]
    proof = proof_of(tree, key)

    for length in range(len(proof)):
        with boa.reverts("Value not reached"):
            harness.proven_value(tree.root_hash, key, proof[:length])


def test_node_after_the_value_reverts(harness):
    entries = random_entries(300, seed=4)
    tree = tree_of(entries)
    key = sorted(entries)[0]
    proof = proof_of(tree, key)

    with boa.reverts("Nodes after the value"):
        harness.proven_value(tree.root_hash, key, proof + [proof[-1]])


def test_nodes_out_of_order_revert(harness):
    entries = random_entries(300, seed=5)
    tree = tree_of(entries)
    key = sorted(entries)[0]

    with boa.reverts("Node does not match"):
        harness.proven_value(tree.root_hash, key, proof_of(tree, key)[::-1])


def test_node_held_inside_its_parent_is_refused(harness):
    """Two short values deep under a common path are small enough to sit inside the branch node
    above them, with no hash to check; the walk does not follow such a node"""
    base = int.from_bytes(keccak(b"key"), "big")
    other = base ^ (1 << (4 * (63 - 12)))
    entries = {key.to_bytes(32, "big"): b"\x01" for key in (base, other)}
    tree = tree_of(entries)
    key = base.to_bytes(32, "big")
    proof = proof_of(tree, key)
    assert any(isinstance(item, list) for node in tree.get_proof(key) for item in node)

    with boa.reverts("Nested node"):
        harness.proven_value(tree.root_hash, key, proof)


def test_value_of_a_branch_node_is_not_taken_for_a_keys_value(harness):
    """A branch node's seventeenth item is the value of a key that ends there; no 32-byte key does"""
    key = keccak(b"key")
    branch = rlp.encode([b""] * 16 + [HASH])
    root, proof = one_node(branch)

    with boa.reverts("Not in the tree"):
        harness.proven_value(root, key, proof)


def test_leaf_of_a_shorter_path_is_not_the_keys_value(harness):
    key = keccak(b"key")
    root, proof = one_node(leaf(b"\x20" + key[:31], b"value"))

    with boa.reverts("Not in the tree"):
        harness.proven_value(root, key, proof)


def test_leaf_of_another_path_is_not_the_keys_value(harness):
    key = keccak(b"key")
    root, proof = one_node(leaf(b"\x20" + keccak(b"another key"), b"value"))

    with boa.reverts("Not in the tree"):
        harness.proven_value(root, key, proof)


@pytest.mark.parametrize("value", [b"value", HASH], ids=["short", "the size of a hash"])
def test_value_of_a_branch_node_where_the_key_ends_is_not_followed(harness, value):
    key = keccak(b"key")
    child = rlp.encode([b""] * 16 + [value])
    extension = rlp.encode([b"\x00" + key, keccak(child)])

    with boa.reverts("Not in the tree"):
        harness.proven_value(keccak(extension), key, [extension, child])


@pytest.mark.parametrize(
    "node, reason",
    [
        (b"\xa0" + HASH, "Not a list"),
        (rlp.encode([b"\x20" + HASH, b"value"]) + b"\x00", "Bad list length"),
        (b"\xc3" + b"\x20", "Bad list length"),
        (rlp.encode([b"\x20" + HASH, b"value", b""]), "Bad node"),
        (rlp.encode([b""] * 18), "Bad node"),
        (rlp.encode([b"", b"value"]), "Bad node"),
        (rlp.encode([b"", b"\x05"]), "Bad node"),
        (rlp.encode([b"\x40" + HASH, HASH]), "Bad node"),
        (rlp.encode([b"\x30" + HASH, b"value"]), "Bad node"),
        (rlp.encode([b"\x00" + HASH[:4], b"short"]), "Bad node"),
        (rlp.encode([[b"\x20" + HASH], b"value"]), "Nested node"),
    ],
    ids=[
        "a string",
        "bytes after the list",
        "list shorter than it says",
        "three items",
        "eighteen items",
        "empty path",
        "empty path before a small value",
        "unknown path flag",
        "path longer than the key",
        "extension without a hash",
        "path that is a list",
    ],
)
def test_malformed_node_reverts(harness, node, reason):
    root, proof = one_node(node)

    with boa.reverts(reason):
        harness.proven_value(root, HASH, proof)


def test_path_item_over_33_bytes_reverts(harness):
    root, proof = one_node(leaf(b"\x20" + HASH + b"\x00", b"value"))

    with boa.reverts():
        harness.proven_value(root, HASH, proof)


def test_node_over_the_size_bound_reverts(harness):
    key = keccak(b"key")
    big = leaf(b"\x20" + key, b"\x01" * (NODE_SIZE - 40 + 1))
    assert len(big) == NODE_SIZE + 1

    with boa.reverts():
        harness.proven_value(keccak(big), key, [big])


def test_largest_node_is_read(harness):
    key = keccak(b"key")
    value = b"\x01" * (NODE_SIZE - 40)
    largest = leaf(b"\x20" + key, value)
    assert len(largest) == NODE_SIZE

    assert harness.proven_value(keccak(largest), key, [largest]) == value


def test_one_node_more_than_a_proof_carries_reverts(harness):
    key = keccak(b"key")
    node = leaf(b"\x20" + key, b"value")

    with boa.reverts():
        harness.proven_value(keccak(node), key, [node] * (MAX_NODES + 1))
