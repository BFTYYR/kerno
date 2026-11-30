"""USD estimates per request. DeepSeek figures from https://api-docs.deepseek.com/quick_start/pricing (read 2026-11-30).

Peak = Monday-Friday 01:00-04:00 and 06:00-10:00 UTC. Chinese public holidays are billed off-peak but are not modelled: Kerno then over-estimates.
An unknown model gets a deliberately high rate so that the cost fuse errs on the side of stopping.
"""

from __future__ import annotations

import time

# model -> (cache hit, cache miss, output) USD per 1M tokens, OFF-PEAK; peak is exactly double.
DEEPSEEK = {"deepseek-flash": (0.003, 0.15, 0.60), "deepseek-v4-flash": (0.003, 0.15, 0.60), "deepseek-v4-flash-vision-exp": (0.003, 0.15, 0.60),
            "deepseek-v4-pro": (0.022, 0.66, 1.98)}
UNKNOWN = (5.0, 5.0, 15.0)


def is_peak(now=None) -> bool:
    t = time.gmtime(time.time() if now is None else now)
    return t.tm_wday < 5 and (1 <= t.tm_hour < 4 or 6 <= t.tm_hour < 10)


def rates(provider: str, model: str, now=None):
    if provider == "ollama":
        return (0.0, 0.0, 0.0)
    base = DEEPSEEK.get(model.rsplit("/", 1)[-1])
    if base is None:
        return UNKNOWN
    factor = 2 if is_peak(now) else 1
    return tuple(value * factor for value in base)


def cost(provider: str, model: str, hit: int, miss: int, completion: int, now=None) -> float:
    r_hit, r_miss, r_out = rates(provider, model, now)
    return (hit * r_hit + miss * r_miss + completion * r_out) / 1_000_000
