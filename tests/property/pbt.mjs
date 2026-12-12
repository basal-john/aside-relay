/** Deterministic property runner with composable, lazy shrink trees. */
import { inspect } from 'node:util'

function random(seed) {
  let state = 2166136261
  for (const char of seed) state = Math.imul(state ^ char.codePointAt(0), 16777619)
  return () => {
    state = (state + 0x6d2b79f5) | 0
    let bits = Math.imul(state ^ (state >>> 15), state | 1)
    bits ^= bits + Math.imul(bits ^ (bits >>> 7), bits | 61)
    return ((bits ^ (bits >>> 14)) >>> 0) / 0x1_0000_0000
  }
}

function example(value, children = function* () {}) {
  return { value, children }
}

function mapExample(node, transform) {
  return example(transform(node.value), function* () {
    for (const child of node.children()) yield mapExample(child, transform)
  })
}

function generator(draw) {
  return { draw, map: transform => generator(rng => mapExample(draw(rng), transform)) }
}

function number(value, target, midpoint, simplify) {
  return example(value, function* () {
    if (value === target) return
    yield number(target, target, midpoint, simplify)
    const simpler = simplify?.(value)
    if (Math.min(target, value) < simpler && simpler < Math.max(target, value)) {
      yield number(simpler, target, midpoint, simplify)
    }
    let candidate = target
    while (true) {
      const next = midpoint(candidate, value)
      if (next === candidate || next === value) return
      yield number(next, target, midpoint, simplify)
      candidate = next
    }
  })
}

export function ints(low = -1000, high = 1000) {
  if (!Number.isSafeInteger(low) || !Number.isSafeInteger(high) || !Number.isSafeInteger(high - low + 1) || low > high) {
    throw new RangeError('expected an ordered safe integer range')
  }
  const target = Math.min(high, Math.max(low, 0))
  return generator(rng => number(low + Math.floor(rng() * (high - low + 1)), target, (a, b) => a + Math.floor((b - a) / 2)))
}

export function floats(low = -1000, high = 1000) {
  if (!Number.isFinite(high - low) || low > high) throw new RangeError('expected an ordered, finite float range')
  const target = Math.min(high, Math.max(low, 0))
  return generator(rng => number(low + rng() * (high - low), target, (a, b) => a + (b - a) / 2, Math.trunc))
}

export function sampled_from(values) {
  const options = Array.from(values)
  return ints(0, options.length - 1).map(index => options[index])
}

export function bools() {
  return sampled_from([false, true])
}

export function one_of(...generators) {
  if (generators.length === 0) throw new RangeError('expected at least one generator')
  return generator(rng => {
    const index = Math.floor(rng() * generators.length)
    const seed = String(rng())
    function branch(choice) {
      const node = generators[choice].draw(random(seed))
      return example(node.value, function* () {
        for (let earlier = 0; earlier < choice; earlier++) yield branch(earlier)
        yield* node.children()
      })
    }
    return branch(index)
  })
}

function sequence(items, minimum) {
  return example(items.map(node => node.value), function* () {
    if (minimum !== undefined) {
      for (let size = items.length - minimum; size > 0; size = Math.floor(size / 2)) {
        for (let start = 0; start + size <= items.length; start++) {
          yield sequence([...items.slice(0, start), ...items.slice(start + size)], minimum)
        }
      }
    }
    for (const [index, node] of items.entries()) {
      for (const child of node.children()) {
        yield sequence([...items.slice(0, index), child, ...items.slice(index + 1)], minimum)
      }
    }
  })
}

export function lists(item, minSize = 0, maxSize = 8) {
  const length = ints(minSize, maxSize)
  if (minSize < 0) throw new RangeError('negative list size')
  return generator(rng => sequence(Array.from({ length: length.draw(rng).value }, () => item.draw(rng)), minSize))
}

export function tuple(...generators) {
  return generator(rng => sequence(generators.map(item => item.draw(rng))))
}

export function dicts(keys, values, maxSize = 8) {
  if (values !== undefined) return lists(tuple(keys, values), 0, maxSize).map(Object.fromEntries)
  const fields = Object.entries(keys)
  return tuple(...fields.map(([, item]) => item))
    .map(items => Object.fromEntries(fields.map(([key], i) => [key, items[i]])))
}

const tokens = [...'abcXYZ019-_ .', 'é', '漢', '🙂', '\u0301', '\0', '\t', '\r', '\n', '\x1b[31m', '..',
  '/', '\\', '<', '>', '&', ';', "'", '"', '{', '}', '%', '#', '?']

export function text(minSize = 0, maxSize = 16, alphabet = tokens) {
  return lists(sampled_from(alphabet), minSize, maxSize).map(parts => parts.join(''))
}

export function urls() {
  return tuple(sampled_from(['https://example.test/', 'http://example.test/', 'javascript:', 'file:///tmp/',
    'data:text/plain,', 'http://[', 'not a URL ']), text()).map(parts => parts.join(''))
}

export function paths() {
  return lists(one_of(text(1, 12, 'abc019-_'), sampled_from(['..', '.', '.hidden', 'symlink', 'a'.repeat(256)])), 1, 5)
    .map(parts => parts.join('/'))
}

export function session_ids() {
  return tuple(sampled_from(['a', '-', '_']), text(11, 63, 'abAB019-_')).map(parts => parts.join(''))
}

export class PropertyFailure extends Error {
  constructor(name, seed, index, counterexample, cause) {
    super(`${name}: PBT_SEED=${JSON.stringify(seed)}, case=${index}, minimal counterexample=${inspect(counterexample, { depth: null, maxArrayLength: null, maxStringLength: null })}`, { cause })
    this.name = 'PropertyFailure'
    this.counterexample = counterexample
  }
}

async function failure(prop, node) {
  try {
    if (await prop(...structuredClone(node.value)) === false) return new Error('property returned false')
  } catch (error) {
    return error instanceof Error ? error : new Error('property threw a non-Error value', { cause: error })
  }
}

function failureSite(error) {
  return error.stack?.split('\n').find(line => /^\s+at /.test(line))
}

async function shrink(prop, node, error, maxShrinks) {
  const site = failureSite(error)
  while (true) {
    let reduced = false
    for (const candidate of node.children()) {
      if (maxShrinks-- <= 0) return [node.value, error]
      const reason = await failure(prop, candidate)
      if (reason?.constructor === error.constructor && failureSite(reason) === site) {
        node = candidate
        error = reason
        reduced = true
        break
      }
    }
    if (!reduced) return [node.value, error]
  }
}

export async function forall(name, generators, prop, cases = 100, { maxShrinks = 1000 } = {}) {
  const seed = process.env.PBT_SEED ?? '334c2d6'
  const rng = random(`${seed}:${name}`)
  const inputs = tuple(...generators)
  for (let index = 1; index <= cases; index++) {
    const node = inputs.draw(rng)
    const error = await failure(prop, node)
    if (error) {
      const [minimal, cause] = await shrink(prop, node, error, maxShrinks)
      throw new PropertyFailure(name, seed, index, minimal, cause)
    }
  }
  return cases
}
