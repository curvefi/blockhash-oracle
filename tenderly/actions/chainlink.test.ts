import { afterAll, afterEach, beforeAll, describe, expect, it, spyOn } from 'bun:test'
import { createHash } from 'crypto'
import { Signature, Wallet, verifyMessage } from 'ethers'
import { ChainlinkKeeper, buildCreRequest, createCreJwt, stableStringify, type Group } from './chainlink'
import { ADDRESSES, CCIP_ISLANDS, CHAINS } from './config'
import type { Env } from './runtime'
import { World } from './testing'

const RELAY_ABI = [
	'function forwarder_address() view returns (address)',
	'function quote_broadcast_fees(uint64[] _target_chain_selectors, uint256 _ccip_receive_gas_limit) view returns (uint256[])',
]
const ZERO = '0x' + '0'.repeat(40)
const FORWARDER = '0x' + '1'.repeat(40)
const RELAY = ADDRESSES.creRelay.toLowerCase()
const wallet = Wallet.createRandom()

const selector = (chain: string): string => CHAINS[chain].cre!.ccipSelector
const chainOf = (sel: bigint): string => Object.keys(CHAINS).find((chain) => CHAINS[chain].cre?.ccipSelector === sel.toString())!
const buffered = (fee: bigint): bigint => (fee * 120n) / 100n
const hex = (value: bigint): string => '0x' + value.toString(16)
const decode = (part: string): string => Buffer.from(part, 'base64url').toString()
const sha256 = (text: string): string => createHash('sha256').update(text).digest('hex')

// A relay on `chain` quoting `fees` per target chain (0 where it has no lane); a source only with a forwarder
const makeRelay = (world: World, chain: string, fees: Record<string, bigint> = {}, forwarder = true): void =>
	world.contract(chain, ADDRESSES.creRelay, RELAY_ABI, {
		forwarder_address: () => (forwarder ? FORWARDER : ZERO),
		quote_broadcast_fees: (selectors: bigint[]) => Array.from(selectors, (sel) => fees[chainOf(sel)] ?? 0n),
	})

// Neither the relay nor the keeper's wallet on `chain` can pay anything
const poor = (world: World, chain: string): void => {
	world.balances[chain] = { [RELAY]: 0n, [world.address.toLowerCase()]: 0n }
}

const makeKeeper = async (world: World, env: Env = world.env()): Promise<ChainlinkKeeper> => {
	const keeper = new ChainlinkKeeper(env)
	await keeper.init()
	return keeper
}

// The group a relay on `chain` sends for `fees` (unbuffered, per target); no fees = its own report only
const group = (chain: string, fees: Record<string, bigint> = {}): Group => {
	const names = Object.keys(fees)
	return { chain, selectors: names.map(selector), names, fees: names.map((name) => buffered(fees[name])) }
}

// Every findBroadcaster call, with `exclude` copied at call time since the planner keeps adding to it
const recordFinds = (keeper: ChainlinkKeeper) => {
	const calls: { candidates: string[]; targets: string[]; exclude: string[] }[] = []
	const find = keeper.findBroadcaster.bind(keeper)
	keeper.findBroadcaster = (candidates, targets, exclude = new Set()) => {
		calls.push({ candidates: [...candidates], targets: [...targets], exclude: [...exclude] })
		return find(candidates, targets, exclude)
	}
	return calls
}

const realFetch = globalThis.fetch
type Posted = { url: string; headers: Record<string, string>; body: string; sentBefore: number }

// The gateway: records what reaches it and answers `status`
const stubFetch = (world: World, status = 200, text = 'accepted'): Posted[] => {
	const posted: Posted[] = []
	globalThis.fetch = (async (url: string, init: RequestInit) => {
		posted.push({ url: String(url), headers: init.headers as Record<string, string>, body: String(init.body), sentBefore: world.sent.length })
		return new Response(text, { status })
	}) as unknown as typeof fetch
	return posted
}

const signingEnv = (world: World, options: Parameters<World['env']>[0] = {}): Env =>
	world.env({ signer: wallet, address: wallet.address, ...options })

const topics = (world: World): string[] => world.alerts.map((alert) => alert.topic)

let log: ReturnType<typeof spyOn>
beforeAll(() => {
	log = spyOn(console, 'log').mockImplementation(() => undefined)
})
afterAll(() => log.mockRestore())
afterEach(() => {
	globalThis.fetch = realFetch
})

// CCIP_ISLANDS[2]: base, fraxtal, celo, xdc, arc
describe('ChainlinkKeeper.planBroadcast', () => {
	it('single chain covers everything', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n, celo: 200n })
		makeRelay(world, 'fraxtal')
		const keeper = await makeKeeper(world)
		const calls = recordFinds(keeper)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'celo'])

		expect(groups).toEqual([group('base', { fraxtal: 100n, celo: 200n })])
		expect(calls.map(({ targets, exclude }) => [targets, exclude])).toEqual([[['fraxtal', 'celo'], []]])
	})

	it('two rounds needed for full coverage', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		makeRelay(world, 'xdc', { celo: 50n })
		const keeper = await makeKeeper(world)
		const calls = recordFinds(keeper)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'celo'])

		expect(groups).toEqual([group('base', { fraxtal: 100n }), group('xdc', { celo: 50n })])
		expect(calls.map(({ targets, exclude }) => [targets, exclude])).toEqual([
			[['fraxtal', 'celo'], []],
			[['celo'], ['base']],
		])
	})

	it('zero reach candidate is skipped for a later one that reaches', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'xdc', { celo: 100n })
		const keeper = await makeKeeper(world)
		const calls = recordFinds(keeper)

		const { groups } = await keeper.planBroadcast(['celo'])

		expect(groups).toEqual([group('xdc', { celo: 100n })])
		expect(calls.map(({ targets, exclude }) => [targets, exclude])).toEqual([
			[['celo'], []],
			[['celo'], ['base']],
		])
	})

	it('unreachable forwarder target gets direct commit group', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		makeRelay(world, 'xdc')
		makeRelay(world, 'celo')
		// celo's node answers no balances, so no round can pick it and the leftover pass must commit it
		world.rpc('celo', 'eth_getBalance', () => {
			throw new Error('down')
		})
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'celo'])

		expect(groups).toEqual([group('base', { fraxtal: 100n }), group('celo')])
	})

	it('unreachable non forwarder target is dropped', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'celo'])

		expect(groups).toEqual([group('base', { fraxtal: 100n })])
	})

	it('nothing reachable direct commits forwarder targets', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'xdc')
		makeRelay(world, 'celo')
		world.rpc('celo', 'eth_getBalance', () => {
			throw new Error('down')
		})
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['celo'])

		expect(groups).toEqual([group('celo')])
	})

	it('nothing reachable drops non forwarder targets', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'xdc')
		makeRelay(world, 'celo', {}, false)
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['celo'])

		expect(groups).toEqual([])
	})

	it('no targets returns empty', async () => {
		const world = new World()
		makeRelay(world, 'base')
		const keeper = await makeKeeper(world)
		const calls = recordFinds(keeper)

		const { groups } = await keeper.planBroadcast([])

		expect(groups).toEqual([])
		expect(calls).toEqual([])
	})

	it('no configured relays returns empty when nothing reachable', async () => {
		const world = new World()
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['celo'])

		expect(groups).toEqual([])
	})
})

describe('ChainlinkKeeper.findBroadcaster forwarder filter', () => {
	it('non forwarder chain never selected as source', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		makeRelay(world, 'fraxtal', { base: 1n }, false)
		const keeper = await makeKeeper(world)

		const { group: found } = await keeper.findBroadcaster(['base', 'fraxtal'], ['fraxtal'])

		expect(found).not.toBeNull()
		expect(found!.chain).toBe('base')
		expect(found!.names).toEqual(['fraxtal'])
		expect(world.callsTo('fraxtal', 'quote_broadcast_fees')).toHaveLength(0)
	})
})

// CCIP_ISLANDS[0]: avalanche, monad, unichain, sonic, ...; [1]: bsc, ..., plumephoenix, ...; [2]: base, fraxtal, celo, xdc, arc
describe('ChainlinkKeeper islands', () => {
	it('each island is planned from its own chains', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { sonic: 100n })
		makeRelay(world, 'base', { fraxtal: 100n })
		poor(world, 'avalanche')
		poor(world, 'base')
		const keeper = await makeKeeper(world)
		const calls = recordFinds(keeper)

		await keeper.planBroadcast(['sonic', 'fraxtal'])

		// ethereum is always configured here, so the stranded pair is also offered to the fallback
		expect(calls.map(({ candidates, targets }) => [candidates, targets])).toEqual([
			[CCIP_ISLANDS[0], ['sonic']],
			[CCIP_ISLANDS[2], ['fraxtal']],
			[['ethereum'], ['sonic', 'fraxtal']],
		])
	})

	it('first candidate that can pay is the source', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { sonic: 100n })
		makeRelay(world, 'monad', { sonic: 1n })
		const keeper = await makeKeeper(world)

		const { group: found } = await keeper.findBroadcaster(['avalanche', 'monad', 'sonic'], ['sonic'])

		expect([found!.chain, found!.selectors, found!.names]).toEqual(['avalanche', [selector('sonic')], ['sonic']])
		// candidates are quoted at once in the port: the cheaper monad is asked, and still loses to the earlier avalanche
		expect(world.callsTo('monad', 'quote_broadcast_fees')).toHaveLength(1)
	})

	it('candidate that cannot pay is passed over', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { sonic: 100n })
		makeRelay(world, 'monad', { sonic: 70n })
		poor(world, 'avalanche')
		const keeper = await makeKeeper(world)

		const { group: found } = await keeper.findBroadcaster(['avalanche', 'monad', 'sonic'], ['sonic'])

		expect([found!.chain, found!.names]).toEqual(['monad', ['sonic']])
	})

	it('relay outside the candidates is never asked', async () => {
		const world = new World()
		makeRelay(world, 'base', { sonic: 1n })
		makeRelay(world, 'avalanche', { sonic: 100n })
		const keeper = await makeKeeper(world)

		const { group: found } = await keeper.findBroadcaster(['avalanche', 'sonic'], ['sonic'])

		expect(found!.chain).toBe('avalanche')
		expect(world.callsTo('base', 'quote_broadcast_fees')).toHaveLength(0)
	})

	it('a lone due hub reports for itself though a later chain could reach it', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		makeRelay(world, 'monad', { avalanche: 60n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['avalanche'])

		// candidates are quoted at once in the port, so monad is asked; its lane still goes unused
		expect(groups).toEqual([group('avalanche')])
	})

	it('a due source with no lane to the rest still reports for itself', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		makeRelay(world, 'monad', { sonic: 50n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['avalanche', 'sonic'])

		expect(groups).toEqual([group('avalanche'), group('monad', { sonic: 50n })])
	})

	it('a chain its island cannot reach goes out from the fallback', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'fraxtal', {}, false)
		makeRelay(world, 'ethereum', { fraxtal: 70n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal'])

		expect(groups).toEqual([group('ethereum', { fraxtal: 70n })])
		expect(world.alerts).toEqual([
			{
				key: 'cre_fallback_used:fraxtal',
				topic: 'CRE report sent from the fallback chain',
				message: 'ethereum sends the Chainlink vote to fraxtal: no chain of their island reaches them',
			},
		])
	})

	it('the fallback group holds only what the fallback reaches', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'fraxtal', {}, false)
		makeRelay(world, 'xdc', {}, false)
		makeRelay(world, 'ethereum', { fraxtal: 70n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'xdc'])

		expect(groups).toEqual([group('ethereum', { fraxtal: 70n })])
		expect(world.alerts.filter((alert) => alert.topic === 'Chains left without a Chainlink vote').map((alert) => alert.message)).toEqual([
			'xdc: neither their island, a report of their own nor ethereum can deliver',
		])
	})

	it('a forwarder chain no island chain can pay for reports for itself not through the fallback', async () => {
		const world = new World()
		makeRelay(world, 'avalanche', { unichain: 50n, sonic: 50n })
		makeRelay(world, 'unichain', {}, false)
		makeRelay(world, 'sonic')
		makeRelay(world, 'ethereum', { unichain: 70n, sonic: 80n })
		poor(world, 'avalanche')
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['unichain', 'sonic'])

		expect(groups).toEqual([group('sonic'), group('ethereum', { unichain: 70n })])
	})

	it('a forwarder chain reports for itself before the fallback is asked', async () => {
		const world = new World()
		makeRelay(world, 'avalanche')
		makeRelay(world, 'sonic')
		makeRelay(world, 'ethereum', { sonic: 70n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['sonic'])

		expect(groups).toEqual([group('sonic')])
		expect(world.callsTo('ethereum', 'quote_broadcast_fees')).toHaveLength(0)
	})

	it('chains two islands cannot reach share one fallback report', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'fraxtal', {}, false)
		makeRelay(world, 'bsc')
		makeRelay(world, 'plumephoenix', {}, false)
		makeRelay(world, 'ethereum', { fraxtal: 70n, plumephoenix: 80n })
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal', 'plumephoenix'])

		// bsc's island comes before base's in config, so plumephoenix is stranded first
		expect(groups).toEqual([group('ethereum', { plumephoenix: 80n, fraxtal: 70n })])
	})

	it('without a fallback relay a chain its island cannot reach is left out', async () => {
		const world = new World()
		makeRelay(world, 'base')
		makeRelay(world, 'fraxtal', {}, false)
		// ethereum always has a relay here; one without a forwarder can send nothing, as if it had none
		makeRelay(world, 'ethereum', { fraxtal: 70n }, false)
		const keeper = await makeKeeper(world)

		const { groups } = await keeper.planBroadcast(['fraxtal'])

		expect(groups).toEqual([])
		expect(world.alerts.map((alert) => alert.message)).toEqual([
			'fraxtal: neither their island, a report of their own nor ethereum can deliver',
		])
	})

	it('a trigger carries ten reports and leaves the rest for the next cycle', async () => {
		const world = new World()
		const due = [...CCIP_ISLANDS[0], ...CCIP_ISLANDS[1].slice(0, 5)]
		for (const chain of due) makeRelay(world, chain)
		const keeper = await makeKeeper(world, signingEnv(world))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(due, 123)).toBe(true)

		expect(posted).toHaveLength(1)
		const input = JSON.parse(posted[0].body).params.input
		expect(input.blockNumber).toBe('123')
		expect(input.data.map((entry: { relay: { chainSelectorName: string } }) => entry.relay.chainSelectorName)).toEqual(
			due.slice(0, 10).map((chain) => CHAINS[chain].cre!.clChainName),
		)
	})
})

describe('stableStringify', () => {
	it('sorts nested keys, leaves out spaces and keeps array order', () => {
		expect(stableStringify({ b: { d: 1, c: [{ z: 1, a: 2 }, 3, 1] }, a: null })).toBe('{"a":null,"b":{"c":[{"a":2,"z":1},3,1],"d":1}}')
	})

	it('serialises a trigger request as python json.dumps with sorted keys and tight separators does', () => {
		const request = buildCreRequest(
			'ff00',
			{
				blockNumber: '123',
				data: [
					{
						relay: { chainSelectorName: 'ethereum-mainnet-base-1', contractAddress: ADDRESSES.creRelay },
						targetChains: [{ selector: '1462016016387883143', fees: '84' }],
						ccipReceiveGasLimit: '150000',
						onReportGasLimit: '950000',
					},
				],
			},
			'id-1',
		)
		expect(stableStringify(request)).toBe(
			'{"id":"id-1","jsonrpc":"2.0","method":"workflows.execute","params":{"input":{"blockNumber":"123","data":[' +
				'{"ccipReceiveGasLimit":"150000","onReportGasLimit":"950000","relay":{"chainSelectorName":"ethereum-mainnet-base-1",' +
				'"contractAddress":"0xee63829A17ABe779Bfed08769B8e2D4c5578066D"},"targetChains":[{"fees":"84","selector":"1462016016387883143"}]}]},' +
				'"workflow":{"workflowID":"ff00"}}}',
		)
	})
})

describe('createCreJwt', () => {
	const request = buildCreRequest('ff00', { blockNumber: '123', data: [] }, 'id-1')
	const now = 1_800_000_000

	it('is three base64url parts without padding', async () => {
		const jwt = await createCreJwt(request, wallet.address, (text) => wallet.signMessage(text), now)
		const parts = jwt.split('.')
		expect(parts).toHaveLength(3)
		for (const part of parts) expect(part).toMatch(/^[A-Za-z0-9_-]+$/)
	})

	it('carries the exact eth header and a sorted payload over the stable request', async () => {
		const jwt = await createCreJwt(request, wallet.address, (text) => wallet.signMessage(text), now, 'jti-1')
		const [header, payload] = jwt.split('.')
		expect(decode(header)).toBe('{"alg":"ETH","typ":"JWT"}')
		const digest = '0x' + sha256('{"id":"id-1","jsonrpc":"2.0","method":"workflows.execute","params":{"input":{"blockNumber":"123","data":[]},"workflow":{"workflowID":"ff00"}}}')
		expect(decode(payload)).toBe(`{"digest":"${digest}","exp":${now + 300},"iat":${now},"iss":"${wallet.address}","jti":"jti-1"}`)
	})

	it('is signed r s recovery id by the issuer as an ethereum personal sign of header and payload', async () => {
		const jwt = await createCreJwt(request, wallet.address, (text) => wallet.signMessage(text), now)
		const [header, payload, signature] = jwt.split('.')
		const bytes = Buffer.from(signature, 'base64url')
		expect(bytes).toHaveLength(65)
		expect([0, 1]).toContain(bytes[64])
		const sig = Signature.from({ r: '0x' + bytes.subarray(0, 32).toString('hex'), s: '0x' + bytes.subarray(32, 64).toString('hex'), v: 27 + bytes[64] })
		expect(verifyMessage(`${header}.${payload}`, sig)).toBe(wallet.address)
	})
})

describe('ChainlinkKeeper.triggerBroadcast', () => {
	it('posts the stable request with a bearer jwt over it and every amount as a string', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		const keeper = await makeKeeper(world, signingEnv(world))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(true)

		expect(posted).toHaveLength(1)
		const { url, headers, body } = posted[0]
		expect(url).toBe('https://gateway.test')
		expect(body).toBe(stableStringify(JSON.parse(body)))
		const [, payload] = headers.Authorization.replace(/^Bearer /, '').split('.')
		expect(JSON.parse(decode(payload))).toMatchObject({ digest: '0x' + sha256(body), iss: wallet.address, iat: world.now })
		const request = JSON.parse(body)
		expect(request.params.workflow).toEqual({ workflowID: 'ab'.repeat(32) })
		expect(request.params.input).toEqual({
			blockNumber: '123',
			data: [
				{
					relay: { chainSelectorName: 'ethereum-mainnet-base-1', contractAddress: ADDRESSES.creRelay },
					targetChains: [{ selector: selector('fraxtal'), fees: '120' }],
					ccipReceiveGasLimit: '150000',
					onReportGasLimit: '950000',
				},
			],
		})
		expect(world.sent).toEqual([])
	})

	it('tops up a relay short of the ccip fees before triggering', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		world.balances.base = { [RELAY]: 20n }
		const keeper = await makeKeeper(world, signingEnv(world))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(true)

		expect(world.sent).toEqual([{ chain: 'base', to: RELAY, data: '0x', value: 100n, label: 'fund CRE relay' }])
		expect(posted.map((post) => post.sentBefore)).toEqual([1])
	})

	it('refuses a top-up above half the wallet and triggers nothing', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 10n ** 18n })
		// the wallet holds 10 ETH when the planner checks and 2 ETH at the top-up, so only the trigger's own guard can stop it
		let walletReads = 0
		world.rpc('base', 'eth_getBalance', ([address]) => {
			if ((address as string).toLowerCase() === RELAY) return '0x0'
			return hex(walletReads++ === 0 ? 10n * 10n ** 18n : 2n * 10n ** 18n)
		})
		const keeper = await makeKeeper(world, signingEnv(world))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(false)

		expect(world.sent).toEqual([])
		expect(posted).toEqual([])
		expect(topics(world)).toEqual(['CRE workflow trigger failed'])
		expect(world.alerts[0].message).toContain('exceeds 50% of the hot wallet')
	})

	it('counts a non 2xx gateway answer as a failure and escalates once it is chronic', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		const keeper = await makeKeeper(world, signingEnv(world))
		stubFetch(world, 500, 'nope')

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(false)
		expect(world.store.get('cre:consecutiveFailures')).toBe(1)
		expect(world.alerts).toEqual([{ key: 'cre_trigger_failed:fraxtal', topic: 'CRE workflow trigger failed', message: 'CRE gateway answered HTTP 500: nope' }])

		await keeper.triggerBroadcast(['fraxtal'], 123)
		await keeper.triggerBroadcast(['fraxtal'], 123)
		expect(world.store.get('cre:consecutiveFailures')).toBe(3)
		expect(world.alerts.at(-1)).toEqual({
			key: 'cre_trigger_chronic',
			topic: 'CRE workflow chronically failing',
			message: '3 consecutive failures: CRE gateway answered HTTP 500: nope',
		})
	})

	it('signs and posts nothing in a dry run and counts it as accepted', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		let signed = 0
		const signer = {
			address: wallet.address,
			signTransaction: (tx: Parameters<Wallet['signTransaction']>[0]) => wallet.signTransaction(tx),
			signMessage: async (text: string) => {
				signed++
				return wallet.signMessage(text)
			},
		}
		const keeper = await makeKeeper(world, signingEnv(world, { dryRun: true, signer }))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(true)

		expect(signed).toBe(0)
		expect(posted).toEqual([])
	})

	it('returns false without planning when the gateway url or workflow id is missing', async () => {
		for (const options of [{ gatewayUrl: '' }, { workflowId: '' }]) {
			const world = new World()
			makeRelay(world, 'base', { fraxtal: 100n })
			const keeper = await makeKeeper(world, signingEnv(world, options))
			let planned = 0
			keeper.planBroadcast = async () => {
				planned++
				return { groups: [], costUsd: null }
			}
			const posted = stubFetch(world)

			expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(false)

			expect(planned).toBe(0)
			expect(world.callsTo('base', 'quote_broadcast_fees')).toHaveLength(0)
			expect(posted).toEqual([])
		}
	})
})

describe('the fee-spike alert', () => {
	const trigger = async (baseline: number | undefined, costUsd: number) => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		if (baseline !== undefined) world.store.set('cre:feeBaselineUsd', baseline)
		const env = signingEnv(world)
		env.usd = async () => costUsd
		const keeper = await makeKeeper(world, env)
		stubFetch(world)
		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(true)
		return world
	}

	it('fires when the cost exceeds three times the baseline and still broadcasts', async () => {
		const world = await trigger(3, 10)
		expect(world.alerts).toEqual([
			{
				key: 'cre_fee_spike',
				topic: 'CRE broadcast fee spike',
				message: 'CRE broadcast from base: $10.00 is 3.3x the $3.00 baseline — funding & broadcasting anyway',
			},
		])
	})

	it('stays quiet up to three times the baseline', async () => {
		const world = await trigger(4, 12)
		expect(world.alerts).toEqual([])
	})

	it('moves the baseline a fifth of the way to the cost', async () => {
		expect((await trigger(3, 10)).store.get('cre:feeBaselineUsd') as number).toBeCloseTo(4.4)
		expect((await trigger(4, 12)).store.get('cre:feeBaselineUsd') as number).toBeCloseTo(5.6)
	})

	it('takes the first cost as the baseline', async () => {
		const world = await trigger(undefined, 10)
		expect(world.store.get('cre:feeBaselineUsd')).toBe(10)
		expect(world.alerts).toEqual([])
	})
})

// Two cases the Python keeper gets wrong as well; the port no longer does
describe('ChainlinkKeeper.triggerBroadcast beyond the Python keeper', () => {
	it('counts a refusal under HTTP 200 as a failure', async () => {
		const world = new World()
		makeRelay(world, 'base', { fraxtal: 100n })
		const keeper = await makeKeeper(world, signingEnv(world))
		stubFetch(world, 200, '{"jsonrpc":"2.0","id":"1","error":{"code":-32600,"message":"Workflow not found"}}')

		expect(await keeper.triggerBroadcast(['fraxtal'], 123)).toBe(false)
		expect(world.store.get('cre:consecutiveFailures')).toBe(1)
		expect(world.alerts[0].message).toContain('CRE gateway refused the request')
	})

	it('still triggers when the gas price behind a cost figure cannot be read', async () => {
		const world = new World()
		makeRelay(world, 'arbitrum')
		world.rpc('arbitrum', 'eth_gasPrice', () => {
			throw new Error('node down')
		})
		const keeper = await makeKeeper(world, signingEnv(world))
		const posted = stubFetch(world)

		expect(await keeper.triggerBroadcast(['arbitrum'], 123)).toBe(true)
		const relays = JSON.parse(posted[0].body).params.input.data.map((entry: { relay: { chainSelectorName: string } }) => entry.relay.chainSelectorName)
		expect(relays).toEqual([CHAINS.arbitrum.cre?.clChainName])
	})
})
