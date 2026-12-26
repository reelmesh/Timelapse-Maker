"""One contained media job at a time, with bounded local automation results."""
from __future__ import annotations

from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import tempfile
import threading
from uuid import uuid4

from .preview import frame_preview
from .rendering import render_project
from .runner import FFmpegRunner, StillRunner


MAX_JOBS = 16
MAX_LOG_LINES = 200
MAX_LOG_CHARS = 2048
MAX_IMAGE_BYTES = 8 * 1024**2


class JobManager:
    """Session-owned jobs; paths and overwrite permission are checked by the caller."""

    def __init__(self, cache_root):
        root = Path(cache_root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        self._scratch = tempfile.TemporaryDirectory(prefix="mcp-jobs-", dir=root)
        self._jobs = OrderedDict()
        self._lock = threading.RLock()
        self._active = self._runner = self._thread = None
        self._closed = False

    def check_available(self):
        with self._lock:
            if self._closed:
                raise ValueError("The job manager is closed.")
            if self._active is not None:
                raise ValueError("A media job is already running; wait or cancel it first.")

    def _snapshot(self, job):
        return deepcopy({key: list(value) if key == "logs" else value
                         for key, value in job.items() if key != "image"})

    def _job(self, identifier):
        try:
            return self._jobs[identifier]
        except (KeyError, TypeError):
            raise ValueError("Unknown or expired job ID.") from None

    def _start(self, kind, work):
        with self._lock:
            self.check_available()
            while len(self._jobs) >= MAX_JOBS:
                self._jobs.popitem(last=False)
            identifier = str(uuid4())
            job = {"id": identifier, "kind": kind, "state": "running", "progress": None,
                   "logs": deque(maxlen=MAX_LOG_LINES), "result": None, "image": None}
            runner = StillRunner() if kind == 'review' else FFmpegRunner()
            self._jobs[identifier] = job
            self._active, self._runner = identifier, runner
            thread = threading.Thread(target=self._run, args=(job, runner, work), daemon=True)
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._jobs.pop(identifier)
                self._active = self._runner = self._thread = None
                raise
            return self._snapshot(job)

    def _log(self, job, text):
        # Iterate without splitlines(), so one large worker message does not duplicate its storage.
        start = 0
        text = str(text)
        with self._lock:
            while start < len(text):
                end = text.find("\n", start)
                if end < 0:
                    end = len(text)
                job["logs"].append(text[start:min(end, start + MAX_LOG_CHARS)].rstrip("\r"))
                start = end + 1

    def _progress(self, job, phase, index, count, name, frame=0, total=None):
        with self._lock:
            job["progress"] = {"phase": str(phase)[:128], "index": index, "count": count,
                               "name": str(name)[:MAX_LOG_CHARS], "frame": frame, "total": total}

    def _run(self, job, runner, work):
        image = None
        try:
            with tempfile.TemporaryDirectory(prefix=f"{job['kind']}-", dir=self._scratch.name) as directory:
                result, image = work(Path(directory), runner,
                    lambda *args: self._progress(job, *args), lambda text: self._log(job, text))
                if image is not None and len(image) > MAX_IMAGE_BYTES:
                    raise ValueError("Preview exceeds the 8 MiB image result limit.")
            if job["kind"] in {"render", "conversion", "photos", "package", "queue", "handoff", "bridge"}:
                # Publication can finish before a racing cancellation reaches this manager.
                # Only the renderer knows whether the last file was actually published.
                state = "cancelled" if result["cancelled"] else "succeeded" if result["success"] else "failed"
            elif runner._cancelled.is_set():
                state = "cancelled"
                result["cancelled"] = True
                result["success"] = False
                result["message"] = "Job cancelled."
                image = None
            else:
                state = "succeeded" if result.get("success", True) else "failed"
        except Exception as error:
            cancelled = runner._cancelled.is_set()
            state = "cancelled" if cancelled else "failed"
            result = {"success": False, "cancelled": cancelled,
                      "message": "Job cancelled." if cancelled else str(error)[:MAX_LOG_CHARS]}
            image = None
        with self._lock:
            if image is not None:
                for previous in self._jobs.values():
                    if previous["image"] is not None:
                        previous["image"] = None
                        previous["result"]["image_available"] = False
            if job["kind"] == "preview":
                result["image_available"] = image is not None
            job.update(state=state, result=result, image=image)
            self._active = self._runner = None

    def start_render(self, project, sequences, output_dir, *, overwrite=False, validate_only=False,
                     name_template=None, review=None):
        if type(validate_only) is not bool:
            raise ValueError("Validation mode must be true or false.")
        sequences = tuple(sequences)
        destination = Path(output_dir).expanduser()
        def work(directory, runner, progress, log):
            result = asdict(render_project(project, sequences, destination, runner, directory,
                                          overwrite=overwrite, validate_only=validate_only, status=progress, log=log,
                                          name_template=name_template, review=review))
            result["completed"] = [str(path) for path in result["completed"]]
            result["planned"] = [str(path) for path in result["planned"]]
            result["failed"] = str(result["failed"]) if result["failed"] is not None else None
            return result, None
        return self._start("validation" if validate_only else "render", work)

    def start_package(self, plan, *, check_read=None, check_write=None):
        from .package import publish_package
        def work(_directory, runner, progress, _log):
            output = publish_package(plan, cancelled=runner._cancelled.is_set, check_read=check_read,
                                     check_write=check_write,
                                     progress=lambda phase, index, count: progress(phase, index, count, plan.destination.name))
            return {"success": True, "cancelled": False, "completed": [str(output)],
                    "message": "Project copy verified."}, None
        return self._start("package", work)

    def start_handoff(self, plan, *, check_read=None, check_write=None):
        from .resolve_handoff import publish_handoff
        def execute(_directory, runner, progress, log):
            return publish_handoff(plan, runner, status=progress, log=log,
                                   check_read=check_read, check_write=check_write)
        return self._start_delivery('handoff', execute, False)

    def start_conversion(self, review, *, validate_only=False):
        from .video_convert import convert_video
        def execute(_directory, runner, progress, log):
            return convert_video(review, runner, validate_only=validate_only, status=progress, log=log)
        return self._start_delivery('conversion', execute, validate_only)

    def start_queue(self, store, *, identifier=None, expected_revision=None):
        def execute(_directory, runner, progress, log):
            return store.run(runner, identifier=identifier, expected_revision=expected_revision,
                             status=progress, log=log), None
        return self._start('queue', execute)

    def start_review(self, task):
        def execute(_directory, runner, progress, log):
            return task(runner, progress), None
        return self._start('review', execute)

    def start_bridge(self, plan, *, check_read, check_write, publication):
        from .gap_bridge import publish_bridge
        def execute(_directory, runner, progress, log):
            project, _ = publish_bridge(plan, cancelled=runner._cancelled.is_set, publication=publication,
                check_read=check_read, check_write=check_write,
                progress=lambda i, count: progress('Copying and verifying photos', i, count, plan.destination.name))
            return dict(success=True, cancelled=False, completed=[str(plan.destination)], clip_id=project.clips[-1].id,
                        message='Joined take added to the project and excluded from delivery. Save to keep the edit.'), None
        return self._start('bridge', execute)

    def start_photos(self, project, sequences, review, *, validate_only=False):
        from .photo_export import render_photos
        sequences = tuple(sequences)
        def execute(directory, runner, progress, log):
            return render_photos(project, sequences, review.paths[0], runner, directory, review=review,
                                 mode=review.mode, format=review.format, validate_only=validate_only,
                                 status=progress, log=log)
        return self._start_delivery('photos', execute, validate_only)

    def _start_delivery(self, kind, execute, validate_only):
        if type(validate_only) is not bool:
            raise ValueError("Validation mode must be true or false.")
        def work(directory, runner, progress, log):
            result = asdict(execute(directory, runner, progress, log))
            for key in ('completed', 'planned'):
                result[key] = [str(path) for path in result[key]]
            result['failed'] = str(result['failed']) if result['failed'] else None
            return result, None
        return self._start('validation' if validate_only else kind, work)

    def start_preview(self, project, sequence, *, output_frame=0, view="output", region=None, timeline_position=None):
        region = tuple(region) if region is not None else None
        timeline_position = dict(timeline_position) if timeline_position is not None else None
        def work(directory, runner, progress, log):
            metadata, image = frame_preview(project, sequence, directory, runner,
                output_frame=output_frame, view=view, region=region, status=progress, log=log)
            if timeline_position is not None:
                metadata["timeline_position"] = timeline_position
            return {**metadata, "success": True, "cancelled": False, "message": "Preview ready."}, image
        return self._start("preview", work)

    def status(self, job_id):
        with self._lock:
            return self._snapshot(self._job(job_id))

    def preview_image(self, job_id):
        with self._lock:
            return self._job(job_id)["image"]

    def cancel(self, job_id):
        with self._lock:
            job = self._job(job_id)
            if job["state"] == "running":
                self._runner.cancel()
            return self._snapshot(job)

    def close(self):
        with self._lock:
            self._closed = True
            runner, thread = self._runner, self._thread
        if runner is not None:
            runner.cancel()
        if thread is not None:
            thread.join()
        with self._lock:
            for job in self._jobs.values():
                job["image"] = None
                if job["kind"] == "preview" and job["result"] is not None:
                    job["result"]["image_available"] = False
            self._scratch.cleanup()
