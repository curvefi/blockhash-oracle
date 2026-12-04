// A measurement, not part of the keeper: what a run on Tenderly is short of, a CPU or the network.
// It sends nothing and needs only the two RPC key secrets. Remove it with its spec in tenderly.yaml.

import os from 'node:os'
import type { ActionFn, Context } from '@tenderly/actions'
import { ZeroAddress, keccak256 } from 'ethers'
import { CHAINS } from './config'
import { rpcUrls, storage } from './keeper'
import { Env, brief, loopLag } from './runtime'

// The chains the keeper sends from, one on dRPC, one on a public RPC
const HUBS = ['ethereum', 'arbitrum', 'avalanche', 'base', 'bsc', 'optimism', 'polygon', 'taiko', 'mantle']
const BUDGET_MS = 22_000 // no new step after this: the run is killed at 30 s
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))
const s = (ms: number) => (ms / 1000).toFixed(2)

// What a stretch of work took on the clock, on the CPU, and how late the timers ran through it
const measure = async <T>(run: () => Promise<T> | T): Promise<{ wall: number; cpu: number; late: number; value: T }> => {
	const start = Date.now()
	const cpu = process.cpuUsage()
	const lag = loopLag()
	const value = await run()
	const used = process.cpuUsage(cpu)
	return { wall: Date.now() - start, cpu: (used.user + used.system) / 1000, late: lag.stop().total, value }
}

// The same work every time, no input or output: 1 kB hashed 300 times, about 0.03 s on a desktop
const burn = () => {
	let data = new Uint8Array(1024)
	for (let i = 0; i < 300; i++) data = Buffer.from(keccak256(data).slice(2).repeat(32), 'hex')
}

const timeOf = async (run: () => Promise<unknown>): Promise<string> => {
	const start = Date.now()
	try {
		await run()
		return `${s(Date.now() - start)}s`
	} catch (error) {
		return `failed after ${s(Date.now() - start)}s (${brief(error)})`
	}
}

export const probe = async (env: Env, extra: Record<string, () => Promise<unknown>> = {}): Promise<void> => {
	const started = Date.now()
	const inTime = () => Date.now() - started < BUDGET_MS
	console.log(`node ${process.version}, ${os.cpus().length} CPUs, ${Math.round(os.totalmem() / 2 ** 20)} MB, lambda memory ${process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE ?? 'not set'}, region ${process.env.AWS_REGION ?? 'not set'}`)

	// 1. Pure CPU work. On the clock much longer than on the CPU: the process gets a share of a CPU.
	for (let round = 1; round <= 3; round++) {
		const { wall, cpu } = await measure(burn)
		console.log(`cpu work, round ${round}: ${s(wall)}s on the clock, ${s(cpu)}s on the CPU`)
	}

	// 2. Nothing to do for a second: timers late here mean the process is held back even when idle
	const idle = await measure(() => sleep(1000))
	console.log(`idle second: ${s(idle.wall)}s on the clock, timers late by ${s(idle.late)}s`)

	// 3. One request at a time: the network alone. The first to a chain opens the connection.
	for (const chain of HUBS) {
		if (!inTime()) break
		const provider = await env.provider(chain)
		const times: string[] = []
		for (let i = 0; i < 3; i++) times.push(await timeOf(() => provider.send('eth_blockNumber', [])))
		console.log(`one at a time, ${chain.padEnd(10)} ${times.join('  ')}`)
	}

	// 4. Every chain at the same moment, as the keeper's status check does
	if (inTime()) {
		const chains = Object.keys(CHAINS)
		const each: number[] = []
		const all = await measure(() =>
			Promise.all(chains.map(async (chain) => {
				const start = Date.now()
				await (await env.provider(chain)).send('eth_blockNumber', []).catch(() => undefined)
				each.push(Date.now() - start)
			})),
		)
		each.sort((a, b) => a - b)
		console.log(`${chains.length} chains side by side: ${s(all.wall)}s on the clock, ${s(all.cpu)}s on the CPU, timers late by ${s(all.late)}s; a request took ${s(each[Math.floor(each.length / 2)])}s in the middle, ${s(each[each.length - 1])}s at worst`)
	}

	// 5. The native commit's read: 64 Ethereum blocks, 16 at a time
	if (inTime()) {
		const provider = await env.provider('ethereum')
		const head = Number(await provider.send('eth_blockNumber', []))
		const numbers = Array.from({ length: 64 }, (_, i) => head - 100 - i)
		let bytes = 0
		const blocks = await measure(async () => {
			for (let i = 0; i < numbers.length; i += 16) {
				const batch = await Promise.all(numbers.slice(i, i + 16).map((n) => provider.send('eth_getBlockByNumber', ['0x' + n.toString(16), false])))
				bytes += JSON.stringify(batch).length
			}
		})
		console.log(`64 Ethereum blocks: ${s(blocks.wall)}s on the clock, ${s(blocks.cpu)}s on the CPU, timers late by ${s(blocks.late)}s, ${Math.round(bytes / 1024)} kB`)
	}

	// 6. What is not an RPC
	for (const [label, run] of Object.entries(extra)) {
		if (!inTime()) break
		console.log(`${label}: ${await timeOf(run)}`)
	}
	console.log(`probe took ${s(Date.now() - started)}s`)
}

export const run: ActionFn = async (context: Context) => {
	const store = storage(context)
	const env = new Env({
		rpcUrl: rpcUrls((name) => context.secrets.get(name)),
		signer: null,
		address: ZeroAddress,
		store,
		dryRun: true,
		gatewayUrl: '',
		workflowId: '',
	})
	await probe(env, {
		'storage read': () => store.get('probe'),
		'price fetch': () => fetch('https://coins.llama.fi/prices/current/coingecko:ethereum', { signal: AbortSignal.timeout(5000) }).then((r) => r.text()),
	})
}
