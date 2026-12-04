// The keeper as Web3 Actions: what curve-burners-infra's blockhash_oracle_keeper does every 20
// minutes. A run on Tenderly gets about a fourteenth of a CPU core and 30 seconds, which the whole
// cycle does not fit, so it runs as four actions (lz, cre, native, headers) a few minutes apart;
// they share one round in Storage, so all of them send the same block. `cycle` is the whole of it
// in one run, for a machine with no time limit.

import type { ActionFn, Context } from '@tenderly/actions'
import { Wallet } from 'ethers'
import { ChainlinkKeeper } from './chainlink'
import { CHAINS, CRE, REPORT_AFTER_MS } from './config'
import { BlockhashKeeper, type NotedError } from './lz'
import { Env, brief, loopLag, type HttpCall, type Store } from './runtime'

const PRIVATE_KEY_SECRET = 'KEEPER_PRIVATE_KEY'
const DRY_RUN_SECRET = 'DRY_RUN' // 1, true or yes: every send is simulated, the key needs no funds

export type Part = 'cycle' | 'lz' | 'cre' | 'native' | 'headers'

// One part of the cycle, or all of it; throws what the keeper throws, after the timings are logged
export const runPart = async (env: Env, part: Part): Promise<void> => {
	const started = Date.now()
	const cpu = process.cpuUsage()
	const lag = loopLag()
	const s = (ms: number) => (ms / 1000).toFixed(1)
	// Timers late by far more than the CPU time means the process was held back: too small a share of
	// a CPU. Timers on time and slow requests means the network.
	const report = (state: string) => {
		const used = process.cpuUsage(cpu)
		const late = lag.read()
		console.log(`${part} ${state} ${s(Date.now() - started)}s, ${s((used.user + used.system) / 1000)}s of it on the CPU, timers late by ${s(late.total)}s in all (worst ${s(late.worst)}s)`)
		for (const { label, ms } of env.timings) console.log(`  ${s(ms).padStart(6)}s  ${label}`)
		for (const line of requestTable(env.requests)) console.log(line)
	}
	const unfinished = setTimeout(() => report('still running after'), REPORT_AFTER_MS)
	let failure: unknown
	try {
		const chainlink = new ChainlinkKeeper(env)
		// only the Chainlink side reads its relays; the other parts never call it
		if (part === 'cycle' || part === 'cre') await env.time('cre init', () => chainlink.init())
		const keeper = new BlockhashKeeper(env, chainlink)
		if (part === 'cycle') await keeper.runOnce()
		else if (part === 'lz') await keeper.runLz()
		else if (part === 'cre') await keeper.runCre()
		else if (part === 'native') await keeper.runNative()
		else await keeper.runHeaders()
	} catch (error) {
		failure = error
	}
	clearTimeout(unfinished)
	report('took')
	lag.stop()
	if (failure) throw failure
}

export const runCycle = (env: Env): Promise<void> => runPart(env, 'cycle')

// One line per chain, the slowest first. Requests run side by side, so the sums are not time on the clock.
export const requestTable = (requests: Map<string, HttpCall[]>): string[] => {
	const rows = [...requests].filter(([, calls]) => calls.length).map(([chain, calls]) => {
		const times = calls.map((call) => call.ms).sort((a, b) => a - b)
		const refused = calls.filter((call) => call.status !== 200).length
		return { chain, count: calls.length, sum: times.reduce((a, b) => a + b, 0), median: times[Math.floor(times.length / 2)], slowest: times[times.length - 1], refused }
	})
	rows.sort((a, b) => b.sum - a.sum)
	const total = rows.reduce((sum, row) => sum + row.count, 0)
	return [
		`${total} RPC requests`,
		...rows.map((row) => `  ${row.chain.padEnd(13)} ${String(row.count).padStart(4)} requests, median ${(row.median / 1000).toFixed(2)}s, slowest ${(row.slowest / 1000).toFixed(2)}s, summed ${(row.sum / 1000).toFixed(1)}s${row.refused ? `, ${row.refused} not answered with 200` : ''}`),
	]
}

// Values are wrapped, so a key Tenderly Storage does not hold reads as null whatever it answers for it
export const storage = (context: Context): Store => ({
	get: async (key) => {
		const raw: unknown = await context.storage.getJson(key)
		return raw !== null && typeof raw === 'object' && 'v' in raw ? ((raw as { v: unknown }).v ?? null) : null
	},
	put: (key, value) => context.storage.putJson(key, { v: value }),
})

// A chain's RPC URL from config, with its {NAME} filled from the secret of that name, read once per run
export const rpcUrls = (secret: (name: string) => Promise<string>) => {
	const keys = new Map<string, Promise<string>>()
	return async (chain: string): Promise<string> => {
		const template = CHAINS[chain].rpc
		const name = template.match(/\{(\w+)\}/)?.[1]
		if (!name) return template
		if (!keys.has(name)) keys.set(name, secret(name))
		return template.replace(`{${name}}`, await keys.get(name)!)
	}
}

// ethers quotes a key it cannot use in its error; this says only what is wrong with it
export const keeperWallet = (secret: string): Wallet => {
	const key = secret.trim()
	if (!/^(0x)?[0-9a-fA-F]{64}$/.test(key)) {
		const hex = /^(0x)?[0-9a-fA-F]*$/.test(key)
		throw new Error(`${PRIVATE_KEY_SECRET} is not a private key: 64 hex characters expected, it has ${key.length}${hex ? '' : ', not all of them hex'}`)
	}
	return new Wallet(key)
}

// secrets.get throws for a secret that is not set
const optionalSecret = async (context: Context, name: string): Promise<string> => {
	try {
		return await context.secrets.get(name)
	} catch {
		return ''
	}
}

// What a failed run says: the keeper's error, then every alert raised. No RPC URL in either.
export const failureMessage = (error: unknown, alerts: { topic: string; message: string }[]): string => {
	const lines: string[] = []
	if (error !== undefined) {
		// A noted summary keeps every note (each already briefed), which brief's 200 characters would cut
		const noted = (error as NotedError).notes !== undefined
		lines.push(noted ? String((error as Error).message).replace(/https?:\/\/\S+/g, '<url>') : brief(error))
	}
	for (const alert of alerts) lines.push(`ALERT ${alert.topic}: ${alert.message}`)
	return lines.join('\n')
}

const action = (part: Part): ActionFn => async (context: Context) => {
	const wallet = keeperWallet(await context.secrets.get(PRIVATE_KEY_SECRET))
	const dryRun = /^(1|true|yes)$/i.test((await optionalSecret(context, DRY_RUN_SECRET)).trim())
	const env = new Env({
		rpcUrl: rpcUrls((name) => context.secrets.get(name)),
		signer: wallet,
		address: wallet.address,
		store: storage(context),
		dryRun,
		assumeFunded: dryRun,
		gatewayUrl: CRE.gatewayUrl,
		workflowId: CRE.workflowId,
	})
	// a skipped trigger alone does not say why
	if ((part === 'cycle' || part === 'cre') && (!CRE.gatewayUrl || !CRE.workflowId)) console.log('Chainlink side off: config.ts names no gateway or no workflow')
	let failure: unknown
	try {
		await runPart(env, part)
	} catch (error) {
		failure = error
	}
	if (dryRun) console.log(`dry run: ${env.planned.length} transactions on ${new Set(env.planned.map((tx) => tx.chain)).size} chains would be sent`)
	// A failed run is how this keeper alerts: Tenderly notifies on it. An alert raised during the
	// run fails it too, or a stall the keeper noticed would end in a green run nobody reads.
	// Alerts are rate-limited per key, so a standing problem turns one run red every three hours.
	if (failure !== undefined || env.alerts.length) throw new Error(failureMessage(failure, env.alerts))
}

export const cycle = action('cycle')
export const lz = action('lz')
export const cre = action('cre')
export const native = action('native')
export const headers = action('headers')
