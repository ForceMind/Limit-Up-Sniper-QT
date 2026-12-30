"""Validate and time an independently designed random grid on Linux CPU."""

import argparse
from hashlib import blake2b
import json
import math
import os
import platform
from statistics import median
from time import perf_counter, process_time
from unittest.mock import patch

from app.services.nn_resolver import private_model_result

PROVIDER = "grid_stress_provider"
SEED = 7471
REPEATS = 3
SIZES = {
    "medium": (256, 256, 768, 704, 512, 1),
    "high": (256, 256, 960, 768, 640, 2),
}


def planned_counts(dimensions, block):
    steps, lanes, w, h, s, rounds = dimensions
    rows = steps * lanes
    macs = {
        "neighbor": rounds * 4 * rows * w,
        "scan": rounds * (steps - 1) * lanes * s * s,
        "project_up": rounds * rows * w * h,
        "project_down": rounds * rows * h * w,
    }
    # Float32 planes, state, hidden, matrices and scratch, followed by
    # three intp arrays, float32 thresholds, and bool route/finite buffers.
    floats = rows * ((3 + rounds) * w + s + h) + s*s + 2*w*h + (lanes + block)*w
    array_bytes = 4*floats + 29*rows + block*w
    return macs, array_bytes


def check_budget(name, macs, array_bytes):
    low, high, mem_low, mem_high = (70, 120, 1.0, 1.6) if name == "medium" else (170, 280, 1.4, 2.0)
    assert low <= sum(macs.values()) / 1e9 <= high
    assert mem_low <= array_bytes / 2**30 <= mem_high


def call(grid, fixture, block, **kwargs):
    result = private_model_result(PROVIDER, "infer", grid, fixture, block, **kwargs)
    assert result["status"] == "ok", result.get("note")
    return result


def independent_reference(fixture):
    """Scalar float64 arithmetic on a tiny grid with explicit coordinate clamps."""
    import numpy as np

    f = fixture
    t_count, lanes, width = f.grid.shape
    original = f.grid.astype(np.float64)
    plane = original.tolist()
    recurrent, up, down = (arr.tolist() for arr in (f.recurrent, f.up, f.down))
    scan_width = len(recurrent)
    rounds = []
    for _ in f.outputs:
        local = []
        state = []
        for t in range(t_count):
            for lane in range(lanes):
                neighbors = (
                    plane[t][lane],
                    plane[t - 1 if t > 0 else t][lane],
                    plane[t + 1 if t + 1 < t_count else t][lane],
                    plane[t][lane - 1 if lane > 0 else lane],
                    plane[t][lane + 1 if lane + 1 < lanes else lane],
                )
                local.append([
                    math.fsum(c * point[j] for c, point in zip((.47, -.19, .23, .11, -.17), neighbors))
                    for j in range(width)
                ])
                prev = state[len(state) - lanes] if t > 0 else [0.0] * scan_width
                state.append([
                    math.tanh(local[-1][j] + math.fsum(x * weight[j] for x, weight in zip(prev, recurrent)))
                    for j in range(scan_width)
                ])
        selected, hidden, output, routes = [], [], [], []
        for i, row in enumerate(state):
            route = int(row[0] >= float(f.threshold[i]))
            routes.append(route)
            source = int(f.right[i] if route else f.left[i])
            value = [
                x + 0.25 * state[source][j] if j < scan_width else x
                for j, x in enumerate(local[source])
            ]
            selected.append(value)
            activations = [math.tanh(math.fsum(x * y for x, y in zip(value, column))) for column in zip(*up)]
            hidden.append(activations)
            residual = original[i // lanes, i % lanes]
            output.append([
                math.tanh(0.13 * residual[j] + math.fsum(x * y for x, y in zip(activations, column)))
                for j, column in enumerate(zip(*down))
            ])
        rounds.append(tuple(np.asarray(value) for value in (local, state, selected, hidden, output, routes)))
        plane = np.asarray(output).reshape(original.shape).tolist()
    final = rounds[-1][4].ravel()
    return rounds, (math.fsum(final), math.fsum(float(x)**2 for x in final))


def verify_small():
    import numpy as np
    from scripts.grid_stress_provider import Fixture, Spec

    spec = Spec(4, 3, 5, 7, 3, 2)
    f = Fixture(spec, 5, SEED)
    regenerated = Fixture(spec, 5, SEED)
    for name in ("grid", "left", "right", "threshold", "recurrent", "up", "down"):
        np.testing.assert_array_equal(getattr(f, name), getattr(regenerated, name))
    # Force each route and non-local picks while retaining data-dependent gates.
    f.threshold[::3] = 2
    f.threshold[1::3] = -2
    f.left[:2] = (10, 9)
    f.right[:2] = (8, 11)
    rounds, reduction = independent_reference(f)

    def observe(iteration, current, fixture, output):
        expected = rounds[iteration]
        actual = (f.local.reshape(spec.rows, spec.width), f.state, f.selected, f.hidden, output, f.routes)
        for actual_stage, expected_stage in zip(actual, expected, strict=True):
            np.testing.assert_allclose(actual_stage, expected_stage, rtol=1e-5, atol=1e-6)
        assert 0 < np.count_nonzero(f.routes) < spec.rows

    for block in (2, 5):
        result = call(f.grid, f, block, observe=observe)
        np.testing.assert_allclose(result["reduction"], reduction, rtol=1e-5, atol=1e-6)
        assert f.array_bytes() == planned_counts((4, 3, 5, 7, 3, 2), 5)[1]

    for package, component, operation in (
        ("", PROVIDER, "infer"), ("missing_grid_stress_fixture", PROVIDER, "infer"),
        ("scripts", PROVIDER, "missing_operation"),
    ):
        with patch.dict(os.environ, QT_PRIVATE_MODELS_PACKAGE=package):
            assert private_model_result(component, operation)["status"] == "unavailable"
    nan, inf = f.grid.copy(), f.grid.copy()
    nan[0, 0, 0] = np.nan
    inf[-1, -1, -1] = np.inf
    for grid, block in (
        (nan, 5), (inf, 5), (f.grid[:0], 5), (f.grid[:, :, :-1], 5),
        (f.grid.astype(np.float64), 5), (f.grid[:, ::-1], 5), (f.grid, 0), (f.grid, 6),
    ):
        try:
            call(grid, f, block)
        except ValueError:
            continue
        raise AssertionError("invalid input accepted through the resolver")


def observe_full(iteration, current, f, output):
    """Follow both routes through sampled rows of every stage at full size."""
    import numpy as np

    t_count, lanes, width = current.shape
    scan_width = f.spec.scan
    for route in (False, True):
        candidates = np.flatnonzero((f.routes == route) & (f.left != f.right))
        assert candidates.size
        row = int(candidates[len(candidates) // 2])
        picked = int(f.right[row] if route else f.left[row])
        other = int(f.left[row] if route else f.right[row])
        assert bool(f.state[row, 0] >= f.threshold[row]) == route
        assert f.picked[row] == picked and picked != other
        t, lane = divmod(picked, lanes)
        center = current[t, lane].astype(np.float64)
        expected_local = (
            .47 * center - .19 * current[max(0, t - 1), lane].astype(np.float64)
            + .23 * current[min(t_count - 1, t + 1), lane].astype(np.float64)
            + .11 * current[t, max(0, lane - 1)].astype(np.float64)
            - .17 * current[t, min(lanes - 1, lane + 1)].astype(np.float64)
        )
        close = np.testing.assert_allclose
        close(f.local[t, lane], expected_local, rtol=1e-5, atol=2e-6)
        assert not np.allclose(expected_local, .47 * center)
        recurrent = f.state[picked - lanes].astype(np.float64) @ f.recurrent if t else 0.0
        expected_state = np.tanh(expected_local[:scan_width] + recurrent)
        close(f.state[picked], expected_state, rtol=1e-5, atol=2e-6)
        if t:
            assert not np.allclose(expected_state, np.tanh(expected_local[:scan_width]))
        expected_selected = expected_local.copy()
        expected_selected[:scan_width] += .25 * expected_state
        close(f.selected[row], expected_selected, rtol=1e-5, atol=2e-6)
        other_selected = f.local.reshape(-1, width)[other].copy()
        other_selected[:scan_width] += .25 * f.state[other]
        assert not np.allclose(expected_selected, other_selected)
        projection = expected_selected @ f.up
        hidden = np.tanh(projection)
        close(f.hidden[row], hidden, rtol=1e-5, atol=2e-6)
        assert not np.allclose(hidden, projection)
        residual = .13 * f.grid.reshape(-1, width)[row]
        projected = hidden @ f.down + residual
        close(output[row], np.tanh(projected), rtol=1e-5, atol=2e-6)
        assert not np.allclose(output[row], projected)
    if iteration:
        assert np.shares_memory(current, f.outputs[iteration - 1])
        assert not np.array_equal(current[0, 0], output[0])


def run(name, cpus, block, compare_block):
    from resource import getrusage, RUSAGE_SELF
    import numpy as np
    import threadpoolctl
    from scripts.grid_stress_provider import Fixture, Spec

    dimensions = SIZES[name]
    affinity = sorted(os.sched_getaffinity(0))
    assert len(affinity) == cpus, f"expected {cpus} bound CPUs, got {affinity}"
    macs, array_bytes = planned_counts(dimensions, block)
    check_budget(name, macs, array_bytes)
    with patch.dict(os.environ, QT_PRIVATE_MODELS_PACKAGE="scripts"), threadpoolctl.threadpool_limits(cpus, user_api="blas"):
        libraries = [p for p in threadpoolctl.threadpool_info() if p["user_api"] == "blas"]
        assert libraries and all(int(p["num_threads"]) == cpus for p in libraries)
        verify_small()
        prepare_wall, prepare_cpu = perf_counter(), process_time()
        f = Fixture(Spec(*dimensions), block, SEED)
        prepare_wall, prepare_cpu = perf_counter() - prepare_wall, process_time() - prepare_cpu
        assert f.array_bytes() == array_bytes
        warmup = call(f.grid, f, block, observe=observe_full)
        expected = blake2b(memoryview(warmup["output"])).digest()
        walls, cpu_times, stages = [], [], {}
        for _ in range(REPEATS):
            start, cpu_start = perf_counter(), process_time()
            result = call(f.grid, f, block)
            walls.append(perf_counter() - start)
            cpu_times.append(process_time() - cpu_start)
            assert all(0 < count < f.spec.rows for count in result["routes"])
            assert result["routes"] == warmup["routes"]
            assert all(math.isfinite(value) for value in result["reduction"]) and result["reduction"][1] > 0
            assert result["reduction"] == warmup["reduction"]
            assert result["macs"] == macs | dict.fromkeys(
                ("input", "route", "activate_hidden", "activate_output", "reduce"), 0
            )
            assert blake2b(memoryview(result["output"])).digest() == expected
            for stage, duration in result["seconds"].items():
                stages.setdefault(stage, []).append(duration)
        rss_mib = getrusage(RUSAGE_SELF).ru_maxrss / 1024

        if compare_block:
            # Keep validation memory out of the timed process RSS snapshot.
            baseline = result["output"].copy()
            alternate = call(f.grid, f, compare_block)
            assert alternate["routes"] == result["routes"] and alternate["macs"] == result["macs"]
            for i in range(0, f.spec.rows, 256):
                np.testing.assert_allclose(alternate["output"][i:i + 256], baseline[i:i + 256], rtol=1e-5, atol=2e-6)
            np.testing.assert_allclose(alternate["reduction"], result["reduction"], rtol=1e-5, atol=2e-6)

    print(json.dumps({
        "size": name, "block": block, "cpus": affinity, "blas_threads": cpus,
        "python": platform.python_version(), "machine": platform.machine(),
        "numpy": np.__version__, "threadpoolctl": threadpoolctl.__version__,
        "blas": [{"name": p["internal_api"], "version": p["version"]} for p in libraries],
        "rows": f.spec.rows, "rounds": f.spec.rounds, "macs": macs, "array_bytes": array_bytes,
        "prepare_wall_s": prepare_wall, "prepare_cpu_s": prepare_cpu, "repeats": REPEATS,
        "wall_s": {"median": median(walls), "min": min(walls), "max": max(walls)},
        "stage_median_s": {stage: median(samples) for stage, samples in stages.items()},
        "cpu_median_s": median(cpu_times), "peak_rss_mib": rss_mib,
        "right_routes_per_round": result["routes"], "verified_alternate_block": compare_block,
    }), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", choices=tuple(SIZES), required=True)
    parser.add_argument("--block", type=int, choices=(1024, 4096), default=4096)
    parser.add_argument("--cpus", type=int, choices=(1, 4), default=1)
    parser.add_argument("--compare-block", action="store_true")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    if args.compare_block and args.block != 4096:
        parser.error("--compare-block requires block 4096")
    if args.plan:
        macs, array_bytes = planned_counts(SIZES[args.size], args.block)
        check_budget(args.size, macs, array_bytes)
        print(json.dumps({"size": args.size, "block": args.block, "macs": macs, "array_bytes": array_bytes}))
    else:
        run(args.size, args.cpus, args.block, 1024 if args.compare_block else None)


if __name__ == "__main__":
    main()
