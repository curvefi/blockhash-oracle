// What every part of the keeper shares: providers, reads with retries, the transaction sender,
// stored state, alerts, prices and timings. Nothing here knows about islands or relays.

import { FetchRequest, JsonRpcProvider, Network, formatEther, type TransactionRequest } from 'ethers'
import { ALERT_DELAY, CHAINS, DRPC_BATCH, POLLING_MS, PRICE_TIMEOUT_MS, RECEIPT_TIMEOUT_MS, RPC_TIMEOUT_MS } from './config'

export type Tx = { to: string; data: string; value?: bigint; gasLimit?: bigint }
export type Receipt = { hash: string; gasUsed: bigint; dryRun: boolean }
export type PlannedTx = { chain: string; label: string; to: string; value: bigint; gas: bigint | null; note?: string }

// Tenderly Storage in an action, a plain map in a local run. State the Python keeper held in memory
// between cycles lives here, since every run starts from nothing.
export type Store = { get(key: string): Promise<unknown>; put(key: string, value: unknown): Promise<void> }

export type Signer = {
	address: string
	signTransaction(tx: TransactionRequest): Promise<string>
	signMessage(text: string): Promise<string>
}

export type EnvOptions = {
	rpcUrl(chain: string): Promise<string>
	signer: Signer | null // null only in a dry run
	address: string // the keeper's address; in a dry run without a key, the address it will have
	store: Store
	dryRun: boolean // simulate every send instead of signing it
	assumeFunded?: boolean // dry run only: balances of `address` count as enough, sends simulate as if funded
	gatewayUrl: string
	workflowId: string
	notify?(text: string): Promise<void> // where alerts go besides the log
	receiptTimeoutMs?: number // how long a send waits for its receipt, 20 s by default
	rpcTimeoutMs?: number // per RPC request, 8 s by default: one hung node must not hold the run
	provider?(chain: string): JsonRpcProvider // tests hand in a provider that answers locally
	retryDelayMs?: number // base wait between read attempts, a second by default
}

const FUNDED = 10n ** 24n
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

type EthersError = {
	code?: unknown
	shortMessage?: string
	reason?: string | null
	message?: string
	data?: string | null
	info?: { error?: { message?: string } }
	error?: { message?: string }
}

// RPC URLs carry API keys and ethers puts the failing URL in its errors: only this goes to a log.
// A node's own words for a refused transaction sit beside or under `info`; ethers only says UNKNOWN_ERROR.
export const brief = (error: unknown): string => {
	const e = error as EthersError
	const node = e?.code === 'UNKNOWN_ERROR' ? (e.error?.message ?? e.info?.error?.message) : undefined
	const code = typeof e?.code === 'string' ? e.code : undefined
	const text = node ?? e?.reason ?? e?.shortMessage ?? code ?? e?.message ?? String(error)
	return String(text).replace(/https?:\/\/\S+/g, '<url>').slice(0, 200)
}

// A contract's own refusal, as against a node that failed to answer: ethers files every error of an
// eth_call or eth_estimateGas under CALL_EXCEPTION, a rate limit as much as a revert
export const isRevert = (error: unknown): boolean => {
	const e = error as EthersError
	if (e?.code !== 'CALL_EXCEPTION') return false
	return (e.data != null && e.data !== '0x') || e.reason != null || /revert|invalid opcode|out of gas/i.test(e.info?.error?.message ?? '')
}

// Errors another attempt cannot change
const FINAL = new Set(['BAD_DATA', 'INSUFFICIENT_FUNDS', 'INVALID_ARGUMENT', 'UNSUPPORTED_OPERATION'])

export type ReadError = Error & { code?: unknown; revert?: boolean }

export type HttpCall = { ms: number; status: number } // status 0: no answer came
type GetUrl = ReturnType<typeof FetchRequest.createGetUrlFunc>

// ethers' own HTTP call, with how long each one took and what the node answered written to `calls`
export const timedGetUrl = (calls: HttpCall[], inner: GetUrl): GetUrl => async (request, signal) => {
	const start = Date.now()
	let status = 0
	try {
		const response = await inner(request, signal)
		status = response.statusCode
		return response
	} finally {
		calls.push({ ms: Date.now() - start, status })
	}
}

// How late a 50 ms timer fires over a stretch of work. A loop that is late by far more than the CPU
// time it used was not busy: the process was held back, which is what too small a share of a CPU does.
export const loopLag = (): { read(): { total: number; worst: number }; stop(): { total: number; worst: number } } => {
	let last = Date.now()
	let total = 0
	let worst = 0
	const tick = () => {
		const late = Date.now() - last - 50
		if (late > 20) { // under that it is the timer's own grain
			total += late
			worst = Math.max(worst, late)
		}
		last = Date.now()
	}
	const timer = setInterval(tick, 50)
	const read = () => ({ total, worst })
	return {
		read,
		stop: () => {
			clearInterval(timer)
			tick()
			return read()
		},
	}
}

export class Env {
	readonly address: string
	readonly dryRun: boolean
	readonly gatewayUrl: string
	readonly workflowId: string
	readonly store: Store
	readonly planned: PlannedTx[] = [] // what a dry run would have sent
	readonly timings: { label: string; ms: number }[] = []
	readonly alerts: { key: string; topic: string; message: string }[] = [] // alerts raised this run, past the rate limit
	readonly requests = new Map<string, HttpCall[]>() // every HTTP request to a chain's RPC this run
	private readonly stuck = new Set<string>() // chains with a transaction of this run unconfirmed: nothing more is sent there
	private readonly providers = new Map<string, Promise<JsonRpcProvider>>()
	private readonly queues = new Map<string, Promise<unknown>>() // one send at a time per chain
	private readonly nonces = new Map<string, number>()
	private priceCache: Promise<Record<string, number>> | null = null

	constructor(private readonly options: EnvOptions) {
		this.address = options.address
		this.dryRun = options.dryRun
		this.gatewayUrl = options.gatewayUrl
		this.workflowId = options.workflowId
		this.store = options.store
	}

	now(): number {
		return Math.floor(Date.now() / 1000)
	}

	provider(chain: string): Promise<JsonRpcProvider> {
		let provider = this.providers.get(chain)
		if (!provider) {
			const config = CHAINS[chain]
			if (!config) throw new Error(`no config for chain ${chain}`)
			const injected = this.options.provider
			provider = injected
				? Promise.resolve(injected(chain))
				: this.options.rpcUrl(chain).then((url) => {
						const network = Network.from(config.chainId)
						const request = new FetchRequest(url)
						request.timeout = this.options.rpcTimeoutMs ?? RPC_TIMEOUT_MS
						const calls: HttpCall[] = []
						this.requests.set(chain, calls)
						request.getUrlFunc = timedGetUrl(calls, request.getUrlFunc)
						// dRPC refuses a batch of more than three calls on the plan in use
						const created = new JsonRpcProvider(request, network, { staticNetwork: network, ...(url.includes('drpc.org') ? { batchMaxCount: DRPC_BATCH } : {}) })
						created.pollingInterval = POLLING_MS
						return created
					})
			this.providers.set(chain, provider)
		}
		return provider
	}

	// Reads only: retrying a send risks broadcasting it twice. A revert is an answer, not retried, and
	// neither is an error a second attempt cannot change. The error keeps its code and says if it was a revert.
	async read<T>(label: string, call: () => Promise<T>): Promise<T> {
		let last: unknown
		for (let attempt = 1; attempt <= 3; attempt++) {
			try {
				return await call()
			} catch (error) {
				last = error
				if (isRevert(error) || FINAL.has(String((error as EthersError).code))) break
				if (attempt < 3) await sleep(attempt * (this.options.retryDelayMs ?? 1000))
			}
		}
		const failure: ReadError = new Error(`${label}: ${brief(last)}`)
		failure.code = (last as EthersError)?.code
		failure.revert = isRevert(last)
		throw failure
	}

	async time<T>(label: string, run: () => Promise<T>): Promise<T> {
		const start = Date.now()
		try {
			return await run()
		} finally {
			this.timings.push({ label, ms: Date.now() - start })
		}
	}

	async balance(chain: string, address: string = this.address): Promise<bigint> {
		if (this.dryRun && this.options.assumeFunded && address === this.address) return FUNDED
		const provider = await this.provider(chain)
		return this.read(`${chain} balance`, () => provider.getBalance(address))
	}

	// send_transaction.py's fee choice: on an EIP-1559 chain the node's gas price plus 20% as the
	// cap and what it holds above the base fee as the tip, elsewhere the gas price plus 20%.
	// Unlike the Python keeper the tip never goes under a tenth of the base fee: a zero tip gives a
	// block builder no reason to take the transaction, and an unmined one stalls the chain's sends.
	async gasPriceParams(chain: string): Promise<{ maxFeePerGas: bigint; maxPriorityFeePerGas: bigint } | { gasPrice: bigint }> {
		const provider = await this.provider(chain)
		const [block, price] = await this.read(`${chain} fee data`, () =>
			Promise.all([provider.getBlock('latest'), provider.send('eth_gasPrice', []).then(BigInt)]),
		)
		const baseFee = block?.baseFeePerGas
		if (baseFee === null || baseFee === undefined) return { gasPrice: (price * 12n) / 10n }
		const suggested = price > baseFee ? price - baseFee : 0n
		const floor = baseFee / 10n > 0n ? baseFee / 10n : 1n
		const tip = suggested > floor ? suggested : floor
		const cap = (price * 12n) / 10n
		return { maxFeePerGas: cap > baseFee + tip ? cap : baseFee + tip, maxPriorityFeePerGas: tip }
	}

	// The price a transaction's gas limit must be covered at
	async effectiveGasPrice(chain: string): Promise<bigint> {
		const params = await this.gasPriceParams(chain)
		return 'maxFeePerGas' in params ? params.maxFeePerGas : params.gasPrice
	}

	// eth_estimateGas from the keeper's address. In a funded dry run the balance is overridden, on
	// nodes that take a state override; null where the node refuses the override.
	async estimateGas(chain: string, tx: Tx): Promise<bigint | null> {
		const provider = await this.provider(chain)
		const call = { from: this.address, to: tx.to, data: tx.data, value: '0x' + (tx.value ?? 0n).toString(16) }
		if (!(this.dryRun && this.options.assumeFunded)) {
			return this.read(`${chain} estimateGas`, () => provider.send('eth_estimateGas', [call]).then(BigInt))
		}
		const override = { [this.address]: { balance: '0x' + FUNDED.toString(16) } }
		try {
			return await this.read(`${chain} estimateGas`, () => provider.send('eth_estimateGas', [call, 'latest', override]).then(BigInt))
		} catch (error) {
			// a revert is the answer; anything else is taken as the node not simulating with an override
			if ((error as ReadError).revert) throw error
			return null
		}
	}

	// Signs and sends one transaction and waits for its receipt; a revert or a timeout throws.
	// Sends on one chain run one after another, so the nonce is counted here and never raced. Once a
	// transaction is refused or left unconfirmed, nothing more is sent on that chain in this run:
	// anything after it would only queue behind it.
	// A dry run only estimates the gas and records what it would have sent.
	send(chain: string, tx: Tx, label: string): Promise<Receipt> {
		const previous = this.queues.get(chain) ?? Promise.resolve()
		const next = previous.catch(() => undefined).then(() => this.time(`send ${chain}: ${label}`, () => this.sendNow(chain, tx, label)))
		this.queues.set(chain, next)
		return next
	}

	private async sendNow(chain: string, tx: Tx, label: string): Promise<Receipt> {
		const value = tx.value ?? 0n
		if (this.dryRun) {
			let gas: bigint | null = null
			let note: string | undefined
			try {
				gas = tx.gasLimit ?? (await this.estimateGas(chain, tx))
				if (gas === null) note = 'not simulated: the node takes no balance override'
			} catch (error) {
				note = `simulation failed: ${brief(error)}`
			}
			this.planned.push({ chain, label, to: tx.to, value, gas, note })
			console.log(`[dry run] ${chain}: ${label}, value ${formatEther(value)}, gas ${gas ?? '?'}${note ? ` (${note})` : ''}`)
			return { hash: '0x' + '0'.repeat(64), gasUsed: gas ?? 0n, dryRun: true }
		}
		const signer = this.options.signer
		if (!signer) throw new Error('no signer')
		if (this.stuck.has(chain)) throw new Error(`${chain}: ${label} not sent, an earlier transaction of this run is unconfirmed there`)
		const provider = await this.provider(chain)
		const estimate = tx.gasLimit ?? (await this.estimateGas(chain, tx))
		if (estimate === null) throw new Error(`${chain}: no gas estimate`)
		const gasLimit = tx.gasLimit ?? (estimate * 15n) / 10n
		const fees = await this.gasPriceParams(chain)
		// A transaction the wallet cannot pay for is taken by some nodes and then never mined: it is
		// refused here, with what is missing, instead of waiting for a receipt that cannot come
		const needed = value + gasLimit * ('gasPrice' in fees ? fees.gasPrice : fees.maxFeePerGas)
		const held = await this.read(`${chain} balance`, () => provider.getBalance(this.address))
		if (held < needed) {
			throw new Error(`${chain}: ${label} not sent, the keeper holds ${formatEther(held)} ${this.symbol(chain)} there and it needs up to ${formatEther(needed)}`)
		}
		// The last mined nonce, not the pending one: a transaction an earlier run left unmined is
		// replaced (or the node refuses this one), never joined by a second paid request behind it
		let nonce = this.nonces.get(chain)
		if (nonce === undefined) nonce = await this.read(`${chain} nonce`, () => provider.getTransactionCount(this.address, 'latest'))
		const signed = await signer.signTransaction({
			chainId: CHAINS[chain].chainId, to: tx.to, data: tx.data, value, gasLimit, nonce,
			...('gasPrice' in fees ? { type: 0, ...fees } : { type: 2, ...fees }),
		})
		let sent
		try {
			sent = await provider.broadcastTransaction(signed)
		} catch (error) {
			// ethers can throw here after the node took the transaction, so it counts as possibly out
			this.stuck.add(chain)
			throw new Error(`${chain}: ${label} not accepted: ${brief(error)}`)
		}
		this.nonces.set(chain, nonce + 1)
		console.log(`${chain}: ${label} sent ${sent.hash}`)
		const timeout = this.options.receiptTimeoutMs ?? RECEIPT_TIMEOUT_MS
		let receipt
		try {
			receipt = await sent.wait(1, timeout)
		} catch (error) {
			// ethers throws CALL_EXCEPTION for a mined revert: that one is settled, the nonce is spent
			if ((error as EthersError).code === 'CALL_EXCEPTION') throw new Error(`${chain}: ${label} reverted (${sent.hash})`)
			this.stuck.add(chain)
			throw new Error(`${chain}: ${label} unconfirmed after ${timeout / 1000}s (${sent.hash}): ${brief(error)}`)
		}
		if (!receipt || receipt.status !== 1) throw new Error(`${chain}: ${label} reverted (${sent.hash})`)
		return { hash: sent.hash, gasUsed: receipt.gasUsed, dryRun: false }
	}

	// send_log_with_rate_limit: one alert per key every three hours. Never throws. An alert that
	// gets through is logged, kept in `alerts` (the action fails its run on them) and handed to
	// `notify`. A store that cannot be read lets the alert through: better twice than never.
	async alert(key: string, topic: string, message: string, delay: number = ALERT_DELAY): Promise<void> {
		const storeKey = `alert:${key}`.slice(0, 900)
		let last = 0
		try {
			last = Number((await this.store.get(storeKey)) ?? 0)
		} catch (error) {
			console.log(`alert state unreadable, alerting anyway: ${brief(error)}`)
		}
		if (last > this.now() - delay) {
			console.log(`alert held back (sent ${this.now() - last}s ago): ${key}`)
			return
		}
		console.log(`ALERT ${topic}: ${message}`)
		this.alerts.push({ key, topic, message })
		try {
			if (this.options.notify && !this.dryRun) await this.options.notify(`${topic}\n${message}`)
		} catch (error) {
			console.log(`alert not delivered: ${brief(error)}`)
		}
		try {
			await this.store.put(storeKey, this.now())
		} catch (error) {
			console.log(`alert state not saved: ${brief(error)}`)
		}
	}

	// Native token prices, fetched once per run; a chain without one answers null
	async usd(wei: bigint, chain: string): Promise<number | null> {
		this.priceCache ??= (async () => {
			const ids = [...new Set(Object.values(CHAINS).map((c) => c.coingeckoId).filter((id): id is string => id !== null))]
			try {
				const url = `https://coins.llama.fi/prices/current/${ids.map((id) => `coingecko:${id}`).join(',')}`
				const response = await fetch(url, { signal: AbortSignal.timeout(PRICE_TIMEOUT_MS) })
				const coins = ((await response.json()) as { coins: Record<string, { price: number }> }).coins
				return Object.fromEntries(Object.entries(coins).map(([id, coin]) => [id.replace('coingecko:', ''), coin.price]))
			} catch (error) {
				console.log(`prices failed: ${brief(error)}`)
				return {}
			}
		})()
		const id = CHAINS[chain]?.coingeckoId
		const price = id ? (await this.priceCache)[id] : undefined
		return price === undefined ? null : (Number(wei) / 1e18) * price
	}

	symbol(chain: string): string {
		return CHAINS[chain]?.symbol ?? 'ETH'
	}

	async signMessage(text: string): Promise<string> {
		if (!this.options.signer) throw new Error('no signer')
		return this.options.signer.signMessage(text)
	}
}

// `1.2345 AVAX ($16.02)`, or without the dollars where the token has no price
export const money = async (env: Env, wei: bigint, chain: string): Promise<string> => {
	const usd = await env.usd(wei, chain)
	return `${Number(formatEther(wei)).toFixed(6)} ${env.symbol(chain)}${usd === null ? '' : ` ($${usd.toFixed(2)})`}`
}
