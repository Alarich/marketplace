"""Ordered process work with a conservative compressed-input budget."""

from __future__ import annotations

import multiprocessing
import os
import signal
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

_BATCH_BYTES = 48 << 20
_SINGLE_BYTES = 24 << 20


def _initialize(setup, settings) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if setup is not None:
        setup(settings)


def _weight(descriptor) -> int:
    # OpenCode reuses a local snapshot connection. Pi parents are extra input
    # not listed in the descriptor and can be much larger than their forks.
    if descriptor.harness in {"opencode", "pi"}:
        return _BATCH_BYTES
    try:
        return sum(path.stat().st_size for path in descriptor.paths)
    except OSError:
        return _BATCH_BYTES


def ordered_work(tasks, work, workers, setup=None, settings=None):
    workers = min(workers, os.cpu_count() or 1, 4)
    if workers < 2:
        for task in tasks:
            yield task, work(*task)
        return
    try:
        pool = ProcessPoolExecutor(
            workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_initialize,
            initargs=(setup, settings),
        )
    except (OSError, RuntimeError, ValueError):
        pool = None

    def finish(batch):
        nonlocal pool
        if pool is None or len(batch) == 1:
            return [(task, work(*task)) for task in batch]
        try:
            futures = [pool.submit(work, *task) for task in batch]
            return [(task, future.result()) for task, future in zip(batch, futures)]
        except (BrokenProcessPool, OSError):
            pool.shutdown(wait=True)
            pool = None
            return [(task, work(*task)) for task in batch]

    batch = []
    size = 0
    try:
        for task in tasks:
            weight = _weight(task[0])
            if batch and (
                len(batch) >= workers
                or size + weight > _BATCH_BYTES
                or weight >= _SINGLE_BYTES
            ):
                yield from finish(batch)
                batch = []
                size = 0
            if weight >= _SINGLE_BYTES:
                yield task, work(*task)
            else:
                batch.append(task)
                size += weight
        if batch:
            yield from finish(batch)
    except KeyboardInterrupt:
        if pool is not None:
            # Python 3.8 has no public executor termination method.
            for process in pool._processes.values():
                process.terminate()
        raise
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
