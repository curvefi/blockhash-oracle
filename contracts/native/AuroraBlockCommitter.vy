# pragma version 0.4.3
# pragma optimize gas

"""
@title Aurora Block Committer

@notice Commits Ethereum block hashes to the BlockOracle on Aurora, as NEAR's light client of
        Ethereum gives them.

@dev Aurora runs inside NEAR, where a contract follows Ethereum's finalized blocks by checking
     its validators' signatures (the Rainbow Bridge's light client). Aurora lets a contract call
     a contract on NEAR through a precompile: the call runs after the transaction, from a NEAR
     account Aurora keeps for the calling contract alone, and its answer comes back in a second
     call, made from the address that stands for that account.
     So `request` asks the light client for a block's hash, and `commit` takes the answer from
     that one caller. Anyone may request: the caller picks the block, never the hash.
     The first request has Aurora create this contract's NEAR account, which takes 2 wNEAR
     out of this contract's own balance: someone has to send them here before. Aurora knows
     of the account some blocks later, and until then a second request reverts. Nothing else
     is ever paid in wNEAR and nobody owns this contract: wNEAR sent here that the first
     request does not take stays here.

@license Copyright (c) Curve.Fi, 2026 - all rights reserved

@author curve.fi

@custom:security security@curve.fi
"""

from ethereum.ercs import IERC20

from ..modules import NativeBlockCommitter as native


event RequestBlock:
    block_number: indexed(uint256)


# Aurora's precompiles: schedule a call on NEAR, read what the call before a callback gave,
# name the NEAR account Aurora itself runs as
CROSS_CONTRACT_CALL: constant(address) = 0x516Cded1D16af10CAd47D6D49128E2eB7d27b372
PROMISE_RESULT: constant(address) = 0x0A3540F79BE10EF14890e87c1A0040A68Cc6AF71
CURRENT_ACCOUNT_ID: constant(address) = 0xfeFAe79E4180Eb0284F261205E3F8CEA737afF56

# What creating this contract's NEAR account takes, in wNEAR (24 decimals)
ACCOUNT_DEPOSIT: public(constant(uint256)) = 2 * 10**24
MAX_ACCOUNT: constant(uint256) = 64
# One answer, a success, of 33 bytes, holding a hash: what the light client gives for a block
# it has, as the precompile hands it over (borsh). 32 bytes of hash follow.
HASH_FOLLOWS: constant(Bytes[10]) = x"01000000012100000001"
# NEAR gas for the light client's answer and for the commit it is brought back with
VIEW_GAS: constant(uint64) = 10 * 10**12
COMMIT_GAS: constant(uint64) = 60 * 10**12

BLOCK_ORACLE: public(immutable(native.IBlockOracle))
# The light client's account on NEAR, and the account Aurora runs as
LIGHT_CLIENT: public(immutable(String[MAX_ACCOUNT]))
ENGINE: public(immutable(String[MAX_ACCOUNT]))
# The address a call from this contract's own NEAR account comes from
NEAR_ACCOUNT_ADDRESS: public(immutable(address))


@deploy
def __init__(_block_oracle: address, _light_client: String[MAX_ACCOUNT], _wnear: address):
    """
    @param _block_oracle BlockOracle on this chain, which must list this contract as a committer
    @param _light_client NEAR account of the light client of Ethereum
    @param _wnear The wNEAR token Aurora's precompile takes the account's deposit in
    """
    assert _block_oracle != empty(address), "Invalid block oracle"
    assert len(_light_client) != 0, "Invalid light client"
    assert _wnear != empty(address), "Invalid wNEAR"
    BLOCK_ORACLE = native.IBlockOracle(_block_oracle)
    LIGHT_CLIENT = _light_client
    engine: String[MAX_ACCOUNT] = convert(
        raw_call(CURRENT_ACCOUNT_ID, b"", max_outsize=MAX_ACCOUNT, is_static_call=True),
        String[MAX_ACCOUNT],
    )
    assert len(engine) != 0, "No engine account"
    ENGINE = engine

    # This contract's account on NEAR is "<its address in hex>.<engine>", and a call from a
    # NEAR account comes from the last 20 bytes of the hash of its name
    head: uint256 = 0
    tail: uint256 = 0
    for i: uint256 in range(40):
        digit: uint256 = (convert(self, uint256) >> (4 * (39 - i))) & 15
        char: uint256 = digit + 48 if digit < 10 else digit + 87
        if i < 32:
            head = (head << 8) | char
        else:
            tail = (tail << 8) | char
    NEAR_ACCOUNT_ADDRESS = convert(
        convert(
            keccak256(
                concat(
                    convert(head, bytes32),
                    convert(convert(tail, uint64), bytes8),
                    b".",
                    convert(engine, Bytes[MAX_ACCOUNT]),
                )
            ),
            uint256,
        ) & (2**160 - 1),
        address,
    )

    # The precompile takes the deposit by transferFrom, once
    assert extcall IERC20(_wnear).approve(
        CROSS_CONTRACT_CALL, ACCOUNT_DEPOSIT, default_return_value=True
    ), "wNEAR not approved"


@pure
@internal
def _length(_length: uint256) -> bytes4:
    """
    @notice A length under 256 the way borsh writes it: four bytes, the lowest first
    """
    return convert(concat(convert(convert(_length, uint8), bytes1), x"000000"), bytes4)


@pure
@internal
def _low_first(_value: uint64) -> bytes8:
    """
    @notice A 64 bit number the way borsh writes it: the lowest byte first
    """
    value: uint256 = convert(_value, uint256)
    reversed: uint256 = 0
    for i: uint256 in range(8):
        reversed = (reversed << 8) | ((value >> (8 * i)) & 255)
    return convert(convert(reversed, uint64), bytes8)


@external
def request(_block_number: uint256, _view_gas: uint64 = VIEW_GAS, _commit_gas: uint64 = COMMIT_GAS):
    """
    @notice Ask NEAR's light client for the hash of an Ethereum block; `commit` is called with
            its answer once this transaction is over
    @dev The light client knows finalized blocks only, some 15 minutes behind Ethereum's head,
         and keeps them for about four weeks. For any other block it answers nothing, and the
         commit reverts. A block the oracle holds, or this contract has voted for, is not asked
         for again.
    @param _block_number The Ethereum block
    @param _view_gas NEAR gas for the light client's answer
    @param _commit_gas NEAR gas for the call of `commit` with it; too little and it fails
    """
    assert (
        staticcall BLOCK_ORACLE.get_block_hash(_block_number) == empty(bytes32)
    ), "Block already confirmed"
    assert (
        staticcall BLOCK_ORACLE.committer_votes(self, _block_number) == empty(bytes32)
    ), "Block already voted for"

    engine: Bytes[MAX_ACCOUNT] = convert(ENGINE, Bytes[MAX_ACCOUNT])
    light_client: Bytes[MAX_ACCOUNT] = convert(LIGHT_CLIENT, Bytes[MAX_ACCOUNT])
    commit: Bytes[36] = abi_encode(_block_number, method_id=method_id("commit(uint256)"))
    # A call of this contract through Aurora's `call`: version, address, no value, calldata
    call: Bytes[93] = concat(
        x"00", convert(self, bytes20), empty(bytes32), self._length(len(commit)), commit
    )
    raw_call(
        CROSS_CONTRACT_CALL,
        concat(
            # Run right after this transaction; one call and a callback
            x"0001",
            # The call: account, method, arguments, no NEAR attached, gas
            self._length(len(light_client)),
            light_client,
            self._length(15),
            b"block_hash_safe",
            self._length(8),
            self._low_first(convert(_block_number, uint64)),
            empty(bytes16),
            self._low_first(_view_gas),
            # The callback, in the same order
            self._length(len(engine)),
            engine,
            self._length(4),
            b"call",
            self._length(len(call)),
            call,
            empty(bytes16),
            self._low_first(_commit_gas),
        ),
    )
    log RequestBlock(block_number=_block_number)


@external
def commit(_block_number: uint256) -> (uint256, bytes32):
    """
    @notice Commit the hash the light client gave for a block requested here
    @dev Only this contract's own NEAR account calls, and it calls only what `request`
         scheduled: the light client's answer for this very block is what the precompile
         holds then. Committing a block twice is a no-op. Above the oracle's threshold 1
         this is a vote: the block applies once enough committers agree.
    @param _block_number The Ethereum block
    @return Number and hash of the block committed or voted for
    """
    assert msg.sender == NEAR_ACCOUNT_ADDRESS, "Not this contract's NEAR account"
    answer: Bytes[64] = raw_call(PROMISE_RESULT, b"", max_outsize=64, is_static_call=True)
    assert len(answer) == 42 and slice(answer, 0, 10) == HASH_FOLLOWS, "No hash for the block"
    block_hash: bytes32 = extract32(answer, 10)
    assert block_hash != empty(bytes32), "Empty block hash"

    native._commit(BLOCK_ORACLE, _block_number, block_hash)
    return _block_number, block_hash
