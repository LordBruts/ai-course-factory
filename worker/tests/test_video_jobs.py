"""The /video/jobs API. Narration and every subprocess are fakes, run synchronously,
so these tests render nothing and spend nothing.

    python -m unittest discover -s worker/tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("JOBS_ROOT", tempfile.mkdtemp())
os.environ["VIDEO_JOBS_ROOT"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "video-production" / "storyboard"))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as worker_app  # noqa: E402
import video_jobs as vj  # noqa: E402
from video_narration import BudgetExceeded  # noqa: E402

BODY = {
    "brand": "radiography", "slug": "ai-triage", "version": 1, "attempt": 1,
    "title": "AI triage", "subtitle": "Evidence", "intro_notes": "Intro.",
    "sections": [{"title": "S1", "bullets": ["b"], "notes": "Narration [1].", "refs": [1]}],
    "takeaways": ["t"], "takeaways_notes": "Recap.",
    "references": [{"n": 1, "citation": "A (2025).", "url": "https://x.org"}],
    "references_notes": "Sources below.", "tts_provider": "edge", "transcribe": False,
}


# Boards as storyboard/build.py writes them; pace_gaps reads start/end, titles[].at and
# elements[].enter_at. PACED changes every few seconds; STILL holds one section for 20 s.
PACED = [{"board_id": "B01", "kind": "hero", "start": 0.0, "end": 8.0, "titles": [{"text": "T", "at": 0.0}],
          "elements": [{"kind": "infographic", "enter_at": 4.0, "spec": {"kind": "roadmap"}}]},
         {"board_id": "B02", "kind": "stack", "start": 8.0, "end": 16.0, "titles": [{"text": "Rich", "at": 8.0}],
          "elements": [{"kind": "statement", "enter_at": 8.2}, {"kind": "study", "enter_at": 12.0}]}]
# Live test 2 vs the user's GymRamp reference: our sections drew plain text lines only, the
# reference drew a list, a study card or a contrast in every section, and a "You will learn" roadmap.
PLAIN = [{"board_id": "B01", "kind": "hero", "start": 0.0, "end": 8.0, "titles": [{"text": "T", "at": 0.0}],
          "elements": [{"kind": "statement", "enter_at": 4.0}]},
         {"board_id": "B02", "kind": "stack", "start": 8.0, "end": 16.0, "titles": [{"text": "Plain Section", "at": 8.0}],
          "elements": [{"kind": "statement", "enter_at": 8.2}, {"kind": "statement", "enter_at": 12.0}]}]
STILL = PACED[:1] + [{"board_id": "B02", "kind": "stack", "start": 8.0, "end": 30.0,
                  "titles": [{"text": "What Radiographers Should Ask", "at": 8.0}], "elements": [{"kind": "study", "enter_at": 8.2}]},
                 {"board_id": "B03", "kind": "recap", "start": 30.0, "end": 52.0,
                  "titles": [{"text": "Key Takeaways", "at": 30.0}], "elements": [{"kind": "infographic", "enter_at": 30.5}]}]


class Fakes:
    def __init__(self, qa_status="pass", run_status="ok", budget=False):
        self.calls, self.envs = [], []
        self.qa_status, self.run_status, self.budget = qa_status, run_status, budget
        self.precheck_boards, self.precheck_reject = PACED, None

    def synth(self, texts, out_dir, provider, transcribe, **kw):
        self.synth_calls = getattr(self, "synth_calls", 0) + 1
        if self.budget:
            raise BudgetExceeded("narration is 9000 characters, over MAX_TTS_CHARS=3000")
        (Path(out_dir) / "durations.json").write_text("{}")
        (Path(out_dir) / "transcripts").mkdir(exist_ok=True)
        (Path(out_dir) / "transcripts" / "audio_00.json").write_text('{"words": []}')
        (Path(out_dir) / "audio_00.mp3").write_bytes(b"ID3voice")
        return {"tts_provider": "elevenlabs", "tts_fallback_reason": None, "tts_characters_charged": 2700,
                "transcript_source": "tts_timings", "transcript_fallback_reason": None}

    def run(self, cmd, env, timeout, log):
        self.calls.append(cmd)
        self.envs.append(env)
        job = Path(cmd[cmd.index("--job") + 1]) if "--job" in cmd else None
        if any(str(c).endswith("build.py") for c in cmd) and "--durations" not in cmd:
            # the pre-check: no audio yet, so no durations and no transcripts
            if self.precheck_reject:
                Path(log).write_text("storyboard failed validation:\n  - " + self.precheck_reject + "\n")
                return 1
            Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps({"boards": self.precheck_boards}))
            return 0
        if any(str(c).endswith("build.py") for c in cmd):
            Path(cmd[cmd.index("--out") + 1]).write_text("{}")
            return 0
        if any(str(c).endswith("run_job.py") for c in cmd):
            (job / "render").mkdir(exist_ok=True)
            (job / "render" / "run.json").write_text(json.dumps({"status": self.run_status, "seconds": 42.0}))
            if self.run_status in ("ok", "qa_failed"):
                (job / "final.mp4").write_bytes(b"mp4")
                (job / "preview.mp4").write_bytes(b"mp4")
                (job / "qa").mkdir(exist_ok=True)
                (job / "qa" / "video_qa.json").write_text(json.dumps({"status": self.qa_status}))
            return 0 if self.run_status == "ok" else 1
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"png")
            return 0
        raise AssertionError("unexpected command %r" % (cmd,))


class VideoJobs(unittest.TestCase):
    def setUp(self):
        vj._jobs.clear()
        self.fakes = Fakes()
        vj.spawn = lambda fn, *a: fn(*a)
        vj.synthesize = self.fakes.synth
        vj.run_cmd = self.fakes.run
        api = FastAPI()
        api.include_router(vj.router)
        self.client = TestClient(api)

    def post(self, **over):
        return self.client.post("/video/jobs", json={**BODY, **over})

    def test_post_then_poll_done(self):
        r = self.post().json()
        self.assertEqual((r["job_id"], r["reused"]), ("ai-triage-v1-a1", False))
        job = self.client.get("/video/jobs/ai-triage-v1-a1").json()
        self.assertEqual((job["status"], job["stage"], job["qa_result"]), ("done", "complete", "pass"))
        self.assertEqual(job["render_seconds"], 42.0)
        names = {f["filename"] for f in job["files"]}
        self.assertEqual(names, {"final.mp4", "preview.mp4", "thumbnail.png", "storyboard.json", "video_qa.json"})

    def test_radiography_brand_reaches_subprocesses(self):
        self.post()
        self.assertTrue(all(e.get("VP_BRAND_DIR", "").endswith("brand/radiography") for e in self.fakes.envs))

    def test_gymramp_brand_uses_default(self):
        self.post(brand="gymramp", slug="g")
        self.assertTrue(all("VP_BRAND_DIR" not in e for e in self.fakes.envs))

    def test_idempotent_repeat(self):
        self.post()
        n = len(self.fakes.calls)
        r = self.post().json()
        self.assertEqual((r["job_id"], r["reused"]), ("ai-triage-v1-a1", True))
        self.assertEqual(len(self.fakes.calls), n)

    def test_new_attempt_is_new_job(self):
        self.post()
        self.assertEqual(self.post(attempt=2).json()["job_id"], "ai-triage-v1-a2")

    def test_transcripts_copied_where_captions_and_qa_read_them(self):
        self.post()
        edit = Path(os.environ["VIDEO_JOBS_ROOT"]) / "ai-triage-v1-a1" / "edit" / "transcripts" / "audio_00.json"
        self.assertTrue(edit.exists())

    # A QA retry is a new job (attempt + 1) with the same script. Voicing it again would spend
    # ~2,700 ElevenLabs credits per attempt for identical audio (spec 5.5: "does not re-voice
    # unless the script changed").
    def test_qa_retry_reuses_narration_of_earlier_attempt(self):
        self.fakes.run_status, self.fakes.qa_status = "qa_failed", "fail"
        self.post(slug="reuse-a")
        self.fakes.run_status, self.fakes.qa_status = "ok", "pass"
        self.post(slug="reuse-a", attempt=2)
        self.assertEqual(self.fakes.synth_calls, 1)
        job = self.client.get("/video/jobs/reuse-a-v1-a2").json()
        self.assertEqual((job["status"], job["tts_characters_charged"], job["narration_reused_from"]), ("done", 0, "reuse-a-v1-a1"))
        self.assertEqual(job["tts_provider"], "elevenlabs")
        src = Path(os.environ["VIDEO_JOBS_ROOT"]) / "reuse-a-v1-a2" / "source"
        self.assertEqual((src / "audio_00.mp3").read_bytes(), b"ID3voice")
        self.assertTrue((Path(os.environ["VIDEO_JOBS_ROOT"]) / "reuse-a-v1-a2" / "edit" / "transcripts" / "audio_00.json").exists())

    def test_changed_script_is_voiced_again(self):
        self.post(slug="reuse-b")
        self.post(slug="reuse-b", attempt=2, intro_notes="A different intro.")
        self.assertEqual(self.fakes.synth_calls, 2)

    def test_other_voice_settings_are_voiced_again(self):
        self.post(slug="reuse-c")
        self.post(slug="reuse-c", attempt=2, tts_provider="elevenlabs")
        self.assertEqual(self.fakes.synth_calls, 2)

    # Live test 2: the storyboard refused a still screen AFTER ~2,700 ElevenLabs credits were
    # spent. build.py with no audio predicts the same gaps, so it runs first, for free.
    def test_precheck_endpoint_names_the_section_and_the_fix(self):
        self.fakes.precheck_boards = STILL
        r = self.client.post("/video/jobs/precheck", json=BODY).json()
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["problems"]), 2)
        self.assertIn("What Radiographers Should Ask", r["problems"][0])
        self.assertIn("takeaway", r["problems"][1].lower())

    def test_precheck_flags_plain_text_sections_and_missing_roadmap(self):
        self.fakes.precheck_boards = PLAIN
        r = self.client.post("/video/jobs/precheck", json=BODY).json()
        self.assertFalse(r["ok"])
        joined = " | ".join(r["problems"])
        self.assertIn("Plain Section", joined)
        self.assertIn("plain text", joined)
        self.assertIn("what", next(p for p in r["problems"] if "intro" in p))

    def test_job_renders_plain_text_sections(self):
        # style is the script loop's job; a render job stops only for what would break the storyboard
        self.fakes.precheck_boards = PLAIN
        self.post(slug="plain-a")
        self.assertEqual(self.client.get("/video/jobs/plain-a-v1-a1").json()["status"], "done")

    def test_precheck_endpoint_ok_when_paced(self):
        self.assertEqual(self.client.post("/video/jobs/precheck", json=BODY).json(), {"ok": True, "problems": []})

    def test_precheck_reports_other_storyboard_problems(self):
        self.fakes.precheck_reject = "S020: on-screen text claims to be a slide bullet but is not one"
        r = self.client.post("/video/jobs/precheck", json=BODY).json()
        self.assertEqual((r["ok"], r["problems"]), (False, ["S020: on-screen text claims to be a slide bullet but is not one"]))

    def test_job_failing_precheck_stops_before_any_voice(self):
        self.fakes.precheck_boards = STILL
        self.post(slug="pre-a")
        job = self.client.get("/video/jobs/pre-a-v1-a1").json()
        self.assertEqual((job["status"], job["stage"]), ("failed", "precheck"))
        self.assertIn("before any voice", job["error"])
        self.assertEqual(getattr(self.fakes, "synth_calls", 0), 0)

    def test_unknown_job_404(self):
        self.assertEqual(self.client.get("/video/jobs/nope-v1-a1").status_code, 404)

    def test_file_whitelist(self):
        self.post()
        base = "/video/jobs/ai-triage-v1-a1/files/"
        self.assertEqual(self.client.get(base + "final.mp4").status_code, 200)
        self.assertEqual(self.client.get(base + "..%2Fapp.py").status_code, 404)
        self.assertEqual(self.client.get(base + "package.json").status_code, 404)

    def test_qa_exit_1_is_qa_failed_not_failed(self):
        self.fakes.run_status, self.fakes.qa_status = "qa_failed", "fail"
        self.post()
        job = self.client.get("/video/jobs/ai-triage-v1-a1").json()
        self.assertEqual((job["status"], job["qa_result"]), ("qa_failed", "fail"))

    def test_render_step_failure_is_failed(self):
        self.fakes.run_status = "failed:render"
        self.post()
        job = self.client.get("/video/jobs/ai-triage-v1-a1").json()
        self.assertEqual(job["status"], "failed")
        self.assertIn("render", job["error"])

    def test_budget_exceeded_is_failed_with_reason_and_no_render(self):
        self.fakes.budget = True
        self.post()
        job = self.client.get("/video/jobs/ai-triage-v1-a1").json()
        self.assertEqual(job["status"], "failed")
        self.assertIn("MAX_TTS_CHARS", job["error"])
        # only the free pre-check ran: no storyboard with audio, no render
        self.assertEqual([c for c in self.fakes.calls if "--durations" in c or any(str(x).endswith("run_job.py") for x in c)], [])

    def test_failed_job_can_be_retried(self):
        self.fakes.budget = True
        self.post()
        self.fakes.budget = False
        r = self.post().json()
        self.assertFalse(r["reused"])
        self.assertEqual(self.client.get("/video/jobs/ai-triage-v1-a1").json()["status"], "done")

    def test_interrupted_job_rehydrates_as_failed(self):
        d = Path(os.environ["VIDEO_JOBS_ROOT"]) / "x-v1-a1"
        d.mkdir(parents=True, exist_ok=True)
        (d / "job.json").write_text(json.dumps({"job_id": "x-v1-a1", "status": "running"}))
        vj._rehydrate()
        self.assertEqual(vj._jobs["x-v1-a1"]["status"], "failed")

    def test_rejects_empty_sections(self):
        self.assertEqual(self.post(sections=[]).status_code, 422)

    def test_router_absent_without_flag(self):
        self.assertNotEqual(os.environ.get("VIDEO_JOBS"), "1")
        paths = {getattr(r, "path", "") for r in worker_app.app.routes}
        self.assertNotIn("/video/jobs", paths)


if __name__ == "__main__":
    unittest.main()
