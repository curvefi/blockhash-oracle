# pragma version 0.4.3
# pragma optimize gas

"""
@title State Proof - an Ethereum block hash out of an Ethereum state root

@notice Ethereum keeps the hashes of its last 8191 blocks in the storage of a system contract
        (EIP-2935). This module proves one of them from the state root of a later block: first
        that contract's account in the state tree, then the block's slot in the account's storage.

@dev Both steps follow a Merkle-Patricia proof as `eth_getProof` returns it: the nodes on the way
     from the root to the value, each one the preimage of the hash the node above holds for it.
     A node held inside its parent instead of by hash is refused: with 32-byte keys such a node
     cannot occur in the two trees read here.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

# A full branch node: sixteen child hashes and an empty value
NODE_SIZE: constant(uint256) = 532
# The history contract's account is under 7 nodes today. Accounts that share its path put more
# above it, each at 16 times the work of the one before: one past this bound takes 2**92 hashes
MAX_NODES: constant(uint256) = 24

# EIP-2935: the hash of block n is at slot n % 8191 from block n + 1 until block n + 8191
HISTORY_SERVE_WINDOW: constant(uint256) = 8191
# keccak256 of the history contract's address 0x0000F90827F1C53a10cb7A02335B175320002935
HISTORY_ACCOUNT_KEY: constant(
    bytes32
) = 0x6c9d57be05dd69371c4dd2e871bce6e9f4124236825bb612ee18a45e5675be51


@pure
@internal
def _number(_data: Bytes[NODE_SIZE], _start: uint256, _length: uint256) -> uint256:
    """
    @dev Big-endian number of at most 32 bytes; abi_decode(abi_encode()) casts the slice down
    """
    return convert(abi_decode(abi_encode(slice(_data, _start, _length)), (Bytes[32])), uint256)


@pure
@internal
def _list_start(_data: Bytes[NODE_SIZE]) -> uint256:
    """
    @return Where the items of an RLP list begin; the list must be all of `_data`
    """
    prefix: uint256 = convert(slice(_data, 0, 1), uint256)
    assert prefix >= 192, "Not a list"
    start: uint256 = 1
    size: uint256 = prefix - 192
    if prefix > 247:
        start = prefix - 246
        size = self._number(_data, 1, prefix - 247)
    assert start + size == len(_data), "Bad list length"
    return start


@pure
@internal
def _item(_data: Bytes[NODE_SIZE], _pos: uint256) -> (uint256, uint256):
    """
    @return (start, length) of the RLP string at `_pos`
    """
    prefix: uint256 = convert(slice(_data, _pos, 1), uint256)
    if prefix < 128:
        return _pos, 1
    if prefix <= 183:
        return _pos + 1, prefix - 128
    assert prefix < 192, "Nested node"
    length_size: uint256 = prefix - 183
    return _pos + 1 + length_size, self._number(_data, _pos + 1, length_size)


@pure
@internal
def _proven_value(
    _root: bytes32, _key: bytes32, _proof: DynArray[Bytes[NODE_SIZE], MAX_NODES]
) -> Bytes[NODE_SIZE]:
    """
    @notice Follow a key down a Merkle-Patricia tree to its value
    @dev Reverts unless the proof ends at the key's own value: a proof that the key is absent
         proves nothing here
    @param _root Root hash of the tree
    @param _key Path of the value: the hash of an address or of a storage slot
    @param _proof The nodes from the root down to the value, RLP encoded
    @return The value as the tree holds it
    """
    key: uint256 = convert(_key, uint256)
    expected: bytes32 = _root
    used: uint256 = 0  # nibbles of the key followed so far
    left: uint256 = len(_proof)

    for node: Bytes[NODE_SIZE] in _proof:
        assert keccak256(node) == expected, "Node does not match"
        left -= 1

        # The child a branch node holds for the key's next nibble; 16 is its own value
        nibble: uint256 = 16
        if used < 64:
            nibble = (key >> (4 * (63 - used))) & 15

        pos: uint256 = self._list_start(node)
        count: uint256 = 0
        start: uint256 = 0
        length: uint256 = 0
        first: uint256[2] = [0, 0]
        second: uint256[2] = [0, 0]
        child: uint256[2] = [0, 0]
        for i: uint256 in range(17):
            if pos == len(node):
                break
            start, length = self._item(node, pos)
            pos = start + length
            if i == 0:
                first = [start, length]
            elif i == 1:
                second = [start, length]
            if i == nibble:
                child = [start, length]
            count += 1
        assert pos == len(node), "Bad node"

        if count == 17:
            # Branch: one child per nibble. An empty one means the key is not in the tree, and
            # so does a key used up here: the node's own value is never followed
            assert used < 64 and child[1] == 32, "Not in the tree"
            expected = extract32(node, child[0])
            used += 1
            continue

        # Extension or leaf: a stretch of the path, then the child's hash or the value. The first
        # nibble of the path item is a flag: 1 for an odd number of nibbles, 2 for a leaf
        assert count == 2 and first[1] != 0, "Bad node"
        flags: uint256 = convert(slice(node, first[0], 1), uint256)
        assert flags < 64, "Bad node"
        path: uint256 = self._number(node, first[0] + 1, first[1] - 1)
        nibbles: uint256 = 2 * (first[1] - 1)
        if flags & 16 != 0:
            path |= (flags & 15) << (4 * nibbles)
            nibbles += 1
        assert used + nibbles <= 64, "Bad node"
        assert (key << (4 * used)) >> (4 * (64 - nibbles)) == path, "Not in the tree"
        used += nibbles

        if flags & 32 != 0:
            assert used == 64, "Not in the tree"
            assert left == 0, "Nodes after the value"
            return slice(node, second[0], second[1])

        assert second[1] == 32, "Bad node"
        expected = extract32(node, second[0])

    raise "Value not reached"


@pure
@internal
def _storage_root(_account: Bytes[NODE_SIZE]) -> bytes32:
    """
    @return Storage root of an account: the list (nonce, balance, storage root, code hash)
    """
    pos: uint256 = self._list_start(_account)
    start: uint256 = 0
    length: uint256 = 0
    for i: uint256 in range(3):
        start, length = self._item(_account, pos)
        pos = start + length
    assert length == 32, "Bad account"
    return extract32(_account, start)


@pure
@internal
def _block_hash(
    _state_root: bytes32,
    _state_number: uint256,
    _block_number: uint256,
    _account_proof: DynArray[Bytes[NODE_SIZE], MAX_NODES],
    _storage_proof: DynArray[Bytes[NODE_SIZE], MAX_NODES],
) -> bytes32:
    """
    @notice Prove the hash of an Ethereum block from the state root of a later one
    @param _state_root State root of Ethereum block `_state_number`
    @param _state_number The block the state root is of
    @param _block_number The block to prove, 1 to 8191 blocks before it
    @param _account_proof Proof of the history contract's account at `_state_number`
    @param _storage_proof Proof of slot `_block_number % 8191` of that contract
    @return Hash of block `_block_number`
    """
    # Outside this range the slot holds the hash of another block
    assert _block_number < _state_number, "Block not in history"
    assert _state_number - _block_number <= HISTORY_SERVE_WINDOW, "Block not in history"

    account: Bytes[NODE_SIZE] = self._proven_value(
        _state_root, HISTORY_ACCOUNT_KEY, _account_proof
    )
    slot: uint256 = _block_number % HISTORY_SERVE_WINDOW
    value: Bytes[NODE_SIZE] = self._proven_value(
        self._storage_root(account), keccak256(convert(slot, bytes32)), _storage_proof
    )

    # A stored word is an RLP string without its leading zero bytes
    start: uint256 = 0
    length: uint256 = 0
    start, length = self._item(value, 0)
    assert start + length == len(value), "Bad value"
    return convert(self._number(value, start, length), bytes32)
