# pragma version 0.4.3

"""
@title Mock Fee Token

@notice Stand-in for the token an Arbitrum chain takes its fees in, on Ethereum: balances and
allowances, anyone mints. Told to, its transferFrom answers False and moves nothing.
"""

balanceOf: public(HashMap[address, uint256])
allowance: public(HashMap[address, HashMap[address, uint256]])
fails: public(bool)


@external
def mint(_to: address, _amount: uint256):
    self.balanceOf[_to] += _amount


@external
def set_fails(_fails: bool):
    self.fails = _fails


@external
def approve(_spender: address, _amount: uint256) -> bool:
    self.allowance[msg.sender][_spender] = _amount
    return True


@external
def transfer(_to: address, _amount: uint256) -> bool:
    self.balanceOf[msg.sender] -= _amount
    self.balanceOf[_to] += _amount
    return True


@external
def transferFrom(_from: address, _to: address, _amount: uint256) -> bool:
    if self.fails:
        return False
    self.allowance[_from][msg.sender] -= _amount
    self.balanceOf[_from] -= _amount
    self.balanceOf[_to] += _amount
    return True
