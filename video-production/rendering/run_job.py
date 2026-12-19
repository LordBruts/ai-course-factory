"""Run one faceless video job end to end inside the worker.

    python3 video-production/rendering/run_job.py --job /data/video-jobs/<id> \
        --title "Course title" [--attempt N] [--corrections file.json]

Steps, each logged to <job>/render/<step>.log with its duration in run.json:

    build     storyboard -> HyperFrames project        (rendering/build_project.py)
    lint      hyperframes lint, errors stop the job
    render    hyperframes render -> render/base.mp4
    timeline  EDL, captions burned in last, preview      (editing/timeline.py)
    qa        video_qa.json + VIDEO_QA_REPORT.md         (qa/checks.py)

A step is retried only for failures known to be transient on this host, and only by
their exact message: HyperFrames' FFmpeg and Chrome preflights give their binaries a
few seconds and intermittently lose that race on a slow disk, page loads occasionally
exceed the navigation budget, and capture can stall on a single slow frame. Any other
failure stops the job with its log.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_VP = os.path.dirname(_HERE)

TRANSIENT = ("FFmpeg cannot start", "Navigation timeout of", "Parallel capture timed out",
             "capture stalled: no frame progress", "Chrome cannot start")


def warm_browser(log_dir: str) -> None:
    """Read the browser binary into the page cache before HyperFrames times it.

    `render` gives `chrome-headless-shell --version` a few seconds before giving up. The
    binary is ~150 MB and this host's disk is an Optane-cached HDD that serves a cold read
    at a few MB/s, so the first launch after a restart takes ~30 s and the preflight fails
    with "Chrome cannot start" — nothing to do with the browser itself. One warm read
    costs little and makes the check pass.
    """
    chrome = os.environ.get("HYPERFRAMES_BROWSER_PATH")
    if not chrome or not os.path.exists(chrome):
        return
    with open(os.path.join(log_dir, "browser_warm.log"), "w", encoding="utf-8") as log:
        for attempt in range(3):
            started = time.time()
            try:
                proc = subprocess.run([chrome, "--version"], stdout=log, stderr=subprocess.STDOUT,
                                      timeout=180)
            except subprocess.TimeoutExpired:
                log.write("attempt %d: timed out after 180s\n" % (attempt + 1))
                continue
            log.write("attempt %d: exit %d in %.1fs\n" % (attempt + 1, proc.returncode, time.time() - started))
            if proc.returncode == 0:
                return

# This host's disk is an Optane-cached HDD: a cold read runs at a few MB/s, which turns
# HyperFrames' own budgets into the failure mode long before the render is at fault. The
# 10-minute default for the final encode is not enough for a long render here, and the
# capture watchdog calls a slow frame a stall after 60 s. Streaming the frames into ffmpeg
# (instead of spilling them to disk and encoding afterwards) keeps the working set small,
# though HyperFrames only takes that path with ONE worker and a composition under
# streamingEncodeMaxDurationSeconds, 240 s by default.
RENDER_ENV = {
    "PRODUCER_ENABLE_STREAMING_ENCODE": "true",
    "FFMPEG_ENCODE_TIMEOUT_MS": "3600000",
    "FFMPEG_STREAMING_TIMEOUT_MS": "3600000",
    "HF_DE_STALL_MS": "300000",
}


def step(job: str, name: str, cmd, timeout: int, retries: int = 0, env: dict | None = None) -> dict:
    log_path = os.path.join(job, "render", name + ".log")
    started = time.time()
    attempts = 0
    run_env = dict(os.environ, **env) if env else None
    while True:
        attempts += 1
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, env=run_env)
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        transient = proc.returncode != 0 and any(m in text for m in TRANSIENT)
        if proc.returncode == 0 or not transient or attempts > retries:
            break
        time.sleep(5)
    return {"step": name, "exit": proc.returncode, "attempts": attempts,
            "seconds": round(time.time() - started, 1), "transient_failure": transient if proc.returncode else False}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    ap.add_argument("--title", default="")
    ap.add_argument("--attempt", type=int, default=1)
    ap.add_argument("--corrections")
    ap.add_argument("--workers", help="render workers (default 2)")
    ap.add_argument("--from-step", help="skip the steps before this one (their outputs must exist)")
    args = ap.parse_args()
    job = os.path.abspath(args.job)
    os.makedirs(os.path.join(job, "render"), exist_ok=True)
    py = sys.executable
    record = {"job": job, "attempt": args.attempt, "started": time.time(), "steps": []}

    pkg_path = os.path.join(job, "source", "package.json")
    plan = [
        ("build", [py, os.path.join(_HERE, "build_project.py"), "--storyboard", os.path.join(job, "storyboard.json"),
                   "--audio-dir", os.path.join(job, "source"),
                   "--out", os.path.join(job, "project"), "--title", args.title], 600, 0),
        ("lint", ["hyperframes", "lint", os.path.join(job, "project")], 600, 1),
        ("render", ["hyperframes", "render", os.path.join(job, "project"), "--output",
                    os.path.join(job, "render", "base.mp4"),
                    "--quality", "looks", "--fps", "30", "--workers", args.workers or "2",
                    "--quiet"], 25200, 2, RENDER_ENV),
        ("timeline", [py, os.path.join(_VP, "editing", "timeline.py"), "--job", job], 3600, 0),
        ("qa", [py, os.path.join(_VP, "qa", "checks.py"), "--job", job, "--package", pkg_path,
                "--attempt", str(args.attempt)]
               + (["--corrections", args.corrections] if args.corrections else []), 3600, 0),
    ]
    status = "ok"
    if args.from_step:
        names = [n for n, *_ in plan]
        if args.from_step not in names:
            raise SystemExit("unknown step %s (steps: %s)" % (args.from_step, ", ".join(names)))
        plan = plan[names.index(args.from_step):]
    if any(n in ("render", "lint") for n, *_ in plan):
        warm_browser(os.path.join(job, "render"))
    for name, cmd, timeout, retries, *rest in plan:
        result = step(job, name, cmd, timeout, retries, rest[0] if rest else None)
        record["steps"].append(result)
        if result["exit"] != 0:
            # QA exits 1 when the render fails its checks: that is a result, not a crash.
            status = "qa_failed" if name == "qa" else "failed:" + name
            break
    record.update({"status": status, "finished": time.time(),
                   "seconds": round(time.time() - record["started"], 1)})
    with open(os.path.join(job, "render", "run.json"), "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
    print(json.dumps(record, indent=2))
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
