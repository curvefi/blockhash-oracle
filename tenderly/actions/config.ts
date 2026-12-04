// Generated from the 2026-12 deploy kit (curve-audit-tools/deploy-2026-12) by the script in this
// session; edit by hand from here on. Names are the deployment's (xlayer, plumephoenix), not the
// Python keeper's (x-layer, plume).

export type ChainConfig = {
	name: string
	chainId: number
	rpc: string // RPC URL; a {NAME} in it is filled from the Action Secret of that name (ANKR_API_KEY, DRPC_API_KEY)
	symbol: string
	coingeckoId: string | null // for USD figures in logs and the fee-spike alert; null = no price
	broadcastFrequency?: number // seconds between hashes; absent on ethereum, which is never a target
	lzEid?: number // absent: no LayerZero rail (gnosis, taiko)
	cre?: { clChainName: string; ccipSelector: string } // absent: no Chainlink relay (kava, tac, taiko)
	nativeCommitter?: string // the chain feeds its own oracle from its record of Ethereum
}

// CREATE3: the same address on every chain
export const ADDRESSES = {
	oracle: '0x92C093c93D77d02A232228A3Cd0c734D8EaFCE01',
	headerVerifier: '0x9Db4Bee041B8798049e7D598C38287Cc1A8A9E84',
	lzRelay: '0x33469c70fda0A73B5B06E9d857Ba396f869767A6',
	creRelay: '0xee63829A17ABe779Bfed08769B8e2D4c5578066D',
}

// rpc: the deploy kit's choice per chain (rpc_choice.json), keys left out as in curve-burners-infra chains.py
// broadcastFrequency: a week everywhere. curve-burners-infra chains.py has 12 h for arbitrum and xdc (set 2026-04,
// no reason recorded); nothing reads these oracles yet, so they went to a week on 2026-12-04. Lower it per chain when a consumer needs it.
export const CHAINS: Record<string, ChainConfig> = {
	ethereum: { name: 'ethereum', chainId: 1, rpc: 'https://rpc.ankr.com/eth/{ANKR_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', lzEid: 30101, cre: { clChainName: 'ethereum-mainnet', ccipSelector: '5009297550715157269' } },
	arbitrum: { name: 'arbitrum', chainId: 42161, rpc: 'https://rpc.ankr.com/arbitrum/{ANKR_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30110, cre: { clChainName: 'ethereum-mainnet-arbitrum-1', ccipSelector: '4949039107694359620' } },
	arc: { name: 'arc', chainId: 5042, rpc: 'https://rpc.mainnet.arc.io', symbol: 'USDC', coingeckoId: 'usd-coin', broadcastFrequency: 604800, lzEid: 30417, cre: { clChainName: 'arc-mainnet', ccipSelector: '6370580034781731079' } },
	avalanche: { name: 'avalanche', chainId: 43114, rpc: 'https://rpc.ankr.com/avalanche/{ANKR_API_KEY}', symbol: 'AVAX', coingeckoId: 'avalanche-2', broadcastFrequency: 604800, lzEid: 30106, cre: { clChainName: 'avalanche-mainnet', ccipSelector: '6433500567565415381' } },
	base: { name: 'base', chainId: 8453, rpc: 'https://rpc.ankr.com/base/{ANKR_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30184, cre: { clChainName: 'ethereum-mainnet-base-1', ccipSelector: '15971525489660198786' } },
	bsc: { name: 'bsc', chainId: 56, rpc: 'https://rpc.ankr.com/bsc/{ANKR_API_KEY}', symbol: 'BNB', coingeckoId: 'binancecoin', broadcastFrequency: 604800, lzEid: 30102, cre: { clChainName: 'binance_smart_chain-mainnet', ccipSelector: '11344663589394136015' } },
	celo: { name: 'celo', chainId: 42220, rpc: 'https://rpc.ankr.com/celo/{ANKR_API_KEY}', symbol: 'CELO', coingeckoId: 'celo', broadcastFrequency: 604800, lzEid: 30125, cre: { clChainName: 'celo-mainnet', ccipSelector: '1346049177634351622' } },
	etherlink: { name: 'etherlink', chainId: 42793, rpc: 'https://rpc.ankr.com/etherlink_mainnet/{ANKR_API_KEY}', symbol: 'XTZ', coingeckoId: 'tezos', broadcastFrequency: 604800, lzEid: 30292, cre: { clChainName: 'etherlink-mainnet', ccipSelector: '13624601974233774587' } },
	fraxtal: { name: 'fraxtal', chainId: 252, rpc: 'https://lb.drpc.org/ogrpc?network=fraxtal&dkey={DRPC_API_KEY}', symbol: 'FRAX', coingeckoId: 'frax-share', broadcastFrequency: 604800, lzEid: 30255, cre: { clChainName: 'fraxtal-mainnet', ccipSelector: '1462016016387883143' } },
	gnosis: { name: 'gnosis', chainId: 100, rpc: 'https://rpc.ankr.com/gnosis/{ANKR_API_KEY}', symbol: 'xDAI', coingeckoId: 'xdai', broadcastFrequency: 604800, cre: { clChainName: 'gnosis_chain-mainnet', ccipSelector: '465200170687744372' } },
	hyperliquid: { name: 'hyperliquid', chainId: 999, rpc: 'https://lb.drpc.org/ogrpc?network=hyperliquid&dkey={DRPC_API_KEY}', symbol: 'HYPE', coingeckoId: 'hyperliquid', broadcastFrequency: 604800, lzEid: 30367, cre: { clChainName: 'hyperliquid-mainnet', ccipSelector: '2442541497099098535' } },
	ink: { name: 'ink', chainId: 57073, rpc: 'https://lb.drpc.org/ogrpc?network=ink&dkey={DRPC_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30339, cre: { clChainName: 'ethereum-mainnet-ink-1', ccipSelector: '3461204551265785888' } },
	mantle: { name: 'mantle', chainId: 5000, rpc: 'https://rpc.mantle.xyz', symbol: 'MNT', coingeckoId: 'mantle', broadcastFrequency: 604800, lzEid: 30181, cre: { clChainName: 'ethereum-mainnet-mantle-1', ccipSelector: '1556008542357238666' } },
	monad: { name: 'monad', chainId: 143, rpc: 'https://rpc.ankr.com/monad_mainnet/{ANKR_API_KEY}', symbol: 'MON', coingeckoId: 'monad', broadcastFrequency: 604800, lzEid: 30390, cre: { clChainName: 'monad-mainnet', ccipSelector: '8481857512324358265' } },
	optimism: { name: 'optimism', chainId: 10, rpc: 'https://lb.drpc.org/ogrpc?network=optimism&dkey={DRPC_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30111, cre: { clChainName: 'ethereum-mainnet-optimism-1', ccipSelector: '3734403246176062136' } },
	plasma: { name: 'plasma', chainId: 9745, rpc: 'https://rpc.plasma.to', symbol: 'XPL', coingeckoId: 'plasma', broadcastFrequency: 604800, lzEid: 30383, cre: { clChainName: 'plasma-mainnet', ccipSelector: '9335212494177455608' } },
	plumephoenix: { name: 'plumephoenix', chainId: 98866, rpc: 'https://rpc.plume.org', symbol: 'PLUME', coingeckoId: 'plume', broadcastFrequency: 604800, lzEid: 30370, cre: { clChainName: 'plume-mainnet', ccipSelector: '17912061998839310979' } },
	polygon: { name: 'polygon', chainId: 137, rpc: 'https://rpc.ankr.com/polygon/{ANKR_API_KEY}', symbol: 'POL', coingeckoId: 'polygon-ecosystem-token', broadcastFrequency: 604800, lzEid: 30109, cre: { clChainName: 'polygon-mainnet', ccipSelector: '4051577828743386545' } },
	robinhood: { name: 'robinhood', chainId: 4663, rpc: 'https://rpc.mainnet.chain.robinhood.com', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30416, cre: { clChainName: 'robinhood-mainnet', ccipSelector: '6180753054346818345' } },
	sonic: { name: 'sonic', chainId: 146, rpc: 'https://lb.drpc.org/ogrpc?network=sonic&dkey={DRPC_API_KEY}', symbol: 'S', coingeckoId: 'sonic-3', broadcastFrequency: 604800, lzEid: 30332, cre: { clChainName: 'sonic-mainnet', ccipSelector: '1673871237479749969' } },
	stable: { name: 'stable', chainId: 988, rpc: 'https://rpc.stable.xyz', symbol: 'gUSDT', coingeckoId: 'tether', broadcastFrequency: 604800, lzEid: 30396, cre: { clChainName: 'stable-mainnet', ccipSelector: '16978377838628290997' } },
	unichain: { name: 'unichain', chainId: 130, rpc: 'https://lb.drpc.org/ogrpc?network=unichain&dkey={DRPC_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, lzEid: 30320, cre: { clChainName: 'ethereum-mainnet-unichain-1', ccipSelector: '1923510103922296319' } },
	xdc: { name: 'xdc', chainId: 50, rpc: 'https://rpc.ankr.com/xdc/{ANKR_API_KEY}', symbol: 'XDC', coingeckoId: 'xdce-crowd-sale', broadcastFrequency: 604800, lzEid: 30365, cre: { clChainName: 'xdc-mainnet', ccipSelector: '17673274061779414707' } },
	xlayer: { name: 'xlayer', chainId: 196, rpc: 'https://rpc.xlayer.tech', symbol: 'OKB', coingeckoId: 'okb', broadcastFrequency: 604800, lzEid: 30274, cre: { clChainName: 'ethereum-mainnet-xlayer-1', ccipSelector: '3016212468291539606' } },
	kava: { name: 'kava', chainId: 2222, rpc: 'https://lb.drpc.org/ogrpc?network=kava&dkey={DRPC_API_KEY}', symbol: 'KAVA', coingeckoId: 'kava', broadcastFrequency: 604800, lzEid: 30177 },
	tac: { name: 'tac', chainId: 239, rpc: 'https://rpc.tac.build', symbol: 'TAC', coingeckoId: null, broadcastFrequency: 604800, lzEid: 30377 },
	taiko: { name: 'taiko', chainId: 167000, rpc: 'https://rpc.ankr.com/taiko/{ANKR_API_KEY}', symbol: 'ETH', coingeckoId: 'ethereum', broadcastFrequency: 604800, nativeCommitter: '0xC4AaAC5401217ED5D1a687d497a129e16d24c924' },
}

// ─── Islands (curve-burners-infra blockhash_oracle_keeper/islands.py) ───
// Sends for an island none of whose own chains can. In no island: every chain accepts it.
export const FALLBACK = 'ethereum'

// Chains fed from their own record of Ethereum; in no island
export const NATIVE: string[] = ['taiko']

// The first chain is the hub, the island's only read-enabled relay
export const LZ_ISLANDS: string[][] = [
	['arbitrum', 'monad', 'unichain', 'sonic', 'ink', 'mantle'],
	['avalanche', 'plasma', 'etherlink', 'xlayer', 'hyperliquid', 'plumephoenix', 'robinhood', 'stable'],
	['bsc', 'fraxtal', 'celo', 'xdc', 'arc'],
	['optimism', 'kava', 'tac'],
	['base'],
	['polygon'],
]

// Hubs that read for themselves first and send the hash on to their members in a second transaction,
// a cycle later. Fees carried inside the read callback cost a multiple there (avalanche 5x, bsc 3.4x,
// against 1.2x on arbitrum and base); sent on directly they cost what LayerZero quotes.
export const READ_THEN_BROADCAST: string[] = ['avalanche', 'bsc']

export const CCIP_ISLANDS: string[][] = [
	['avalanche', 'monad', 'unichain', 'sonic', 'ink', 'mantle', 'gnosis'],
	['bsc', 'plasma', 'etherlink', 'xlayer', 'hyperliquid', 'plumephoenix', 'robinhood', 'stable'],
	['base', 'fraxtal', 'celo', 'xdc', 'arc'],
	['arbitrum'],
	['optimism'],
	['polygon'],
]

// ─── Settings: every number the keeper can be tuned with ───

// When a chain is due, and when it is late
export const BLOCK_TIME = 12 // seconds per Ethereum block
export const DEFAULT_BROADCAST_FREQUENCY = 7 * 24 * 3600 // for a chain without its own broadcastFrequency above
export const HEADER_CHECK_INTERVAL = 10 * 60
export const BLOCKHASH_CHECK_INTERVAL = 30 * 60
// Pinned block N = mainnet_head - PINNED_BLOCK_LAG; must clear MainnetBlockView's head-64 floor
export const PINNED_BLOCK_LAG = 70
// A round is one pinned block and everything sent for it, over as many runs as it takes. While it is
// open every run sends that block and each rail sends to a chain once, so both rails name the same
// block and a hash still on its way is not paid for again. It ends this many seconds after the last
// thing sent for it (a hub that read late still sends that block on a run later), and no later than
// ROUND_MAX after it opened; then a new block is pinned.
export const ROUND_LIFE = 60 * 60
export const ROUND_MAX = 3 * 3600
// The gateway only says it took a trigger. A chain whose oracle shows no vote of the Chainlink relay
// for the round's block this long after is triggered again, with the same block (CCIP from base takes about 20 min)
export const CRE_RETRY_AFTER = 40 * 60
// How long the list of due chains one action stored is taken as it is by the others
export const DUE_FRESH = 10 * 60
export const ORACLE_STALE_MULTIPLIER = 2 // alert once the last confirmed block is this many frequencies old
// A never-confirmed oracle gets this long for its first hash before alerting
export const FRESH_ORACLE_GRACE = 2 * BLOCKHASH_CHECK_INTERVAL
export const ALERT_DELAY = 3 * 3600 // seconds between two alerts with the same key, as in the Python keeper

// LayerZero
export const GAS_LIMIT_PER_TARGET = 150_000n
// Targets that need more for lzReceive: Monad charges more for cold reads (~138k for the relay
// alone, oracle README). One gas value covers a whole request, so a request takes its targets' most.
export const LZ_RECEIVE_GAS: Record<string, bigint> = { monad: 200_000n }
export const GAS_LIMIT_BROADCAST_PER_TARGET = 500_000n

// Native commits
// The most block headers one commit can carry (MAX_HEADERS in NativeBlockCommitter.vy)
export const MAX_HEADERS = 128
export const BLOCK_FETCHES = 16 // mainnet blocks fetched at once for a native commit

// Chainlink
// Where the trigger goes; neither is a secret. The workflow ID changes with every redeploy of the
// workflow, a config change included. An empty one turns the Chainlink side off.
// The workflow lets one address trigger it (authorizedEVMAddress in cre-workflow/workflow/config.mainnets.json):
// the keeper's own, 0x3Fb33FDC3A8301f818B88C5a16eAD10Fe0BB41A0 since 2026-12-04.
export const CRE = {
	gatewayUrl: 'https://01.gateway.zone-a.cre.chain.link',
	workflowId: '0066c476038aa55c98fb6263975b6f24c5aab3ff21ec141c41ed513e87ac9c76',
}
export const CCIP_RECEIVE_GAS_LIMIT = 150_000 // gas for ccipReceive on each target chain
// writeReport gas limit = these three, measured cold
export const KEYSTONE_FORWARDER_OVERHEAD_GAS = 130_000 // forwarder report(), signatures included
export const BASE_ON_REPORT_GAS = 570_000 // the relay holds 500k back per send; one target measures ~886k
export const CCIP_SEND_GAS = 250_000 // per getFee + ccipSend
export const MAX_REPORTS_PER_TRIGGER = 10 // the workflow rejects a request naming more relays; the rest waits a cycle
export const FUNDING_TX_GAS = 21_000n // plain transfer top-up from the signer to the relay
export const FEE_BUFFER_PERCENT = 120n // headroom on CCIP fee quotes, fees can drift before the workflow executes
export const FUND_RELAY: boolean = true // top up the source relay from the keeper when it can't cover CCIP fees
export const CHRONIC_FAILURE_THRESHOLD = 3 // consecutive CRE failures before escalating to a distinct alert
export const FEE_SPIKE_FACTOR = 3 // alert (but still broadcast) when the quote exceeds this x the rolling baseline
export const FEE_BASELINE_ALPHA = 0.2 // EMA weight of the USD fee baseline; slow so one spike barely moves it
export const MAX_FUND_WALLET_PERCENT = 50n // bug-guard: refuse a single top-up larger than this share of the wallet
export const JWT_TTL_SECONDS = 300 // as in the CRE SDK reference implementation

// The run itself
export const RECEIPT_TIMEOUT_MS = 12_000 // how long a send waits for its receipt: 20 s left a slow chain to take a part past its 30 s
export const RPC_TIMEOUT_MS = 8_000 // per RPC request: one hung node must not hold the run
export const DRPC_BATCH = 3 // calls per HTTP request to a dRPC endpoint: its plan refuses a larger batch with a 400
export const PRICE_TIMEOUT_MS = 5_000
export const POLLING_MS = 1_000 // ethers looks for a receipt every 4 s by default, longer than most chains' blocks
export const REPORT_AFTER_MS = 20_000 // a run is killed at 30 s with nothing said: by then it has reported where it stands
