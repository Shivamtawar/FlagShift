"""Shared test helpers."""


def random_expression(rng, flags, depth=0):
    roll = rng.random()
    if depth >= 3 or roll < 0.3:
        return rng.choice(flags)
    if roll < 0.45:
        return f"not ({random_expression(rng, flags, depth + 1)})"
    op = rng.choice(["and", "or", "implies"])
    left = random_expression(rng, flags, depth + 1)
    right = random_expression(rng, flags, depth + 1)
    return f"({left}) {op} ({right})"
