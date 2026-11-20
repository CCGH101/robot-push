#!/usr/bin/env python3
"""Sandbox process manager for the robot-push fleet — no systemd required.

Built for environments like the Altare Sandbox: a persistent Linux box
with SSH but no systemd. It replaces the systemd units + watchdog timers
used on the home VM:

- The 3 daemon projects run under a tiny restart wrapper (the equivalent
  of Restart=always): if the process exits, it is relaunched after 5 s.
- The 4 oneshot projects are fired by a built-in scheduler that ticks in
  Asia/Shanghai time and reproduces the systemd timer calendar exactly,
  including the dedup-safe catch-up slots. Fired slots are recorded in a
  state file so a scheduler restart never double-fires a slot.
- Everything is started with start_new_session, so logging out of SSH
  does not kill the fleet. Processes do NOT survive a sandbox reboot;
  re-run deploy_sandbox.sh after a restart.

Usage:
    python3 sandbox/sandbox_ctl.py start
    python3 sandbox/sandbox_ctl.py stop
    python3 sandbox/sandbox_ctl.py restart
    python3 sandbox/sandbox_ctl.py status
    python3 sandbox/sandbox_ctl.py run-once <project>   # real run, pushes!
    python3 sandbox/sandbox_ctl.py next                 # today's remaining slots
"""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME = os.path.join(ROOT, ".sandbox-runtime")
CST = ZoneInfo("Asia/Shanghai")
PY = sys.executable or "/usr/bin/python3"

DAEMONS = {
    "polymarket-monitor": ["-m", "src.monitor"],
    "breaking-alert": ["-m", "src.detector"],
    "first-shock-detector": ["-m", "src.detector"],
}

# Oneshot projects: module args + firing slots (hour, minute) in CST.
# These mirror the systemd timers in each project's systemd/ directory.
ONESHOTS = {
    "web3-radar": (["-m", "src.radar", "--once"],
                   [(h, 30) for h in range(0, 24, 2)]),
    "global-deal-hunter": (["-m", "src.monitor", "--once"],
                           [(h, 0) for h in range(1, 24, 2)]),
    "market-calendar": (["-m", "src.calendar_daily"], [(8, 0), (9, 45)]),
    "etf-flow-tracker": (["-m", "src.flow_daily"], [(9, 30), (11, 15)]),
}


def now_cst():
    return datetime.now(CST)


def pidfile(name):
    return os.path.join(RUNTIME, f"{name}.pid")


def read_pid(name):
    try:
        with open(pidfile(name)) as f:
            return int(f.read().strip())
    except Exception:
        return None


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_pid(name, pid):
    os.makedirs(RUNTIME, exist_ok=True)
    with open(pidfile(name), "w") as f:
        f.write(str(pid))


def launch(name, argv, logname):
    """Start a detached (own session) process, return its pid."""
    os.makedirs(RUNTIME, exist_ok=True)
    logpath = os.path.join(RUNTIME, logname)
    log = open(logpath, "ab")
    proc = subprocess.Popen(
        argv, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True)
    write_pid(name, proc.pid)
    return proc.pid


# ---------------------------------------------------------------- daemons
def start_daemon(name):
    pid = read_pid(name)
    if pid_alive(pid):
        print(f"{name}: already running (pid {pid})")
        return
    pid = launch(name, [PY, os.path.abspath(__file__), "_run_daemon", name],
                 f"{name}.stdout.log")
    print(f"{name}: started wrapper pid {pid}")


def _run_daemon(name):
    """Restart loop: the systemd Restart=always equivalent."""
    args = DAEMONS[name]
    workdir = os.path.join(ROOT, name)
    write_pid(name, os.getpid())
    restarts = []
    while True:
        started = time.time()
        proc = subprocess.run([PY, "-u"] + args, cwd=workdir)
        dur = time.time() - started
        print(f"[{now_cst():%F %T} CST] {name} exited rc={proc.returncode} "
              f"after {dur:.0f}s, restarting in 5s", flush=True)
        restarts = [t for t in restarts if time.time() - t < 3600]
        restarts.append(time.time())
        if len(restarts) > 20:
            print(f"{name}: >20 restarts in an hour, backing off 300s",
                  flush=True)
            time.sleep(300)
        else:
            time.sleep(5)


# -------------------------------------------------------------- scheduler
def state_path():
    return os.path.join(RUNTIME, "scheduler_state.json")


def load_state():
    try:
        with open(state_path()) as f:
            return json.load(f)
    except Exception:
        return {"fired": []}


def save_state(state):
    os.makedirs(RUNTIME, exist_ok=True)
    state["fired"] = state["fired"][-500:]
    with open(state_path(), "w") as f:
        json.dump(state, f)


def _scheduler():
    write_pid("scheduler", os.getpid())
    state = load_state()
    fired = set(state.get("fired", []))
    print(f"[{now_cst():%F %T} CST] scheduler started", flush=True)
    while True:
        try:
            n = now_cst()
            key_day = n.strftime("%F")
            for proj, (args, slots) in ONESHOTS.items():
                for (h, m) in slots:
                    if (n.hour, n.minute) == (h, m):
                        key = f"{key_day} {h:02d}:{m:02d} {proj}"
                        if key in fired:
                            continue
                        fired.add(key)
                        state["fired"] = sorted(fired)
                        save_state(state)
                        print(f"[{n:%F %T} CST] firing {proj}", flush=True)
                        try:
                            rc = subprocess.run(
                                [PY, "-u"] + args,
                                cwd=os.path.join(ROOT, proj),
                                timeout=3600).returncode
                            print(f"[{now_cst():%F %T} CST] {proj} done "
                                  f"rc={rc}", flush=True)
                        except Exception as e:
                            print(f"[{now_cst():%F %T} CST] {proj} failed: "
                                  f"{e}", flush=True)
        except Exception as e:
            print(f"scheduler tick error: {e}", flush=True)
        time.sleep(20)


def start_scheduler():
    pid = read_pid("scheduler")
    if pid_alive(pid):
        print(f"scheduler: already running (pid {pid})")
        return
    pid = launch("scheduler",
                 [PY, os.path.abspath(__file__), "_scheduler"],
                 "scheduler.stdout.log")
    print(f"scheduler: started pid {pid}")


# ---------------------------------------------------------------- control
def stop_one(name):
    pid = read_pid(name)
    if not pid_alive(pid):
        print(f"{name}: not running")
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.25)
    if pid_alive(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    print(f"{name}: stopped (pid {pid})")


def cmd_start():
    for name in DAEMONS:
        start_daemon(name)
    start_scheduler()


def cmd_stop():
    stop_one("scheduler")
    for name in DAEMONS:
        stop_one(name)


def cmd_status():
    print(f"root: {ROOT}")
    print(f"time: {now_cst():%F %T} CST (scheduler fires in CST)")
    for name in list(DAEMONS) + ["scheduler"]:
        pid = read_pid(name)
        state = f"running pid {pid}" if pid_alive(pid) else "NOT running"
        print(f"  {name}: {state}")
    state = load_state()
    today = now_cst().strftime("%F")
    todays = [k for k in state.get("fired", []) if k.startswith(today)]
    print(f"  oneshot slots fired today: {len(todays)}")
    for k in todays[-8:]:
        print(f"    {k}")


def cmd_next():
    n = now_cst()
    print(f"now: {n:%F %T} CST")
    upcoming = []
    for proj, (_args, slots) in ONESHOTS.items():
        for (h, m) in slots:
            if (h, m) > (n.hour, n.minute):
                upcoming.append((h, m, proj))
    for h, m, proj in sorted(upcoming):
        print(f"  today {h:02d}:{m:02d}  {proj}")
    if not upcoming:
        print("  (no more slots today)")


def cmd_run_once(proj):
    if proj not in ONESHOTS:
        print(f"unknown oneshot project: {proj} "
              f"(choose from {', '.join(ONESHOTS)})", file=sys.stderr)
        return 2
    args, _slots = ONESHOTS[proj]
    print(f"running {proj} once for real — this pushes to Telegram")
    return subprocess.run([PY, "-u"] + args,
                          cwd=os.path.join(ROOT, proj)).returncode


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 0
    cmd = sys.argv[1]
    if cmd == "start":
        cmd_start()
    elif cmd == "stop":
        cmd_stop()
    elif cmd == "restart":
        cmd_stop()
        time.sleep(1)
        cmd_start()
    elif cmd == "status":
        cmd_status()
    elif cmd == "next":
        cmd_next()
    elif cmd == "run-once":
        if len(sys.argv) < 3:
            print("usage: run-once <project>", file=sys.stderr)
            return 2
        return cmd_run_once(sys.argv[2])
    elif cmd == "_run_daemon":
        _run_daemon(sys.argv[2])
    elif cmd == "_scheduler":
        _scheduler()
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
