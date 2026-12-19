"""/video/jobs: the HyperFrame faceless pipeline behind an HTTP job, for n8n to call.

Until now the pipeline ran by hand inside this container:
`storyboard/build.py -> rendering/run_job.py` (build, lint, render, timeline, QA). This
wraps it the way `/courses/render` wraps the slide video: POST returns a job id at once,
the work runs in a background thread, n8n polls GET. Mounted only when VIDEO_JOBS=1, so
the course worker image is unaffected.

    precheck    build.py on the package alone, before any voice is paid for
    narration   one clip per narrated deck entry + word transcripts   (video_narration)
    storyboard  build.py --layout boards                              (deterministic rules)
    render      run_job.py: build -> lint -> render -> timeline -> QA
    thumbnail   one frame of final.mp4

Idempotent per (slug, version, attempt): a repeat POST of a queued, running or finished
job returns it unchanged, so an n8n retry never pays for narration twice. A NEW attempt
(a QA retry) reuses an earlier attempt's narration when the spoken text and voice settings
are identical, so it re-renders without paying for the voice again. A failed job
may be posted again. State lives in <job>/job.json and survives a restart; a job that
was mid-run when the worker stopped comes back as failed, so n8n stops polling it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import PUBLIC_BASE_URL
from video_narration import BudgetExceeded, synthesize_sections
from video_package import VideoJobRequest, narration_texts, to_course_package

ROOT = Path(os.environ.get("VIDEO_JOBS_ROOT", "/data/video-jobs"))
VP = Path(__file__).resolve().parent / "video-production"
BRAND_DIRS = {"radiography": VP / "brand" / "radiography"}  # gymramp = the default tokens
RENDER_TIMEOUT = int(os.environ.get("VIDEO_RENDER_TIMEOUT", "28800"))
# The storyboard refuses 14 s with nothing new on screen. The pre-check has no audio, so it
# times sentences by its own estimate, which ran ~3 s short of real ElevenLabs timing on the
# first live script: hold it to a stricter limit.
PRECHECK_MAX_SECONDS = float(os.environ.get("VIDEO_PRECHECK_MAX_SECONDS", "12"))

# Published file name -> path inside the job folder. Nothing else is served.
FILES = {
    "final.mp4": "final.mp4",
    "preview.mp4": "preview.mp4",
    "thumbnail.png": "thumbnail.png",
    "storyboard.json": "storyboard.json",
    "video_qa.json": "qa/video_qa.json",
    "VIDEO_QA_REPORT.md": "qa/VIDEO_QA_REPORT.md",
}
KIND = {".mp4": "mp4", ".png": "png", ".json": "json", ".md": "md"}

router = APIRouter(prefix="/video/jobs")
_jobs: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()


def spawn(fn: Callable, *args: Any) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def run_cmd(cmd: List[str], env: Dict[str, str], timeout: int, log: Path) -> int:
    with open(log, "w", encoding="utf-8") as fh:
        try:
            return subprocess.run(cmd, env=env, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            fh.write("\ntimed out after %ds\n" % timeout)
            return 124


synthesize = synthesize_sections


def _set(job_id: str, **fields: Any) -> None:
    with _lock:
        job = _jobs.setdefault(job_id, {"job_id": job_id})
        job.update(fields)
        snapshot = dict(job)
    d = ROOT / job_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "job.json").write_text(json.dumps(snapshot, indent=2))


def _rehydrate() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for d in ROOT.iterdir():
        f = d / "job.json"
        if d.is_dir() and f.exists():
            job = json.loads(f.read_text())
            if job.get("status") not in ("done", "failed", "qa_failed"):
                job.update(status="failed", error="worker restarted before this job finished")
            _jobs[d.name] = job


def _env(req: VideoJobRequest) -> Dict[str, str]:
    env = dict(os.environ)
    env.pop("VP_BRAND_DIR", None)
    if req.brand in BRAND_DIRS:
        env["VP_BRAND_DIR"] = str(BRAND_DIRS[req.brand])
    return env


def _files(job_id: str) -> List[Dict[str, Any]]:
    d, out = ROOT / job_id, []
    for name, rel in FILES.items():
        p = d / rel
        if p.exists():
            out.append({"kind": KIND[p.suffix], "filename": name, "bytes": p.stat().st_size,
                        "url": "%s/video/jobs/%s/files/%s" % (PUBLIC_BASE_URL, job_id, name)})
    return out


def _pace_gaps(boards: List[Dict[str, Any]], limit: float) -> List[Dict[str, Any]]:
    sb = str(VP / "storyboard")
    if sb not in sys.path:
        sys.path.insert(0, sb)
    from boards import pace_gaps
    return pace_gaps(boards, limit)


def _describe_gap(gap: Dict[str, Any], boards: List[Dict[str, Any]]) -> str:
    """Name the part of the script and the kind of rewrite that gives the screen something to show."""
    b = next((x for x in boards if x["start"] <= gap["from"] < x["end"]), boards[-1])
    if b.get("kind") == "recap":
        where = ("the takeaways: make each takeaway one short sentence (under 15 words) with no markers "
                 "or figures, so each one gets its own visual")
    elif b.get("kind") == "hero":
        where = "the intro: shorten it to one or two short sentences"
    else:
        title = ((b.get("titles") or [{}])[0]).get("text", "")
        where = ("section %r: use shorter sentences, name lists of 2 to 4 items, and make every bullet a "
                 "phrase the narration says word for word, never a question" % title)
    return "nothing new on screen for about %.0f s in %s" % (gap["seconds"], where)


# What the planner draws beyond a plain text line (boards.py): a study card, an infographic
# (list, contrast, do/don't, time points, roadmap ...) or a term card.
RICH_KINDS = {"study", "infographic", "term"}


def _richness(boards: List[Dict[str, Any]]) -> List[str]:
    """Parts that would render as plain text only. GymRamp's videos draw something in every
    section and open on a "You will learn" roadmap; ours did not until the writer was asked to."""
    out = []
    for b in boards:
        kinds = {e.get("kind") for e in b.get("elements", [])}
        if b.get("kind") == "hero":
            if not any((e.get("spec") or {}).get("kind") == "roadmap" for e in b.get("elements", [])):
                out.append("the intro would show no 'You will learn' roadmap: end it by listing three things the viewer "
                           "will learn as short clauses, e.g. 'what X is, why Y matters, and how to Z'")
        elif b.get("kind") in ("stack", "gallery") and not kinds & RICH_KINDS:
            title = ((b.get("titles") or [{}])[0]).get("text", "")
            out.append("section %r would show plain text lines only: give it at least one of a named list of three "
                       "items ('X, Y, and Z'), a specific study with its population and result and its marker, a "
                       "contrast ('..., but ...'), 'That means ...', or 'X, not Y'" % title)
    return out


def precheck(req: VideoJobRequest, style: bool = True) -> List[str]:
    """Storyboard problems for this package, found WITHOUT audio. Empty when it should render.
    style=False keeps only what would make the storyboard refuse (a render job's gate)."""
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "package.json").write_text(json.dumps(to_course_package(req)))
        cfg_path = VP / "config" / "video.config.json"
        cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
        cfg.setdefault("storyboard", {})["max_scene_seconds"] = 999  # pacing is judged below, with a margin
        (t / "config.json").write_text(json.dumps(cfg))
        log = t / "precheck.log"
        rc = run_cmd([sys.executable, str(VP / "storyboard" / "build.py"), "--package", str(t / "package.json"),
                      "--layout", "boards", "--config", str(t / "config.json"), "--out", str(t / "storyboard.json")],
                     _env(req), 300, log)
        if rc != 0:
            text = log.read_text() if log.exists() else ""
            found = [ln.strip()[2:] for ln in text.splitlines() if ln.strip().startswith("- ")]
            return found or ["storyboard pre-check failed: " + text[-300:]]
        boards = json.loads((t / "storyboard.json").read_text()).get("boards") or []
        return [_describe_gap(g, boards) for g in _pace_gaps(boards, PRECHECK_MAX_SECONDS)] + (_richness(boards) if style else [])


VOICE_FIELDS = ("tts_provider", "tts_fallback_reason", "tts_characters_charged", "transcript_source", "transcript_fallback_reason")


def _voice_key(req: VideoJobRequest, texts: List[Optional[str]]) -> str:
    return hashlib.sha256(json.dumps([texts, req.tts_provider, req.transcribe, req.brand]).encode()).hexdigest()


def _reuse_narration(req: VideoJobRequest, key: str, src: Path) -> Optional[Dict[str, Any]]:
    """Copy an earlier attempt's narration into src when it was voiced from the same text."""
    for a in range(req.attempt - 1, 0, -1):
        prev_id = "%s-v%d-a%d" % (req.slug, req.version, a)
        prev = ROOT / prev_id / "source"
        meta = prev / "narration.json"
        if not meta.exists():
            continue
        saved = json.loads(meta.read_text())
        if saved.get("key") != key or not (prev / "durations.json").exists():
            continue
        for f in list(prev.glob("audio_*.mp3")) + [prev / "durations.json"]:
            shutil.copyfile(f, src / f.name)
        shutil.copytree(prev / "transcripts", src / "transcripts", dirs_exist_ok=True)
        return {**saved["voice"], "tts_characters_charged": 0, "narration_reused_from": prev_id}
    return None


def _run(job_id: str, req: VideoJobRequest) -> None:
    d = ROOT / job_id
    src, logs = d / "source", d / "render"
    try:
        src.mkdir(parents=True, exist_ok=True)
        logs.mkdir(parents=True, exist_ok=True)
        (src / "package.json").write_text(json.dumps(to_course_package(req), indent=2))
        env, py = _env(req), sys.executable

        _set(job_id, status="running", stage="precheck")
        problems = precheck(req, style=False)
        if problems:
            _set(job_id, status="failed", error="storyboard pre-check failed before any voice was paid for: " + "; ".join(problems))
            return

        _set(job_id, stage="narration")
        texts = narration_texts(req)
        key = _voice_key(req, texts)
        voice = _reuse_narration(req, key, src)
        if voice is None:
            voice = synthesize(texts, src, req.tts_provider, req.transcribe)
            (src / "narration.json").write_text(json.dumps({"key": key, "voice": {k: voice.get(k) for k in VOICE_FIELDS}}))
        _set(job_id, **voice)
        # Captions (video-use build_master_srt) and QA's narration check both read
        # edit/transcripts/; by hand, video-use's transcribe step put them there.
        edit = d / "edit" / "transcripts"
        edit.mkdir(parents=True, exist_ok=True)
        for t in (src / "transcripts").glob("*.json"):
            shutil.copyfile(t, edit / t.name)

        _set(job_id, stage="storyboard")
        if run_cmd([py, str(VP / "storyboard" / "build.py"), "--package", str(src / "package.json"),
                    "--durations", str(src / "durations.json"), "--transcripts", str(src / "transcripts"),
                    "--layout", "boards", "--out", str(d / "storyboard.json")],
                   env, 600, logs / "storyboard.log") != 0:
            raise RuntimeError("storyboard build failed, see render/storyboard.log")

        _set(job_id, stage="render")
        run_cmd([py, str(VP / "rendering" / "run_job.py"), "--job", str(d), "--title", req.title,
                 "--attempt", str(req.attempt)], env, RENDER_TIMEOUT, logs / "run_job.log")
        run = json.loads((logs / "run.json").read_text()) if (logs / "run.json").exists() else {}
        status = run.get("status", "failed:render")
        qa_path = d / "qa" / "video_qa.json"
        qa = json.loads(qa_path.read_text()).get("status") if qa_path.exists() else None
        fields = {"render_seconds": run.get("seconds"), "qa_result": qa}
        if status == "qa_failed":
            _set(job_id, status="qa_failed", stage="qa", files=_files(job_id), **fields)
            return
        if status != "ok":
            raise RuntimeError("%s, see render/run_job.log" % status)

        run_cmd(["ffmpeg", "-y", "-loglevel", "error", "-ss", "3.0", "-i", str(d / "final.mp4"),
                 "-frames:v", "1", str(d / "thumbnail.png")], env, 120, logs / "thumbnail.log")
        _set(job_id, status="done", stage="complete", files=_files(job_id), **fields)
    except BudgetExceeded as exc:
        _set(job_id, status="failed", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - reported to n8n via the poll
        traceback.print_exc()
        _set(job_id, status="failed", error=str(exc)[:2000])


@router.post("/precheck")
def precheck_endpoint(req: VideoJobRequest) -> Dict[str, Any]:
    """The same check a job runs first. Free: no voice, no render. Build Script calls it."""
    problems = precheck(req)
    return {"ok": not problems, "problems": problems}


@router.post("")
def start(req: VideoJobRequest) -> Dict[str, Any]:
    job_id = "%s-v%d-a%d" % (req.slug, req.version, req.attempt)
    if "/" in job_id or ".." in job_id:
        raise HTTPException(status_code=422, detail="invalid slug")
    with _lock:
        existing = _jobs.get(job_id)
    if existing and existing.get("status") in ("queued", "running", "done"):
        return {"job_id": job_id, "status": existing["status"], "reused": True}
    with _lock:
        _jobs[job_id] = {"job_id": job_id}
    _set(job_id, status="queued", stage="queued", attempt=req.attempt, brand=req.brand, error=None)
    spawn(_run, job_id, req)
    return {"job_id": job_id, "status": "queued", "reused": False}


@router.get("/{job_id}")
def status(job_id: str) -> Dict[str, Any]:
    with _lock:
        job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job")
    return dict(job)


@router.get("/{job_id}/files/{name}")
def file(job_id: str, name: str) -> FileResponse:
    rel = FILES.get(name)
    path = ROOT / job_id / rel if rel else None
    if rel is None or "/" in job_id or ".." in job_id or not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path)


_rehydrate()
