"""Spawn run_pipeline detached, capture summary to run_pipeline.log."""
import os, subprocess, sys

BASE = r"e:\programming\projects\nexly-main\nexly-main"
log_path = os.path.join(BASE, "run_pipeline.log")
done_path = os.path.join(BASE, "run_pipeline.done")

args = [sys.executable, r"nexly-intel\run_pipeline.py",
        "--subreddit", "SaaS", "--subreddit", "startups",
        "--limit-per-sub", "3", "--min-score", "60", "--batch", "6"]

flags = 0
try:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
except AttributeError:
    flags = 0
try:
    with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
        proc = subprocess.Popen(args, cwd=BASE, stdin=subprocess.DEVNULL,
                                stdout=lf, stderr=subprocess.STDOUT,
                                creationflags=flags, close_fds=True)
    print("SPAWNED_PID", proc.pid)
except Exception as exc:
    with open(done_path, "w", encoding="utf-8") as df:
        df.write(f"ERR {exc}\n")
    print("ERR", repr(exc))