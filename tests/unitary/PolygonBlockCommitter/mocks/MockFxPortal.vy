# pragma version 0.4.3

"""
@title Mock Fx Portal

@notice Stand-in for both ends of Polygon's state sync. As FxRoot on Ethereum it keeps the last
message it was asked to send and numbers the messages, being its own state sender. As FxChild on
Polygon it calls a receiver the way FxChild does, naming the contract that sent the message.
"""

interface IProcessor:
    def processMessageFromRoot(_state_id: uint256, _root_sender: address, _data: Bytes[1024]): nonpayable


struct Message:
    caller: address
    receiver: address
    data: Bytes[1024]


last: public(Message)
counter: public(uint256)
stateSender: public(address)
refuses: public(bool)


@deploy
def __init__():
    self.stateSender = self
    self.counter = 1000


@external
def set_refuses(_refuses: bool):
    self.refuses = _refuses


@external
def sendMessageToChild(_receiver: address, _data: Bytes[1024]):
    assert not self.refuses, "Invalid sender"
    self.last = Message(caller=msg.sender, receiver=_receiver, data=_data)
    self.counter += 1


@external
def deliver(_receiver: address, _state_id: uint256, _root_sender: address, _data: Bytes[1024]):
    extcall IProcessor(_receiver).processMessageFromRoot(_state_id, _root_sender, _data)
