"""Spread independent jobs over worker processes."""

from __future__ import annotations

import gc
import multiprocessing
import os
import signal
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from typing import Callable, Iterable, Iterator

DEFAULT_WORKERS = min(8, os.cpu_count() or 1)


def _initialize() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # Parsed records hold no cycles, and scanning millions of them is slow.
    gc.disable()


class Workers:
    """Runs jobs in processes, or in this one if there are none to use."""

    def __init__(self, count: int) -> None:
        self._count = min(count, os.cpu_count() or 1)
        self._pool: ProcessPoolExecutor | None = None
        if self._count < 2:
            return
        try:
            self._pool = ProcessPoolExecutor(
                self._count,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_initialize,
            )
        except (OSError, RuntimeError, ValueError):
            pass

    def __enter__(self) -> Workers:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._pool is None:
            return
        if exc_type is not None and issubclass(exc_type, KeyboardInterrupt):
            # Python 3.8 has no public executor termination method.
            for process in self._pool._processes.values():
                process.terminate()
        self._pool.shutdown(wait=True)

    def run(self, work: Callable, jobs: Iterable[tuple]) -> Iterator[tuple]:
        """Yield (job, result) as jobs finish, in any order.

        Jobs are drawn only as workers free up, so a generator of jobs can
        react to earlier results.
        """
        pending: dict = {}
        jobs = iter(jobs)
        while True:
            while self._pool is not None and len(pending) < 2 * self._count:
                job = next(jobs, None)
                if job is None:
                    break
                try:
                    pending[self._pool.submit(work, *job)] = job
                except (BrokenProcessPool, OSError):
                    self._abandon()
                    yield job, work(*job)
            if not pending:
                break
            for future in wait(pending, return_when=FIRST_COMPLETED).done:
                job = pending.pop(future)
                try:
                    result = future.result()
                except (BrokenProcessPool, OSError):
                    self._abandon()
                    result = work(*job)
                yield job, result
        for job in jobs:
            yield job, work(*job)

    def _abandon(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None
