# pragma version 0.4.3

"""
@title Mock L1Block

@notice Stand-in for an OP Stack chain's L1Block predeploy: reports the latest Ethereum block a
test set.
"""

number: public(uint64)
hash: public(bytes32)


@external
def set_block(_number: uint64, _hash: bytes32):
    self.number = _number
    self.hash = _hash
