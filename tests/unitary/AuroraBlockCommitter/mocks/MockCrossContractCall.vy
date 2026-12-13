# pragma version 0.4.3

"""
@title Mock Cross Contract Call

@notice Stand-in for Aurora's precompile that schedules calls on NEAR. It takes what the real one
takes: the 2 wNEAR a caller's NEAR account costs, by transferFrom, on every call until Aurora
knows of the account, which it learns some blocks after the first call and a test tells it
here. Told to, it refuses every call. The call's bytes are read from the test's trace.
"""

from ethereum.ercs import IERC20

# Where the real precompile sends the deposit: the address Aurora's own NEAR account stands for
ENGINE_ADDRESS: public(constant(address)) = 0x4444588443C3a91288c5002483449Aba1054192b
DEPOSIT: constant(uint256) = 2 * 10**24

wnear: public(address)
has_account: public(HashMap[address, bool])
calls: public(uint256)
refuses: public(bool)


@deploy
def __init__(_wnear: address):
    self.wnear = _wnear


@external
def set_refuses(_refuses: bool):
    self.refuses = _refuses


@external
def set_has_account(_caller: address, _has_account: bool):
    self.has_account[_caller] = _has_account


@external
def __default__():
    assert not self.refuses, "ERR_INVALID_XCC_INPUT"
    if not self.has_account[msg.sender]:
        extcall IERC20(self.wnear).transferFrom(msg.sender, ENGINE_ADDRESS, DEPOSIT)
    self.calls += 1
