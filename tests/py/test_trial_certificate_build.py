"""Trial branch only, never merged: how long building the shared certificates takes in a new process, and how long one
call keeps every other thread from running. Prints numbers only."""
import json
import subprocess
import sys
from pathlib import Path

_SCRIPT = """
import json, sys, threading, time
from music_app.services import cover_provider_http as http

def measured(work):
    done, took = threading.Event(), []
    def run():
        began = time.perf_counter()
        work()
        took.append((time.perf_counter() - began) * 1000)
        done.set()
    worker = threading.Thread(target=run)
    gaps, last = [], time.perf_counter()
    worker.start()
    while not done.is_set():  # this thread wants to run all the time: a gap is a time in which it could not
        now = time.perf_counter()
        if now - last > 0.001:
            gaps.append((now - last) * 1000)
        last = now
    worker.join()
    return {"ms": round(took[0], 1), "longest_block_ms": round(max(gaps, default=0), 1),
            "blocks_over_10_ms": sum(gap > 10 for gap in gaps)}

idle = measured(lambda: time.sleep(0.3))
first = measured(http._http_ssl_context)
second = measured(http._build_http_ssl_context)
print(json.dumps({"python": sys.version.split()[0], "idle": idle, "first_build": first, "second_build": second}))
"""


def test_certificate_build_time_and_how_long_it_blocks_other_threads(capsys):
    ran = subprocess.run([sys.executable, "-c", _SCRIPT], cwd=Path(__file__).resolve().parents[2],
                         capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr[-2000:]
    result = json.loads(ran.stdout.strip().splitlines()[-1])
    with capsys.disabled():
        print(f"\n[trial-certificates] {json.dumps(result)}", flush=True)
