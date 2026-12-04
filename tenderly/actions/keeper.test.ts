import { afterEach, beforeEach, describe, expect, it } from 'bun:test'
import type { Context } from '@tenderly/actions'
import { FetchRequest, Wallet, type FetchRequest as Request } from 'ethers'
import { ADDRESSES, CHAINS, CRE, LZ_ISLANDS, NATIVE } from './config'
import { cycle, failureMessage, keeperWallet, requestTable, rpcUrls, storage } from './keeper'
import { Revert, World } from './testing'

const KEY = 'SECRETKEY' // both RPC keys

const RELAY_ABI = [
	'function read_enabled() view returns (bool)',
	'function quote_broadcast_fees(uint32[] _target_eids, uint128 _lz_receive_gas_limit) view returns (uint256[])',
	'function quote_read_fee(uint128 _read_gas_limit, uint128 _value) view returns (uint256)',
]
const ORACLE_ABI = [
	'function last_confirmed_block_number() view returns (uint256)',
	'function last_confirmed_header() view returns (tuple(bytes32 block_hash, bytes32 parent_hash, bytes32 state_root, bytes32 receipt_root, uint256 block_number, uint256 timestamp))',
]

type Payload = { id: number; method: string; params: unknown[] }

const answer = (world: World, chain: string, { id, method, params }: Payload) => {
	try {
		return { jsonrpc: '2.0', id, result: world.answer(chain, method, params) }
	} catch (error) {
		if (error instanceof Revert) return { jsonrpc: '2.0', id, error: { code: 3, message: `execution reverted: ${error.message}`, data: '0x' } }
		return { jsonrpc: '2.0', id, error: { code: -32000, message: (error as Error).message } }
	}
}

// A Tenderly run over `world`: cycle builds its own Env from config and secrets, so its RPC URLs are
// answered by `world` in ethers' transport. A raw transaction fails the way a dead connection does, URL and all.
const makeContext = (world: World, without: string[] = [], extra: Record<string, string> = {}): Context => {
	const secrets: Record<string, string> = {
		KEEPER_PRIVATE_KEY: Wallet.createRandom().privateKey,
		ANKR_API_KEY: KEY,
		DRPC_API_KEY: KEY,
		...extra,
	}
	for (const name of without) delete secrets[name]
	const url = rpcUrls(async () => KEY)
	const chains = new Map<string, string>()
	FetchRequest.registerGetUrl(async (request: Request) => {
		if (!chains.size) for (const chain of Object.keys(CHAINS)) chains.set(await url(chain), chain)
		const chain = chains.get(request.url)
		if (!chain) throw new Error(`request to an RPC URL no chain has`)
		const payload = JSON.parse(new TextDecoder().decode(request.body ?? new Uint8Array()))
		const payloads: Payload[] = Array.isArray(payload) ? payload : [payload]
		if (payloads.some((p) => p.method === 'eth_sendRawTransaction')) throw new Error(`request to ${request.url} failed, reason: socket hang up`)
		const results = payloads.map((p) => answer(world, chain, p))
		const body = new TextEncoder().encode(JSON.stringify(Array.isArray(payload) ? results : results[0]))
		return { statusCode: 200, statusMessage: 'OK', headers: { 'content-type': 'application/json' }, body }
	})
	return {
		secrets: { get: async (key: string) => secrets[key] ?? Promise.reject(new Error(`no secret ${key}`)) },
		storage: {
			getJson: async (key: string) => world.store.get(key) ?? {},
			putJson: async (key: string, value: unknown) => void world.store.set(key, value),
		},
	} as unknown as Context
}

const realFetch = globalThis.fetch
// No test may reach the real gateway: config's CRE values are stood in for, and put back after
const realCre = { ...CRE }
beforeEach(() => void Object.assign(CRE, { gatewayUrl: 'https://gateway.test', workflowId: 'ab'.repeat(32) }))
afterEach(() => {
	FetchRequest.registerGetUrl(FetchRequest.createGetUrlFunc())
	globalThis.fetch = realFetch
	Object.assign(CRE, realCre)
})

const failure = async (run: Promise<unknown>): Promise<Error> => {
	try {
		await run
	} catch (error) {
		return error as Error
	}
	throw new Error('did not throw')
}

// What the Python scheduler's alert carried, the failed run carries here: Tenderly shows its error
describe('a failed cycle', () => {
	it('an exception without notes is still alerted', async () => {
		const world = new World()
		const native = [...NATIVE]
		NATIVE.push('sonic')
		CHAINS.sonic.nativeCommitter = '0x' + 'c0'.repeat(20)
		try {
			const error = await failure(cycle(makeContext(world)))

			expect(String(error)).toContain('Error: sonic: no native committer wrapper')
		} finally {
			NATIVE.splice(0, NATIVE.length, ...native)
			delete CHAINS.sonic.nativeCommitter
		}
	})

	it('notes are listed in the alert', async () => {
		const world = new World()
		globalThis.fetch = (async () => { throw new Error('no network in tests') }) as unknown as typeof fetch // token prices
		world.head.ethereum = 26_546_372
		// Every oracle a week and more behind, every relay able to pay: each island's hub sends and fails
		world.contract('*', ADDRESSES.oracle, ORACLE_ABI, {
			last_confirmed_block_number: () => 1,
			last_confirmed_header: () => ['0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), 1, 0],
		})
		world.contract('*', ADDRESSES.lzRelay, RELAY_ABI, {
			read_enabled: () => true,
			quote_broadcast_fees: (eids: bigint[]) => eids.map(() => 100n),
			quote_read_fee: (_gas: bigint, value: bigint) => value + 7n,
		})
		// taiko's committer is not there: its read fails, the seventh failure

		const error = await failure(cycle(makeContext(world)))

		const hubs = [...LZ_ISLANDS.map((island) => island[0]), 'taiko']
		expect(error.message).toContain(`${hubs.length} blockhash send(s) failed`)
		for (const chain of hubs) expect(error.message).toContain(`Chain: ${chain};`)
		expect(error.message).not.toContain(KEY)
		expect(error.message).not.toContain('rpc.ankr.com')
		expect(error.message).not.toContain('drpc.org')
	})
})

// Every oracle a block behind the head: nothing is due, nothing is stale
const quiet = (world: World) => {
	world.head.ethereum = 26_546_372
	const header = ['0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), 26_546_371, 0]
	world.contract('*', ADDRESSES.oracle, ORACLE_ABI, { last_confirmed_block_number: () => 26_546_371, last_confirmed_header: () => header })
	world.contract('*', ADDRESSES.lzRelay, RELAY_ABI, { read_enabled: () => true })
}

describe('the run as the alert', () => {
	it('a cycle with nothing to do and nothing wrong ends green', async () => {
		const world = new World()
		quiet(world)
		await cycle(makeContext(world))
	})

	it('runs with no workflow named in config: that rail is optional', async () => {
		CRE.workflowId = ''
		const world = new World()
		quiet(world)
		await cycle(makeContext(world))
	})

	it('sends nothing with DRY_RUN set: the send that fails live is only simulated', async () => {
		const due = () => {
			const world = new World()
			quiet(world)
			// arbitrum's oracle is just past its weekly frequency: its hub reads for the island
			world.contract('arbitrum', ADDRESSES.oracle, ORACLE_ABI, { last_confirmed_block_number: () => 26_546_372 - 50_500 })
			world.contract('*', ADDRESSES.lzRelay, RELAY_ABI, {
				quote_broadcast_fees: (eids: bigint[]) => eids.map(() => 100n),
				quote_read_fee: (_gas: bigint, value: bigint) => value + 7n,
			})
			return world
		}

		const live = await failure(cycle(makeContext(due())))
		expect(live.message).toContain('Chain: arbitrum;')

		// the fake world still alerts (no Chainlink vote, no real header), but no send was tried
		const dry = await failure(cycle(makeContext(due(), [], { DRY_RUN: 'true' })))
		expect(dry.message).not.toContain('send(s) failed')
		expect(dry.message).not.toContain('Chain: arbitrum;')
	})

	it('fails on an alert raised during the cycle, though nothing threw', async () => {
		const world = new World()
		globalThis.fetch = (async () => { throw new Error('no network in tests') }) as unknown as typeof fetch // token prices
		quiet(world)
		// arbitrum's oracle is past twice its weekly frequency and its hub cannot read: nothing is sent, and that is alerted
		world.contract('arbitrum', ADDRESSES.oracle, ORACLE_ABI, { last_confirmed_block_number: () => 26_546_372 - 108_000 })
		world.contract('*', ADDRESSES.lzRelay, RELAY_ABI, { read_enabled: () => false })

		const error = await failure(cycle(makeContext(world)))

		expect(error.message).toContain('ALERT Oracle confirmation stalled: arbitrum')
		expect(error.message).toContain('ALERT Blockhash broadcast skipped')
		expect(error.message).not.toContain('send(s) failed')
		expect(error.message).not.toContain(KEY)
	})

	it('does not fail again while the same alert is held back', async () => {
		const world = new World()
		globalThis.fetch = (async () => { throw new Error('no network in tests') }) as unknown as typeof fetch
		quiet(world)
		world.contract('arbitrum', ADDRESSES.oracle, ORACLE_ABI, { last_confirmed_block_number: () => 26_546_372 - 7200 })
		world.contract('*', ADDRESSES.lzRelay, RELAY_ABI, { read_enabled: () => false })
		const context = makeContext(world)
		await failure(cycle(context))
		await cycle(context)
	})

	it('fails when Ethereum cannot be read: nothing would count as due', async () => {
		const world = new World()
		quiet(world)
		world.rpc('ethereum', 'eth_blockNumber', () => {
			throw new Error('node down')
		})

		const error = await failure(cycle(makeContext(world)))

		expect(error.message).toContain('ALERT Ethereum unreadable: no chain was checked this cycle')
	})

	it('fails when a header cannot be submitted', async () => {
		const world = new World()
		quiet(world)
		// base holds a header for an older block than its last confirmed one; the fake block is no real header
		const stale = ['0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), '0x' + '00'.repeat(32), 5, 0]
		world.contract('base', ADDRESSES.oracle, ORACLE_ABI, { last_confirmed_header: () => stale })

		const error = await failure(cycle(makeContext(world)))

		expect(error.message).toContain('ALERT Block header not submitted: base:')
	})

	it('lists the error first, then the alerts', () => {
		const message = failureMessage(new Error('request to https://rpc.test/x/SECRETKEY failed'), [{ topic: 'Oracle stale', message: 'base' }])
		expect(message).toBe('request to <url> failed\nALERT Oracle stale: base')
	})
})

describe('the keeper key', () => {
	const key = Wallet.createRandom().privateKey

	it('is taken with or without 0x, and with the whitespace a paste leaves', () => {
		const address = new Wallet(key).address
		for (const secret of [key, key.slice(2), ` ${key}
`]) expect(keeperWallet(secret).address).toBe(address)
	})

	it('a value that is no key is refused without being quoted', () => {
		for (const secret of [`"${key}"`, key.slice(0, -1), `KEEPER_PRIVATE_KEY=${key}`, 'test test test junk']) {
			let message = ''
			try {
				keeperWallet(secret)
			} catch (error) {
				message = (error as Error).message
			}
			expect(message).toContain('KEEPER_PRIVATE_KEY is not a private key')
			expect(message).not.toContain(key.slice(4, 20))
			expect(message).not.toContain('junk')
		}
	})
})

describe('RPC URLs', () => {
	it('fills the key a URL names from its secret, read once for all chains', async () => {
		const asked: string[] = []
		const url = rpcUrls(async (name) => (asked.push(name), `key-of-${name}`))

		expect(await url('arbitrum')).toBe('https://rpc.ankr.com/arbitrum/key-of-ANKR_API_KEY')
		expect(await url('optimism')).toBe('https://lb.drpc.org/ogrpc?network=optimism&dkey=key-of-DRPC_API_KEY')
		expect(await url('base')).toContain('key-of-ANKR_API_KEY')
		expect(asked).toEqual(['ANKR_API_KEY', 'DRPC_API_KEY'])
	})

	it('a public URL needs no secret', async () => {
		const url = rpcUrls(async (name) => Promise.reject(new Error(`no secret ${name}`)))

		expect(await url('mantle')).toBe('https://rpc.mantle.xyz')
		expect((await failure(url('base'))).message).toBe('no secret ANKR_API_KEY')
	})

	it('every chain has a URL, and no URL carries a key', () => {
		for (const { name, rpc } of Object.values(CHAINS)) expect(rpc.replace(/\{(ANKR|DRPC)_API_KEY\}/, '')).toMatch(/^https:\/\/[a-z0-9.-]+(\/[a-z_]*\/?|\/ogrpc\?network=[a-z]+&dkey=)?$/)
	})
})

describe('the store over Tenderly Storage', () => {
	const over = (answer: unknown) => storage({ storage: { getJson: async () => answer } } as unknown as Context)

	it('reads a key that is not there as null, whatever the service answers for it', async () => {
		for (const answer of [{}, null, undefined, '', 0]) expect(await over(answer).get('key')).toBeNull()
	})

	it('reads back zero as zero', async () => {
		expect(await over({ v: 0 }).get('key')).toBe(0)
		expect(await over({ v: { a: 1 } }).get('key')).toEqual({ a: 1 })
	})
})

describe('the request table', () => {
	it('lists the chain that took longest first and counts what was not answered with 200', () => {
		const lines = requestTable(new Map([
			['base', [{ ms: 100, status: 200 }]],
			['ethereum', [{ ms: 300, status: 200 }, { ms: 1200, status: 429 }, { ms: 200, status: 200 }]],
			['kava', []],
		]))
		expect(lines).toEqual([
			'4 RPC requests',
			'  ethereum         3 requests, median 0.30s, slowest 1.20s, summed 1.7s, 1 not answered with 200',
			'  base             1 requests, median 0.10s, slowest 0.10s, summed 0.1s',
		])
	})
})
