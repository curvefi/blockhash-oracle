// Per chain: does the fee read work through ethers' strict block parser, and does the token have a
// price. Reads only.
//   uv run --env-file .env -- bun run tenderly/scripts/check_chains.ts
import { CHAINS } from '../actions/config'
import { rpcUrls } from '../actions/keeper'
import { Env, brief } from '../actions/runtime'

const env = new Env({
	rpcUrl: rpcUrls(async (name) => process.env[name] ?? ''),
	signer: null, address: '0x1E554f5a9f3B9302df65Bcd3fCe390a842a1c165', store: { get: async () => null, put: async () => undefined },
	dryRun: true, gatewayUrl: '', workflowId: '',
})

const main = async () => {
	const rows = await Promise.all(Object.keys(CHAINS).map(async (chain) => {
		let fees: string
		try {
			const params = await env.gasPriceParams(chain)
			fees = 'gasPrice' in params ? `legacy ${params.gasPrice}` : `1559 cap ${params.maxFeePerGas} tip ${params.maxPriorityFeePerGas}`
		} catch (error) {
			fees = `FAILS: ${brief(error)}`
		}
		const usd = await env.usd(10n ** 18n, chain)
		return `${chain.padEnd(13)} ${fees.padEnd(60)} ${CHAINS[chain].symbol.padEnd(6)} ${usd === null ? 'NO PRICE' : '$' + usd.toFixed(4)}`
	}))
	console.log(rows.join('\n'))
}
main().then(() => process.exit(0))
