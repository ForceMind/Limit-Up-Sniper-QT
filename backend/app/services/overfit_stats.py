'Anti-overfitting statistics for the genetic-algorithm strategy search.'

from __future__ import annotations

import itertools
import math
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import NormalDist

# Euler–Mascheroni constant (used in the expected-maximum-Sharpe approximation).
EULER_MASCHERONI = 0.5772156649015329


_MAX_PBO_SPLITS = 16

_NORMAL = NormalDist()


def _phi_cdf(x: float) -> float:
    """Standard normal CDF Φ(x)."""
    return _NORMAL.cdf(x)


def _phi_inv(p: float) -> float:
    """Standard normal inverse CDF Φ⁻¹(p), clamped away from {0,1}."""
    p = min(1.0 - 1e-12, max(1e-12, float(p)))
    return _NORMAL.inv_cdf(p)


# ---------------------------------------------------------------------------
# A.2  Deflated Sharpe Ratio (Bailey & López de Prado 2014)
# ---------------------------------------------------------------------------


def expected_max_sharpe(n_trials: int, variance_of_trial_sharpes: float) -> float:
    'Expected maximum Sharpe ratio under the null (no skill), across N trials.'
    n = int(n_trials)
    var = float(variance_of_trial_sharpes)
    # Defensive: a non-finite variance would propagate NaN into the result (and
    # into JSON). Treat it as "no usable spread" -> no selection benchmark.
    if not math.isfinite(var):
        return 0.0
    if n <= 1 or var <= 0.0:
        return 0.0
    sqrt_v = math.sqrt(var)
    term_a = (1.0 - EULER_MASCHERONI) * _phi_inv(1.0 - 1.0 / n)
    term_b = EULER_MASCHERONI * _phi_inv(1.0 - 1.0 / (n * math.e))
    return sqrt_v * (term_a + term_b)


@dataclass
class DeflatedSharpeResult:
    deflated_sharpe: float            # DSR = probability the strategy has real skill, in [0,1]
    observed_sharpe: float            # SR̂ (non-annualized, per-period)
    expected_max_sharpe: float        # SR0 benchmark under the null
    n_trials: int
    n_observations: int
    skew: float
    kurtosis: float                   # non-excess (normal = 3.0)
    significant: bool                 # DSR >= threshold (default 0.95)

    def as_dict(self) -> dict:
        return {
            "deflated_sharpe": round(self.deflated_sharpe, 6),
            "observed_sharpe": round(self.observed_sharpe, 6),
            "expected_max_sharpe": round(self.expected_max_sharpe, 6),
            "n_trials": self.n_trials,
            "n_observations": self.n_observations,
            "skew": round(self.skew, 6),
            "kurtosis": round(self.kurtosis, 6),
            "significant": bool(self.significant),
        }


def deflated_sharpe_ratio(
    observed_sharpe: float,
    *,
    n_trials: int,
    n_observations: int,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    variance_of_trial_sharpes: float | None = None,
    sr0: float | None = None,
    significance_threshold: float = 0.95,
) -> DeflatedSharpeResult:
    'Deflated Sharpe Ratio (Bailey & López de Prado 2014).'
    sr = float(observed_sharpe)
    t = int(n_observations)
    n = int(n_trials)
    g3 = float(skew)
    g4 = float(kurtosis)
    if sr0 is None:
        if variance_of_trial_sharpes is None:
            raise ValueError("deflated_sharpe_ratio needs either sr0 or variance_of_trial_sharpes")
        sr0_value = expected_max_sharpe(n, float(variance_of_trial_sharpes))
    else:
        sr0_value = float(sr0)

    if t < 2:
        # Not enough observations to say anything; treat as not significant.
        return DeflatedSharpeResult(0.0, sr, sr0_value, n, t, g3, g4, False)

    denom_var = 1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * (sr ** 2)


    if not math.isfinite(denom_var) or denom_var <= 0.0:
        return DeflatedSharpeResult(0.0, sr, sr0_value, n, t, g3, g4, False)
    z = (sr - sr0_value) * math.sqrt(t - 1) / math.sqrt(denom_var)
    dsr = _phi_cdf(z)
    significant = dsr >= float(significance_threshold)
    return DeflatedSharpeResult(dsr, sr, sr0_value, n, t, g3, g4, significant)


def sample_skew_kurtosis(returns: Sequence[float]) -> tuple[float, float]:
    'Population skewness (γ3) and non-excess kurtosis (γ4) of a return series.'
    vals = [float(r) for r in returns]
    n = len(vals)
    if n < 2:
        return 0.0, 3.0
    mean = sum(vals) / n
    m2 = sum((x - mean) ** 2 for x in vals) / n
    if m2 <= 0.0:
        return 0.0, 3.0
    m3 = sum((x - mean) ** 3 for x in vals) / n
    m4 = sum((x - mean) ** 4 for x in vals) / n
    skew = m3 / (m2 ** 1.5)
    kurtosis = m4 / (m2 ** 2)
    return skew, kurtosis


def deflated_sharpe_from_returns(
    returns: Sequence[float],
    *,
    n_trials: int,
    variance_of_trial_sharpes: float,
    significance_threshold: float = 0.95,
) -> DeflatedSharpeResult:
    'Convenience wrapper: compute SR̂, T, γ3, γ4 from a per-period return series.'
    vals = [float(r) for r in returns]
    t = len(vals)
    if t < 2:
        return DeflatedSharpeResult(0.0, 0.0, 0.0, int(n_trials), t, 0.0, 3.0, False)
    mean = sum(vals) / t
    var = sum((x - mean) ** 2 for x in vals) / (t - 1)
    std = math.sqrt(var) if var > 0 else 0.0
    sr = mean / std if std > 0 else 0.0
    skew, kurt = sample_skew_kurtosis(vals)
    return deflated_sharpe_ratio(
        sr,
        n_trials=int(n_trials),
        n_observations=t,
        skew=skew,
        kurtosis=kurt,
        variance_of_trial_sharpes=float(variance_of_trial_sharpes),
        significance_threshold=significance_threshold,
    )


# ---------------------------------------------------------------------------
# A.3  Probability of Backtest Overfitting via CSCV
# ---------------------------------------------------------------------------


@dataclass
class PBOResult:
    pbo: float                         # probability of backtest overfitting in [0,1]
    n_combinations: int                # number of CSCV train/test splits evaluated
    logits: list[float] = field(default_factory=list)
    overfit: bool = False              # pbo > threshold (default 0.5)

    def as_dict(self) -> dict:
        return {
            "pbo": round(self.pbo, 6),
            "n_combinations": self.n_combinations,
            "overfit": bool(self.overfit),
        }


def probability_of_backtest_overfitting(
    performance_matrix: Sequence[Sequence[float]],
    *,
    n_splits: int = 16,
    overfit_threshold: float = 0.5,
) -> PBOResult:
    'PBO via CSCV (Combinatorially Symmetric Cross-Validation).'
    matrix = [[float(v) for v in row] for row in performance_matrix]
    n_rows = len(matrix)
    if n_rows < 2:
        return PBOResult(0.0, 0, [], False)
    n_cols = len(matrix[0])
    if n_cols < 2 or any(len(row) != n_cols for row in matrix):
        return PBOResult(0.0, 0, [], False)

    # Force S even and no larger than the available rows.
    s = int(n_splits)
    if s < 2:
        s = 2
    if s > n_rows:
        s = n_rows

    if s > _MAX_PBO_SPLITS:
        warnings.warn(
            f"probability_of_backtest_overfitting: n_splits={n_splits} truncated to "
            f"{_MAX_PBO_SPLITS} to bound the C(S, S/2) CSCV enumeration cost.",
            RuntimeWarning,
            stacklevel=2,
        )
        s = _MAX_PBO_SPLITS
    if s % 2 == 1:
        s -= 1
    if s < 2:
        return PBOResult(0.0, 0, [], False)

    # Partition rows into S contiguous blocks of as-equal-as-possible size.
    block_size = n_rows // s
    if block_size == 0:
        return PBOResult(0.0, 0, [], False)
    blocks: list[list[int]] = []
    for b in range(s):
        start = b * block_size
        end = (b + 1) * block_size if b < s - 1 else n_rows
        blocks.append(list(range(start, end)))

    half = s // 2
    logits: list[float] = []
    for is_block_ids in itertools.combinations(range(s), half):
        is_set = set(is_block_ids)
        is_rows: list[int] = []
        os_rows: list[int] = []
        for b in range(s):
            (is_rows if b in is_set else os_rows).extend(blocks[b])
        if not is_rows or not os_rows:
            continue
        # Mean performance of each candidate IS and OS.
        is_perf = [sum(matrix[r][c] for r in is_rows) / len(is_rows) for c in range(n_cols)]
        os_perf = [sum(matrix[r][c] for r in os_rows) / len(os_rows) for c in range(n_cols)]
        # Best candidate in-sample.
        best_c = max(range(n_cols), key=lambda c: is_perf[c])
        best_os = os_perf[best_c]
        # Relative rank OOS: fraction of candidates strictly beaten, with ties
        # counted as half (so the median candidate maps to ω̄ = 0.5).
        beaten = sum(1 for c in range(n_cols) if os_perf[c] < best_os)
        tied = sum(1 for c in range(n_cols) if os_perf[c] == best_os) - 1  # exclude itself
        rank = (beaten + 0.5 * tied) / (n_cols - 1) if n_cols > 1 else 0.5
        # Clamp away from {0,1} for the logit.
        rank = min(1.0 - 1e-9, max(1e-9, rank))
        logits.append(math.log(rank / (1.0 - rank)))

    if not logits:
        return PBOResult(0.0, 0, [], False)
    pbo = sum(1 for lam in logits if lam <= 0.0) / len(logits)
    return PBOResult(pbo, len(logits), logits, pbo > float(overfit_threshold))
