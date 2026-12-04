// The LayerZero side of the keeper and everything around it: oracle statuses, which chains are due,
// island sends with the Ethereum fallback, native commits and header submission. A port of
// curve-burners-infra app/blockhash_oracle_keeper/keeper.py; the CRE path is handed in.

import { Interface, encodeRlp, formatEther, keccak256, toBeArray, type Result } from 'ethers'
import {
	ADDRESSES, BLOCK_FETCHES, BLOCK_TIME, CCIP_ISLANDS, CHAINS, CRE_RETRY_AFTER, DEFAULT_BROADCAST_FREQUENCY, DUE_FRESH, FALLBACK, FRESH_ORACLE_GRACE,
	GAS_LIMIT_BROADCAST_PER_TARGET, GAS_LIMIT_PER_TARGET, HEADER_CHECK_INTERVAL, LZ_ISLANDS, LZ_RECEIVE_GAS, MAX_HEADERS, NATIVE, ORACLE_STALE_MULTIPLIER,
	PINNED_BLOCK_LAG, READ_THEN_BROADCAST, ROUND_LIFE, ROUND_MAX,
} from './config'
import { brief, money, type Env, type ReadError } from './runtime'

const ORACLE = new Interface([
	'function last_confirmed_block_number() view returns (uint256)',
	'function get_block_hash(uint256 _block_number) view returns (bytes32)',
	'function committer_votes(address _committer, uint256 _block_number) view returns (bytes32)',
	'function last_confirmed_header() view returns (tuple(bytes32 block_hash, bytes32 parent_hash, bytes32 state_root, bytes32 receipt_root, uint256 block_number, uint256 timestamp))',
])
const HEADER_VERIFIER = new Interface(['function submit_block_header(address _oracle_address, bytes _encoded_header)'])
// Only the five-argument request_block_hash: the overload without a block number would make the name ambiguous
const LZ_RELAY = new Interface([
	'function read_enabled() view returns (bool)',
	'function quote_broadcast_fees(uint32[] _target_eids, uint128 _lz_receive_gas_limit) view returns (uint256[])',
	'function quote_read_fee(uint128 _read_gas_limit, uint128 _value) view returns (uint256)',
	'function request_block_hash(uint32[] _target_eids, uint256[] _target_fees, uint128 _lz_receive_gas_limit, uint128 _read_gas_limit, uint256 _block_number) payable',
	'function broadcast_block(uint256 _block_number, uint32[] _target_eids, uint256[] _target_fees, uint128 _lz_receive_gas_limit) payable',
])
const TAIKO_COMMITTER = new Interface([
	'function commit(uint256 _checkpoint_number, bytes[] _headers) returns (uint256, bytes32)',
	'function ANCHOR() view returns (address)',
	'function MIN_DEPTH() view returns (uint256)',
])
const TAIKO_ANCHOR = new Interface(['function getBlockState() view returns (tuple(uint48 anchorBlockNumber, bytes32 ancestorsHash))'])

// Persistent between runs: what the Python keeper held on `self` between cycles
const FRESH_SINCE = 'blockhash:fresh_since'
const LAST_HEADER_CHECK = 'blockhash:last_header_check'
const ROUND = 'blockhash:round'

// One pinned block and what has gone out for it. `sent` holds, per chain and rail, when this round
// sent to it; `due` is the list the action that last read the oracles left for the others.
export type Rail = 'lz' | 'cre' | 'native'
export type Round = { block: number; at: number; due: string[]; dueAt: number; sent: Record<string, Partial<Record<Rail, number>>> }
type Statuses = { head: number | null; chains: Record<string, ChainStatus> }

export type CreTrigger = { triggerBroadcast(targetChains: string[], blockNumber: number): Promise<boolean>; covered?: string[] }
export type ChainStatus = { lastBlock: number; blocksBehind: number; delaySeconds: number } | { error: string }
export type RawBlock = Record<string, unknown> // a block or a header as the node returns it
type Option = { chain: string; eids: number[]; fees: bigint[]; totalCost: bigint }
type Search = { option: Option | null; diagnostics: string | null }
type Viewer = (iface: Interface, to: string, method: string, args?: unknown[]) => Promise<Result>
export type NotedError = Error & { notes?: string[] }

// One wrapper per kind of native record: where the chain's latest Ethereum block is read, and the commit
type NativeCommitter = {
	minDepth(view: Viewer, address: string): Promise<number>
	latestEthereumBlock(view: Viewer, address: string): Promise<number>
	commitData(start: number, headers: string[]): string
}
export const NATIVE_COMMITTERS: Record<string, NativeCommitter> = {
	taiko: {
		minDepth: async (view, address) => Number((await view(TAIKO_COMMITTER, address, 'MIN_DEPTH'))[0]),
		latestEthereumBlock: async (view, address) => {
			const anchor = String((await view(TAIKO_COMMITTER, address, 'ANCHOR'))[0])
			return Number((await view(TAIKO_ANCHOR, anchor, 'getBlockState'))[0][0])
		},
		commitData: (start, headers) => TAIKO_COMMITTER.encodeFunctionData('commit', [start, headers]),
	},
}

// A hub refreshing only itself broadcasts nothing, but its response still has to commit
export const readGasLimit = (numTargets: number): bigint => BigInt(Math.max(numTargets, 1)) * GAS_LIMIT_BROADCAST_PER_TARGET

// LayerZero fees are frozen until the read response lands; a rise by then reverts the whole
// delivery, so they carry headroom (the oracle README's 1.2). The unspent part is refunded.
export const withBuffer = (fee: bigint): bigint => (fee * 12n) / 10n

// Gas for lzReceive on every target of a request: the most any of them needs
export const lzReceiveGas = (eids: number[], lzEids: Record<string, number>): bigint => {
	const names = new Map(Object.entries(lzEids).map(([chain, eid]) => [eid, chain]))
	return eids.reduce((most, eid) => {
		const gas = LZ_RECEIVE_GAS[names.get(eid) ?? ''] ?? 0n
		return gas > most ? gas : most
	}, GAS_LIMIT_PER_TARGET)
}

// A fresh oracle has confirmed nothing: block 0 is as old as the chain, so it is due
export const dueChains = (statuses: Record<string, ChainStatus>, head: number | null, frequencies: Record<string, number>): string[] => {
	if (head === null) return []
	const due: string[] = []
	for (const [chain, status] of Object.entries(statuses)) {
		if (chain === 'ethereum' || 'error' in status || typeof status.lastBlock !== 'number') continue // no reading this cycle
		const age = (head - status.lastBlock) * BLOCK_TIME
		const frequency = frequencies[chain] ?? DEFAULT_BROADCAST_FREQUENCY
		if (age < frequency) continue
		due.push(chain)
		console.log(`${chain}: Due for broadcast (block ${status.lastBlock} is ${(age / 3600).toFixed(1)}h old, frequency: ${(frequency / 3600).toFixed(1)}h)`)
	}
	return due
}

// The RLP whose keccak is the block hash: London, Shanghai, Cancun and Prague fields when present
export const encodeHeader = (block: RawBlock): string => {
	const present = (key: string) => block[key] !== undefined && block[key] !== null
	const data = (key: string): string => {
		const value = block[key]
		if (typeof value !== 'string') throw new Error(`block ${String(block.number)}: no ${key}`)
		return value
	}
	const quantity = (key: string): Uint8Array => toBeArray(BigInt(data(key)))
	const fields: (string | Uint8Array)[] = [
		data('parentHash'), data('sha3Uncles'), data('miner'), data('stateRoot'), data('transactionsRoot'),
		data('receiptsRoot'), data('logsBloom'), quantity('difficulty'), quantity('number'), quantity('gasLimit'),
		quantity('gasUsed'), quantity('timestamp'), data('extraData'), data('mixHash'), data('nonce'),
	]
	if (present('baseFeePerGas')) fields.push(quantity('baseFeePerGas'))
	if (present('withdrawalsRoot') && block.withdrawalsRoot !== '0x') fields.push(data('withdrawalsRoot'))
	if (present('blobGasUsed')) fields.push(quantity('blobGasUsed'))
	if (present('excessBlobGas')) fields.push(quantity('excessBlobGas'))
	if (present('parentBeaconBlockRoot') && block.parentBeaconBlockRoot !== '0x') fields.push(data('parentBeaconBlockRoot'))
	if (present('requestsHash') && block.requestsHash !== '0x') fields.push(data('requestsHash'))
	const encoded = encodeRlp(fields)
	// A fork that adds a header field would otherwise send headers every verifier rejects
	if (keccak256(encoded) !== String(block.hash).toLowerCase()) {
		throw new Error(`block ${Number(block.number)}: encoded header does not hash to ${String(block.hash)}, a header field is missing`)
	}
	return encoded
}

const eth = (wei: bigint) => Number(formatEther(wei)).toFixed(6)
const nameOf = (error: unknown) => (error instanceof Error ? error.name : 'Error')

// Python's e.add_note: the chain travels with the error up to the summary run_once raises
const noted = (error: unknown, note: string): NotedError => {
	const e: NotedError = error instanceof Error ? error : new Error(String(error))
	e.notes = [...(e.notes ?? []), note]
	return e
}

const mapLimit = async <T, R>(items: T[], limit: number, run: (item: T) => Promise<R>): Promise<R[]> => {
	const results: R[] = new Array(items.length)
	let next = 0
	const worker = async () => {
		while (next < items.length) {
			const i = next++
			results[i] = await run(items[i])
		}
	}
	await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker))
	return results
}

export class BlockhashKeeper {
	private readonly oracles: string[] = [] // tracked chains, in config order
	private readonly relays = new Set<string>() // chains with a relay that can send, the fallback's included
	private readonly lzEids: Record<string, number> = {} // chains that can be sent to over LayerZero
	private readonly natives = new Map<string, string>() // native chain -> its committer
	private readonly frequencies: Record<string, number> = {}
	private readonly blocks = new Map<number, Promise<RawBlock>>() // mainnet blocks, for one run only
	private round: Round | null = null // the open round, once a run has begun or joined it
	private headerCall = true // until the Ethereum node shows it has no eth_getHeaderByNumber
	private fallbackQueue: Promise<unknown> = Promise.resolve()

	constructor(private readonly env: Env, private readonly chainlink: CreTrigger) {
		const islandChains = new Set([...LZ_ISLANDS, ...CCIP_ISLANDS].flat())
		for (const [chain, config] of Object.entries(CHAINS)) {
			if (chain === FALLBACK) continue // its relay only sends: it has no oracle to keep fresh
			// Nothing sends to a chain in no island: tracking it would only ever report it stale
			const committer = NATIVE.includes(chain) ? config.nativeCommitter : undefined
			if (!committer && !islandChains.has(chain)) {
				console.warn(`${chain} is in no island and has no native committer: not monitored, never sent to`)
				continue
			}
			this.oracles.push(chain)
			this.frequencies[chain] = config.broadcastFrequency ?? DEFAULT_BROADCAST_FREQUENCY
			// A native chain takes its hash from itself: no relay, whatever else its config holds
			if (committer) {
				if (!NATIVE_COMMITTERS[chain]) throw new Error(`${chain}: no native committer wrapper`)
				this.natives.set(chain, committer)
				continue
			}
			if (config.lzEid === undefined) {
				console.warn(`Initialized ${chain} without lz_eid; chain will be excluded from blockhash broadcasts until lz_eid is configured`)
				continue
			}
			this.lzEids[chain] = config.lzEid
			this.relays.add(chain)
		}
		if (CHAINS[FALLBACK]?.lzEid !== undefined) this.relays.add(FALLBACK)
		console.log(`Initialized blockhash oracle keeper with ${this.oracles.length} chains, ${this.relays.size} relays (fallback ${this.relays.has(FALLBACK) ? FALLBACK : 'none'}), native: ${[...this.natives.keys()].join(', ') || 'none'}`)
	}

	private async view(chain: string, to: string, iface: Interface, method: string, args: unknown[] = []): Promise<Result> {
		const provider = await this.env.provider(chain)
		const data = iface.encodeFunctionData(method, args)
		return this.env.read(`${chain} ${method}`, async () => iface.decodeFunctionResult(method, await provider.call({ to, data })))
	}

	private viewer(chain: string): Viewer {
		return (iface, to, method, args) => this.view(chain, to, iface, method, args)
	}

	private async lastConfirmed(chain: string): Promise<number> {
		return Number((await this.view(chain, ADDRESSES.oracle, ORACLE, 'last_confirmed_block_number'))[0])
	}

	private async mainnetHead(): Promise<number> {
		const provider = await this.env.provider('ethereum')
		return this.env.read('ethereum head', () => provider.getBlockNumber())
	}

	// The header alone where the node offers it: a full block carries every transaction's hash, some
	// twenty times the bytes, and only the header is used. The call is not a standard one, so a node
	// without it is asked for full blocks. ethers' Block drops the newer header fields: the raw answer is taken.
	// A node cannot make a wrong block pass: the hash is checked in encodeHeader and again on chain.
	private mainnetBlock(number: number): Promise<RawBlock> {
		let block = this.blocks.get(number)
		if (!block) {
			block = (async () => {
				const provider = await this.env.provider('ethereum')
				const hex = '0x' + number.toString(16)
				const raw = await this.env.read(`ethereum block ${number}`, async () => {
					if (this.headerCall) {
						try {
							const header = await provider.send('eth_getHeaderByNumber', [hex])
							if (header) return header
						} catch (error) {
							if (this.headerCall) console.log(`ethereum: no header-only call (${brief(error)}), full blocks are fetched`)
						}
						this.headerCall = false
					}
					return provider.send('eth_getBlockByNumber', [hex, false])
				})
				if (!raw) throw new Error(`ethereum block ${number} not found`)
				// The answer must be for the block asked: another block's header would only fail later, on chain
				const answered = Number(BigInt(String((raw as RawBlock).number ?? -1)))
				if (answered !== number) throw new Error(`ethereum block ${number}: the node answered for block ${answered}`)
				return raw as RawBlock
			})()
			block.catch(() => this.blocks.delete(number))
			this.blocks.set(number, block)
		}
		return block
	}

	private lzReceiveGas(eids: number[]): bigint {
		return lzReceiveGas(eids, this.lzEids)
	}

	private requestData(eids: number[], fees: bigint[], blockNumber: number): string {
		return LZ_RELAY.encodeFunctionData('request_block_hash', [eids, fees, this.lzReceiveGas(eids), readGasLimit(eids.length), blockNumber])
	}

	async checkChainStatuses(): Promise<{ head: number | null; chains: Record<string, ChainStatus> }> {
		let head: number
		try {
			head = await this.mainnetHead()
		} catch (error) {
			console.error(`Error checking chain statuses: ${brief(error)}`)
			// Without the head nothing counts as due: the Python keeper only logs that, a run here would end green
			await this.env.alert('mainnet_unreadable', 'Ethereum unreadable', `no chain was checked this cycle: ${brief(error)}`)
			return { head: null, chains: {} }
		}
		console.log(`Mainnet block: ${head}`)
		const freshSince = await this.loadFreshSince()
		const before = JSON.stringify(freshSince)
		const now = this.env.now()
		const entries = await Promise.all(
			this.oracles.map(async (chain): Promise<[string, ChainStatus]> => {
				try {
					const lastBlock = await this.lastConfirmed(chain)
					const blocksBehind = head - lastBlock
					const delaySeconds = blocksBehind * BLOCK_TIME
					const staleAfter = (this.frequencies[chain] ?? DEFAULT_BROADCAST_FREQUENCY) * ORACLE_STALE_MULTIPLIER
					if (!lastBlock) {
						// A fresh oracle is as stale as the chain is old; that says nothing until it had time for a first hash
						freshSince[chain] ??= now
						const waited = now - freshSince[chain]
						if (waited >= FRESH_ORACLE_GRACE) await this.notifyOracleNeverConfirmed(chain, waited)
					} else {
						delete freshSince[chain]
						if (delaySeconds >= staleAfter) await this.notifyOracleStale(chain, delaySeconds)
					}
					console.log(`${chain}: block ${lastBlock} (${blocksBehind} blocks behind, ${Math.floor(delaySeconds / 3600)}h ${Math.floor((delaySeconds % 3600) / 60)}m)`)
					return [chain, { lastBlock, blocksBehind, delaySeconds }]
				} catch (error) {
					console.error(`Error checking ${chain}: ${brief(error)}`)
					return [chain, { error: brief(error) }]
				}
			}),
		)
		if (JSON.stringify(freshSince) !== before) {
			await this.env.store.put(FRESH_SINCE, freshSince).catch((error) => console.error(`storing fresh oracles failed: ${brief(error)}`))
		}
		return { head, chains: Object.fromEntries(entries) }
	}

	private async loadFreshSince(): Promise<Record<string, number>> {
		try {
			const stored = await this.env.store.get(FRESH_SINCE)
			return stored && typeof stored === 'object' ? { ...(stored as Record<string, number>) } : {}
		} catch (error) {
			console.error(`reading fresh oracles failed: ${brief(error)}`)
			return {}
		}
	}

	private async estimateRequiredBalance(chain: string, eids: number[], fees: bigint[], totalCost: bigint, blockNumber: number): Promise<bigint> {
		const tx = { to: ADDRESSES.lzRelay, data: this.requestData(eids, fees, blockNumber), value: totalCost }
		const [estimate, gasPrice] = await Promise.all([this.env.estimateGas(chain, tx), this.env.effectiveGasPrice(chain)])
		if (estimate === null) {
			console.log(`${chain}: no gas estimate in this dry run, the required balance counts the fees only`)
			return totalCost
		}
		return totalCost + ((estimate * 15n) / 10n) * gasPrice
	}

	// The first of `candidates`, in order, that can broadcast to the target chains
	async findBroadcaster(candidates: string[], targets: string[], blockNumber: number): Promise<Search> {
		if (!targets.length) {
			console.log('No target chains specified for broadcast')
			return { option: null, diagnostics: null }
		}
		const insufficient: string[] = []
		const skipped: string[] = []
		console.log(`Finding broadcaster for ${targets.length} target chains: ${targets.join(', ')}`)
		for (const chain of candidates) {
			if (!this.relays.has(chain)) continue
			try {
				if (!(await this.view(chain, ADDRESSES.lzRelay, LZ_RELAY, 'read_enabled'))[0]) {
					console.log(`${chain}: Relay not enabled`)
					skipped.push(`${chain}: relay not enabled`)
					continue
				}
				const wanted = targets.filter((target) => target in this.lzEids && target !== chain).map((target) => this.lzEids[target])
				// A due hub with nothing else to reach still requests: the response commits on the hub itself
				if (!wanted.length && !targets.includes(chain)) {
					skipped.push(`${chain}: no eligible target chains`)
					continue
				}
				// Quoted with the gas each wanted target's lzReceive gets
				const gas = this.lzReceiveGas(wanted)
				const quoted: bigint[] = wanted.length ? [...(await this.view(chain, ADDRESSES.lzRelay, LZ_RELAY, 'quote_broadcast_fees', [wanted, gas]))[0]] : []
				// A zero quote means the relay has no peer for that target: leave it out
				const routed = wanted.flatMap((eid, i) => (quoted[i] !== undefined && quoted[i] > 0n ? [{ eid, fee: quoted[i] }] : []))
				if (!routed.length && !targets.includes(chain)) {
					skipped.push(`${chain}: no route to any target`)
					continue
				}
				const eids = routed.map((route) => route.eid)
				const fees = routed.map((route) => withBuffer(route.fee))
				const lzFees = fees.reduce((sum, fee) => sum + fee, 0n)
				const totalCost = BigInt((await this.view(chain, ADDRESSES.lzRelay, LZ_RELAY, 'quote_read_fee', [readGasLimit(eids.length), lzFees]))[0])
				const [required, balance] = await Promise.all([
					this.estimateRequiredBalance(chain, eids, fees, totalCost, blockNumber),
					this.env.balance(chain),
				])
				const symbol = this.env.symbol(chain)
				if (balance < required) {
					const message = `${chain}: insufficient balance (${eth(balance)} ${symbol} < ${eth(required)} ${symbol})`
					console.log(message)
					insufficient.push(message)
					continue
				}
				console.log(`${chain}: ${eids.length} targets, LZ fees: ${eth(lzFees)} ${symbol}, Total: ${await money(this.env, totalCost, chain)}, Balance: ${eth(balance)} ${symbol}`)
				return { option: { chain, eids, fees, totalCost }, diagnostics: null }
			} catch (error) {
				console.error(`Error getting quote from ${chain}: ${brief(error)}`)
				skipped.push(`${chain}: quote error ${nameOf(error)}: ${brief(error)}`)
			}
		}
		const details = insufficient.length ? insufficient : skipped
		return { option: null, diagnostics: `targets=${targets.join(', ')}; ${details.length ? details.join('; ') : 'no candidates'}` }
	}

	// Islands run side by side and the fallback chain serves them all: one fallback send at a time,
	// so two islands never both count on the same balance
	private onFallback<T>(run: () => Promise<T>): Promise<T> {
		const next = this.fallbackQueue.catch(() => undefined).then(run)
		this.fallbackQueue = next
		return next
	}

	// Broadcast to the target chains from the first of `candidates` that can, else from the fallback.
	// Due chains the sender has no peer for are sent to from the fallback afterwards.
	// fallbackReason marks a call that is itself that fallback, and why.
	async broadcastBlockHashes(candidates: string[], targets: string[], blockNumber: number, fallbackReason: string | null = null): Promise<boolean> {
		if (!targets.length) {
			console.log('No chains require broadcasting')
			return false
		}
		const search = await this.findBroadcaster(candidates, targets, blockNumber)
		if (!search.option && this.relays.has(FALLBACK) && !candidates.includes(FALLBACK)) {
			const islandDiagnostics = search.diagnostics
			console.warn(`No chain of the island can broadcast (${islandDiagnostics}), trying ${FALLBACK}`)
			return this.onFallback(async () => {
				const fallback = await this.findBroadcaster([FALLBACK], targets, blockNumber)
				if (!fallback.option) return this.noBroadcaster(targets, `${islandDiagnostics}; ${fallback.diagnostics}`)
				return this.request(fallback.option, targets, blockNumber, islandDiagnostics)
			})
		}
		if (!search.option) return this.noBroadcaster(targets, search.diagnostics)
		return this.request(search.option, targets, blockNumber, fallbackReason)
	}

	private async noBroadcaster(targets: string[], diagnostics: string | null): Promise<false> {
		console.error('No viable broadcaster found')
		await this.notifyNoViableBroadcaster(targets, diagnostics)
		return false
	}

	private async request(option: Option, targets: string[], blockNumber: number, fallbackReason: string | null): Promise<true> {
		const { chain, eids, fees, totalCost } = option
		// The targets this request reaches: a target the sender quotes zero for was left out
		const reached = targets.filter((target) => target in this.lzEids && eids.includes(this.lzEids[target]))
		console.log(`Broadcasting from ${chain} to ${eids.length} chains (${reached.join(', ')}) for ${await money(this.env, totalCost, chain)}`)
		try {
			const tx = { to: ADDRESSES.lzRelay, data: this.requestData(eids, fees, blockNumber), value: totalCost }
			const receipt = await this.env.send(chain, tx, `request_block_hash for ${reached.join(', ') || chain}`)
			console.log(`Broadcast successful! Tx hash: ${receipt.hash}, Target chains: ${reached.join(', ') || 'none, the sender only'}`)
			await this.mark('lz', chain === FALLBACK ? reached : [chain, ...reached]) // a hub gets the hash it reads
			if (fallbackReason) await this.notifyFallbackUsed(reached, fallbackReason) // an island that cannot send for itself must not go unnoticed
		} catch (error) {
			console.error(`Failed to broadcast from ${chain}: ${brief(error)}`)
			throw noted(error, `Chain: ${chain}`)
		}
		// A due chain the sender has no peer for still needs its hash: from the fallback, or reported
		const unreached = targets.filter((target) => target !== chain && target in this.lzEids && !reached.includes(target))
		if (unreached.length) {
			const reason = `${chain}: no peer for ${unreached.join(', ')}`
			if (this.relays.has(FALLBACK) && chain !== FALLBACK) {
				console.warn(`${reason}, trying ${FALLBACK}`)
				await this.onFallback(() => this.broadcastBlockHashes([FALLBACK], unreached, blockNumber, reason))
			} else {
				console.warn(`${reason}, and no other chain can send to them`)
				await this.notifyNoViableBroadcaster(unreached, `targets=${unreached.join(', ')}; ${reason}`)
			}
		}
		return true
	}

	// For a hub of READ_THEN_BROADCAST. Once the hub holds the round's block, its due members get it in
	// a transaction of its own; until then the hub reads that block for itself and the members follow
	// a run later. A hub that cannot read falls back to the one-transaction request.
	async readThenBroadcast(island: string[], targets: string[], blockNumber: number, statuses: Statuses): Promise<boolean> {
		const hub = island[0]
		const last = (chain: string): number => {
			const status = statuses.chains[chain]
			return status && !('error' in status) ? status.lastBlock : 0
		}
		const behind = targets.filter((target) => target !== hub && last(target) < blockNumber)
		if (behind.length && last(hub) === blockNumber) {
			const sent = await this.broadcastHeld(island, behind, blockNumber)
			if (sent !== null) return sent
		}
		// The hub's read of this round is out already: its members wait for it to land
		if (this.round?.sent[hub]?.lz) {
			console.log(`${hub}: its read of block ${blockNumber} is not confirmed yet, ${behind.join(', ') || 'nothing'} waits for it`)
			return false
		}
		const search = await this.findBroadcaster([hub], [hub], blockNumber)
		if (!search.option) {
			console.warn(`${hub} cannot read for itself (${search.diagnostics}), requesting in one transaction`)
			return this.broadcastBlockHashes(island, targets, blockNumber)
		}
		// The relay sends on only what its oracle has confirmed: the hub is due on every rail this round
		await this.alsoDue(hub)
		return this.request(search.option, [hub], blockNumber, null)
	}

	// Sends the round's block, which the hub holds, to its members with broadcast_block, fees paid as
	// quoted. Null when the relay will not send it on yet (it sends only what it read itself).
	private async broadcastHeld(island: string[], members: string[], block: number): Promise<boolean | null> {
		const hub = island[0]
		let reached: string[]
		try {
			const wanted = members.filter((member) => member in this.lzEids).map((member) => this.lzEids[member])
			const gas = this.lzReceiveGas(wanted)
			const quoted: bigint[] = wanted.length ? [...(await this.view(hub, ADDRESSES.lzRelay, LZ_RELAY, 'quote_broadcast_fees', [wanted, gas]))[0]] : []
			// A zero quote means the relay has no peer for that target: leave it out
			const routed = wanted.flatMap((eid, i) => (quoted[i] !== undefined && quoted[i] > 0n ? [{ eid, fee: withBuffer(quoted[i]) }] : []))
			const eids = routed.map((route) => route.eid)
			const fees = routed.map((route) => route.fee)
			const value = fees.reduce((sum, fee) => sum + fee, 0n) // what is not spent comes back in the same transaction
			reached = members.filter((member) => member in this.lzEids && eids.includes(this.lzEids[member]))
			if (routed.length) {
				const tx = { to: ADDRESSES.lzRelay, data: LZ_RELAY.encodeFunctionData('broadcast_block', [block, eids, fees, gas]), value }
				const symbol = this.env.symbol(hub)
				const balance = await this.env.balance(hub)
				let required = value
				if (balance >= value) {
					let estimate: bigint | null
					try {
						estimate = await this.env.estimateGas(hub, tx)
					} catch (error) {
						if (!(error as ReadError).revert) throw error
						console.log(`${hub}: block ${block} cannot be sent on yet (${brief(error)})`)
						return null
					}
					if (estimate !== null) required += ((estimate * 15n) / 10n) * (await this.env.effectiveGasPrice(hub))
				}
				if (balance < required) {
					console.warn(`${hub}: insufficient balance to send block ${block} on (${eth(balance)} ${symbol} < ${eth(required)} ${symbol}), requesting in one transaction`)
					return this.broadcastBlockHashes(island, members, block)
				}
				console.log(`Sending block ${block} on from ${hub} to ${eids.length} chains (${reached.join(', ')}) for ${await money(this.env, value, hub)}`)
				const receipt = await this.env.send(hub, tx, `broadcast_block ${block} to ${reached.join(', ')}`)
				console.log(`Broadcast successful! Tx hash: ${receipt.hash}, Target chains: ${reached.join(', ')}`)
				await this.mark('lz', reached)
			}
		} catch (error) {
			console.error(`Failed to send block ${block} on from ${hub}: ${brief(error)}`)
			throw noted(error, `Chain: ${hub}`)
		}
		// A due member the hub has no peer for still needs its hash: from the fallback, or reported
		const unreached = members.filter((member) => member in this.lzEids && !reached.includes(member))
		if (unreached.length) {
			const reason = `${hub}: no peer for ${unreached.join(', ')}`
			if (this.relays.has(FALLBACK) && hub !== FALLBACK) {
				console.warn(`${reason}, trying ${FALLBACK}`)
				await this.onFallback(() => this.broadcastBlockHashes([FALLBACK], unreached, block, reason))
			} else {
				console.warn(`${reason}, and no other chain can send to them`)
				await this.notifyNoViableBroadcaster(unreached, `targets=${unreached.join(', ')}; ${reason}`)
			}
		}
		return true
	}

	// The pinned block when the chain's record is far enough past it and one commit reaches it, else
	// the newest block that is deep enough. Headers from the chain's latest Ethereum block down prove it.
	async commitNativeBlock(chain: string, pinnedBlock: number): Promise<boolean> {
		try {
			const committer = NATIVE_COMMITTERS[chain]
			const address = this.natives.get(chain)
			if (!committer || !address) throw new Error(`${chain}: no native committer`)
			const view = this.viewer(chain)
			const [start, minDepth] = await Promise.all([committer.latestEthereumBlock(view, address), committer.minDepth(view, address)])
			let target = Math.min(pinnedBlock, start - minDepth)
			// A round's block falls behind as the round ages. The chain is its oracle's only committer,
			// so it need not name the block the rails name: past one commit's reach it takes the newest deep enough.
			if (start - target > MAX_HEADERS) {
				console.log(`${chain}: block ${target} is ${start - target} headers below its latest ${start}, over ${MAX_HEADERS}: committing ${start - minDepth} instead`)
				target = start - minDepth
			}
			const count = start - target
			if (count > MAX_HEADERS) throw new Error(`${chain}: block ${target} is ${count} headers below its latest ${start}, over ${MAX_HEADERS}`)
			// The chain's record has not moved past what the oracle holds: a commit would change nothing
			const last = await this.lastConfirmed(chain)
			if (target <= last) {
				console.warn(`${chain}: its newest committable block ${target} is not past ${last}, nothing to commit`)
				return false
			}
			const numbers = Array.from({ length: count }, (_, i) => start - i)
			const headers = await mapLimit(numbers, BLOCK_FETCHES, async (number) => encodeHeader(await this.mainnetBlock(number)))
			const receipt = await this.env.send(chain, { to: address, data: committer.commitData(start, headers) }, `commit block ${target} (${count} headers)`)
			console.log(`Committed block ${target} on ${chain} from its own block ${start} (${count} headers). Tx hash: ${receipt.hash}`)
			return true
		} catch (error) {
			console.error(`Failed to commit natively on ${chain}: ${brief(error)}`)
			throw noted(error, `Chain: ${chain}`)
		}
	}

	// Unreadable counts as needed, as in the Python keeper
	private async needsHeaderSubmission(chain: string): Promise<boolean> {
		try {
			const [last, header] = await Promise.all([this.lastConfirmed(chain), this.view(chain, ADDRESSES.oracle, ORACLE, 'last_confirmed_header')])
			return Number(header[0][4]) !== last
		} catch {
			return true
		}
	}

	async submitBlockHeaders(): Promise<void> {
		const done = await Promise.all(
			this.oracles.map(async (chain) => {
				try {
					if (!(await this.needsHeaderSubmission(chain))) return false
					const blockNumber = await this.lastConfirmed(chain)
					const header = encodeHeader(await this.mainnetBlock(blockNumber))
					console.log(`Submitting header through HeaderVerifier for block ${blockNumber} on ${chain}`)
					const data = HEADER_VERIFIER.encodeFunctionData('submit_block_header', [ADDRESSES.oracle, header])
					const receipt = await this.env.send(chain, { to: ADDRESSES.headerVerifier, data }, `submit header ${blockNumber}`)
					console.log(`Submitted header for block ${blockNumber} on ${chain}. Tx: ${receipt.hash}`)
					return true
				} catch (error) {
					console.error(`Failed to submit header on ${chain}: ${brief(error)}`)
					// The Python keeper only logs this; here nobody reads the log of a green run
					await this.env.alert(`header_failed:${chain}`, 'Block header not submitted', `${chain}: ${brief(error)}`)
					return false
				}
			}),
		)
		const submitted = done.filter(Boolean).length
		if (submitted > 0) console.log(`Submitted ${submitted} block headers`)
		await this.env.store.put(LAST_HEADER_CHECK, this.env.now()).catch((error) => console.error(`storing the header check time failed: ${brief(error)}`))
	}

	private async shouldCheckHeaders(): Promise<boolean> {
		try {
			const last = Number((await this.env.store.get(LAST_HEADER_CHECK)) ?? 0)
			return this.env.now() - last >= HEADER_CHECK_INTERVAL
		} catch (error) {
			console.error(`reading the header check time failed: ${brief(error)}`)
			return true
		}
	}

	private async loadRound(): Promise<Round | null> {
		try {
			const stored = (await this.env.store.get(ROUND)) as Round | null
			if (!stored || typeof stored.block !== 'number') return null
			const round = { ...stored, due: stored.due ?? [], sent: stored.sent ?? {} }
			const lastSent = Math.max(round.at, ...Object.values(round.sent).flatMap((rails) => Object.values(rails)))
			const now = this.env.now()
			return now - lastSent > ROUND_LIFE || now - round.at > ROUND_MAX ? null : round
		} catch (error) {
			console.error(`reading the round failed: ${brief(error)}`)
			return null
		}
	}

	private async saveRound(): Promise<void> {
		await this.env.store.put(ROUND, this.round).catch((error) => console.error(`storing the round failed: ${brief(error)}`))
	}

	// Reads the oracles and, when chains are due and no round is open, opens one: the block pinned
	// here is what every run sends until the round ends, so the LZ read and the CRE workflow commit
	// the same (number, hash) however many runs and actions it takes
	async beginRound(): Promise<{ round: Round | null; statuses: Statuses }> {
		const statuses = await this.checkChainStatuses()
		const due = dueChains(statuses.chains, statuses.head, this.frequencies)
		const now = this.env.now()
		const open = await this.loadRound()
		if (open) {
			this.round = { ...open, due, dueAt: now }
			console.log(`Round of block ${open.block}, open for ${Math.floor((now - open.at) / 60)} min`)
		} else if (statuses.head !== null && due.length) {
			this.round = { block: statuses.head - PINNED_BLOCK_LAG, at: now, due, dueAt: now, sent: {} }
			console.log(`New round: block ${this.round.block}`)
		} else {
			this.round = null
			return { round: null, statuses }
		}
		await this.saveRound()
		return { round: this.round, statuses }
	}

	// The open round as another action left it, while its list of due chains is fresh; else as beginRound makes it
	async joinRound(): Promise<Round | null> {
		const open = await this.loadRound()
		if (open && this.env.now() - open.dueAt <= DUE_FRESH) return (this.round = open)
		return (await this.beginRound()).round
	}

	// What a rail has sent in this round, stored at once: a run killed later must not send it again.
	// A dry run sends nothing, so it marks nothing.
	private async mark(rail: Rail, chains: string[]): Promise<void> {
		if (!this.round || !chains.length || this.env.dryRun) return
		const now = this.env.now()
		for (const chain of chains) this.round.sent[chain] = { ...this.round.sent[chain], [rail]: now }
		await this.saveRound()
	}

	private async alsoDue(chain: string): Promise<void> {
		if (!this.round || this.round.due.includes(chain)) return
		this.round.due.push(chain)
		await this.saveRound()
	}

	private notifyNoViableBroadcaster(targets: string[], diagnostics: string | null): Promise<void> {
		const message = diagnostics ?? `targets=${targets.join(', ')}; no candidates`
		return this.env.alert(`no_viable_broadcaster:${[...targets].sort().join(',')}`, 'Blockhash broadcast skipped', message)
	}

	private notifyFallbackUsed(targets: string[], reason: string): Promise<void> {
		const message = `${FALLBACK} sent to ${targets.join(', ')}: no chain of their island could (${reason})`
		return this.env.alert(`fallback_used:${[...targets].sort().join(',')}`, 'Blockhash sent from the fallback chain', message)
	}

	private notifyOracleNeverConfirmed(chain: string, waitedSeconds: number): Promise<void> {
		const message = `${chain}: no block confirmed ${(waitedSeconds / 3600).toFixed(1)}h after the keeper first saw the oracle — its first hash is not arriving`
		return this.env.alert(`oracle_never_confirmed:${chain}`, 'Oracle never confirmed a block', message)
	}

	private notifyOracleStale(chain: string, delaySeconds: number): Promise<void> {
		const message = `${chain}: last confirmed block is ${(delaySeconds / 3600).toFixed(1)}h old — confirmations may have stopped`
		return this.env.alert(`oracle_stale:${chain}`, 'Oracle confirmation stalled', message)
	}

	// A chain is sent to from its own island, by the first of the island's chains that can, else from the fallback chain.
	// One in no LayerZero island is left to the CRE path, which plans from its own table, or commits natively.
	// Islands send from different chains, so they go out side by side.
	private lzRuns(round: Round, statuses: Statuses): Promise<unknown>[] {
		const runs: Promise<unknown>[] = []
		for (const island of LZ_ISLANDS) {
			const islandDue = island.filter((chain) => round.due.includes(chain) && !round.sent[chain]?.lz)
			if (!islandDue.length) continue
			const twoSteps = READ_THEN_BROADCAST.includes(island[0])
			runs.push(this.env.time(`lz island ${island[0]}`, () => (twoSteps ? this.readThenBroadcast(island, islandDue, round.block, statuses) : this.broadcastBlockHashes(island, islandDue, round.block))))
		}
		return runs
	}

	// A native chain commits for itself; the headers that prove the block start from the round's
	private nativeRuns(round: Round): Promise<unknown>[] {
		const runs: Promise<unknown>[] = []
		for (const chain of NATIVE) {
			if (!round.due.includes(chain) || !this.natives.has(chain) || round.sent[chain]?.native) continue
			runs.push(this.env.time(`native ${chain}`, async () => {
				if (await this.commitNativeBlock(chain, round.block)) await this.mark('native', [chain])
			}))
		}
		return runs
	}

	// The due chains the Chainlink rail still owes this round. A mark is only the gateway's word that
	// it took the trigger: one older than CRE_RETRY_AFTER with no vote of the Chainlink relay on chain
	// for the round's block did not deliver, and the chain goes out again.
	private async creTargets(round: Round): Promise<string[]> {
		const now = this.env.now()
		const owed = await Promise.all(round.due.map(async (chain) => {
			const at = round.sent[chain]?.cre
			if (at === undefined) return true
			if (now - at < CRE_RETRY_AFTER || !CHAINS[chain]?.cre) return false
			try {
				const [applied, vote] = await Promise.all([
					this.view(chain, ADDRESSES.oracle, ORACLE, 'get_block_hash', [round.block]),
					this.view(chain, ADDRESSES.oracle, ORACLE, 'committer_votes', [ADDRESSES.creRelay, round.block]),
				])
				if (BigInt(applied[0]) !== 0n || BigInt(vote[0]) !== 0n) return false
				console.log(`${chain}: no Chainlink vote for block ${round.block} ${Math.floor((now - at) / 60)} min after the trigger, it goes out again`)
				return true
			} catch (error) {
				console.error(`${chain}: Chainlink vote unreadable, not triggered again: ${brief(error)}`)
				return false
			}
		}))
		return round.due.filter((_, i) => owed[i])
	}

	// The CRE path goes alongside LZ, best-effort, for the same chains and the same block
	private async triggerCre(round: Round): Promise<void> {
		const targets = await this.creTargets(round)
		if (!targets.length) return void console.log('CRE: nothing left to trigger in this round')
		const accepted = await this.env
			.time('cre trigger', () => this.chainlink.triggerBroadcast(targets, round.block))
			.catch((error) => (console.error(`CRE trigger failed: ${brief(error)}`), false))
		// Only what the trigger carried is sent: a chain the planner could not reach stays owed
		const covered = this.chainlink.covered
		if (accepted) await this.mark('cre', covered ? targets.filter((chain) => covered.includes(chain)) : targets)
	}

	// allSettled keeps the errors in the order the runs were given, as the Python keeper raised them
	private async settle(runs: Promise<unknown>[]): Promise<unknown[]> {
		return (await Promise.allSettled(runs)).flatMap((outcome) => (outcome.status === 'rejected' ? [outcome.reason] : []))
	}

	// Raised last, so a failed send costs neither the other islands, the CRE trigger nor the header check
	private raise(errors: unknown[]): void {
		if (!errors.length) return
		const notes = errors.map((e) => [...((e as NotedError).notes ?? []), `${nameOf(e)}: ${brief(e)}`].join('; '))
		const error: NotedError = new Error([`${errors.length} blockhash send(s) failed`, ...notes].join('\n'))
		error.notes = notes
		throw error
	}

	private async checkHeaders(): Promise<void> {
		if (!(await this.shouldCheckHeaders())) return
		console.log('Checking for missing block headers...')
		await this.env.time('headers', () => this.submitBlockHeaders())
	}

	// The whole cycle in one run, for where a run has no time limit
	async runOnce(): Promise<void> {
		console.log('='.repeat(60))
		console.log('Starting keeper cycle')
		// Blocks are cached for one run only: the native step fetches ~70 new ones every attempt
		this.blocks.clear()
		const { round, statuses } = await this.env.time('statuses', () => this.beginRound())
		let errors: unknown[] = []
		if (round?.due.length) {
			console.log(`Broadcasting needed for ${round.due.length} chains: ${round.due.join(', ')}`)
			errors = await this.settle([...this.lzRuns(round, statuses), ...this.nativeRuns(round)])
			await this.triggerCre(round)
		} else {
			console.log('No chains require broadcasting at this time')
		}
		await this.checkHeaders()
		console.log('Keeper cycle complete')
		console.log('='.repeat(60))
		this.raise(errors)
	}

	// The cycle in four parts, each short enough for a run with a time limit. They share the round
	// in the store: whichever runs first pins the block, the others send the same one.
	async runLz(): Promise<void> {
		const { round, statuses } = await this.env.time('statuses', () => this.beginRound())
		if (!round?.due.length) return void console.log('No chains require broadcasting at this time')
		console.log(`Broadcasting needed for ${round.due.length} chains: ${round.due.join(', ')}`)
		this.raise(await this.settle(this.lzRuns(round, statuses)))
	}

	async runCre(): Promise<void> {
		const round = await this.env.time('round', () => this.joinRound())
		if (!round?.due.length) return void console.log('No chains require broadcasting at this time')
		await this.triggerCre(round)
	}

	async runNative(): Promise<void> {
		this.blocks.clear()
		const round = await this.env.time('round', () => this.joinRound())
		if (!round?.due.length) return void console.log('No chains require broadcasting at this time')
		this.raise(await this.settle(this.nativeRuns(round)))
	}

	async runHeaders(): Promise<void> {
		this.blocks.clear()
		await this.checkHeaders()
	}
}
