import { describe, expect, it } from 'bun:test'
import { Contract, FetchRequest, Wallet } from 'ethers'
import { ADDRESSES } from './config'
import { brief, isRevert, loopLag, timedGetUrl, type HttpCall } from './runtime'
import { Revert, World } from './testing'

const ABI = ['function last_confirmed_block_number() view returns (uint256)']

describe('the fake world', () => {
	it('answers a contract read through a real provider', async () => {
		const world = new World()
		world.contract('arbitrum', ADDRESSES.oracle, ABI, { last_confirmed_block_number: () => 42n })
		const provider = await world.env().provider('arbitrum')
		const { Contract } = await import('ethers')
		expect(await new Contract(ADDRESSES.oracle, ABI, provider).last_confirmed_block_number()).toBe(42n)
		expect(world.callsTo('arbitrum', 'last_confirmed_block_number')).toHaveLength(1)
	})
})

describe('Env.read', () => {
	it('retries a node failure and gives up after three attempts', async () => {
		const world = new World()
		let attempts = 0
		const env = world.env()
		await expect(env.read('thing', async () => { attempts++; throw new Error('down') })).rejects.toThrow('thing: down')
		expect(attempts).toBe(3)
	})

	it('retries a contract read the node failed to answer: ethers calls that a call exception too', async () => {
		const world = new World()
		let attempts = 0
		world.contract('arbitrum', ADDRESSES.oracle, ABI, {
			last_confirmed_block_number: () => {
				if (++attempts < 3) throw new Error('rate limit exceeded')
				return 42n
			},
		})
		const env = world.env()
		const oracle = new Contract(ADDRESSES.oracle, ABI, await env.provider('arbitrum'))
		expect(await env.read('oracle', () => oracle.last_confirmed_block_number())).toBe(42n)
		expect(attempts).toBe(3)
	})

	it('does not retry an error another attempt cannot change, and keeps its code', async () => {
		const world = new World()
		let attempts = 0
		const failing = async () => {
			attempts++
			throw Object.assign(new Error('could not decode result data'), { code: 'BAD_DATA' })
		}
		const error = await world.env().read('thing', failing).catch((e) => e)
		expect(attempts).toBe(1)
		expect(error.code).toBe('BAD_DATA')
		expect(error.revert).toBe(false)
	})

	it('does not retry a revert', async () => {
		const world = new World()
		let attempts = 0
		world.contract('arbitrum', ADDRESSES.oracle, ABI, { last_confirmed_block_number: () => { attempts++; throw new Revert('no') } })
		const env = world.env()
		const provider = await env.provider('arbitrum')
		const { Contract } = await import('ethers')
		const oracle = new Contract(ADDRESSES.oracle, ABI, provider)
		await expect(env.read('oracle', () => oracle.last_confirmed_block_number())).rejects.toThrow()
		expect(attempts).toBe(1)
	})
})

describe('Env.gasPriceParams', () => {
	it('adds 20% to the gas price on a chain without a base fee', async () => {
		const world = new World()
		world.gasPrice.bsc = 1000n
		expect(await world.env().gasPriceParams('bsc')).toEqual({ gasPrice: 1200n })
	})

	it('caps at the gas price plus 20% and tips what it holds above the base fee', async () => {
		const world = new World()
		world.gasPrice.base = 1000n
		world.baseFee.base = 900n
		expect(await world.env().gasPriceParams('base')).toEqual({ maxFeePerGas: 1200n, maxPriorityFeePerGas: 100n })
	})

	it('never tips under a tenth of the base fee, and the cap covers base fee and tip', async () => {
		const world = new World()
		world.gasPrice.base = 1000n
		world.baseFee.base = 1500n
		expect(await world.env().gasPriceParams('base')).toEqual({ maxFeePerGas: 1650n, maxPriorityFeePerGas: 150n })
	})

	it('floors the tip when the node suggests none', async () => {
		const world = new World()
		world.gasPrice.arbitrum = 1000n
		world.baseFee.arbitrum = 1000n
		expect(await world.env().gasPriceParams('arbitrum')).toEqual({ maxFeePerGas: 1200n, maxPriorityFeePerGas: 100n })
	})

	it('tips one wei at least where the base fee is zero', async () => {
		const world = new World()
		world.gasPrice.bsc = 0n
		world.baseFee.bsc = 0n
		expect(await world.env().gasPriceParams('bsc')).toEqual({ maxFeePerGas: 1n, maxPriorityFeePerGas: 1n })
	})
})

describe('Env.send in a dry run', () => {
	it('records the transaction with its simulated gas and sends nothing', async () => {
		const world = new World()
		world.gasEstimate = 123_456n
		const env = world.env({ dryRun: true })
		const receipt = await env.send('arbitrum', { to: ADDRESSES.lzRelay, data: '0x', value: 5n }, 'a request')
		expect(receipt.dryRun).toBe(true)
		expect(env.planned).toEqual([{ chain: 'arbitrum', label: 'a request', to: ADDRESSES.lzRelay, value: 5n, gas: 123_456n, note: undefined }])
		expect(world.sent).toHaveLength(0)
	})

	it('notes a failed simulation instead of throwing', async () => {
		const world = new World()
		world.rpc('arbitrum', 'eth_estimateGas', () => { throw new Revert('nope') })
		const env = world.env({ dryRun: true })
		await env.send('arbitrum', { to: ADDRESSES.lzRelay, data: '0x' }, 'a request')
		expect(env.planned[0].gas).toBeNull()
		expect(env.planned[0].note).toContain('simulation failed')
	})

	it('takes a revert under a balance override as a revert, a node that fails as not simulated', async () => {
		const world = new World()
		const env = world.env({ dryRun: true, assumeFunded: true })
		world.rpc('arbitrum', 'eth_estimateGas', () => { throw new Revert('Read not enabled') })
		await expect(env.estimateGas('arbitrum', { to: ADDRESSES.lzRelay, data: '0x' })).rejects.toThrow()
		world.rpc('arbitrum', 'eth_estimateGas', () => { throw new Error('too many arguments, want at most 2') })
		expect(await env.estimateGas('arbitrum', { to: ADDRESSES.lzRelay, data: '0x' })).toBeNull()
	})

	it('counts the keeper as funded only when told to', async () => {
		const world = new World()
		world.balances.arbitrum = { [world.address.toLowerCase()]: 7n }
		expect(await world.env({ dryRun: true }).balance('arbitrum')).toBe(7n)
		expect(await world.env({ dryRun: true, assumeFunded: true }).balance('arbitrum')).toBe(10n ** 24n)
	})
})

describe('Env.alert', () => {
	it('sends one alert per key every three hours', async () => {
		const world = new World()
		const env = world.env()
		await env.alert('stale:arbitrum', 'Oracle stale', 'first')
		await env.alert('stale:arbitrum', 'Oracle stale', 'second')
		await env.alert('stale:base', 'Oracle stale', 'another key')
		expect(world.alerts.map((a) => a.message)).toEqual(['first', 'another key'])
		world.now += 3 * 3600 + 1
		await env.alert('stale:arbitrum', 'Oracle stale', 'third')
		expect(world.alerts.map((a) => a.message)).toEqual(['first', 'another key', 'third'])
	})

	it('never throws and still alerts when the store is down', async () => {
		const world = new World()
		const down = async () => { throw new Error('store down') }
		const env = world.env({ store: { get: down, put: down } })
		await env.alert('key', 'topic', 'message')
		expect(world.alerts.map((a) => a.message)).toEqual(['message'])
	})

	it('keeps what got through for the run to fail on', async () => {
		const world = new World()
		const env = world.env()
		await env.alert('a', 'topic', 'first')
		await env.alert('a', 'topic', 'held back')
		expect(env.alerts).toEqual([{ key: 'a', topic: 'topic', message: 'first' }])
	})
})

// The real send path: a signed transaction through the fake node
const sender = () => {
	const world = new World()
	const wallet = Wallet.createRandom()
	const env = world.env({ signer: wallet, address: wallet.address, receiptTimeoutMs: 150 }, true)
	return { world, wallet, env }
}
const transfer = { to: ADDRESSES.creRelay, data: '0x', value: 5n }

describe('Env.send for real', () => {
	it('signs at the last mined nonce, not the pending one, with half again the estimated gas', async () => {
		const { world, wallet, env } = sender()
		world.nonces.arbitrum = { latest: 7, pending: 9 }
		world.gasEstimate = 100_000n
		const receipt = await env.send('arbitrum', transfer, 'a top-up')
		expect(world.broadcasts).toHaveLength(1)
		const { tx } = world.broadcasts[0]
		expect(receipt).toEqual({ hash: tx.hash as string, gasUsed: 21_000n, dryRun: false })
		expect([tx.nonce, tx.gasLimit, tx.value, tx.from, tx.chainId]).toEqual([7, 150_000n, 5n, wallet.address, 42161n])
	})

	it('refuses a send the wallet cannot pay for, says what is missing, and leaves the chain open to the next one', async () => {
		const { world, wallet, env } = sender()
		world.gasEstimate = 100_000n // a limit of 150,000 at 1.2 gwei: 0.00018 and the 5 wei sent
		world.balances.arbitrum = { [wallet.address.toLowerCase()]: 10n ** 14n }

		const error = await env.send('arbitrum', transfer, 'a header').catch((e) => e as Error)

		expect((error as Error).message).toBe('arbitrum: a header not sent, the keeper holds 0.0001 ETH there and it needs up to 0.000180000000000005')
		expect(world.broadcasts).toHaveLength(0)
		world.balances.arbitrum = { [wallet.address.toLowerCase()]: 10n ** 16n }
		await env.send('arbitrum', transfer, 'the next one')
		expect(world.broadcasts).toHaveLength(1)
	})

	it('counts the nonce itself for the next send of the run', async () => {
		const { world, env } = sender()
		world.nonces.arbitrum = { latest: 7 }
		await env.send('arbitrum', transfer, 'first')
		await env.send('arbitrum', transfer, 'second')
		expect(world.broadcasts.map((b) => b.tx.nonce)).toEqual([7, 8])
	})

	it('sends a type 2 transaction where the chain has a base fee and a legacy one where it has none', async () => {
		const { world, env } = sender()
		world.gasPrice.base = 1000n
		world.baseFee.base = 900n
		world.gasPrice.kava = 1000n
		await env.send('base', transfer, 'with a base fee')
		await env.send('kava', transfer, 'without')
		const [modern, legacy] = world.broadcasts.map((b) => b.tx)
		expect([modern.type, modern.maxFeePerGas, modern.maxPriorityFeePerGas]).toEqual([2, 1200n, 100n])
		expect([legacy.type, legacy.gasPrice]).toEqual([0, 1200n])
	})

	it('sends nothing more on a chain whose transaction stayed unconfirmed, and goes on elsewhere', async () => {
		const { world, env } = sender()
		world.unmined.arbitrum = true
		await expect(env.send('arbitrum', transfer, 'a request')).rejects.toThrow('unconfirmed after 0.15s')
		await expect(env.send('arbitrum', transfer, 'a header')).rejects.toThrow('a header not sent, an earlier transaction of this run is unconfirmed there')
		await env.send('base', transfer, 'another chain')
		expect(world.broadcasts.map((b) => b.chain)).toEqual(['arbitrum', 'base'])
	})

	it('throws on a mined revert and leaves the chain usable', async () => {
		const { world, env } = sender()
		world.revertSends.arbitrum = true
		await expect(env.send('arbitrum', transfer, 'a request')).rejects.toThrow('a request reverted')
		world.revertSends.arbitrum = false
		await env.send('arbitrum', transfer, 'a header')
		expect(world.broadcasts.map((b) => b.tx.nonce)).toEqual([0, 1])
	})

	it('reports a refusal in the node\'s own words and sends nothing more there', async () => {
		const { world, env } = sender()
		world.refuseSend.arbitrum = 'max fee per gas less than block base fee'
		await expect(env.send('arbitrum', transfer, 'a request')).rejects.toThrow('a request not accepted: max fee per gas less than block base fee')
		world.refuseSend = {}
		await expect(env.send('arbitrum', transfer, 'a header')).rejects.toThrow('not sent')
		expect(world.broadcasts).toHaveLength(0)
	})

	it('lets a failed send through the queue without holding the next chain\'s', async () => {
		const { world, env } = sender()
		world.rpc('arbitrum', 'eth_estimateGas', () => { throw new Revert('nope') })
		const [first, second] = await Promise.allSettled([env.send('arbitrum', transfer, 'reverts in simulation'), env.send('base', transfer, 'fine')])
		expect([first.status, second.status]).toEqual(['rejected', 'fulfilled'])
		expect(world.broadcasts.map((b) => b.chain)).toEqual(['base'])
	})
})

describe('isRevert', () => {
	it('tells a contract refusal from a node that did not answer', () => {
		expect(isRevert({ code: 'CALL_EXCEPTION', data: '0x08c379a0', reason: 'Read not enabled' })).toBe(true)
		expect(isRevert({ code: 'CALL_EXCEPTION', data: '0x', info: { error: { message: 'execution reverted' } } })).toBe(true)
		expect(isRevert({ code: 'CALL_EXCEPTION', data: null, info: { error: { message: 'rate limit exceeded' } } })).toBe(false)
		expect(isRevert({ code: 'SERVER_ERROR' })).toBe(false)
	})
})

describe('brief', () => {
	it('strips the url an ethers error carries', () => {
		expect(brief(new Error('request to https://rpc.example/v1/SECRETKEY failed'))).toBe('request to <url> failed')
	})

	it('gives the node\'s words for a refused transaction, where ethers has none', () => {
		const error = { code: 'UNKNOWN_ERROR', shortMessage: 'could not coalesce error', info: { error: { message: 'already known' } } }
		expect(brief(error)).toBe('already known')
	})

	it('falls back to the message when the code is not a name', () => {
		expect(brief({ code: 23, message: 'The operation timed out.' })).toBe('The operation timed out.')
	})
})

describe('request timing', () => {
	it('records how long a request took and what was answered, also when no answer came', async () => {
		const calls: HttpCall[] = []
		const answered = timedGetUrl(calls, async () => ({ statusCode: 429, statusMessage: '', headers: {}, body: null }))
		expect((await answered(new FetchRequest('https://rpc.test'))).statusCode).toBe(429)
		const dead = timedGetUrl(calls, async () => {
			throw new Error('socket hang up')
		})
		await expect(dead(new FetchRequest('https://rpc.test'))).rejects.toThrow('socket hang up')
		expect(calls.map((call) => call.status)).toEqual([429, 0])
	})

	it('counts timers as late while the loop is blocked, not while it waits', async () => {
		const waiting = loopLag()
		await new Promise((resolve) => setTimeout(resolve, 200))
		expect(waiting.stop().total).toBeLessThan(100)
		const blocked = loopLag()
		const until = Date.now() + 300
		while (Date.now() < until);
		expect(blocked.stop().total).toBeGreaterThan(200)
	})
})
