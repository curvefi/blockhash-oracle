# pragma version 0.4.3

"""
@title Mock Bridge

@notice Stand-in for both ends of Gnosis's Arbitrary Message Bridge. As the end on Ethereum it
keeps the last message it was asked to pass and numbers the messages. As the end on Gnosis it
delivers a call and, for the length of that call, answers who sent it and from which chain.
"""

struct Message:
    caller: address
    target: address
    data: Bytes[1024]
    gas: uint256


last: public(Message)
count: public(uint256)
refuses: public(bool)

messageSender: public(address)
messageSourceChainId: public(bytes32)


@external
def set_refuses(_refuses: bool):
    self.refuses = _refuses


@external
def requireToPassMessage(_contract: address, _data: Bytes[1024], _gas: uint256) -> bytes32:
    assert not self.refuses, "Gas limit over the bridge's"
    self.last = Message(caller=msg.sender, target=_contract, data=_data, gas=_gas)
    self.count += 1
    return convert(self.count + 1000, bytes32)


@external
def set_message(_sender: address, _chain_id: bytes32):
    self.messageSender = _sender
    self.messageSourceChainId = _chain_id


@external
def deliver(_target: address, _data: Bytes[1024], _sender: address, _chain_id: bytes32):
    self.messageSender = _sender
    self.messageSourceChainId = _chain_id
    raw_call(_target, _data)
    self.messageSender = empty(address)
    self.messageSourceChainId = empty(bytes32)
