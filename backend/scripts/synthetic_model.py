"""Synthetic provider used only by the Linux CPU benchmark."""

import numpy as np

FEATURES = 8


def make_weights(seed):
    rng = np.random.default_rng(seed)
    return tuple(
        rng.standard_normal((width, out), dtype=np.float32) / np.float32(width**0.5)
        for width, out in ((FEATURES, 256), (256, 128), (128, 1))
    )


def make_market_features(rows, seed):
    rng = np.random.default_rng(seed)
    prices = rng.uniform(8, 120, rows)
    opens = prices * (1 + rng.normal(0, 0.01, rows))
    closes = opens * (1 + rng.normal(0, 0.02, rows))
    highs = np.maximum(opens, closes) * rng.uniform(1, 1.03, rows)
    lows = np.minimum(opens, closes) * rng.uniform(0.97, 1, rows)
    volumes = rng.integers(100, 5_000_000, rows)
    return np.column_stack((
        opens / 120, highs / 120, lows / 120, closes / 120,
        np.log1p(volumes) / 16, closes / opens - 1,
        highs / lows - 1, (closes - lows) / (highs - lows),
    )).astype(np.float32)


def infer(features, weights):
    if not isinstance(features, np.ndarray) or features.dtype != np.float32:
        raise ValueError("expected float32 array")
    if features.ndim != 2 or features.shape[1] != FEATURES or len(features) == 0:
        raise ValueError(f"expected non-empty (rows, {FEATURES}) array")
    if not np.isfinite(features).all():
        raise ValueError("features must be finite")
    first, second, output = weights
    hidden = np.maximum(features @ first, 0)
    hidden = np.maximum(hidden @ second, 0)
    return {"status": "ok", "scores": (hidden @ output).ravel()}
