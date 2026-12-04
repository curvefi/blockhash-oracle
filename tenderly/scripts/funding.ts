// What the keeper's address needs for a first full round, against what it holds on each chain.
// Runs one dry cycle (every read and quote real, nothing signed) and prices what it would send, then
// adds what the hubs of READ_THEN_BROADCAST send on to their members a cycle later.
//
//   uv run --env-file .env -- bun run tenderly/scripts/funding.ts --address 0x..
//
// from the blockhash-oracle repo. Lines of the answer start with FUND; the rest is the cycle's own log.

import { Interface } from '../actions/node_modules/ethers'
import { ADDRESSES, CHAINS, CRE, LZ_ISLANDS, READ_THEN_BROADCAST } from '../actions/config'
import { rpcUrls, runCycle } from '../actions/keeper'
import { lzReceiveGas, withBuffer } from '../actions/lz'
import { Env, brief } from '../actions/runtime'

const at = process.argv.indexOf('--address')
const address = at > 0 ? process.argv[at + 1] : ''
if (!/^0x[0-9a-fA-F]{40}$/.test(address)) throw new Error('--address 0x.. is needed')

const HEADER_GAS = 340_000n // submit_block_header, as simulated on the chains that have a hash
const SEND_ON_GAS = 250_000n // broadcast_block per member: a guess, it cannot be simulated before the hub has read
const RELAY = new Interface(['function quote_broadcast_fees(uint32[] _target_eids, uint128 _lz_receive_gas_limit) view returns (uint256[])'])
const LZ_EIDS = Object.fromEntries(Object.entries(CHAINS).filter(([, c]) => c.lzEid !== undefined).map(([name, c]) => [name, c.lzEid as number]))

// What a hub of READ_THEN_BROADCAST pays a cycle after its read, to send the hash on to every member
const sendOn = async (hub: string): Promise<{ fees: bigint; gas: bigint }> => {
	const island = LZ_ISLANDS.find((chains) => chains[0] === hub) ?? []
	const eids = island.slice(1).filter((chain) => chain in LZ_EIDS).map((chain) => LZ_EIDS[chain])
	if (!READ_THEN_BROADCAST.includes(hub) || !eids.length) return { fees: 0n, gas: 0n }
	const provider = await env.provider(hub)
	const out = await provider.call({ to: ADDRESSES.lzRelay, data: RELAY.encodeFunctionData('quote_broadcast_fees', [eids, lzReceiveGas(eids, LZ_EIDS)]) })
	const quoted: bigint[] = [...RELAY.decodeFunctionResult('quote_broadcast_fees', out)[0]]
	return { fees: quoted.reduce((sum, fee) => sum + withBuffer(fee), 0n), gas: SEND_ON_GAS * BigInt(eids.length) }
}

const env = new Env({
	rpcUrl: rpcUrls(async (name) => process.env[name] ?? ''),
	signer: null,
	address,
	store: { get: async () => null, put: async () => undefined },
	dryRun: true,
	assumeFunded: true,
	gatewayUrl: CRE.gatewayUrl,
	workflowId: CRE.workflowId,
})

const main = async () => {
	await runCycle(env).catch((error) => console.log(`the cycle ended with: ${brief(error)}`))
	const rows = await Promise.all(Object.keys(CHAINS).filter((chain) => chain !== 'ethereum' || env.planned.some((tx) => tx.chain === chain)).map(async (chain) => {
		try {
			const provider = await env.provider(chain)
			const [balance, price, later] = await Promise.all([provider.getBalance(address), env.effectiveGasPrice(chain), sendOn(chain)])
			const txs = env.planned.filter((tx) => tx.chain === chain)
			const fees = txs.reduce((sum, tx) => sum + tx.value, 0n) + later.fees
			// the keeper sets the limit at 1.5 times the estimate and the node wants it covered at the fee cap
			const gas = txs.reduce((sum, tx) => sum + (((tx.gas ?? 0n) * 15n) / 10n) * price, 0n) + ((later.gas * 15n) / 10n) * price
			// a chain with nothing to send this cycle still submits a header once its hash lands
			const header = txs.some((tx) => tx.label.startsWith('submit header')) || chain === 'ethereum' ? 0n : ((HEADER_GAS * 15n) / 10n) * price
			const need = fees + gas + header
			return { chain, balance, fees, gas: gas + header, need, usd: await env.usd(need, chain), count: txs.length }
		} catch (error) {
			return { chain, error: brief(error) }
		}
	}))
	const eth = (wei: bigint) => (Number(wei) / 1e18).toFixed(6)
	let total = 0
	console.log(`FUND ${'chain'.padEnd(13)} ${'tx'.padStart(2)} ${'fees'.padStart(11)} ${'gas'.padStart(11)} ${'one round'.padStart(11)} ${'holds'.padStart(11)} ${'short by'.padStart(11)}`)
	for (const row of rows.sort((a, b) => ('usd' in b ? (b.usd ?? 0) : 0) - ('usd' in a ? (a.usd ?? 0) : 0))) {
		if ('error' in row) {
			console.log(`FUND ${row.chain.padEnd(13)} unreadable: ${row.error}`)
			continue
		}
		total += row.usd ?? 0
		const short = row.need > row.balance ? row.need - row.balance : 0n
		console.log(`FUND ${row.chain.padEnd(13)} ${String(row.count).padStart(2)} ${eth(row.fees).padStart(11)} ${eth(row.gas).padStart(11)} ${eth(row.need).padStart(11)} ${eth(row.balance).padStart(11)} ${(short ? eth(short) : '-').padStart(11)} ${env.symbol(row.chain)}${row.usd === null ? '' : `  ($${row.usd.toFixed(2)})`}`)
	}
	console.log(`FUND one round in all: about $${total.toFixed(2)}, chains without a price not counted`)
}

main().then(() => process.exit(0))
