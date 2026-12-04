// Test support only: chains that answer from memory. Contract reads go through a real ethers
// provider whose transport is replaced, so the code under test builds its calls exactly as in
// production; sends are recorded instead of signed.

import { Interface, JsonRpcProvider, Network, Transaction, Wallet, type JsonRpcError, type JsonRpcPayload, type JsonRpcResult } from 'ethers'
import { CHAINS } from './config'
import { Env, type EnvOptions, type Receipt, type Tx } from './runtime'

// Throw from a handler to make the call revert; any other error is a node failure (retried by env.read)
export class Revert extends Error {}

// What a contract function answers: one value, or an array for several outputs
export type Handler = (...args: any[]) => unknown // eslint-disable-line @typescript-eslint/no-explicit-any
export type Call = { chain: string; to: string; method: string; args: unknown[] }
export type Sent = { chain: string; to: string; data: string; value: bigint; label: string }

const lower = (address: string) => address.toLowerCase()
const hex = (value: bigint | number) => '0x' + BigInt(value).toString(16)

class FakeProvider extends JsonRpcProvider {
	constructor(
		private readonly chain: string,
		private readonly world: World,
	) {
		const network = Network.from(CHAINS[chain].chainId)
		super('http://localhost:0', network, { staticNetwork: network, batchMaxCount: 1, batchStallTime: 0, cacheTimeout: -1 })
		this.pollingInterval = 5 // a receipt is looked for at once, not every 4 s
	}

	async _send(payload: JsonRpcPayload | JsonRpcPayload[]): Promise<(JsonRpcResult | JsonRpcError)[]> {
		const requests = Array.isArray(payload) ? payload : [payload]
		return requests.map(({ id, method, params }) => {
			try {
				return { id, result: this.world.answer(this.chain, method, params as unknown[]) }
			} catch (error) {
				if (error instanceof Revert) return { id, error: { code: 3, message: `execution reverted: ${error.message}`, data: '0x' } }
				return { id, error: { code: -32000, message: (error as Error).message } }
			}
		})
	}
}

export class World {
	readonly address = Wallet.createRandom().address // the keeper
	now = 1_800_000_000 // what env.now() answers; tests move it
	balances: Record<string, Record<string, bigint>> = {} // chain -> lowercase address -> wei; 1 ether when unset
	gasPrice: Record<string, bigint> = {} // 1 gwei when unset
	baseFee: Record<string, bigint | null> = {} // unset or null: a chain without EIP-1559
	head: Record<string, number> = {} // latest block number, 1000 when unset
	blocks: Record<string, Record<number, Record<string, unknown>>> = {} // chain -> number -> raw block
	gasEstimate: bigint | ((chain: string, tx: Record<string, string>) => bigint) = 100_000n
	failSend: Record<string, string> = {} // chain -> message: env.send on that chain rejects with it
	// For an Env made with `real` sends: what the node says and does with a signed transaction
	nonces: Record<string, { latest?: number; pending?: number }> = {} // 0 when unset; pending defaults to latest
	refuseSend: Record<string, string> = {} // chain -> the node's words for refusing eth_sendRawTransaction
	unmined: Record<string, boolean> = {} // chain: accepted, but no receipt ever comes
	revertSends: Record<string, boolean> = {} // chain: mined with status 0
	readonly broadcasts: { chain: string; tx: Transaction }[] = [] // every signed transaction a node accepted
	readonly calls: Call[] = [] // every contract call seen, in order
	readonly sent: Sent[] = [] // every env.send, in order
	readonly alerts: { key: string; topic: string; message: string }[] = [] // alerts that got past the rate limit
	readonly store = new Map<string, unknown>()
	private readonly contracts = new Map<string, { iface: Interface; handlers: Record<string, Handler> }>()
	private readonly raw = new Map<string, (params: unknown[]) => unknown>()
	private readonly providers = new Map<string, FakeProvider>()

	// A contract at `address` on `chain` (or on every chain with '*'): `handlers` by function name.
	// A second call for the same contract adds to or replaces its handlers.
	contract(chain: string, address: string, abi: string[], handlers: Record<string, Handler>): void {
		const key = `${chain}:${lower(address)}`
		const existing = this.contracts.get(key)
		this.contracts.set(key, { iface: new Interface(abi), handlers: { ...existing?.handlers, ...handlers } })
	}

	// Answer one JSON-RPC method on a chain yourself, e.g. to make eth_getBalance fail
	rpc(chain: string, method: string, handler: (params: unknown[]) => unknown): void {
		this.raw.set(`${chain}:${method}`, handler)
	}

	// Calls of one contract function, e.g. to assert a relay was never asked
	callsTo(chain: string, method: string): Call[] {
		return this.calls.filter((call) => call.chain === chain && call.method === method)
	}

	answer(chain: string, method: string, params: unknown[]): unknown {
		const raw = this.raw.get(`${chain}:${method}`)
		if (raw) return raw(params)
		switch (method) {
			case 'eth_chainId':
				return hex(CHAINS[chain].chainId)
			case 'eth_blockNumber':
				return hex(this.head[chain] ?? 1000)
			case 'eth_gasPrice':
				return hex(this.gasPrice[chain] ?? 1_000_000_000n)
			case 'eth_getBalance':
				return hex(this.balances[chain]?.[lower(params[0] as string)] ?? 10n ** 18n)
			case 'eth_getTransactionCount': {
				const { latest = 0, pending } = this.nonces[chain] ?? {}
				return hex(params[1] === 'pending' ? (pending ?? latest) : latest)
			}
			case 'eth_sendRawTransaction': {
				if (this.refuseSend[chain]) throw new Error(this.refuseSend[chain])
				const tx = Transaction.from(params[0] as string)
				this.broadcasts.push({ chain, tx })
				return tx.hash
			}
			case 'eth_getTransactionByHash':
				return null
			case 'eth_getTransactionReceipt': {
				const sent = this.broadcasts.find((b) => b.chain === chain && b.tx.hash === params[0])
				if (!sent || this.unmined[chain]) return null
				const number = this.head[chain] ?? 1000
				return {
					transactionHash: sent.tx.hash, transactionIndex: '0x0', blockNumber: hex(number), blockHash: '0x' + number.toString(16).padStart(64, '0'),
					from: sent.tx.from, to: sent.tx.to, contractAddress: null, cumulativeGasUsed: '0x5208', gasUsed: '0x5208', effectiveGasPrice: '0x1',
					logs: [], logsBloom: '0x' + '00'.repeat(256), status: this.revertSends[chain] ? '0x0' : '0x1', type: hex(sent.tx.type ?? 0),
				}
			}
			case 'eth_estimateGas':
				return hex(typeof this.gasEstimate === 'function' ? this.gasEstimate(chain, params[0] as Record<string, string>) : this.gasEstimate)
			case 'eth_getBlockByNumber': {
				const tag = params[0] as string
				const number = tag === 'latest' ? (this.head[chain] ?? 1000) : Number(BigInt(tag))
				const stored = this.blocks[chain]?.[number]
				if (stored) return stored
				const baseFee = this.baseFee[chain]
				return {
					number: hex(number), hash: '0x' + number.toString(16).padStart(64, '0'), parentHash: '0x' + '0'.repeat(64),
					timestamp: hex(this.now), nonce: '0x0000000000000000', difficulty: '0x0', gasLimit: '0x1c9c380', gasUsed: '0x0',
					miner: '0x' + '0'.repeat(40), extraData: '0x', transactions: [],
					...(baseFee === null || baseFee === undefined ? {} : { baseFeePerGas: hex(baseFee) }),
				}
			}
			case 'eth_call': {
				const { to, data } = params[0] as { to: string; data: string }
				const contract = this.contracts.get(`${chain}:${lower(to)}`) ?? this.contracts.get(`*:${lower(to)}`)
				if (!contract) throw new Revert(`no contract at ${to} on ${chain}`)
				const fragment = contract.iface.getFunction(data.slice(0, 10))
				if (!fragment) throw new Revert(`unknown function ${data.slice(0, 10)} at ${to} on ${chain}`)
				const args = [...contract.iface.decodeFunctionData(fragment, data)]
				this.calls.push({ chain, to: lower(to), method: fragment.name, args })
				const handler = contract.handlers[fragment.name]
				if (!handler) throw new Revert(`${fragment.name} has no handler on ${chain}`)
				const result = handler(...args)
				return contract.iface.encodeFunctionResult(fragment, fragment.outputs.length === 1 ? [result] : (result as unknown[]))
			}
			default:
				throw new Error(`fake chain ${chain} has no answer for ${method}`)
		}
	}

	// An Env over this world. Sends are recorded in `sent` and answered with a receipt; a chain in
	// `failSend` rejects instead. Pass `dryRun: true` to exercise the real dry-run path of Env.send,
	// or `real` (with a signer) for the real one: signed transactions then land in `broadcasts`.
	env(options: Partial<EnvOptions> = {}, real = false): Env {
		const env = new Env({
			rpcUrl: async () => 'http://localhost:0',
			signer: null,
			address: this.address,
			store: { get: async (key) => this.store.get(key) ?? null, put: async (key, value) => void this.store.set(key, value) },
			dryRun: false,
			gatewayUrl: 'https://gateway.test',
			workflowId: 'ab'.repeat(32),
			provider: (chain) => {
				let provider = this.providers.get(chain)
				if (!provider) this.providers.set(chain, (provider = new FakeProvider(chain, this)))
				return provider
			},
			retryDelayMs: 0,
			notify: async (text) => {
				const [topic, ...rest] = text.split('\n')
				this.alerts.push({ key: '', topic, message: rest.join('\n') })
			},
			...options,
		})
		env.now = () => this.now
		// the sink only sees topic and message: the key is filled in for an alert that got through
		const alert = env.alert.bind(env)
		env.alert = async (key, topic, message, delay) => {
			const before = this.alerts.length
			await alert(key, topic, message, delay)
			if (this.alerts.length > before) this.alerts[this.alerts.length - 1].key = key
		}
		env.usd = async () => 0 // no price lookups in tests; override per test where a price matters
		if (!options.dryRun && !real) {
			env.send = async (chain: string, tx: Tx, label: string): Promise<Receipt> => {
				if (this.failSend[chain]) throw new Error(this.failSend[chain])
				this.sent.push({ chain, to: lower(tx.to), data: tx.data, value: tx.value ?? 0n, label })
				return { hash: '0x' + (this.sent.length).toString(16).padStart(64, '0'), gasUsed: 100_000n, dryRun: false }
			}
		}
		return env
	}
}
