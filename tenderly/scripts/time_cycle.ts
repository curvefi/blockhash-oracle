// Runs one keeper cycle locally as a dry run and reports where the time went: every read and quote
// is real, every send is simulated. Then estimates what waiting for the receipts would add.
//
//   uv run --env-file .env -- bun run tenderly/scripts/time_cycle.ts [--address 0x..] [--not-funded] [--kit <dir>]
//
// from the blockhash-oracle repo. RPC URLs are the action's own (config.ts), with ANKR_API_KEY and
// DRPC_API_KEY from the environment; nothing is signed.

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { CHAINS, CRE } from '../actions/config'
import { rpcUrls, runCycle } from '../actions/keeper'
import { Env, brief } from '../actions/runtime'

const arg = (name: string, fallback: string) => {
	const i = process.argv.indexOf(name)
	return i > 0 ? process.argv[i + 1] : fallback
}
const KIT = arg('--kit', 'C:/workspace/curve/curve-audit-tools/deploy-2026-12')
const settings = JSON.parse(readFileSync(join(KIT, 'deploy_settings.json'), 'utf8')) as { deployer: string }

const rpcUrl = rpcUrls(async (name) => process.env[name] ?? '')

const memory = new Map<string, unknown>()
const env = new Env({
	rpcUrl,
	signer: null,
	address: arg('--address', settings.deployer), // a stand-in: the keeper's own key does not exist yet
	store: { get: async (key) => memory.get(key) ?? null, put: async (key, value) => void memory.set(key, value) },
	dryRun: true,
	assumeFunded: !process.argv.includes('--not-funded'),
	gatewayUrl: CRE.gatewayUrl,
	workflowId: CRE.workflowId,
})

// Seconds per block over the last 50 blocks: how long one receipt takes at best
const blockTime = async (chain: string): Promise<number | null> => {
	try {
		const provider = await env.provider(chain)
		const head = await provider.getBlock('latest')
		const back = head && (await provider.getBlock(head.number - 50))
		return head && back ? (head.timestamp - back.timestamp) / 50 : null
	} catch {
		return null
	}
}

const main = async () => {
	const started = Date.now()
	let failure: unknown
	try {
		await runCycle(env)
	} catch (error) {
		failure = error
	}
	const dry = (Date.now() - started) / 1000
	console.log(`\n== dry cycle: ${dry.toFixed(1)}s (all reads, quotes and simulations; no receipt waits)`)
	if (failure) console.log(`   the cycle ended with: ${brief(failure)}`)

	const perChain = new Map<string, number>()
	for (const tx of env.planned) perChain.set(tx.chain, (perChain.get(tx.chain) ?? 0) + 1)
	console.log(`== ${env.planned.length} transactions on ${perChain.size} chains would be sent`)
	for (const tx of env.planned) console.log(`   ${tx.chain.padEnd(13)} ${tx.label}${tx.note ? `  [${tx.note}]` : ''}`)

	// A receipt needs the next block or two; sends on one chain wait one after another
	const times = await Promise.all([...perChain.keys()].map(async (chain) => [chain, await blockTime(chain)] as const))
	let sum = 0
	let longest = 0
	for (const [chain, seconds] of times) {
		const wait = perChain.get(chain)! * 2 * (seconds ?? 12)
		sum += wait
		longest = Math.max(longest, wait)
		console.log(`   ${chain.padEnd(13)} block every ${seconds === null ? '?' : seconds.toFixed(1)}s, ${perChain.get(chain)} tx: about ${wait.toFixed(0)}s of waiting`)
	}
	console.log(`== receipt waits, two blocks each: ${sum.toFixed(0)}s if chains wait in turn, ${longest.toFixed(0)}s if they wait side by side`)
	console.log(`== a real cycle: about ${(dry + longest).toFixed(0)}s to ${(dry + sum).toFixed(0)}s; chains: ${Object.keys(CHAINS).length}`)
}

main().then(() => process.exit(0))
