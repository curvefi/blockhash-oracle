# pragma version 0.4.3

"""
@title Mock Block View

@notice Stand-in for the MainnetBlockView: gives the hashes a test set, refuses any other block
the way the real one refuses a block too recent or too old, and gives its newest block for 0.
"""

hashes: public(HashMap[uint256, bytes32])
known: public(HashMap[uint256, bool])
newest: public(uint256)


@external
def set_block(_number: uint256, _hash: bytes32):
    self.hashes[_number] = _hash
    self.known[_number] = True
    self.newest = max(self.newest, _number)


@view
@external
def get_blockhash(_block_number: uint256, _avoid_failure: bool) -> (uint256, bytes32):
    number: uint256 = _block_number
    if number == 0:
        number = self.newest
    if not self.known[number]:
        if _avoid_failure:
            return 0, empty(bytes32)
        raise "Block is too recent or too old"
    return number, self.hashes[number]
