# pragma version 0.4.3

"""
@title Mock State Oracle

@notice Stand-in for the Sonic Gateway's StateOracle: reports the Ethereum block and state root a
test set.
"""

lastBlockNum: public(uint256)
lastState: public(bytes32)
chainId: public(uint256)


@deploy
def __init__(_chain_id: uint256):
    self.chainId = _chain_id


@external
def set_state(_number: uint256, _root: bytes32):
    self.lastBlockNum = _number
    self.lastState = _root
