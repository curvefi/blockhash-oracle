import { afterEach, beforeEach, describe, expect, it } from 'bun:test'
import { Interface, decodeRlp, encodeRlp, keccak256, toBeArray } from 'ethers'
import {
	ADDRESSES, BLOCK_TIME, CCIP_ISLANDS, CHAINS, CRE_RETRY_AFTER, DEFAULT_BROADCAST_FREQUENCY, DUE_FRESH, FALLBACK, FRESH_ORACLE_GRACE, GAS_LIMIT_PER_TARGET,
	HEADER_CHECK_INTERVAL, LZ_ISLANDS, LZ_RECEIVE_GAS, MAX_HEADERS, NATIVE, ORACLE_STALE_MULTIPLIER, PINNED_BLOCK_LAG, READ_THEN_BROADCAST, ROUND_LIFE,
	ROUND_MAX,
} from './config'
import FIXTURE from './fixtures/mainnet_block_26546302.json'
import { BlockhashKeeper, NATIVE_COMMITTERS, dueChains, encodeHeader, readGasLimit, withBuffer, type ChainStatus, type NotedError, type RawBlock, type Round } from './lz'
import { Revert, World } from './testing'

// The Python tests' avalanche / polygon / sonic island is avalanche / plasma / etherlink here, their
// base / fraxtal island is bsc / fraxtal; gnosis is in no LayerZero island, taiko is native.

const RELAY_ABI = [
	'function read_enabled() view returns (bool)',
	'function quote_broadcast_fees(uint32[] _target_eids, uint128 _lz_receive_gas_limit) view returns (uint256[])',
	'function quote_read_fee(uint128 _read_gas_limit, uint128 _value) view returns (uint256)',
	'function request_block_hash(uint32[] _target_eids, uint256[] _target_fees, uint128 _lz_receive_gas_limit, uint128 _read_gas_limit, uint256 _block_number) payable',
	'function broadcast_block(uint256 _block_number, uint32[] _target_eids, uint256[] _target_fees, uint128 _lz_receive_gas_limit) payable',
]
const ORACLE_ABI = [
	'function last_confirmed_block_number() view returns (uint256)',
	'function last_confirmed_header() view returns (tuple(bytes32 block_hash, bytes32 parent_hash, bytes32 state_root, bytes32 receipt_root, uint256 block_number, uint256 timestamp))',
]
const TAIKO_ABI = [
	'function commit(uint256 _checkpoint_number, bytes[] _headers) returns (uint256, bytes32)',
	'function ANCHOR() view returns (address)',
	'function MIN_DEPTH() view returns (uint256)',
]
const ANCHOR_ABI = ['function getBlockState() view returns (tuple(uint48 anchorBlockNumber, bytes32 ancestorsHash))']
const RELAY = new Interface(RELAY_ABI)
const TAIKO = new Interface(TAIKO_ABI)

const READ_FEE = 7n
const ZERO = '0x' + '00'.repeat(32)
const COMMITTER = CHAINS.taiko.nativeCommitter as string
const ANCHOR = '0x' + 'a1'.repeat(20)
const FIXTURE_NUMBER = Number(FIXTURE.number)
const HEAD = FIXTURE_NUMBER + PINNED_BLOCK_LAG // so a cycle pins the fixture's block
const PINNED = FIXTURE_NUMBER
const FALLBACK_USED = 'Blockhash sent from the fallback chain'
const SKIPPED = 'Blockhash broadcast skipped'

const eid = (chain: string) => CHAINS[chain].lzEid as number

// A relay quoting `fee` for every target, and 0 for the chains it has no peer for
const makeRelay = (world: World, chain: string, { fee = 100n, readEnabled = true, noPeer = [] as string[] } = {}) =>
	world.contract(chain, ADDRESSES.lzRelay, RELAY_ABI, {
		read_enabled: () => readEnabled,
		quote_broadcast_fees: (eids: bigint[]) => eids.map((id) => (noPeer.map(eid).includes(Number(id)) ? 0n : fee)),
		quote_read_fee: (_gas: bigint, value: bigint) => value + READ_FEE,
	})

const makeCre = () => {
	const calls: [string[], number][] = []
	return { calls, triggerBroadcast: async (targets: string[], blockNumber: number) => (calls.push([targets, blockNumber]), true) }
}

// No gas estimate: the balance a send needs is its quoted cost, as the Python tests patch it
const makeKeeper = (world: World) => {
	world.gasEstimate = 0n
	const env = world.env()
	const cre = makeCre()
	return { keeper: new BlockhashKeeper(env, cre), cre, env }
}

const broke = (world: World, chain: string) => {
	world.balances[chain] = { [world.address.toLowerCase()]: 0n }
}

const REQUEST = RELAY.getFunction('request_block_hash')!.selector
const BROADCAST = RELAY.getFunction('broadcast_block')!.selector

const requests = (world: World, chain: string) =>
	world.sent
		.filter((tx) => tx.chain === chain && tx.to === ADDRESSES.lzRelay.toLowerCase() && tx.data.startsWith(REQUEST))
		.map((tx) => {
			const [eids, fees, gas, readGas, blockNumber] = RELAY.decodeFunctionData('request_block_hash', tx.data)
			return { eids: [...eids].map(Number), fees: [...fees] as bigint[], gas, readGas, blockNumber: Number(blockNumber), value: tx.value }
		})

const broadcasts = (world: World, chain: string) =>
	world.sent
		.filter((tx) => tx.chain === chain && tx.to === ADDRESSES.lzRelay.toLowerCase() && tx.data.startsWith(BROADCAST))
		.map((tx) => {
			const [blockNumber, eids, fees, gas] = RELAY.decodeFunctionData('broadcast_block', tx.data)
			return { blockNumber: Number(blockNumber), eids: [...eids].map(Number), fees: [...fees] as bigint[], gas, value: tx.value }
		})

const commits = (world: World) =>
	world.sent
		.filter((tx) => tx.chain === 'taiko' && tx.to === COMMITTER.toLowerCase())
		.map((tx) => {
			const [start, headers] = TAIKO.decodeFunctionData('commit', tx.data)
			return { start: Number(start), numbers: [...headers].map((header: string) => Number((decodeRlp(header) as string[])[8])) }
		})

const alerted = (world: World, topic: string) => world.alerts.filter((alert) => alert.topic === topic).map((alert) => alert.message)

// The rate-limit stamps env.alert leaves name each alert's key: here, the targets it was for
const alertKeys = (world: World, kind: string) =>
	[...world.store.keys()].filter((key) => key.startsWith(`alert:${kind}:`)).map((key) => key.slice(`alert:${kind}:`.length))

const failure = async (run: Promise<unknown>): Promise<NotedError> => {
	try {
		await run
	} catch (error) {
		return error as NotedError
	}
	throw new Error('did not throw')
}

const range = (from: number, to: number) => Array.from({ length: from - to + 1 }, (_, i) => from - i)

// Ethereum blocks that hash right: the fixture renumbered and resealed
const HEADER_FIELDS = [
	'parentHash', 'sha3Uncles', 'miner', 'stateRoot', 'transactionsRoot', 'receiptsRoot', 'logsBloom', 'difficulty', 'number', 'gasLimit',
	'gasUsed', 'timestamp', 'extraData', 'mixHash', 'nonce', 'baseFeePerGas', 'withdrawalsRoot', 'blobGasUsed', 'excessBlobGas',
	'parentBeaconBlockRoot', 'requestsHash',
] as const
const QUANTITIES = new Set(['difficulty', 'number', 'gasLimit', 'gasUsed', 'timestamp', 'baseFeePerGas', 'blobGasUsed', 'excessBlobGas'])
const block = (number: number): RawBlock => {
	if (number === FIXTURE_NUMBER) return FIXTURE
	const fields: Record<string, string> = { ...FIXTURE, number: '0x' + number.toString(16) } as Record<string, string>
	const rlp = encodeRlp(HEADER_FIELDS.map((key) => (QUANTITIES.has(key) ? toBeArray(BigInt(fields[key])) : fields[key])))
	return { ...fields, hash: keccak256(rlp) }
}

// Mainnet answers every block from `block`; the numbers asked for are returned
const mainnet = (world: World): number[] => {
	const fetched: number[] = []
	world.rpc('ethereum', 'eth_getBlockByNumber', ([tag]) => {
		if (tag === 'latest') return block(world.head.ethereum ?? 1000)
		fetched.push(Number(BigInt(tag as string)))
		return block(Number(BigInt(tag as string)))
	})
	return fetched
}

const oracle = (world: World, chain: string, last: number, headerBlock: number = last) =>
	world.contract(chain, ADDRESSES.oracle, ORACLE_ABI, {
		last_confirmed_block_number: () => last,
		last_confirmed_header: () => [ZERO, ZERO, ZERO, ZERO, headerBlock, 0],
	})

const makeTaiko = (world: World, { start, minDepth = 64 }: { start: number; minDepth?: number }) => {
	world.contract('taiko', COMMITTER, TAIKO_ABI, { ANCHOR: () => ANCHOR, MIN_DEPTH: () => minDepth })
	world.contract('taiko', ANCHOR, ANCHOR_ABI, { getBlockState: () => [start, ZERO] })
}

// Every oracle current and its header submitted, except `due`, which still hold block 1
const makeCycle = (world: World, due: string[]) => {
	world.head.ethereum = HEAD
	for (const chain of Object.keys(CHAINS)) oracle(world, chain, due.includes(chain) ? 1 : HEAD - 10)
	return makeKeeper(world)
}

// The Python tests hand _initialize_contracts a config; here the shared tables change for one test
const withConfig = async (change: () => void, run: () => Promise<void>) => {
	const chains = structuredClone(CHAINS)
	const native = [...NATIVE]
	change()
	try {
		await run()
	} finally {
		for (const chain of Object.keys(CHAINS)) delete CHAINS[chain]
		Object.assign(CHAINS, chains)
		NATIVE.splice(0, NATIVE.length, ...native)
	}
}

const tracked = async (keeper: BlockhashKeeper) => Object.keys((await keeper.checkChainStatuses()).chains)

describe('islands', () => {
	for (const [name, islands] of [['LZ_ISLANDS', LZ_ISLANDS], ['CCIP_ISLANDS', CCIP_ISLANDS]] as const) {
		it(`a chain is in one island per rail (${name})`, () => {
			const chains = islands.flat()
			expect(new Set(chains).size).toBe(chains.length)
		})
	}

	it('the fallback is in no island', () => {
		expect([...LZ_ISLANDS, ...CCIP_ISLANDS].flat()).not.toContain(FALLBACK)
	})

	it('a native chain is in no island', () => {
		const islandChains = new Set([...LZ_ISLANDS, ...CCIP_ISLANDS].flat())
		expect(NATIVE.filter((chain) => islandChains.has(chain))).toEqual([])
		expect(NATIVE).not.toContain(FALLBACK)
	})

	it('every native chain has a committer wrapper', () => {
		for (const chain of NATIVE) expect(Object.keys(NATIVE_COMMITTERS)).toContain(chain)
	})

	// A hub votes on its LayerZero island and every chain votes on its CCIP island, so the two must not meet
	it('no chain can cast both votes on another', () => {
		const ccipIsland = new Map(CCIP_ISLANDS.flatMap((island, number) => island.map((chain) => [chain, number] as const)))
		for (const [hub, ...members] of LZ_ISLANDS) {
			const shared = members.filter((chain) => ccipIsland.has(hub) && ccipIsland.get(chain) === ccipIsland.get(hub))
			expect(shared, `${hub} is the LayerZero hub of ${shared} and shares a CCIP island with them`).toEqual([])
		}
	})
})

describe('BlockhashKeeper.findBroadcaster', () => {
	it('first candidate that can send is taken', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { fee: 100n })
		makeRelay(world, 'plasma', { fee: 1n }) // cheaper, but later in the island
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['etherlink'], 0)

		expect([option?.chain, option?.eids]).toEqual(['avalanche', [eid('etherlink')]])
		expect(option?.totalCost).toBe(option!.fees.reduce((a, b) => a + b, 0n) + READ_FEE)
		expect(world.callsTo('plasma', 'quote_broadcast_fees')).toHaveLength(0)
	})

	it('candidate whose relay cannot read is passed over', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { readEnabled: false })
		makeRelay(world, 'plasma')
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['etherlink'], 0)

		expect([option?.chain, option?.eids]).toEqual(['plasma', [eid('etherlink')]])
		expect(world.callsTo('avalanche', 'quote_broadcast_fees')).toHaveLength(0)
	})

	it('candidate that cannot pay is passed over', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		makeRelay(world, 'plasma')
		broke(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['etherlink'], 0)

		expect(option?.chain).toBe('plasma')
	})

	it('relay outside the candidates is never asked', async () => {
		const world = new World()
		makeRelay(world, 'base', { fee: 1n }) // before avalanche in config: a search over every relay would take it
		makeRelay(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'etherlink'], ['etherlink'], 0)

		expect(option?.chain).toBe('avalanche')
		expect(world.callsTo('base', 'read_enabled')).toHaveLength(0)
	})

	// Nobody else in the island can send to it, and the response commits on the hub
	it('a due hub requests for itself with no targets', async () => {
		const world = new World()
		makeRelay(world, 'bsc')
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['bsc', 'fraxtal'], ['bsc'], 0)

		expect(option).toEqual({ chain: 'bsc', eids: [], fees: [], totalCost: READ_FEE })
		expect(world.callsTo('bsc', 'quote_broadcast_fees')).toHaveLength(0)
		expect(world.callsTo('bsc', 'quote_read_fee').map((call) => call.args)).toEqual([[readGasLimit(0), 0n]])
		expect(readGasLimit(0)).toBe(readGasLimit(1))
	})

	// A fee rise before the read response lands would revert the whole delivery
	it('fees carry headroom over the quote', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { fee: 100n })
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma'], ['plasma'], 0)

		expect(option?.fees).toEqual([120n])
		expect(option?.totalCost).toBe(120n + READ_FEE)
	})

	it('fees are quoted with the gas one target gets', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 0)

		const [eids, gas] = world.callsTo('avalanche', 'quote_broadcast_fees')[0].args as [bigint[], bigint]
		expect([[...eids].map(Number), gas]).toEqual([[eid('plasma'), eid('etherlink')], GAS_LIMIT_PER_TARGET])
	})

	it('a request with monad quotes and sends the gas monad needs', async () => {
		const world = new World()
		makeRelay(world, 'arbitrum')
		const { keeper } = makeKeeper(world)

		await keeper.broadcastBlockHashes(['arbitrum', 'monad', 'unichain'], ['monad', 'unichain'], 123)

		expect(world.callsTo('arbitrum', 'quote_broadcast_fees')[0].args[1]).toBe(LZ_RECEIVE_GAS.monad)
		expect(requests(world, 'arbitrum')[0].gas).toBe(LZ_RECEIVE_GAS.monad)
	})

	it('a target the relay has no peer for is left out', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { fee: 100n, noPeer: ['etherlink'] })
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 0)

		expect([option?.chain, option?.eids, option?.fees]).toEqual(['avalanche', [eid('plasma')], [withBuffer(100n)]])
		expect(world.callsTo('avalanche', 'quote_read_fee').map((call) => call.args)).toEqual([[readGasLimit(1), withBuffer(100n)]])
	})

	it('a hub with no peer for any target is passed over', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'plasma')
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'plasma', 'etherlink'], ['etherlink'], 0)

		expect([option?.chain, option?.eids]).toEqual(['plasma', [eid('etherlink')]])
		expect(world.callsTo('avalanche', 'quote_read_fee')).toHaveLength(0)
	})

	it('a due hub with no peer for its target still requests for itself', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		const { keeper } = makeKeeper(world)

		const { option } = await keeper.findBroadcaster(['avalanche', 'etherlink'], ['avalanche', 'etherlink'], 0)

		expect(option).toEqual({ chain: 'avalanche', eids: [], fees: [], totalCost: READ_FEE })
	})

	// gnosis is due but has no LayerZero id, and avalanche itself is not due (Python deletes sonic's id instead)
	it('an idle hub with nothing to reach is skipped', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		expect((await keeper.findBroadcaster(['avalanche', 'gnosis'], ['gnosis'], 0)).option).toBeNull()
	})
})

// Which chains the keeper tracks, and where the fallback relay comes from. Tracked: it has a status;
// a relay: it is asked as a candidate; sent to: another chain can target it.
describe('the BlockhashKeeper constructor', () => {
	it("the fallback relay is built from the fallback chain's own block", async () => {
		const world = new World()
		makeRelay(world, 'ethereum')
		makeRelay(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		expect((await keeper.findBroadcaster(['ethereum'], ['etherlink'], 0)).option?.chain).toBe('ethereum')
		expect(await tracked(keeper)).not.toContain('ethereum') // it sends, it is never sent to
		expect((await keeper.findBroadcaster(['avalanche'], ['ethereum'], 0)).diagnostics).toContain('avalanche: no eligible target chains')
	})

	it('without that block there is no fallback relay', async () => {
		await withConfig(() => delete CHAINS.ethereum.lzEid, async () => {
			const world = new World()
			makeRelay(world, 'ethereum')
			makeRelay(world, 'avalanche', { readEnabled: false })
			const { keeper } = makeKeeper(world)

			expect((await keeper.findBroadcaster(['ethereum'], ['etherlink'], 0)).option).toBeNull()
			expect(await keeper.broadcastBlockHashes(['avalanche'], ['etherlink'], 0)).toBe(false)
			expect(world.callsTo('ethereum', 'read_enabled')).toHaveLength(0)
		})
	})

	// The Python test also checks fantom gets no web3, so the Chainlink side builds no relay; the
	// port's Chainlink side takes its relays from config, not from this keeper
	it('a chain in no island is not tracked', async () => {
		const fantom = { name: 'fantom', chainId: 250, rpc: 'https://rpc.test/fantom', symbol: 'FTM', coingeckoId: null, broadcastFrequency: 604800, lzEid: 30112 }
		await withConfig(() => (CHAINS.fantom = fantom), async () => {
			const world = new World()
			makeRelay(world, 'fantom')
			makeRelay(world, 'sonic')
			makeRelay(world, 'avalanche')
			const { keeper } = makeKeeper(world)

			const chains = await tracked(keeper)
			expect(chains).toContain('sonic')
			expect(chains).not.toContain('fantom')
			expect((await keeper.findBroadcaster(['fantom', 'sonic'], ['arbitrum'], 0)).option?.chain).toBe('sonic')
			expect(world.callsTo('fantom', 'read_enabled')).toHaveLength(0)
			expect((await keeper.findBroadcaster(['avalanche'], ['fantom'], 0)).option).toBeNull()
		})
	})

	it('a native chain is tracked through its committer and gets no relay', async () => {
		await withConfig(() => (CHAINS.taiko.lzEid = 30290), async () => {
			const world = new World()
			makeRelay(world, 'taiko')
			makeRelay(world, 'avalanche')
			makeTaiko(world, { start: 1000 })
			oracle(world, 'taiko', 2000) // past anything it could commit: only the committer is read
			const { keeper } = makeKeeper(world)

			expect(await keeper.commitNativeBlock('taiko', 900)).toBe(false)
			expect(world.callsTo('taiko', 'MIN_DEPTH').map((call) => call.to)).toEqual([COMMITTER.toLowerCase()])
			expect(await tracked(keeper)).toContain('taiko')
			expect((await keeper.findBroadcaster(['taiko'], ['etherlink'], 0)).option).toBeNull()
			expect(world.callsTo('taiko', 'read_enabled')).toHaveLength(0)
			expect((await keeper.findBroadcaster(['avalanche'], ['taiko'], 0)).option).toBeNull()
		})
	})

	it('a native chain without a committer is not tracked', async () => {
		await withConfig(() => {
			delete CHAINS.taiko.nativeCommitter
			CHAINS.taiko.lzEid = 30290
		}, async () => {
			const world = new World()
			makeRelay(world, 'taiko')
			const { keeper } = makeKeeper(world)

			expect(await tracked(keeper)).not.toContain('taiko')
			expect(await keeper.commitNativeBlock('taiko', 900).catch((error) => error.message)).toBe('taiko: no native committer')
			await keeper.findBroadcaster(['taiko'], ['etherlink'], 0)
			expect(world.callsTo('taiko', 'read_enabled')).toHaveLength(0)
		})
	})

	it('a committer on a chain outside the native table is ignored', async () => {
		await withConfig(() => (CHAINS.sonic.nativeCommitter = '0x' + 'c0'.repeat(20)), async () => {
			const world = new World()
			makeRelay(world, 'sonic')
			const { keeper } = makeKeeper(world)

			expect(await keeper.commitNativeBlock('sonic', 900).catch((error) => error.message)).toBe('sonic: no native committer')
			expect((await keeper.findBroadcaster(['sonic'], ['arbitrum'], 0)).option?.chain).toBe('sonic')
		})
	})

	// gnosis: in a CCIP island only, its config carries no lzEid
	it('a chain without layerzero is tracked but has no relay', async () => {
		const world = new World()
		makeRelay(world, 'gnosis')
		makeRelay(world, 'avalanche')
		const { keeper } = makeKeeper(world)

		expect(await tracked(keeper)).toContain('gnosis')
		expect((await keeper.findBroadcaster(['gnosis'], ['etherlink'], 0)).option).toBeNull()
		expect(world.callsTo('gnosis', 'read_enabled')).toHaveLength(0)
		expect((await keeper.findBroadcaster(['avalanche'], ['gnosis'], 0)).option).toBeNull()
	})
})

describe('BlockhashKeeper.runOnce', () => {
	const headersChecked = (world: World) => world.store.get('blockhash:last_header_check') === world.now

	// These are about the cycle around the islands, with every hub requesting in one transaction
	const twoSteps = [...READ_THEN_BROADCAST]
	beforeEach(() => void READ_THEN_BROADCAST.splice(0))
	afterEach(() => void READ_THEN_BROADCAST.splice(0, READ_THEN_BROADCAST.length, ...twoSteps))

	it('each island broadcasts to its own due chains', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['fraxtal', 'etherlink', 'plasma'])
		makeRelay(world, 'avalanche')
		makeRelay(world, 'bsc')

		await keeper.runOnce()

		expect(requests(world, 'avalanche').map((r) => [r.eids, r.blockNumber])).toEqual([[[eid('plasma'), eid('etherlink')], PINNED]])
		expect(requests(world, 'bsc').map((r) => [r.eids, r.blockNumber])).toEqual([[[eid('fraxtal')], PINNED]])
		expect(world.sent).toHaveLength(2)
	})

	it('an island with nothing due is left alone', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['fraxtal'])
		makeRelay(world, 'avalanche')
		makeRelay(world, 'bsc')

		await keeper.runOnce()

		expect(world.callsTo('avalanche', 'read_enabled')).toHaveLength(0)
		expect(requests(world, 'bsc').map((r) => r.eids)).toEqual([[eid('fraxtal')]])
	})

	it('a due chain in no layerzero island is left to cre', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['gnosis', 'fraxtal'])
		makeRelay(world, 'bsc')

		await keeper.runOnce()

		expect(world.sent).toHaveLength(1)
		expect(requests(world, 'bsc').map((r) => r.eids)).toEqual([[eid('fraxtal')]])
		expect(cre.calls).toEqual([[['fraxtal', 'gnosis'], PINNED]]) // due chains in config order
	})

	it('a failed island stops neither the next one nor cre nor the header check', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['etherlink', 'fraxtal'])
		makeRelay(world, 'avalanche')
		world.failSend.avalanche = 'nonce too low'
		// Every send failure in the port is noted with its chain, so the noteless one is thrown by hand
		const islands: string[] = []
		const broadcast = keeper.broadcastBlockHashes.bind(keeper)
		keeper.broadcastBlockHashes = async (candidates, ...rest) => {
			islands.push(candidates[0])
			if (candidates[0] === 'bsc') throw new TypeError('no note on this one')
			return broadcast(candidates, ...rest)
		}

		const error = await failure(keeper.runOnce())

		expect(islands.sort()).toEqual(['avalanche', 'bsc'])
		expect(cre.calls).toHaveLength(1)
		expect(headersChecked(world)).toBe(true)
		// The summary line is Python's str(error); the port puts the notes in the message as well
		expect(error.message.split('\n')[0]).toBe('2 blockhash send(s) failed')
		expect(error.notes).toEqual(['Chain: avalanche; Error: nonce too low', 'TypeError: no note on this one'])
		for (const note of error.notes!) expect(error.message).toContain(note)
	})

	it('a due native chain commits for itself with the pinned block', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['taiko', 'fraxtal'])
		makeTaiko(world, { start: HEAD, minDepth: 10 }) // deep enough well above the pinned block: only the pin decides
		mainnet(world)
		makeRelay(world, 'bsc')

		await keeper.runOnce()

		const [commit] = commits(world)
		expect(commit.start - commit.numbers.length).toBe(PINNED)
		expect(commits(world)).toHaveLength(1)
		expect(requests(world, 'bsc').map((r) => r.eids)).toEqual([[eid('fraxtal')]])
	})

	it('a native chain that is not due is left alone', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['fraxtal'])
		makeTaiko(world, { start: HEAD })
		makeRelay(world, 'bsc')

		await keeper.runOnce()

		expect(world.callsTo('taiko', 'MIN_DEPTH')).toHaveLength(0)
		expect(commits(world)).toHaveLength(0)
	})

	// Without a committer the port does not track taiko at all, so it never comes up due
	it('a due native chain without a committer is left alone', async () => {
		await withConfig(() => delete CHAINS.taiko.nativeCommitter, async () => {
			const world = new World()
			const { keeper } = makeCycle(world, ['taiko'])
			makeTaiko(world, { start: HEAD })

			await keeper.runOnce()

			expect(world.callsTo('taiko', 'MIN_DEPTH')).toHaveLength(0)
			expect(world.sent.filter((tx) => tx.chain === 'taiko')).toHaveLength(0)
		})
	})

	it('a failed native commit stops neither the islands nor cre nor the header check', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['taiko', 'fraxtal'])
		makeTaiko(world, { start: HEAD, minDepth: 10 })
		mainnet(world)
		makeRelay(world, 'bsc')
		world.failSend.taiko = 'out of gas'

		const error = await failure(keeper.runOnce())

		expect(requests(world, 'bsc')).toHaveLength(1)
		expect(cre.calls).toHaveLength(1)
		expect(headersChecked(world)).toBe(true)
		expect(error.message.split('\n')[0]).toBe('1 blockhash send(s) failed')
		expect(error.notes).toEqual(['Chain: taiko; Error: out of gas'])
	})

	// The cache is private in the port: a block a first cycle fetched is fetched again by the next
	it('each cycle starts with an empty block cache', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, [])
		oracle(world, 'fraxtal', HEAD - 10, 0) // its header is missing: each header check fetches the block
		const fetched = mainnet(world)

		await keeper.runOnce()
		world.now += HEADER_CHECK_INTERVAL
		await keeper.runOnce()

		expect(fetched.filter((number) => number === HEAD - 10)).toHaveLength(2)
		expect(world.sent.filter((tx) => tx.to === ADDRESSES.headerVerifier.toLowerCase())).toHaveLength(2)
	})

})

// Which block a native chain commits, and the headers that prove it
describe('BlockhashKeeper.commitNativeBlock', () => {
	const START = FIXTURE_NUMBER // the chain's latest Ethereum block
	const MIN_DEPTH = 64

	const makeNative = (last = 0) => {
		const world = new World()
		makeTaiko(world, { start: START, minDepth: MIN_DEPTH })
		oracle(world, 'taiko', last)
		const fetched = mainnet(world)
		return { world, fetched, ...makeKeeper(world) }
	}

	it("the pinned block is committed when the chain's record is far enough past it", async () => {
		const { world, keeper } = makeNative()

		expect(await keeper.commitNativeBlock('taiko', START - 70)).toBe(true)

		expect(commits(world)).toEqual([{ start: START, numbers: range(START, START - 69) }])
		expect(world.sent).toHaveLength(1)
	})

	it('a pinned block too close gives way to the newest deep enough one', async () => {
		const { world, keeper } = makeNative()

		await keeper.commitNativeBlock('taiko', START - 10)

		expect(commits(world)).toEqual([{ start: START, numbers: range(START, START - MIN_DEPTH + 1) }])
	})

	it('a pinned block exactly deep enough is committed', async () => {
		const { world, keeper } = makeNative()

		await keeper.commitNativeBlock('taiko', START - MIN_DEPTH)

		expect(commits(world)[0].numbers).toHaveLength(MIN_DEPTH)
	})

	// A round's block ages while the round is open; the chain is its oracle's only committer
	it("a pinned block out of one commit's reach gives way to the newest deep enough one", async () => {
		const { world, keeper } = makeNative()

		expect(await keeper.commitNativeBlock('taiko', START - MAX_HEADERS - 1)).toBe(true)

		expect(commits(world)[0].numbers).toHaveLength(MIN_DEPTH)
	})

	// The header alone is a twentieth of a full block's bytes; not every node has the call
	it('headers are asked for alone where the node offers that, and full blocks are not fetched', async () => {
		const { world, fetched, keeper } = makeNative()
		const headers: number[] = []
		world.rpc('ethereum', 'eth_getHeaderByNumber', ([tag]) => {
			headers.push(Number(BigInt(tag as string)))
			const { transactions: _transactions, ...header } = { transactions: [], ...block(Number(BigInt(tag as string))) }
			return header
		})

		expect(await keeper.commitNativeBlock('taiko', START - 70)).toBe(true)

		expect(headers.sort()).toEqual(commits(world)[0].numbers.sort())
		expect(fetched).toHaveLength(0)
	})

	it('a node without the header call is asked for full blocks, and for the header only once', async () => {
		const { world, fetched, keeper } = makeNative()
		let asked = 0
		world.rpc('ethereum', 'eth_getHeaderByNumber', () => {
			asked++
			throw new Error('the method eth_getHeaderByNumber does not exist')
		})

		expect(await keeper.commitNativeBlock('taiko', START - 70)).toBe(true)

		expect(fetched.sort()).toEqual(commits(world)[0].numbers.sort())
		expect(asked).toBeLessThanOrEqual(16) // the first fetches go out side by side; none after they fail
	})

	it('a node answering with another block is refused and nothing is sent', async () => {
		const { world, keeper } = makeNative()
		world.rpc('ethereum', 'eth_getHeaderByNumber', ([tag]) => block(Number(BigInt(tag as string)) + 1))

		expect((await failure(keeper.commitNativeBlock('taiko', START - 70))).message).toContain('the node answered for block')

		expect(world.sent).toHaveLength(0)
	})

	it('a header that does not hash to its block is refused and nothing is sent', async () => {
		const { world, keeper } = makeNative()
		world.rpc('ethereum', 'eth_getHeaderByNumber', ([tag]) => ({ ...block(Number(BigInt(tag as string))), stateRoot: '0x' + '22'.repeat(32) }))

		expect((await failure(keeper.commitNativeBlock('taiko', START - 70))).message).toContain('does not hash to')

		expect(world.sent).toHaveLength(0)
	})

	it('a depth no commit can carry is refused before anything is fetched', async () => {
		const world = new World()
		makeTaiko(world, { start: START, minDepth: MAX_HEADERS + 1 })
		oracle(world, 'taiko', 1)
		const fetched = mainnet(world)
		const { keeper } = makeKeeper(world)

		expect((await failure(keeper.commitNativeBlock('taiko', START - 70))).message).toContain(`over ${MAX_HEADERS}`)

		expect(fetched).toHaveLength(0)
		expect(world.sent).toHaveLength(0)
	})

	it('the longest walk one commit carries goes out', async () => {
		const { world, keeper } = makeNative()

		await keeper.commitNativeBlock('taiko', START - MAX_HEADERS)

		expect(commits(world)[0].numbers).toHaveLength(MAX_HEADERS)
	})

	for (const heldPastTarget of [0, 6]) {
		it(`a record not past what the oracle holds sends nothing (${heldPastTarget} past)`, async () => {
			const { world, fetched, keeper } = makeNative(START - 70 + heldPastTarget)

			expect(await keeper.commitNativeBlock('taiko', START - 70)).toBe(false)

			expect(world.sent).toHaveLength(0)
			expect(fetched).toHaveLength(0)
		})
	}

	it("a failed read of the chain's record names the chain", async () => {
		const { world, keeper } = makeNative()
		world.contract('taiko', ANCHOR, ANCHOR_ABI, { getBlockState: () => { throw new Error('rpc down') } })

		expect((await failure(keeper.commitNativeBlock('taiko', START - 70))).notes).toEqual(['Chain: taiko'])
	})

	it('a failed send names the chain', async () => {
		const { world, keeper } = makeNative()
		world.failSend.taiko = 'nonce too low'

		expect((await failure(keeper.commitNativeBlock('taiko', START - 70))).notes).toEqual(['Chain: taiko'])
	})
})

describe('BlockhashKeeper.broadcastBlockHashes', () => {
	it('the request goes out from inside the island', async () => {
		const world = new World()
		makeRelay(world, 'base', { fee: 1n }) // before avalanche in config: a search over every relay would take it
		makeRelay(world, 'avalanche', { fee: 100n })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(true)

		expect(world.callsTo('base', 'read_enabled')).toHaveLength(0)
		expect(requests(world, 'base')).toHaveLength(0)
		const fee = withBuffer(100n)
		expect(requests(world, 'avalanche')).toEqual([
			{ eids: [eid('etherlink')], fees: [fee], gas: GAS_LIMIT_PER_TARGET, readGas: readGasLimit(1), blockNumber: 123, value: fee + READ_FEE },
		])
	})

	it('the fallback sends when no chain of the island can', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { readEnabled: false })
		makeRelay(world, 'ethereum', { fee: 100n })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(true)

		const fee = withBuffer(100n)
		expect(requests(world, 'ethereum')).toEqual([
			{ eids: [eid('etherlink')], fees: [fee], gas: GAS_LIMIT_PER_TARGET, readGas: readGasLimit(1), blockNumber: 123, value: fee + READ_FEE },
		])
		expect(requests(world, 'avalanche')).toHaveLength(0)
		expect(alertKeys(world, 'fallback_used')).toEqual(['etherlink'])
		const [message] = alerted(world, FALLBACK_USED)
		expect(message).toStartWith('ethereum sent to etherlink:')
		expect(message).toContain('avalanche: relay not enabled')
	})

	it('the fallback is asked when the hub has no peer for the due chain', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum', { fee: 100n })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(true)

		expect(requests(world, 'avalanche')).toHaveLength(0)
		expect(requests(world, 'ethereum')).toHaveLength(1)
	})

	it('the fallback is not asked while the island can send', async () => {
		const world = new World()
		makeRelay(world, 'ethereum', { fee: 1n }) // cheaper, but an island sends for itself whenever it can
		makeRelay(world, 'avalanche', { fee: 100n })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(true)

		expect(world.callsTo('ethereum', 'read_enabled')).toHaveLength(0)
		expect(requests(world, 'ethereum')).toHaveLength(0)
		expect(alerted(world, FALLBACK_USED)).toHaveLength(0)
	})

	// The diagnostics Python kept on the keeper are what the alert says
	it('nothing goes out when neither the island nor the fallback can send', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { readEnabled: false })
		makeRelay(world, 'ethereum')
		broke(world, 'ethereum')
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(false)

		expect(world.sent).toHaveLength(0)
		expect(alertKeys(world, 'no_viable_broadcaster')).toEqual(['etherlink'])
		const [message] = alerted(world, SKIPPED)
		expect(message).toContain('avalanche: relay not enabled')
		expect(message).toContain(`${FALLBACK}: insufficient balance`)
	})

	it('a due chain the hub has no peer for goes out from the fallback', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { fee: 100n, noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum', { fee: 100n })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 123)).toBe(true)

		expect(requests(world, 'avalanche').map((r) => r.eids)).toEqual([[eid('plasma')]])
		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('etherlink')]])
		expect(alertKeys(world, 'fallback_used')).toEqual(['etherlink'])
		expect(alerted(world, FALLBACK_USED)).toEqual(['ethereum sent to etherlink: no chain of their island could (avalanche: no peer for etherlink)'])
	})

	it('a due hub with no peer for its member refreshes itself and the fallback sends to the member', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum')
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['avalanche', 'etherlink'], 123)).toBe(true)

		expect(requests(world, 'avalanche').map((r) => r.eids)).toEqual([[]])
		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('etherlink')]])
	})

	it('the fallback alert names only the chains the fallback reached', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { readEnabled: false })
		makeRelay(world, 'ethereum', { fee: 100n, noPeer: ['etherlink'] })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 123)).toBe(true)

		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('plasma')]])
		expect(alertKeys(world, 'fallback_used')).toEqual(['plasma'])
		expect(world.callsTo('ethereum', 'quote_broadcast_fees')).toHaveLength(1)
		expect(alertKeys(world, 'no_viable_broadcaster')).toEqual(['etherlink']) // the fallback is not asked twice
		expect(alerted(world, SKIPPED)).toHaveLength(1)
	})

	it('a chain neither the hub nor the fallback has a peer for is quoted once and reported', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum', { noPeer: ['etherlink'] })
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 123)).toBe(true)

		expect(world.callsTo('ethereum', 'quote_broadcast_fees')).toHaveLength(1)
		expect(requests(world, 'ethereum')).toHaveLength(0)
		expect(alertKeys(world, 'no_viable_broadcaster')).toEqual(['etherlink'])
		expect(alerted(world, SKIPPED)).toHaveLength(1)
	})

	it('without a fallback relay a chain the hub has no peer for is reported', async () => {
		await withConfig(() => delete CHAINS.ethereum.lzEid, async () => {
			const world = new World()
			makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
			const { keeper } = makeKeeper(world)

			expect(await keeper.broadcastBlockHashes(['avalanche', 'plasma', 'etherlink'], ['plasma', 'etherlink'], 123)).toBe(true)

			expect(alertKeys(world, 'no_viable_broadcaster')).toEqual(['etherlink'])
			const [message] = alerted(world, SKIPPED)
			expect(message).toContain('avalanche: no peer for etherlink')
		})
	})

	it('without a fallback relay an island that cannot send is skipped', async () => {
		await withConfig(() => delete CHAINS.ethereum.lzEid, async () => {
			const world = new World()
			makeRelay(world, 'avalanche', { readEnabled: false })
			const { keeper } = makeKeeper(world)

			expect(await keeper.broadcastBlockHashes(['avalanche', 'etherlink'], ['etherlink'], 123)).toBe(false)

			expect(alertKeys(world, 'no_viable_broadcaster')).toEqual(['etherlink'])
			expect(alerted(world, SKIPPED)).toHaveLength(1)
		})
	})

	it('a lone due hub sends a request with no targets', async () => {
		const world = new World()
		makeRelay(world, 'bsc')
		const { keeper } = makeKeeper(world)

		expect(await keeper.broadcastBlockHashes(['bsc', 'fraxtal'], ['bsc'], 123)).toBe(true)

		expect(requests(world, 'bsc')).toEqual([
			{ eids: [], fees: [], gas: GAS_LIMIT_PER_TARGET, readGas: readGasLimit(0), blockNumber: 123, value: READ_FEE },
		])
		expect(readGasLimit(0)).toBeGreaterThan(0n)
	})
})

// What the keeper keeps of a round between runs
const roundOf = (world: World) => world.store.get('blockhash:round') as Round | undefined
const openRound = (world: World, round: Partial<Round>) =>
	world.store.set('blockhash:round', { block: PINNED, at: world.now - 1200, due: [], dueAt: world.now - 1200, sent: {}, ...round })

// One block for everything a round sends, over as many runs and actions as it takes
describe('rounds', () => {
	const again = (world: World) => new BlockhashKeeper(world.env(), makeCre())

	it('the first run with chains due pins a block and keeps what it sent', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')

		await keeper.runOnce()

		expect(roundOf(world)).toEqual({
			block: PINNED, at: world.now, due: ['monad'], dueAt: world.now,
			sent: { arbitrum: { lz: world.now }, monad: { lz: world.now, cre: world.now } },
		})
	})

	it('no round is opened while nothing is due', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, [])

		await keeper.runOnce()

		expect(roundOf(world)).toBeUndefined()
	})

	it('a later run of the round sends nothing twice, though the chain is still due', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runOnce()
		world.now += 1200
		world.head.ethereum = HEAD + 100

		await keeper.runOnce()

		expect(requests(world, 'arbitrum')).toHaveLength(1)
		expect(cre.calls).toHaveLength(1)
	})

	it('a chain that comes due during the round is sent the round\'s block on both rails', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runOnce()
		world.now += 1200
		world.head.ethereum = HEAD + 100
		oracle(world, 'sonic', 1)

		await keeper.runOnce()

		expect(requests(world, 'arbitrum').map((r) => [r.eids, r.blockNumber])).toEqual([[[eid('monad')], PINNED], [[eid('sonic')], PINNED]])
		expect(cre.calls).toEqual([[['monad'], PINNED], [['sonic'], PINNED]])
	})

	it('a round stays open ROUND_LIFE past its last send: a hub that read late still sends that block on', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runOnce()
		world.now += 2400 // 40 minutes in, sonic comes due and is sent to
		oracle(world, 'sonic', 1)
		await keeper.runOnce()
		world.now += 1800 // 70 minutes after the round opened, 30 after its last send
		world.head.ethereum = HEAD + 350
		oracle(world, 'ink', 1)

		await keeper.runOnce()

		expect(requests(world, 'arbitrum').map((r) => r.blockNumber)).toEqual([PINNED, PINNED, PINNED])
	})

	it('no round outlives ROUND_MAX, however lately it sent', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		openRound(world, { at: world.now - ROUND_MAX - 1, sent: { sonic: { lz: world.now - 60 } } })
		makeRelay(world, 'arbitrum')

		await keeper.runOnce()

		expect(roundOf(world)?.at).toBe(world.now)
	})

	it('past ROUND_LIFE a new block is pinned and what is still due goes out again', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runOnce()
		world.now += ROUND_LIFE + 1
		world.head.ethereum = HEAD + 300

		await keeper.runOnce()

		expect(requests(world, 'arbitrum').map((r) => r.blockNumber)).toEqual([PINNED, PINNED + 300])
		expect(cre.calls.map(([, blockNumber]) => blockNumber)).toEqual([PINNED, PINNED + 300])
		expect(roundOf(world)?.block).toBe(PINNED + 300)
	})

	it('a chain the Chainlink trigger did not carry stays owed and goes out with the next run', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad', 'sonic'])
		makeRelay(world, 'arbitrum')
		Object.assign(cre, { covered: ['monad'] })
		await keeper.runOnce()
		expect(roundOf(world)?.sent.sonic).toEqual({ lz: world.now })
		world.now += 1200

		await keeper.runOnce()

		expect(cre.calls).toEqual([[['monad', 'sonic'], PINNED], [['sonic'], PINNED]])
	})

	it('a Chainlink trigger with no vote on chain after CRE_RETRY_AFTER goes out again, with the same block', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad', 'sonic'])
		makeRelay(world, 'arbitrum')
		const votes: Record<string, string> = { monad: '0x' + '11'.repeat(32), sonic: ZERO }
		for (const chain of ['monad', 'sonic']) {
			world.contract(chain, ADDRESSES.oracle, [...ORACLE_ABI, 'function get_block_hash(uint256) view returns (bytes32)', 'function committer_votes(address, uint256) view returns (bytes32)'], {
				last_confirmed_block_number: () => 1, get_block_hash: () => ZERO, committer_votes: () => votes[chain],
			})
		}
		await keeper.runOnce()
		world.now += CRE_RETRY_AFTER - 60
		await keeper.runOnce()
		expect(cre.calls).toHaveLength(1) // too early to tell: CCIP may still be on its way
		world.now += 120

		await keeper.runOnce()

		expect(cre.calls).toEqual([[['monad', 'sonic'], PINNED], [['sonic'], PINNED]])
	})

	it('a dry run keeps nothing as sent', async () => {
		const world = new World()
		makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')

		await new BlockhashKeeper(world.env({ dryRun: true }), makeCre()).runOnce()

		expect(roundOf(world)?.sent).toEqual({})
	})

	it('the parts share the round: the Chainlink part triggers the block the LayerZero part pinned, without reading the oracles again', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runLz()
		const reads = world.callsTo('monad', 'last_confirmed_block_number').length
		world.now += 180
		world.head.ethereum = HEAD + 15 // a part pinning for itself would name another block
		const cre = makeCre()

		await new BlockhashKeeper(world.env(), cre).runCre()

		expect(cre.calls).toEqual([[['monad'], PINNED]])
		expect(world.callsTo('monad', 'last_confirmed_block_number')).toHaveLength(reads)
		expect(roundOf(world)?.sent.monad).toEqual({ lz: world.now - 180, cre: world.now })
	})

	it('the LayerZero part alone sends no trigger, commits nothing natively and checks no headers', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad', 'taiko'])
		makeRelay(world, 'arbitrum')
		makeTaiko(world, { start: HEAD, minDepth: 10 })

		await keeper.runLz()

		expect(requests(world, 'arbitrum')).toHaveLength(1)
		expect(cre.calls).toHaveLength(0)
		expect(commits(world)).toHaveLength(0)
		expect(world.store.has('blockhash:last_header_check')).toBe(false)
	})

	it('a part that finds no round opens one itself', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad'])

		await keeper.runCre()

		expect(cre.calls).toEqual([[['monad'], PINNED]])
		expect(roundOf(world)?.block).toBe(PINNED)
	})

	it('a part that finds an old list of due chains reads the oracles itself', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')
		await keeper.runLz()
		world.now += DUE_FRESH + 1
		oracle(world, 'sonic', 1)
		const cre = makeCre()

		await new BlockhashKeeper(world.env(), cre).runCre()

		expect(cre.calls).toEqual([[['monad', 'sonic'], PINNED]])
	})

	it('the native part commits the round\'s block once', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['taiko'])
		makeTaiko(world, { start: HEAD, minDepth: 10 })
		mainnet(world)
		await keeper.runLz()

		await again(world).runNative()
		await again(world).runNative()

		const [commit] = commits(world)
		expect(commit.start - commit.numbers.length).toBe(PINNED)
		expect(commits(world)).toHaveLength(1)
	})

	it('the header part only submits headers', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['monad'])
		oracle(world, 'fraxtal', HEAD - 10, 0) // its header is missing
		mainnet(world)

		await keeper.runHeaders()

		expect(world.sent.map((tx) => tx.to)).toEqual([ADDRESSES.headerVerifier.toLowerCase()])
		expect(cre.calls).toHaveLength(0)
		expect(roundOf(world)).toBeUndefined()
	})
})

// Hubs of READ_THEN_BROADCAST: the hub reads the round's block for itself, its members get it a run later
describe('read, then broadcast', () => {
	const HELD = HEAD - 10 // what a hub that is not due holds in makeCycle
	// The round the hub's read belongs to: its block is the one the hub now holds
	const afterTheRead = (world: World, block = HELD) => openRound(world, { block, sent: { avalanche: { lz: world.now - 1200 } } })

	it('the list names hubs', () => {
		expect(READ_THEN_BROADCAST).toEqual(['avalanche', 'bsc'])
		for (const hub of READ_THEN_BROADCAST) expect(LZ_ISLANDS.map((island) => island[0])).toContain(hub)
	})

	it('a hub that does not hold the round\'s block reads it for itself and sends nothing on', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['avalanche', 'etherlink', 'plasma'])
		makeRelay(world, 'avalanche')

		await keeper.runOnce()

		expect(requests(world, 'avalanche')).toEqual([
			{ eids: [], fees: [], gas: GAS_LIMIT_PER_TARGET, readGas: readGasLimit(0), blockNumber: PINNED, value: READ_FEE },
		])
		expect(broadcasts(world, 'avalanche')).toHaveLength(0)
		expect(roundOf(world)?.sent.avalanche?.lz).toBe(world.now)
		expect(roundOf(world)?.sent.etherlink?.lz).toBeUndefined()
	})

	it('a hub reading for its members is due on the Chainlink rail too: its relay sends on only a confirmed block', async () => {
		const world = new World()
		const { keeper, cre } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche')

		await keeper.runOnce()

		expect(requests(world, 'avalanche').map((r) => r.eids)).toEqual([[]])
		expect(cre.calls).toEqual([[['etherlink', 'avalanche'], PINNED]])
	})

	it('once the hub holds the round\'s block its due members get it, for the fees as quoted', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink', 'plasma'])
		makeRelay(world, 'avalanche', { fee: 100n })
		afterTheRead(world)

		await keeper.runOnce()

		const fee = withBuffer(100n)
		expect(broadcasts(world, 'avalanche')).toEqual([
			{ blockNumber: HELD, eids: [eid('plasma'), eid('etherlink')], fees: [fee, fee], gas: GAS_LIMIT_PER_TARGET, value: 2n * fee },
		])
		expect(requests(world, 'avalanche')).toHaveLength(0)
		expect(world.callsTo('avalanche', 'quote_read_fee')).toHaveLength(0)
		expect(roundOf(world)?.sent.plasma?.lz).toBe(world.now)
	})

	it('while the hub\'s read is on its way its members wait, and the hub does not read twice', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche')
		afterTheRead(world, HELD + 5) // the hub still holds an older block

		await keeper.runOnce()

		expect(world.sent.filter((tx) => tx.chain === 'avalanche')).toHaveLength(0)
	})

	it('a block the relay will not send on yet leaves the members waiting', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche')
		afterTheRead(world)
		world.gasEstimate = (_chain, tx) => {
			if (tx.data.startsWith(BROADCAST)) throw new Revert('Unknown source')
			return 0n
		}

		await keeper.runOnce()

		expect(world.sent.filter((tx) => tx.chain === 'avalanche')).toHaveLength(0)
	})

	it('a member the hub has no peer for goes out from the fallback, with the same block', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink', 'plasma'])
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum')
		afterTheRead(world)

		await keeper.runOnce()

		expect(broadcasts(world, 'avalanche').map((b) => b.eids)).toEqual([[eid('plasma')]])
		expect(requests(world, 'ethereum').map((r) => [r.eids, r.blockNumber])).toEqual([[[eid('etherlink')], HELD]])
		expect(alertKeys(world, 'fallback_used')).toEqual(['etherlink'])
	})

	it('a hub with no peer for any due member sends nothing and leaves them to the fallback', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche', { noPeer: ['etherlink'] })
		makeRelay(world, 'ethereum')
		afterTheRead(world)

		await keeper.runOnce()

		expect(world.sent.filter((tx) => tx.chain === 'avalanche')).toHaveLength(0)
		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('etherlink')]])
	})

	it('a hub short of the fees leaves its members to the fallback', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche')
		makeRelay(world, 'ethereum')
		broke(world, 'avalanche')
		afterTheRead(world)

		await keeper.runOnce()

		expect(world.sent.filter((tx) => tx.chain === 'avalanche')).toHaveLength(0)
		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('etherlink')]])
		expect(alertKeys(world, 'fallback_used')).toEqual(['etherlink'])
	})

	it('a hub that cannot read hands the whole island to the fallback in one transaction', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['avalanche', 'etherlink'])
		makeRelay(world, 'avalanche', { readEnabled: false })
		makeRelay(world, 'ethereum')

		await keeper.runOnce()

		expect(world.sent.filter((tx) => tx.chain === 'avalanche')).toHaveLength(0)
		expect(requests(world, 'ethereum').map((r) => r.eids)).toEqual([[eid('avalanche'), eid('etherlink')]])
	})

	it('a failed send on is noted with its chain', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['etherlink'])
		makeRelay(world, 'avalanche')
		world.failSend.avalanche = 'nonce too low'
		afterTheRead(world)

		const error = await failure(keeper.runOnce())

		expect(error.notes).toEqual(['Chain: avalanche; Error: nonce too low'])
	})

	it('a hub outside the list still requests in one transaction', async () => {
		const world = new World()
		const { keeper } = makeCycle(world, ['monad'])
		makeRelay(world, 'arbitrum')

		await keeper.runOnce()

		expect(requests(world, 'arbitrum').map((r) => r.eids)).toEqual([[eid('monad')]])
		expect(broadcasts(world, 'arbitrum')).toHaveLength(0)
	})
})

// test_blockhash_keeper.py: when an oracle is due, and when it alerts for being behind
const FREQUENCY_BLOCKS = DEFAULT_BROADCAST_FREQUENCY / BLOCK_TIME
const reading = (lastBlock: number): ChainStatus => ({ lastBlock, blocksBehind: HEAD - lastBlock, delaySeconds: (HEAD - lastBlock) * BLOCK_TIME })

describe('dueChains', () => {
	// It has confirmed nothing, so its last block reads 0: the keeper must send it a first hash
	it('a fresh oracle is due', () => {
		expect(dueChains({ fraxtal: reading(0) }, HEAD, {})).toEqual(['fraxtal'])
	})

	it('a chain with no reading is skipped', () => {
		expect(dueChains({ fraxtal: {} as ChainStatus, celo: { error: 'rpc down' } }, HEAD, {})).toEqual([])
	})

	it('an oracle older than its frequency is due and a newer one is not', () => {
		const statuses = { fraxtal: reading(HEAD - FREQUENCY_BLOCKS), celo: reading(HEAD - FREQUENCY_BLOCKS + 1) }

		expect(dueChains(statuses, HEAD, {})).toEqual(['fraxtal'])
	})
})

// The port keeps what Python held on the keeper in env.store: every check here is a new keeper, as every run is
describe('behind alerts', () => {
	const NEVER = 'Oracle never confirmed a block'
	const STALE = 'Oracle confirmation stalled'

	const check = (world: World) => new BlockhashKeeper(world.env(), makeCre()).checkChainStatuses()
	const makeOracles = (lastBlocks: Record<string, number>) => {
		const world = new World()
		world.head.ethereum = HEAD
		for (const [chain, last] of Object.entries(lastBlocks)) oracle(world, chain, last)
		return world
	}

	it('a fresh oracle reports block zero and does not alert at first sight', async () => {
		const world = makeOracles({ fraxtal: 0 })

		const statuses = await check(world)

		expect((statuses.chains.fraxtal as { lastBlock: number }).lastBlock).toBe(0)
		expect(alerted(world, NEVER)).toHaveLength(0)
		expect(alerted(world, STALE)).toHaveLength(0)
	})

	it('a fresh oracle alerts once it had time for a first hash', async () => {
		const world = makeOracles({ fraxtal: 0 })
		const start = world.now
		await check(world)

		world.now = start + FRESH_ORACLE_GRACE - 1
		await check(world)
		expect(alerted(world, NEVER)).toHaveLength(0)

		world.now = start + FRESH_ORACLE_GRACE
		await check(world)
		expect(alertKeys(world, 'oracle_never_confirmed')).toEqual(['fraxtal'])
		const messages = alerted(world, NEVER)
		expect(messages).toHaveLength(1)
		expect(messages[0]).toStartWith(`fraxtal: no block confirmed ${(FRESH_ORACLE_GRACE / 3600).toFixed(1)}h after`)
		expect(alerted(world, STALE)).toHaveLength(0)
	})

	it('the wait starts again after a first confirmation', async () => {
		const world = makeOracles({ fraxtal: 0 })
		await check(world)
		expect(world.store.get('blockhash:fresh_since')).toEqual({ fraxtal: world.now })

		oracle(world, 'fraxtal', HEAD - 70)
		world.now += FRESH_ORACLE_GRACE
		await check(world)

		expect(world.store.get('blockhash:fresh_since')).toEqual({})
		expect(alerted(world, NEVER)).toHaveLength(0)
	})

	it('a confirmed oracle two frequencies behind is stale', async () => {
		const staleBlocks = FREQUENCY_BLOCKS * ORACLE_STALE_MULTIPLIER
		const world = makeOracles({ fraxtal: HEAD - staleBlocks, celo: HEAD - staleBlocks + 1 })

		await check(world)

		expect(alertKeys(world, 'oracle_stale')).toEqual(['fraxtal'])
		expect(alerted(world, STALE)).toEqual([`fraxtal: last confirmed block is ${((staleBlocks * BLOCK_TIME) / 3600).toFixed(1)}h old — confirmations may have stopped`])
		expect(alerted(world, NEVER)).toHaveLength(0)
	})
})

describe('encodeHeader', () => {
	it('encodes a mainnet header to the bytes its block hash is taken over', () => {
		expect(keccak256(encodeHeader(FIXTURE))).toBe(FIXTURE.hash)
	})

	it('refuses a header whose fields do not hash to its block hash', () => {
		expect(() => encodeHeader({ ...FIXTURE, gasUsed: '0x1' })).toThrow('does not hash to')
		expect(() => encodeHeader({ ...FIXTURE, requestsHash: undefined })).toThrow('does not hash to')
	})
})
