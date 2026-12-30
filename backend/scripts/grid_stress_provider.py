"""Standalone random-grid provider for the public CPU stress test."""

from dataclasses import dataclass
from time import perf_counter

import numpy as np

NEIGHBOR = (0.47, -0.19, 0.23, 0.11, -0.17)


@dataclass(frozen=True)
class Spec:
    steps: int
    lanes: int
    width: int
    hidden: int
    scan: int
    rounds: int

    @property
    def rows(self):
        return self.steps * self.lanes


class Fixture:
    def __init__(self, spec, capacity, seed):
        self.spec = spec
        self.capacity = capacity
        n, w, h, s = spec.rows, spec.width, spec.hidden, spec.scan
        rng = np.random.default_rng(seed)

        def matrix(rows, cols):
            return rng.standard_normal((rows, cols), dtype=np.float32) / np.float32(rows**0.5)

        self.grid = rng.standard_normal((spec.steps, spec.lanes, w), dtype=np.float32)
        self.recurrent = matrix(s, s) * np.float32(0.65)
        self.up = matrix(w, h)
        self.down = matrix(h, w)
        self.left = rng.integers(n, size=n, dtype=np.intp)
        self.right = rng.integers(n, size=n, dtype=np.intp)
        self.threshold = rng.uniform(-0.45, 0.45, n).astype(np.float32)
        self.local = np.empty((spec.steps, spec.lanes, w), dtype=np.float32)
        self.state = np.empty((n, s), dtype=np.float32)
        self.routes = np.empty(n, dtype=bool)
        self.picked = np.empty(n, dtype=np.intp)
        self.selected = np.empty((n, w), dtype=np.float32)
        self.hidden = np.empty((n, h), dtype=np.float32)
        self.outputs = np.empty((spec.rounds, n, w), dtype=np.float32)
        self.neighbor_tmp = np.empty((spec.lanes, w), dtype=np.float32)
        self.block_tmp = np.empty((capacity, w), dtype=np.float32)
        self.finite = np.empty((capacity, w), dtype=bool)

    def array_bytes(self):
        return sum(value.nbytes for value in vars(self).values() if isinstance(value, np.ndarray))


def _clamped_neighbors(grid, local, tmp):
    center, before, after, left, right = NEIGHBOR
    for t, plane in enumerate(grid):
        dst = local[t]
        np.multiply(plane, center, out=dst)
        np.multiply(grid[max(0, t - 1)], before, out=tmp)
        dst += tmp
        np.multiply(grid[min(len(grid) - 1, t + 1)], after, out=tmp)
        dst += tmp
        np.multiply(plane[:-1], left, out=tmp[1:])
        np.multiply(plane[0], left, out=tmp[0])
        dst += tmp
        np.multiply(plane[1:], right, out=tmp[:-1])
        np.multiply(plane[-1], right, out=tmp[-1])
        dst += tmp


def _scan(local, state, weight):
    steps, lanes, _ = local.shape
    view = state.reshape(steps, lanes, -1)
    width = weight.shape[0]
    np.tanh(local[0, :, :width], out=view[0])
    for t in range(1, steps):
        np.matmul(view[t - 1], weight, out=view[t])
        view[t] += local[t, :, :width]
        np.tanh(view[t], out=view[t])


def _blocks(rows, block):
    for start in range(0, rows, block):
        yield slice(start, min(start + block, rows))


def infer(grid, fixture, block, *, observe=None):
    """Return a reused output buffer, full-grid reductions and stage totals."""
    f = fixture
    spec = f.spec
    n, w, s = spec.rows, spec.width, spec.scan
    if (
        not isinstance(grid, np.ndarray)
        or grid.dtype != np.float32
        or grid.shape != (spec.steps, spec.lanes, w)
        or not grid.flags.c_contiguous
    ):
        raise ValueError("expected contiguous float32 grid matching the fixture")
    if type(block) is not int or not 1 <= block <= min(n, f.capacity):
        raise ValueError("invalid projection block size")

    macs, seconds = {}, {}

    def record(name, start, count=0):
        seconds[name] = seconds.get(name, 0.0) + (perf_counter() - start)
        macs[name] = macs.get(name, 0) + count

    start = perf_counter()
    original = grid.reshape(n, w)
    for rows in _blocks(n, block):
        finite = f.finite[: rows.stop - rows.start]
        if not np.isfinite(original[rows], out=finite).all():
            raise ValueError("grid values must be finite")
    record("input", start)

    current = grid
    route_counts = []
    for iteration, out in enumerate(f.outputs):
        start = perf_counter()
        _clamped_neighbors(current, f.local, f.neighbor_tmp)
        record("neighbor", start, 4 * n * w)

        start = perf_counter()
        _scan(f.local, f.state, f.recurrent)
        record("scan", start, (n - spec.lanes) * s * s)

        start = perf_counter()
        np.greater_equal(f.state[:, 0], f.threshold, out=f.routes)
        np.copyto(f.picked, f.left)
        np.copyto(f.picked, f.right, where=f.routes)
        route_counts.append(int(np.count_nonzero(f.routes)))
        local = f.local.reshape(n, w)
        for rows in _blocks(n, block):
            size = rows.stop - rows.start
            tmp = f.block_tmp.ravel()[:size * s].reshape(size, s)
            np.take(local, f.picked[rows], axis=0, out=f.selected[rows], mode="clip")
            np.take(f.state, f.picked[rows], axis=0, out=tmp, mode="clip")
            tmp *= np.float32(0.25)
            f.selected[rows, :s] += tmp
        record("route", start)

        start = perf_counter()
        projected = 0
        for rows in _blocks(n, block):
            np.matmul(f.selected[rows], f.up, out=f.hidden[rows])
            projected += (rows.stop - rows.start) * w * spec.hidden
        record("project_up", start, projected)

        start = perf_counter()
        np.tanh(f.hidden, out=f.hidden)
        record("activate_hidden", start)

        start = perf_counter()
        projected = 0
        for rows in _blocks(n, block):
            np.matmul(f.hidden[rows], f.down, out=out[rows])
            projected += (rows.stop - rows.start) * spec.hidden * w
        record("project_down", start, projected)

        start = perf_counter()
        for rows in _blocks(n, block):
            tmp = f.block_tmp[: rows.stop - rows.start]
            np.multiply(original[rows], np.float32(0.13), out=tmp)
            out[rows] += tmp
        np.tanh(out, out=out)
        record("activate_output", start)

        if observe is not None:
            observe(iteration, current, fixture, out)
        current = out.reshape(grid.shape)

    start = perf_counter()
    # Float64 accumulation includes every final output element.
    reduction = (
        float(np.sum(out, dtype=np.float64)),
        float(np.einsum("ij,ij->", out, out, dtype=np.float64)),
    )
    record("reduce", start)
    return {
        "status": "ok", "output": out, "reduction": reduction,
        "routes": route_counts, "macs": macs, "seconds": seconds,
    }
