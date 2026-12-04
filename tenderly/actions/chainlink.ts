// The Chainlink rail (curve-burners-infra blockhash_oracle_keeper/chainlink_keeper.py): picks in each
// island the relay chain that triggers the CRE workflow, tops that relay up for CCIP fees, and posts
// the signed trigger to the CRE gateway. Also the gateway's JWT client (alg ETH, personal-signed).

import { createHash, randomUUID } from 'crypto'
import { Contract, formatEther, getAddress, getBytes } from 'ethers'
import {
	ADDRESSES, BASE_ON_REPORT_GAS, CCIP_ISLANDS, CCIP_RECEIVE_GAS_LIMIT, CCIP_SEND_GAS, CHAINS, CHRONIC_FAILURE_THRESHOLD, FALLBACK, FEE_BASELINE_ALPHA,
	FEE_BUFFER_PERCENT, FEE_SPIKE_FACTOR, FUNDING_TX_GAS, FUND_RELAY, JWT_TTL_SECONDS, KEYSTONE_FORWARDER_OVERHEAD_GAS, MAX_FUND_WALLET_PERCENT,
	MAX_REPORTS_PER_TRIGGER,
} from './config'
import { brief, type Env } from './runtime'

const RELAY_ABI = [
	'function forwarder_address() view returns (address)',
	'function quote_broadcast_fees(uint64[] _target_chain_selectors, uint256 _ccip_receive_gas_limit) view returns (uint256[])',
]

// What the Python keeper kept on `self` between cycles
const FAILURES_KEY = 'cre:consecutiveFailures'
const BASELINE_KEY = 'cre:feeBaselineUsd'

// One report: `chain`'s relay ccip-sends to `selectors`; none = it only commits on itself
export type Group = { chain: string; selectors: string[]; names: string[]; fees: bigint[] }

type Candidate =
	| { kind: 'skip'; reason: string }
	| { kind: 'poor'; reason: string }
	| { kind: 'error'; reason: string }
	| { kind: 'ok'; group: Group; line: string }

const sum = (values: bigint[]): bigint => values.reduce((total, value) => total + value, 0n)
const eth = (wei: bigint): string => Number(formatEther(wei)).toFixed(6)
const sorted = (names: string[]): string => [...names].sort().join(',')

export const reportGasLimit = (numTargets: number): number =>
	KEYSTONE_FORWARDER_OVERHEAD_GAS + BASE_ON_REPORT_GAS + numTargets * CCIP_SEND_GAS

// The targets of a group CCIP reaches (fee > 0) and the names it does not
const split = (group: Group): { reached: Group; unreached: string[] } => {
	const reached: Group = { chain: group.chain, selectors: [], names: [], fees: [] }
	const unreached: string[] = []
	const count = Math.min(group.selectors.length, group.names.length, group.fees.length)
	for (let i = 0; i < count; i++) {
		if (group.fees[i] > 0n) {
			reached.selectors.push(group.selectors[i])
			reached.names.push(group.names[i])
			reached.fees.push(group.fees[i])
		} else {
			unreached.push(group.names[i])
		}
	}
	return { reached, unreached }
}

// ─── CRE gateway client ───

// Python's json.dumps(sort_keys=True, separators=(',', ':')), i.e. json-stable-stringify
export const stableStringify = (value: unknown): string => {
	if (Array.isArray(value)) return `[${value.map(stableStringify).join(',')}]`
	if (value !== null && typeof value === 'object') {
		const object = value as Record<string, unknown>
		const keys = Object.keys(object).filter((key) => object[key] !== undefined).sort()
		return `{${keys.map((key) => `${JSON.stringify(key)}:${stableStringify(object[key])}`).join(',')}}`
	}
	return JSON.stringify(value) // throws on a bigint: pass amounts as strings
}

const b64url = (data: Uint8Array): string => Buffer.from(data).toString('base64url')

export const sha256Stable = (value: unknown): string => createHash('sha256').update(stableStringify(value)).digest('hex')

// `sign` is an Ethereum personal-sign returning r‖s‖v; the gateway wants r‖s‖recoveryId
export const createCreJwt = async (
	request: unknown,
	issuer: string,
	sign: (text: string) => Promise<string>,
	now: number,
	jti: string = randomUUID(),
): Promise<string> => {
	const header = { alg: 'ETH', typ: 'JWT' }
	const payload = { digest: '0x' + sha256Stable(request), iss: issuer, iat: now, exp: now + JWT_TTL_SECONDS, jti }
	const raw = `${b64url(Buffer.from(stableStringify(header)))}.${b64url(Buffer.from(stableStringify(payload)))}`
	const signature = getBytes(await sign(raw))
	if (signature.length !== 65) throw new Error(`signature is ${signature.length} bytes, not 65`)
	const v = signature[64]
	const recoveryId = v >= 27 ? v - 27 : v
	return `${raw}.${b64url(Buffer.concat([signature.subarray(0, 64), Buffer.from([recoveryId])]))}`
}

export type CreRequest = { jsonrpc: '2.0'; id: string; method: 'workflows.execute'; params: { input: unknown; workflow: { workflowID: string } } }

export const buildCreRequest = (workflowId: string, input: unknown, id: string = randomUUID()): CreRequest => ({
	jsonrpc: '2.0',
	id,
	method: 'workflows.execute',
	params: { input, workflow: { workflowID: workflowId } },
})

// The body must be the same stable serialisation the JWT digest was taken over
export const triggerCreWorkflow = async (
	request: CreRequest,
	issuer: string,
	sign: (text: string) => Promise<string>,
	gatewayUrl: string,
	now: number,
	timeoutMs = 30_000,
): Promise<Response> => {
	const jwt = await createCreJwt(request, issuer, sign, now)
	return fetch(gatewayUrl, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${jwt}` },
		body: stableStringify(request),
		signal: AbortSignal.timeout(timeoutMs),
	})
}

// ─── Keeper ───

// True for a JSON-RPC answer with an `error` member; a body that is not JSON is left to the status code
export const rejected = (body: string): boolean => {
	try {
		const parsed: unknown = JSON.parse(body)
		return parsed !== null && typeof parsed === 'object' && 'error' in parsed && (parsed as { error: unknown }).error != null
	} catch {
		return false
	}
}

export class ChainlinkKeeper {
	readonly relays: string[] = Object.keys(CHAINS).filter((chain) => CHAINS[chain].cre)
	readonly forwarders = new Set<string>() // only these can run onReport, so only these can be a source
	covered: string[] = [] // the chains the last trigger carried a report or a CCIP send for
	private readonly gasPrices = new Map<string, Promise<bigint>>()

	constructor(private readonly env: Env) {}

	get configured(): boolean {
		return this.relays.length > 0
	}

	// A relay whose forwarder can't be read is a CCIP target only, never a source
	async init(): Promise<void> {
		await Promise.all(
			this.relays.map(async (chain) => {
				let hasForwarder = false
				try {
					const relay = await this.relay(chain)
					const forwarder: string = await this.env.read(`${chain} forwarder_address`, () => relay.forwarder_address())
					hasForwarder = BigInt(forwarder) !== 0n
				} catch (error) {
					console.log(`${chain}: couldn't read relay forwarder_address, treating as target-only: ${brief(error)}`)
				}
				if (hasForwarder) this.forwarders.add(chain)
				console.log(
					`Initialized ${chain} CRE relay: ${ADDRESSES.creRelay} ` +
						`(cl_chain_name=${CHAINS[chain].cre?.clChainName}, forwarder=${hasForwarder ? 'yes' : 'no'})`,
				)
			}),
		)
	}

	private async relay(chain: string): Promise<Contract> {
		return new Contract(ADDRESSES.creRelay, RELAY_ABI, await this.env.provider(chain))
	}

	// One price per chain per trigger: planning asks for it many times within seconds
	private gasPrice(chain: string): Promise<bigint> {
		let price = this.gasPrices.get(chain)
		if (!price) {
			price = this.env.effectiveGasPrice(chain)
			this.gasPrices.set(chain, price)
			price.catch(() => this.gasPrices.delete(chain))
		}
		return price
	}

	private async reportGasCost(chain: string, numTargets: number): Promise<bigint> {
		return BigInt(reportGasLimit(numTargets)) * (await this.gasPrice(chain))
	}

	private async quote(chain: string, selectors: string[]): Promise<bigint[]> {
		const relay = await this.relay(chain)
		const fees = await this.env.read(`${chain} quote_broadcast_fees`, () =>
			relay.quote_broadcast_fees(selectors.map((selector) => BigInt(selector)), CCIP_RECEIVE_GAS_LIMIT),
		)
		return Array.from(fees as ArrayLike<bigint>, (fee) => BigInt(fee))
	}

	// Null if the relay, topped up from the keeper where allowed, can pay `totalFees`; else why not
	private async balancesShortfall(chain: string, totalFees: bigint): Promise<string | null> {
		const symbol = this.env.symbol(chain)
		const relayBalance = await this.env.balance(chain, ADDRESSES.creRelay)
		if (relayBalance >= totalFees) return null

		const shortfall = totalFees - relayBalance
		if (!FUND_RELAY) {
			return `relay underfunded by ${eth(shortfall)} ${symbol} (has ${eth(relayBalance)}, needs ${eth(totalFees)}); FUND_RELAY off`
		}
		const signerBalance = await this.env.balance(chain)
		// Same bug-guard as the real top-up: a top-up above this share of the wallet is a bad quote, not a real spike
		if (shortfall * 100n > signerBalance * MAX_FUND_WALLET_PERCENT) {
			return `relay top-up ${eth(shortfall)} ${symbol} exceeds ${MAX_FUND_WALLET_PERCENT}% of the signer wallet (${eth(signerBalance)})`
		}
		const signerRequired = shortfall + FUNDING_TX_GAS * (await this.gasPrice(chain)) // top-up + its gas
		if (signerBalance < signerRequired) {
			return `signer can't fund relay: needs ${eth(signerRequired)} ${symbol} (top-up ${eth(shortfall)} + gas), has ${eth(signerBalance)}`
		}
		return null
	}

	private async evaluate(chain: string, targets: string[]): Promise<Candidate> {
		try {
			const selectors: string[] = []
			const names: string[] = []
			for (const target of targets) {
				const cre = CHAINS[target]?.cre
				if (cre && target !== chain) { // don't ccip-send to self
					selectors.push(cre.ccipSelector)
					names.push(target)
				}
			}
			// A due chain with nothing else to reach still reports: onReport commits on the chain itself
			if (!selectors.length && !targets.includes(chain)) return { kind: 'skip', reason: `${chain}: no eligible CCIP target chains` }

			const baseFees = selectors.length ? await this.quote(chain, selectors) : []
			const fees = baseFees.map((fee) => (fee * FEE_BUFFER_PERCENT) / 100n)
			const totalFees = sum(fees)

			const reason = await this.balancesShortfall(chain, totalFees)
			if (reason) return { kind: 'poor', reason }

			const reportGas = await this.reportGasCost(chain, selectors.length)
			const totalCost = totalFees + reportGas
			const usd = await this.env.usd(totalCost, chain)
			const line =
				`${chain}: ${selectors.length} CCIP targets, CCIP fees: ${eth(totalFees)} + report gas: ${eth(reportGas)} = ` +
				`${eth(totalCost)} ${this.env.symbol(chain)}${usd === null ? '' : ` ($${usd.toFixed(2)} USD)`}`
			return { kind: 'ok', group: { chain, selectors, names, fees }, line }
		} catch (error) {
			return { kind: 'error', reason: `${chain}: quote error ${(error as Error)?.name ?? 'Error'}: ${brief(error)}` }
		}
	}

	// First affordable source among the forwarder chains in `candidates`, in list order. All are
	// quoted at once, but a later one only counts if every earlier one fell through.
	async findBroadcaster(
		candidates: string[],
		targets: string[],
		exclude: Set<string> = new Set(),
	): Promise<{ group: Group | null; diagnostics: string | null }> {
		if (!targets.length) return { group: null, diagnostics: null }
		console.log(`Finding CRE broadcaster for ${targets.length} target chains: ${targets.join(', ')}`)

		const eligible = candidates.filter((chain) => this.relays.includes(chain) && !exclude.has(chain) && this.forwarders.has(chain))
		const pending = eligible.map((chain) => this.evaluate(chain, targets))
		const skipped: string[] = []
		const insufficient: string[] = []
		for (const [i, chain] of eligible.entries()) {
			const result = await pending[i]
			if (result.kind === 'ok') {
				console.log(result.line)
				return { group: result.group, diagnostics: null }
			}
			if (result.kind === 'poor') {
				console.log(`${chain}: ${result.reason}`)
				insufficient.push(`${chain}: ${result.reason}`)
			} else if (result.kind === 'error') {
				console.log(`Error getting CRE quote from ${chain}: ${result.reason}`)
				skipped.push(result.reason)
			} else {
				skipped.push(result.reason)
			}
		}
		const details = insufficient.length ? insufficient : skipped
		return { group: null, diagnostics: `targets=${targets.join(', ')}; ` + (details.length ? details.join('; ') : 'no candidates') }
	}

	// Each island on its own, then one report on the fallback chain for what no island could reach
	async planBroadcast(targetChains: string[]): Promise<{ groups: Group[]; costUsd: number | null }> {
		const plans = await Promise.all(
			CCIP_ISLANDS.map((island) => this.planIsland(island, island.filter((chain) => targetChains.includes(chain)))),
		)
		const groups = plans.flatMap((plan) => plan.groups)
		let stranded = plans.flatMap((plan) => plan.stranded)

		if (stranded.length && this.relays.includes(FALLBACK)) {
			const { group } = await this.findBroadcaster([FALLBACK], stranded)
			if (group) {
				const { reached } = split(group)
				if (reached.names.length) {
					groups.push(reached)
					console.log(`CRE: ${reached.names.join(', ')} sent from ${FALLBACK}, their islands cannot reach them`)
					await this.notifyFallbackUsed(reached.names)
					stranded = stranded.filter((name) => !reached.names.includes(name))
				}
			}
		}
		if (stranded.length) {
			console.log(`CRE: no Chainlink vote for ${stranded.join(', ')} this cycle`)
			await this.notifyUnreachable(stranded)
		}

		// A token without a price, or a gas price that cannot be read, leaves the total unknown: no
		// fee-spike check rather than a partial one. The cost is for the log and that check only, so a
		// failed read here must not cost every island its report (in the Python keeper it does).
		let costUsd: number | null = null
		if (groups.length) {
			const costs = await Promise.all(
				groups.map(async (group) => {
					try {
						return await this.env.usd(sum(group.fees) + (await this.reportGasCost(group.chain, group.names.length)), group.chain)
					} catch (error) {
						console.log(`CRE: no cost figure for ${group.chain}: ${brief(error)}`)
						return null
					}
				}),
			)
			costUsd = costs.some((cost) => cost === null) ? null : costs.reduce<number>((total, cost) => total + (cost as number), 0)
		}
		return { groups, costUsd }
	}

	// Repeats the search on what is still uncovered, skipping any candidate that reaches nothing.
	// Leftovers with a forwarder commit directly (gas-only), the rest go to the fallback chain.
	private async planIsland(island: string[], targets: string[]): Promise<{ groups: Group[]; stranded: string[] }> {
		const groups: Group[] = []
		const stranded: string[] = []
		const tried = new Set<string>()
		let remaining = [...targets]

		while (remaining.length) {
			const { group, diagnostics } = await this.findBroadcaster(island, remaining, tried)
			if (!group) {
				console.log(`CRE: no broadcaster (${diagnostics})`)
				break // no untried candidate can afford or reach any of what's left
			}
			tried.add(group.chain)

			// A source that was itself due drops out here: onReport commits on it
			const { reached, unreached } = split(group)
			if (!reached.names.length) {
				if (remaining.includes(group.chain)) { // nothing to send, but its own report still commits on it
					groups.push({ chain: group.chain, selectors: [], names: [], fees: [] })
					remaining = remaining.filter((chain) => chain !== group.chain)
				}
				continue // a later candidate may still reach something
			}
			groups.push(reached)
			remaining = unreached
		}

		for (const name of remaining) {
			if (this.forwarders.has(name)) {
				groups.push({ chain: name, selectors: [], names: [], fees: [] })
				console.log(`CRE: ${name} unreachable via CCIP — direct gas-only onReport commit instead`)
			} else {
				stranded.push(name)
			}
		}
		return { groups, stranded }
	}

	// Best-effort, never throws. One trigger carries up to MAX_REPORTS_PER_TRIGGER reports; the rest
	// stay due and go out next cycle.
	async triggerBroadcast(targetChains: string[], blockNumber: number): Promise<boolean> {
		this.covered = []
		try {
			if (!this.env.gatewayUrl || !this.env.workflowId) {
				console.log('CRE trigger skipped: CRE gateway URL / workflow ID not configured')
				return false
			}
			if (!this.configured) {
				console.log('CRE trigger skipped: no chains have a CRE relay configured')
				return false
			}
			this.gasPrices.clear()

			const plan = await this.planBroadcast(targetChains)
			let groups = plan.groups
			if (!groups.length) {
				console.log('CRE trigger skipped: no viable broadcaster')
				return false
			}
			if (groups.length > MAX_REPORTS_PER_TRIGGER) {
				const deferred = groups.slice(MAX_REPORTS_PER_TRIGGER).map((group) => group.chain)
				console.log(`CRE: reports for ${deferred.join(', ')} wait for the next cycle`)
				groups = groups.slice(0, MAX_REPORTS_PER_TRIGGER)
			}

			// A high aggregate quote means market-wide fees: alert but still proceed
			await this.checkFeeSpike(groups[0].chain, plan.costUsd)

			// Read up front: no two groups share a chain, so no top-up below changes another's balance
			const relayBalances = await Promise.all(
				groups.map((group) => (sum(group.fees) > 0n ? this.env.balance(group.chain, ADDRESSES.creRelay) : Promise.resolve(0n))),
			)

			const data = []
			for (const [i, group] of groups.entries()) {
				const totalFees = sum(group.fees)
				const symbol = this.env.symbol(group.chain)
				// onReport pays CCIP fees from the relay's own balance: top up any shortfall
				if (totalFees > 0n && relayBalances[i] < totalFees) {
					const shortfall = totalFees - relayBalances[i]
					if (!FUND_RELAY) {
						throw new Error(
							`CRE relay ${ADDRESSES.creRelay} on ${group.chain} underfunded by ${eth(shortfall)} ${symbol} ` +
								`(has ${eth(relayBalances[i])}, needs ${eth(totalFees)})`,
						)
					}
					// Bug-guard: refuse an absurd top-up (garbage quote, not a real spike) that would drain the wallet
					const walletBalance = await this.env.balance(group.chain)
					if (shortfall * 100n > walletBalance * MAX_FUND_WALLET_PERCENT) {
						throw new Error(
							`CRE relay top-up ${eth(shortfall)} ${symbol} exceeds ${MAX_FUND_WALLET_PERCENT}% of the hot wallet ` +
								`(${eth(walletBalance)} ${symbol}) on ${group.chain} — likely a bad fee quote; skipping to protect the wallet`,
						)
					}
					await this.fundRelay(group.chain, shortfall)
				}

				data.push({
					relay: { chainSelectorName: CHAINS[group.chain].cre?.clChainName, contractAddress: ADDRESSES.creRelay },
					targetChains: group.selectors.map((selector, j) => ({ selector, fees: group.fees[j].toString() })),
					ccipReceiveGasLimit: String(CCIP_RECEIVE_GAS_LIMIT),
					onReportGasLimit: String(reportGasLimit(group.selectors.length)), // caps the whole forwarder tx
				})
			}

			const request = buildCreRequest(this.env.workflowId, { blockNumber: String(blockNumber), data })
			const summary = groups.map((group) => `${group.chain}->[${group.names.map((name) => `'${name}'`).join(', ')}]`).join(', ')
			console.log(`Triggering CRE workflow (${summary}, block=${blockNumber})`)
			this.covered = groups.flatMap((group) => [group.chain, ...group.names])

			if (this.env.dryRun) {
				console.log(`[dry run] CRE request: ${stableStringify(request)}`)
				console.log('[dry run] CRE trigger not signed and not sent to the gateway; counted as accepted')
				return true
			}

			const response = await triggerCreWorkflow(
				request, getAddress(this.env.address), (text) => this.env.signMessage(text), this.env.gatewayUrl, this.env.now(),
			)
			const text = await response.text()
			if (!response.ok) throw new Error(`CRE gateway answered HTTP ${response.status}: ${text.slice(0, 200)}`)
			// JSON-RPC can carry a refusal under HTTP 200
			if (rejected(text)) throw new Error(`CRE gateway refused the request: ${text.slice(0, 200)}`)
			// Only the gateway's async ack: delivery shows in each target's oracle
			console.log(`CRE workflow triggered: HTTP ${response.status}, response: ${text.slice(0, 500)}`)
			await this.save(FAILURES_KEY, 0)
			return true
		} catch (error) {
			const message = brief(error)
			console.log(`CRE trigger failed: ${message}`)
			let consecutive = 1
			try {
				consecutive = (await this.stored(FAILURES_KEY) ?? 0) + 1
			} catch (storeError) {
				console.log(`CRE: failure count unreadable: ${brief(storeError)}`)
			}
			await this.save(FAILURES_KEY, consecutive)
			await this.notifyFailure(message, targetChains, consecutive)
			return false
		}
	}

	// Sends `amount` from the keeper to the relay so onReport can pay CCIP fees
	private async fundRelay(chain: string, amount: bigint): Promise<void> {
		const receipt = await this.env.send(chain, { to: ADDRESSES.creRelay, data: '0x', value: amount }, 'fund CRE relay')
		console.log(
			`CRE: funded relay ${ADDRESSES.creRelay} on ${chain} with ${eth(amount)} ${this.env.symbol(chain)} ` +
				`(${receipt.dryRun ? 'dry run' : `tx ${receipt.hash}`})`,
		)
	}

	private async stored(key: string): Promise<number | null> {
		const value = await this.env.store.get(key)
		if (value === null || value === undefined) return null
		const number = Number(value)
		return Number.isFinite(number) ? number : null
	}

	// A dry run triggers nothing, so it leaves the failure count and the fee baseline alone
	private async save(key: string, value: number): Promise<void> {
		if (this.env.dryRun) return
		try {
			await this.env.store.put(key, value)
		} catch (error) {
			console.log(`CRE: couldn't store ${key}: ${brief(error)}`)
		}
	}

	private async notifyFallbackUsed(names: string[]): Promise<void> {
		await this.env.alert(
			`cre_fallback_used:${sorted(names)}`,
			'CRE report sent from the fallback chain',
			`${FALLBACK} sends the Chainlink vote to ${names.join(', ')}: no chain of their island reaches them`,
		)
	}

	private async notifyUnreachable(names: string[]): Promise<void> {
		await this.env.alert(
			`cre_unreachable:${sorted(names)}`,
			'Chains left without a Chainlink vote',
			`${names.join(', ')}: neither their island, a report of their own nor ${FALLBACK} can deliver`,
		)
	}

	// Once chronic, a distinct key so it isn't absorbed into the per-blip rate-limit bucket
	private async notifyFailure(message: string, targetChains: string[], consecutive: number): Promise<void> {
		const chronic = consecutive >= CHRONIC_FAILURE_THRESHOLD
		await this.env.alert(
			chronic ? 'cre_trigger_chronic' : `cre_trigger_failed:${sorted(targetChains)}`,
			chronic ? 'CRE workflow chronically failing' : 'CRE workflow trigger failed',
			chronic ? `${consecutive} consecutive failures: ${message}` : message,
		)
	}

	// Alerts but never blocks; the baseline rolls forward every cycle (slow EMA)
	private async checkFeeSpike(chain: string, costUsd: number | null): Promise<void> {
		if (costUsd === null) return
		let baseline: number | null
		try {
			baseline = await this.stored(BASELINE_KEY)
		} catch (error) {
			console.log(`CRE: fee baseline unreadable, no fee-spike check: ${brief(error)}`)
			return
		}
		if (baseline !== null && costUsd > baseline * FEE_SPIKE_FACTOR) {
			await this.env.alert(
				'cre_fee_spike',
				'CRE broadcast fee spike',
				`CRE broadcast from ${chain}: $${costUsd.toFixed(2)} is ${(costUsd / baseline).toFixed(1)}x the ` +
					`$${baseline.toFixed(2)} baseline — funding & broadcasting anyway`,
			)
		}
		await this.save(BASELINE_KEY, baseline === null ? costUsd : (1 - FEE_BASELINE_ALPHA) * baseline + FEE_BASELINE_ALPHA * costUsd)
	}
}
