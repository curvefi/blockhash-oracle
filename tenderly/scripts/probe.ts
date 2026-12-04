// The probe action's measurements from this machine, to set beside a run of it on Tenderly.
//
//   uv run --env-file .env -- bun run tenderly/scripts/probe.ts
//
// from the blockhash-oracle repo. Sends nothing; ANKR_API_KEY and DRPC_API_KEY come from the environment.

import { rpcUrls } from '../actions/keeper'
import { probe } from '../actions/probe'
import { Env } from '../actions/runtime'

const env = new Env({
	rpcUrl: rpcUrls(async (name) => process.env[name] ?? ''),
	signer: null,
	address: '0x' + '0'.repeat(40),
	store: { get: async () => null, put: async () => undefined },
	dryRun: true,
	gatewayUrl: '',
	workflowId: '',
})

probe(env, {
	'price fetch': () => fetch('https://coins.llama.fi/prices/current/coingecko:ethereum', { signal: AbortSignal.timeout(5000) }).then((r) => r.text()),
}).then(() => process.exit(0))
