"""Crash a disposable process immediately after each persistent step, then reopen the journal."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
CHILD = """
import json, runpy, sys
m=runpy.run_path(sys.argv[1])
print("ready",flush=True)
payload=json.loads(sys.stdin.buffer.readline())
print(json.dumps(m["worker"](**payload)),flush=True)
"""


def worker(folder, identity, step):
    # Invoked by the child process only. Everything in this test is synthetic.
    import os
    import runpy
    m = runpy.run_path(str(HERE/"demo.py"))
    router = m["Router"](Path(folder)/"test.db", identity)
    args = m["ARGS"]
    if step == "probe":
        try:
            card = router.reserve(*args)
            router.claim(*args, card)
        except m["Hold"]:
            return "held"
        return "winner"
    if step not in range(6):
        raise ValueError("test step")
    card = router.reserve(*args)
    if step >= 1:
        ticket = router.claim(*args, card)
    if step >= 2:
        router.record_authorization(*args, card, ticket, m["AUTH"])
    if step >= 3:
        router.admit_verified(*args, card, m["AUTH"], verified_event=m["EVENT"])
    if step >= 4:
        owner = router.start(*args, card)
    if step >= 5:
        router.finish(*args, card, owner, m["FILE"])
    os._exit(91)


def run():
    import runpy
    m = runpy.run_path(str(HERE/"demo.py"))
    router_class = m["Router"]
    phases = m["orders"].PHASES
    args = m["ARGS"]

    def children(count, folder, identity, step):
        payload = json.dumps(dict(folder=folder, identity=identity, step=step)).encode("ascii") + b"\n"
        processes = []
        try:
            for _ in range(count):
                p = subprocess.Popen([sys.executable, "-IB", "-c", CHILD, str(Path(__file__).resolve())],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                processes.append(p)
            for proc in processes:
                if proc.stdout.readline() != b"ready\n":
                    raise RuntimeError("child did not start")
            for proc in processes:
                proc.stdin.write(payload)
                proc.stdin.flush()
            return [(p.wait(timeout=20), p.stdout.read()) for p in processes]
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    stream.close()

    def observe(router):
        card = router.find(*args)
        return m["orders"].recover(router, *args, card, read_challenge=m["orders"].challenge())["phase"]

    recovered = []
    for step in range(6):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.db"
            identity = router_class.create(path)
            if children(1, folder, identity, step) != [(91, b"")]:
                raise RuntimeError("unexpected exit")
            reopened = router_class(path, identity)
            if observe(reopened) != phases[step]:
                raise RuntimeError("unstable outcome")
            card = reopened.find(*args)
            if step > 0:
                try:
                    reopened.claim(*args, card)
                except m["Hold"]:
                    pass
                else:
                    raise RuntimeError("repeated claim")
            if step >= 4:
                try:
                    reopened.start(*args, card)
                except m["Hold"]:
                    pass
                else:
                    raise RuntimeError("work reissued")
            if step == 5 and reopened.original(*args, card) != m["FILE"]:
                raise RuntimeError("result mismatch")
            recovered.append(observe(reopened))
    with TemporaryDirectory() as folder:
        path = Path(folder) / "test.db"
        identity = router_class.create(path)
        attempts = children(8, folder, identity, "probe")
        if (attempts.count((0, b'"winner"\n')) != 1 or attempts.count((0, b'"held"\n')) != 7
                or observe(router_class(path, identity)) != phases[1]):
            raise RuntimeError("unexpected contention")
    return dict(crash_points=recovered, processes_in_race=8, claimed=1, held=7, real_payments=0)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
