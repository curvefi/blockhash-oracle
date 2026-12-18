"""Native chains keep their own record of Ethereum, so they need neither bridge: a committer
contract there reads that record and no relay is deployed. The oracle there lists that committer
and the emergency committer below at threshold 1, so either of the two confirms a block alone.

One table for deploy.ipynb, config.ipynb and set_dvn.ipynb, so the three cannot disagree on which
chains are native. "committer" names the contract under contracts/native/, "args" are its
constructor arguments after the oracle's address.

Beside it, what config.ipynb needs to leave a chain's committers as they are meant to be: the
chains whose own record votes next to their relays, and the emergency committer.
"""

NATIVE_CHAINS = {
    "mainnets": {
        "taiko": {
            "committer": "TaikoBlockCommitter",
            "args": [
                "0x1670000000000000000000000000000000000005",  # signal service
                "0x1670000000000000000000000000000000010001",  # anchor
            ],
        },
        "aurora": {
            "committer": "AuroraBlockCommitter",
            "args": [
                "client-eth2.bridge.near",  # NEAR's light client of Ethereum
                "0xC42C30aC6Cc15faC9bD938618BcaA1a1FaE8501d",  # wNEAR, as Aurora's engine names it
            ],
        },
    },
    "testnets": {},
}

# Chains whose own record of Ethereum is one more vote beside their relays: they keep the relays
# and their place in the islands. Names the contract under contracts/native/, which is deployed
# apart from deploy.ipynb and found through the deployment record.
NATIVE_VOTERS = {
    "mainnets": {
        "optimism": "OPStackBlockCommitter",
        "base": "OPStackBlockCommitter",
        "fraxtal": "OPStackBlockCommitter",
        "unichain": "OPStackBlockCommitter",
        "ink": "OPStackBlockCommitter",
        "mantle": "OPStackBlockCommitter",
        "celo": "OPStackBlockCommitter",
        "xlayer": "OPStackBlockCommitter",
        "sonic": "SonicBlockCommitter",
        "arbitrum": "ArbitrumBlockCommitter",
        "robinhood": "ArbitrumBlockCommitter",
        "gnosis": "GnosisBlockCommitter",
        "polygon": "PolygonBlockCommitter",
        "plumephoenix": "ArbitrumBlockCommitter",
    },
    "testnets": {},
}

# The emergency DAO's Safe, a committer of every oracle: it votes by hand when the rails cannot
EMERGENCY_COMMITTER = {
    "mainnets": "0x6d447e544D01a59cb0774763bf15526574CffFeD",
    "testnets": None,
}
