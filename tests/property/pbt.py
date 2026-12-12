"""Small deterministic property runner. Generators carry their own shrink trees."""

from copy import deepcopy
from dataclasses import dataclass
import inspect
import math
import os
import random


@dataclass(frozen=True)
class Example:
    value: object
    children: object = tuple

    def map(self, transform):
        return Example(transform(self.value), lambda: (x.map(transform) for x in self.children()))


@dataclass(frozen=True)
class Generator:
    draw: object

    def map(self, transform):
        return Generator(lambda rng: self.draw(rng).map(transform))


def _number(value, target, midpoint, simplify=None):
    def children():
        if target == value:
            return
        yield _number(target, target, midpoint, simplify)
        if simplify is not None:
            simpler = simplify(value)
            if min(target, value) < simpler < max(target, value):
                yield _number(simpler, target, midpoint, simplify)
        candidate = target
        while (next_value := midpoint(candidate, value)) not in (candidate, value):
            yield _number(next_value, target, midpoint, simplify)
            candidate = next_value

    return Example(value, children)


def ints(low=-1000, high=1000):
    if low > high:
        raise ValueError("empty integer range")
    target = min(high, max(low, 0))

    def midpoint(left, right):
        return left + (right - left) // 2

    return Generator(lambda rng: _number(rng.randint(low, high), target, midpoint))


def floats(low=-1000.0, high=1000.0):
    if not (math.isfinite(high - low) and low <= high):
        raise ValueError("expected an ordered, finite float range")
    target = min(high, max(low, 0.0))
    return Generator(lambda rng: _number(rng.uniform(low, high), target, lambda a, b: a + (b - a) / 2, lambda x: float(math.trunc(x))))


def sampled_from(values):
    values = tuple(values)
    return ints(0, len(values) - 1).map(values.__getitem__)


def bools():
    return sampled_from((False, True))


def one_of(*generators):
    if not generators:
        raise ValueError("expected at least one generator")

    def draw(rng):
        index = rng.randrange(len(generators))
        seed = rng.getrandbits(64)

        def branch(i):
            example = generators[i].draw(random.Random(seed))

            def children():
                yield from (branch(earlier) for earlier in range(i))
                yield from example.children()

            return Example(example.value, children)

        return branch(index)

    return Generator(draw)


def _replace(items, index, child):
    return (*items[:index], child, *items[index + 1:])


def _sequence(items, minimum=None):
    def children():
        if minimum is not None:
            removable = len(items) - minimum
            size = removable
            while size:
                for start in range(len(items) - size + 1):
                    yield _sequence(items[:start] + items[start + size:], minimum)
                size //= 2
        for index, item in enumerate(items):
            for child in item.children():
                yield _sequence(_replace(items, index, child), minimum)

    return Example(tuple(x.value for x in items), children)


def lists(generator, min_size=0, max_size=8):
    size = ints(min_size, max_size)
    if min_size < 0:
        raise ValueError("negative list size")
    return Generator(lambda rng: _sequence(
        tuple(generator.draw(rng) for _ in range(size.draw(rng).value)), min_size
    ).map(list))


def _tuple(*generators):
    return Generator(lambda rng: _sequence(tuple(g.draw(rng) for g in generators)))


def dicts(keys, values=None, max_size=8):
    if values is not None:
        return lists(_tuple(keys, values), max_size=max_size).map(dict)
    return _tuple(*keys.values()).map(lambda items: dict(zip(keys, items)))


TOKENS = (*"abcXYZ019-_ .", "é", "漢", "🙂", "\u0301", "\0", "\t", "\r", "\n",
          "\x1b[31m", "..", "/", "\\", "<", ">", "&", ";", "'", '"', "{", "}", "%", "#", "?")


def text(min_size=0, max_size=16, alphabet=TOKENS):
    return lists(sampled_from(alphabet), min_size, max_size).map("".join)


def urls():
    return _tuple(sampled_from(("https://example.test/", "http://example.test/", "javascript:",
                                "file:///tmp/", "data:text/plain,", "http://[", "not a URL ")),
                  text()).map("".join)


def paths():
    segment = one_of(text(1, 12, "abc019-_"), sampled_from(("..", ".", ".hidden", "symlink", "a" * 256)))
    return lists(segment, 1, 5).map("/".join)


def session_ids():
    return _tuple(sampled_from(("a", "-", "_")), text(11, 63, "abAB019-_")).map("".join)


class PropertyFailure(AssertionError):
    def __init__(self, name, seed, case, examples):
        self.counterexample = examples.value
        super().__init__(f"{name}: PBT_SEED={seed!r}, case={case}, minimal counterexample={self.counterexample!r}")


def _seed(name):
    seed = os.environ.get("PBT_SEED", "334c2d6")
    return seed, random.Random(f"{seed}:{name}")


def _failure(prop, examples):
    try:
        result = prop(*deepcopy(examples.value))
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("awaitable property requires forall_async")
        if result is False:
            return AssertionError("property returned False")
    except Exception as error:
        return error
    return None


async def _async_failure(prop, examples):
    try:
        if await prop(*deepcopy(examples.value)) is False:
            return AssertionError("property returned False")
    except Exception as error:
        return error
    return None


def _failure_site(error):
    trace = error.__traceback__
    if trace is None:
        return type(error), None, None
    trace = trace.tb_next or trace
    entry = trace.tb_frame.f_code, trace.tb_lineno
    while trace.tb_next is not None:
        trace = trace.tb_next
    return type(error), entry, (trace.tb_frame.f_code, trace.tb_lineno)


def _shrink(examples, failure, max_shrinks):
    """Descend until a local minimum or the probe budget is reached."""
    site = _failure_site(failure)
    while True:
        for candidate in examples.children():
            if max_shrinks <= 0:
                return examples, failure
            max_shrinks -= 1
            error = yield candidate
            if error is not None and _failure_site(error) == site:
                examples, failure = candidate, error
                break
        else:
            return examples, failure


def forall(name, generators, prop, cases=100, *, max_shrinks=1000):
    seed, rng = _seed(name)
    generator = _tuple(*generators)
    for case in range(1, cases + 1):
        examples = generator.draw(rng)
        failure = _failure(prop, examples)
        if failure is not None:
            shrinker = _shrink(examples, failure, max_shrinks)
            try:
                candidate = next(shrinker)
                while True:
                    candidate = shrinker.send(_failure(prop, candidate))
            except StopIteration as result:
                minimal, cause = result.value
            raise PropertyFailure(name, seed, case, minimal) from cause
    return cases


async def forall_async(name, generators, prop, cases=100, *, max_shrinks=1000):
    seed, rng = _seed(name)
    generator = _tuple(*generators)
    for case in range(1, cases + 1):
        examples = generator.draw(rng)
        failure = await _async_failure(prop, examples)
        if failure is not None:
            shrinker = _shrink(examples, failure, max_shrinks)
            try:
                candidate = next(shrinker)
                while True:
                    candidate = shrinker.send(await _async_failure(prop, candidate))
            except StopIteration as result:
                minimal, cause = result.value
            raise PropertyFailure(name, seed, case, minimal) from cause
    return cases
