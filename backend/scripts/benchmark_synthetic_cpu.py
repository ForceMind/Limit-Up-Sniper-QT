"""Measure the optional provider contract on a standalone synthetic workload."""

import argparse
import os
import resource
from statistics import median, quantiles
from time import perf_counter, process_time
from unittest.mock import patch

import numpy as np
from threadpoolctl import threadpool_info, threadpool_limits

from app.services.nn_resolver import private_model_callable, private_model_result
from scripts.synthetic_model import make_market_features, make_weights

COMPONENT = "synthetic_model"
ROWS = 5200
REPEATS = 11
WEIGHT_SEED = 4103
MARKET_SEED = 4104


def verify_contract(features, weights):
    np.testing.assert_array_equal(features, make_market_features(len(features), MARKET_SEED))
    for actual, regenerated in zip(weights, make_weights(WEIGHT_SEED), strict=True):
        np.testing.assert_array_equal(actual, regenerated)
    with patch.dict(os.environ, QT_PRIVATE_MODELS_PACKAGE=""):
        assert private_model_result(COMPONENT, "infer")["status"] == "unavailable"
    with patch.dict(os.environ, QT_PRIVATE_MODELS_PACKAGE="missing_synthetic_fixture"):
        assert private_model_result(COMPONENT, "infer")["status"] == "unavailable"
    assert private_model_result(COMPONENT, "unknown_operation")["status"] == "unavailable"

    nan = features[:1].copy()
    inf = features[:1].copy()
    nan[0, 0] = np.nan
    inf[0, 0] = np.inf
    for invalid in (features[:0], features[:, :-1], features[0], features.astype(np.float64), nan, inf):
        try:
            private_model_result(COMPONENT, "infer", invalid, weights)
        except ValueError:
            continue
        raise AssertionError("invalid input must raise ValueError through the adapter")

    result = private_model_result(COMPONENT, "infer", features[:2], weights)
    assert result["status"] == "ok" and result["scores"].shape == (2,)


def benchmark(batch, cpus):
    available = sorted(os.sched_getaffinity(0))
    if len(available) < cpus:
        raise RuntimeError(f"need {cpus} CPUs, only {len(available)} available")
    os.sched_setaffinity(0, available[:cpus])
    features = make_market_features(ROWS, MARKET_SEED)
    weights = make_weights(WEIGHT_SEED)
    with patch.dict(os.environ, QT_PRIVATE_MODELS_PACKAGE="scripts"), threadpool_limits(cpus, user_api="blas"):
        pools = [pool for pool in threadpool_info() if pool["user_api"] == "blas"]
        assert pools and all(pool["num_threads"] == cpus for pool in pools)
        verify_contract(features, weights)
        infer = private_model_callable(COMPONENT, "infer")
        # Float64 whole-panel reference checks the batched float32 calculation.
        reference = features.astype(np.float64)
        for weight in weights[:-1]:
            reference = np.maximum(reference @ weight.astype(np.float64), 0)
        reference = (reference @ weights[-1].astype(np.float64)).ravel()
        assert np.isfinite(reference).all() and np.ptp(reference) > 0

        def forward():
            return np.concatenate([
                infer(features[start:start + batch], weights)["scores"]
                for start in range(0, ROWS, batch)
            ])

        np.testing.assert_allclose(forward(), reference, rtol=1e-5, atol=1e-6)
        wall_samples, cpu_samples = [], []
        for _ in range(REPEATS):
            wall_start, cpu_start = perf_counter(), process_time()
            scores = forward()
            wall_samples.append(perf_counter() - wall_start)
            cpu_samples.append(process_time() - cpu_start)
            np.testing.assert_allclose(scores, reference, rtol=1e-5, atol=1e-6)
    return wall_samples, cpu_samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, choices=(32, 256, 5200), required=True)
    parser.add_argument("--cpus", type=int, choices=(1, 4), required=True)
    args = parser.parse_args()
    wall, cpu = benchmark(args.batch, args.cpus)
    p50 = median(wall)
    p95 = quantiles(wall, n=20, method="inclusive")[-1]
    rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(
        f"| {args.cpus} | {args.batch} | {p50 * 1000:.2f} | {p95 * 1000:.2f} | "
        f"{ROWS / p50:,.0f} | {median(cpu) * 1000:.2f} | "
        f"{100 * sum(cpu) / sum(wall):.1f}% | {rss_mib:.1f} |"
    )


if __name__ == "__main__":
    main()
