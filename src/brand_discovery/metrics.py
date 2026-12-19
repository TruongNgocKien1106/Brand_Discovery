"""Monotonic wall-clock timings. Values are observations, not benchmark guarantees."""

from __future__ import annotations

from time import perf_counter_ns


def start_ns() -> int:
    return perf_counter_ns()


def elapsed_ms(start: int) -> float:
    return round((perf_counter_ns() - start) / 1_000_000, 3)
