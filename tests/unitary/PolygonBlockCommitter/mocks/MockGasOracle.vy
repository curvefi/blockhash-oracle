# pragma version 0.4.3

"""
@title Mock Gas Oracle

@notice Stand-in for the contract Polygon's StateReceiver asks how much gas a receiver gets. The
answer is part of the code, so the code can be placed at the real oracle's address on a fork.
"""

GAS: immutable(uint256)


@deploy
def __init__(_gas: uint256):
    GAS = _gas


@view
@external
def getGasLimit(_state_id: uint256, _receiver: address, _data: Bytes[1024]) -> uint256:
    return GAS
