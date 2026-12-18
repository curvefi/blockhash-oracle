# Curve Block Oracle
## https://curvefi.github.io/blockhash-oracle/


## 1. Overview

The Curve Block Oracle is a decentralized system for securely providing Ethereum mainnet block hashes and state roots to other blockchain networks. This enables permissionless storage proofs and cross-chain verification of Ethereum state, which is essential for a variety of use cases, including cross-chain governance, bridge security, and DeFi protocols.

The system is designed to be highly reliable and secure, with several independent rails delivering each hash (LayerZero, Chainlink CRE with CCIP, and a chain's own bridge where it has one) and a multi-committer consensus mechanism confirming it. It is currently deployed on over 20 EVM-compatible chains.

## 2. Key Features

- **Permissionless Access**: Anyone can use the oracle to verify Ethereum state on supported chains.
- **Multi-Chain Support**: Deployed across a wide range of EVM-compatible chains.
- **Decentralized Security**: Utilizes a multi-committer consensus mechanism with threshold validation to ensure the integrity of block data.
- **Independent Rails**: LayerZero, Chainlink and native bridges each deliver the hash; a block is confirmed once enough of them agree.
- **Storage Proof Ready**: Provides the necessary block hashes and state roots for Ethereum storage proofs.
- **Resilient Design**: The system is designed to be resilient to reorgs and other network disruptions.

## 3. System Architecture

The Curve Block Oracle consists of these contracts:

1.  **`MainnetBlockView`** (Ethereum only):
    -   **Address**: `0xb10cface00696B1390875DB2a0113B3ab99752a4`
    -   Provides access to historical block hashes on the Ethereum mainnet.
    -   To prevent reorg-related issues, it only returns hashes for blocks that are at least 65 blocks old.
    -   Read through LayerZero's `lzRead` and by the Chainlink CRE workflow. `MainnetViewOracle` serves it to the relays deployed on Ethereum.

2.  **`BlockOracle`** (All supported chains):
    -   **Address**: `0x92C093c93D77d02A232228A3Cd0c734D8EaFCE01`
    -   Stores confirmed block hashes and decoded block headers.
    -   Uses a threshold-based consensus mechanism to validate block data; see Current Configuration for the committers and thresholds.
    -   Once confirmed, a block hash changes only through the owner's `admin_apply_block`.

3.  **`LZBlockRelay`** (All supported chains):
    -   **Address**: `0x33469c70fda0A73B5B06E9d857Ba396f869767A6`
    -   Handles cross-chain messaging via LayerZero.
    -   Commits block hashes to the `BlockOracle`.
    -   Supports read-enabled chains for direct queries to Ethereum.

4.  **`HeaderVerifier`** (All supported chains):
    -   **Address**: `0x9Db4Bee041B8798049e7D598C38287Cc1A8A9E84`
    -   Decodes RLP-encoded Ethereum block headers.
    -   Extracts key information, such as the state root, parent hash, and other fields.

5.  **`ChainlinkBlockRelay`** (Chains with CCIP):
    -   **Address**: `0xee63829A17ABe779Bfed08769B8e2D4c5578066D`
    -   Commits the block hash a Chainlink CRE workflow reports, and forwards it to other chains over CCIP.

6.  **Native committers** (`contracts/native/`, chains with their own route to Ethereum):
    -   Commit the Ethereum block hash obtained through the chain's own bridge or light client. Addresses are in `scripts/deployment/deployment_state.json`.

### Data Flow

The process of retrieving and verifying a block hash is as follows:

1.  **Request**: A user initiates a request for a block hash by calling the `request_block_hash()` function on a read-enabled chain's `LZBlockRelay` contract.
2.  **Read**: LayerZero reads the requested block hash from the `MainnetBlockView` contract on the Ethereum mainnet.
3.  **Commit**: The `LZBlockRelay` contract receives the response from LayerZero and commits the block hash to the `BlockOracle`.
4.  **Broadcast**: The `LZBlockRelay` can optionally broadcast the block hash to other specified chains.
5.  **Verify**: Once the block hash is confirmed, anyone can submit the RLP-encoded block header to the `HeaderVerifier` to extract the state root and other data.

The Chainlink and native rails commit the same block on their own; the oracle confirms it once its threshold is met.

## 4. Usage

### For Developers

To use the block hashes for storage proofs, you can interact with the `BlockOracle` contract as follows:

```solidity
// Get the confirmed block hash for a given block number
bytes32 blockHash = IBlockOracle(ORACLE_ADDRESS).get_block_hash(blockNumber);

// Get the state root for storage proofs
bytes32 stateRoot = IBlockOracle(ORACLE_ADDRESS).get_state_root(blockNumber);
```

### Requesting Block Hashes

On read-enabled chains (such as Optimism, Arbitrum, and Base), you can request a block hash using the following steps:

```python
# 1. Quote the broadcast fees with headroom: they are frozen until the read response lands minutes
#    later, and a rise in that window reverts the delivery. The unspent part is refunded.
lz_receive_gas_limit = 150000  # 200000 for Monad, see Gas Considerations
broadcast_fees = [
    f * 12 // 10 for f in relay.quote_broadcast_fees(target_chains, gas_limit=lz_receive_gas_limit)
]
# The response executes every broadcast, ~200k gas each when cold, so size its gas per target.
read_gas_limit = 400000 + 200000 * len(target_chains)
# The read fee carries the broadcast fees back with the response, so quote it with their sum:
# that value is the whole payment.
read_fee = relay.quote_read_fee(read_gas_limit=read_gas_limit, value=sum(broadcast_fees))

# 2. Request the block hash
relay.request_block_hash(
    target_chains,
    broadcast_fees,
    lz_receive_gas_limit=lz_receive_gas_limit,
    read_gas_limit=read_gas_limit,
    block_number=0,  # 0 indicates the latest safe block
    value=read_fee
)
```

### Submitting Block Headers

Anyone can submit a block header for a confirmed block hash:

```python
# Get the RLP-encoded header from an Ethereum node
encoded_header = eth.get_block(block_number).rawHeader

# Submit the header to the HeaderVerifier
verifier.submit_block_header(oracle_address, encoded_header)
```

## 5. Deployed Addresses

### Ethereum Mainnet

-   **`MainnetBlockView`**: `0xb10cface00696B1390875DB2a0113B3ab99752a4`
-   **`MainnetViewOracle`**: `0xE6E4b38d6B4c659a832d6B38c45989C9EA38e584`

### All Other Chains

-   **`BlockOracle`**: `0x92C093c93D77d02A232228A3Cd0c734D8EaFCE01`
-   **`LZBlockRelay`**: `0x33469c70fda0A73B5B06E9d857Ba396f869767A6`
-   **`HeaderVerifier`**: `0x9Db4Bee041B8798049e7D598C38287Cc1A8A9E84`
-   **`ChainlinkBlockRelay`**: `0xee63829A17ABe779Bfed08769B8e2D4c5578066D` (chains with CCIP)

### Supported Chains

The Curve Block Oracle is deployed on the following chains:

Ethereum, Arbitrum, Arc, Aurora, Avalanche, Base, BSC, Celo, Etherlink, Fraxtal, Gnosis, Hyperliquid, Ink, Kava, Mantle, Monad, Optimism, Plasma, Plume, Polygon, Robinhood, Sonic, Stable, TAC, Taiko, Unichain, XDC, X Layer.

## 6. Security Model

### Trust Assumptions

-   **Owner**: Manages committers and thresholds. It is the Curve DAO: its cross-chain ownership agent (`0xdB087A84eE5b1480857e0Fd29C4c6ECC3FE47238`) owns the oracle and relays on every destination chain, its ownership agent (`0x40907540d8a6C65c637785e8f8B742ae6b0b9968`) the relays on Ethereum, so every change is a DAO vote.
-   **LayerZero**: LayerZero is trusted for message delivery and the `lzRead` functionality.
-   **Chainlink and native bridges**: The CRE workflow with CCIP, and each chain's own bridge, are trusted for the votes they deliver.
-   **Threshold Security**: The system requires a threshold of committers to agree on a block hash before it is confirmed.
-   **Chain Security**: Chains exchange hashes only inside their island, a different one on each rail (`scripts/deployment/config.ipynb`), so a compromised chain reaches only its own island.

### Current Configuration

-   **Committers**: `LZBlockRelay`, `ChainlinkBlockRelay`, the chain's native committer where there is one, and the emergency DAO multisig.
-   **Threshold**: 2 where at least two rails reach the chain; 1 on Kava, TAC, Taiko and Aurora, which a single rail reaches.
-   **Read-Enabled Chains**: Can query Ethereum directly.
-   **Non-Read-Enabled Chains**: Rely on broadcasts from read-enabled chains.

## 7. Technical Details

### Block Hash Constraints

-   **Minimum Age**: 65 blocks (for reorg protection).
-   **Maximum Age**: 8192 blocks (due to the EVM limit post-EIP-2935).
-   **Default**: `block.number - 65` for safety.

### Gas Considerations

-   **Read Operations**: 400,000 gas plus 200,000 per broadcast target. The response sends every
    broadcast; measured cold, one target needs ~490k and five ~1.24M, and ~570k for one when the
    fee headroom leaves change, since a refund needs over ~75k left. That holds at the default
    refund settings: raising `refund_gas` or `refund_call_cost` adds `refund_gas` × 64/63 plus the
    cost increase to every response that leaves change, ~51k at the 100k cap.
-   **Broadcast Receive**: 150,000 gas per chain (LayerZero `lzReceive`), about 1.5x the ~100k
    measured on Ethereum. Monad charges more for cold reads (~138k measured for the relay alone),
    so send it 200,000. Polygon charges ~11k for each committer and has four, so send it 250,000.
-   **CCIP Receive**: 150,000 gas on every destination, see below.
-   **Header Size**: Headers must be under 1024 bytes.

### Retuning gas without a redeploy

The owner can retune these, but gas limits already fixed in pending requests do not follow:

-   **`router_call_gas` / `router_call_cost`** (Chainlink relay, 500k / 25k): each CCIP send in
    `onReport` holds `router_call_gas` × 64/63 + `router_call_cost` back. To raise them, first raise
    every `writeReport` gas limit (the hub's `base_on_report_gas`, the keeper's `BASE_ON_REPORT_GAS`,
    any workflow `onReportGasLimit`) and let pending reports land. To lower them, lower the relay
    first.
-   **`refund_gas` / `refund_call_cost`** (hub and both relays, 50k / 20k): an LZ read response that
    leaves change refunds it, so raise the read gas first and let pending reads land. The hub and the
    Chainlink relay refund their own caller, who sends the gas.

### CCIP receive gas limit

`ChainlinkBlockRelay` sends one `ccipReceive` gas limit to every destination, and CCIP charges for
the limit requested, not the gas used. It is set to **150,000**: the highest measured cost is
~128k (Monad, when a vote confirms the block), so this leaves ~17% headroom there and roughly 1.8x
on standard-EVM chains.

`ccipReceive` gas measured on each chain's own node, September 2026, with two committers
(`scripts/ccip_gas_probe.py`). The oracle counts votes over its current committers, so each
further committer adds ~4.4k gas per threshold check (its slot in the committers array plus its
vote, both cold):

| Chains | First vote (threshold 2) | Completing vote (threshold 2) | Sole vote applies (threshold 1) | Already applied |
|---|---|---|---|---|
| Ethereum, Arbitrum, Avalanche, Base, BSC, Celo, Fraxtal, Gnosis, HyperEVM, Ink, Mantle, Optimism, Plasma, Plume, Sonic, TAC, Taiko, Unichain, XDC, X Layer | 55k | 82k | 82k | 16k |
| Polygon | 92k | 121k | 121k | 30k |
| Monad | 103k | 128k | 128k | 47k |

Etherlink (its RPC ignores `eth_call` state overrides) and Corn (no working RPC) were not measured.

**Re-run the probe and update this table** before adding a CCIP destination, when a chain reprices
opcodes in a hard fork, when `ccipReceive` or `BlockOracle.commit_block` change, and when the number
of committers grows. If a chain needs more than ~130k, raise the shared limit; if the spread between
chains grows, per-destination limits (audit finding #057) become worth their cost.

Up to 32 committers are allowed, but these limits fit only a few more than the two measured. Each
costs ~4.4k on standard-EVM chains, ~8.4k on Monad and ~11k on Polygon, which price cold reads
higher: 150k fits about fifteen more in `ccipReceive` on standard-EVM chains and two on Monad and
Polygon. `lzReceive` starts ~30k higher and fits about half as many, none more on Polygon. Raise
both receive limits before adding committers.

A delivery of a block this relay already voted for costs ~19k instead of ~35k: the relay reads its
own vote and skips the oracle call. That read costs ~650 gas on every other delivery, so it pays for
itself above roughly one duplicate in 24 deliveries.

### RLP Header Decoding

The system extracts the following fields from the RLP-encoded block header:

-   `block_hash`: The Keccak256 hash of the header.
-   `parent_hash`: A reference to the previous block.
-   `state_root`: The Merkle root for storage proofs.
-   `receipt_root`: The root of the transaction receipt trie.
-   `block_number`: The block height.
-   `timestamp`: The block timestamp.

## 8. Example Use Cases

1.  **Cross-Chain Governance**: Verify mainnet votes on L2s.
2.  **Bridge Security**: Validate token locks on Ethereum.
3.  **State Synchronization**: Prove account balances across different chains.
4.  **DeFi Protocols**: Access mainnet price feeds on L2s.
5.  **Cross-Chain dApps**: Build applications that utilize mainnet state.

## 9. Development

### Prerequisites

-   Python 3.12+
-   [uv](https://github.com/astral-sh/uv)

### Setup

1.  Clone the repository:
    ```bash
    git clone https://github.com/curvefi/blockhash-oracle.git
    cd blockhash-oracle
    ```

2.  Install dependencies:
    ```bash
    uv sync
    ```

### Running Tests

To run the test suite:

```bash
pytest
```

### Deployment

The `scripts/deployment` directory contains scripts for deploying and configuring the contracts. The `DeploymentManager.py` class helps manage the deployment state across multiple sessions.

## 10. Resources

-   **Example Scripts**: `/scripts/deployment/`
-   **Contract Source Code**: `/contracts/`
-   **Security Audit**: `/audits/`, ChainSecurity's report on this repo at commit `83e2756`. `BlockhashRequestHub.vy`, `MainnetViewOracle.vy` and the native committers are outside its scope.

## 11. License

Copyright (c) Curve.Fi, 2025 - All Rights Reserved.
