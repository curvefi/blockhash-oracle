// One real keeper cycle from this machine: the action's own code, with no 30 s limit.
// It runs the cycle dry first, on the keeper's real balances, lists what it would send, and sends
// only after "yes" is typed. The key is read from the environment and never printed.
//
//   uv run --env-file <file with the keeper's key> --env-file .env -- bun run tenderly/scripts/live_cycle.ts --address 0x.. [--key-env NAME]
//
// from the blockhash-oracle repo. --address is the keeper the key must belong to; --key-env names
// the variable holding the key (KEEPER_PRIVATE_KEY when left out). State the keeper keeps between
// cycles (alert times, fee baselines) is in tenderly/.keeper-store.json, so a second run continues the first.

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { CRE } from '../actions/config'
import { failureMessage, keeperWallet, rpcUrls, runCycle } from '../actions/keeper'
import { Env, type Store } from '../actions/runtime'

const arg = (name: string, fallback: string) => {
	const i = process.argv.indexOf(name)
	return i > 0 ? process.argv[i + 1] : fallback
}
const address = arg('--address', '')
const keyEnv = arg('--key-env', 'KEEPER_PRIVATE_KEY')
if (!/^0x[0-9a-fA-F]{40}$/.test(address)) throw new Error('--address 0x.. is needed: the keeper the key must belong to')
const wallet = keeperWallet(process.env[keyEnv] ?? '')
if (wallet.address.toLowerCase() !== address.toLowerCase()) throw new Error(`the key in ${keyEnv} is not the key of ${address}`)

const STORE_FILE = join(import.meta.dir, '..', '.keeper-store.json')
const fileStore = (): Store => {
	const data: Record<string, unknown> = existsSync(STORE_FILE) ? JSON.parse(readFileSync(STORE_FILE, 'utf8')) : {}
	return {
		get: async (key) => data[key] ?? null,
		put: async (key, value) => {
			data[key] = value
			writeFileSync(STORE_FILE, JSON.stringify(data, null, '\t'))
		},
	}
}
const memory = new Map<string, unknown>()
const rpcUrl = rpcUrls(async (name) => process.env[name] ?? '')
const base = { rpcUrl, address: wallet.address, gatewayUrl: CRE.gatewayUrl, workflowId: CRE.workflowId }

const ask = (question: string): Promise<string> =>
	new Promise((resolve) => {
		const lines = createInterface({ input: process.stdin, output: process.stdout })
		lines.on('close', () => resolve(''))
		lines.question(question, (answer) => {
			resolve(answer)
			lines.close()
		})
	})

const main = async () => {
	// Dry, on the real balances: a chain that is short shows here, not as a failed send
	const dry = new Env({ ...base, signer: null, dryRun: true, store: { get: async (key) => memory.get(key) ?? null, put: async (key, value) => void memory.set(key, value) } })
	await runCycle(dry).catch((error) => console.log(`the dry cycle ended with: ${failureMessage(error, [])}`))
	console.log(`\n== keeper ${wallet.address}: ${dry.planned.length} transactions on ${new Set(dry.planned.map((tx) => tx.chain)).size} chains would be sent`)
	for (const tx of dry.planned) console.log(`   ${tx.chain.padEnd(13)} ${tx.label}, value ${(Number(tx.value) / 1e18).toFixed(6)}${tx.note ? `  [${tx.note}]` : ''}`)
	for (const alert of dry.alerts) console.log(`   ALERT ${alert.topic}: ${alert.message}`)
	if (!dry.planned.length) return console.log('nothing to send')
	if ((await ask('\nsend these for real, on fresh quotes? type yes: ')).trim() !== 'yes') return console.log('stopped, nothing sent')

	const live = new Env({ ...base, signer: wallet, dryRun: false, store: fileStore() })
	let failure: unknown
	try {
		await runCycle(live)
	} catch (error) {
		failure = error
	}
	if (failure !== undefined || live.alerts.length) console.log(`\n== the cycle ended with:\n${failureMessage(failure, live.alerts)}`)
	else console.log('\n== the cycle ended clean')
}

main().then(() => process.exit(0))
