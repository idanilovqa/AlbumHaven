"""Temporary diagnostic (never merged): how long the cover code's SSL context takes to build while
the shard's pytest workers run. Samples every 2 seconds until the stop file appears; each line is
`<unix time> <certifi-context ms> <fixed-work ms>`, where fixed-work is a constant CPU loop that
shows general scheduling stalls."""

import os
import ssl
import sys
import time

import certifi

out_path, stop_path = sys.argv[1], sys.argv[2]
cafile = certifi.where()


def fixed_work() -> None:
    total = 0
    for value in range(200_000):
        total += value


with open(out_path, "a", encoding="utf-8") as out:
    while not os.path.exists(stop_path):
        started = time.perf_counter()
        ssl.create_default_context(cafile=cafile)
        context_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        fixed_work()
        work_ms = (time.perf_counter() - started) * 1000
        out.write(f"{time.time():.1f} {context_ms:.1f} {work_ms:.1f}\n")
        out.flush()
        time.sleep(2)
