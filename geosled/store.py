"""Durable JSON storage for analysis jobs."""
from __future__ import annotations

import copy
import re
import secrets
import shutil
import threading
from pathlib import Path

from . import config
from .util import atomic_write_json, now_iso, read_json

ID_RE = re.compile(r"^[a-f0-9]{10,24}$")


class JobStore:
    def __init__(self, jobs_dir: Path | None = None):
        self.jobs_dir = Path(jobs_dir or config.JOBS_DIR)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    @staticmethod
    def valid_id(job_id: str) -> bool:
        return bool(job_id and ID_RE.match(job_id))

    def _lock(self, job_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(job_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[job_id] = lock
            return lock

    def job_dir(self, job_id: str) -> Path:
        if not self.valid_id(job_id):
            raise ValueError("invalid job id")
        return self.jobs_dir / job_id

    def result_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "result.json"

    def new_id(self) -> str:
        for _ in range(20):
            job_id = secrets.token_hex(6)
            if not self.result_path(job_id).exists():
                return job_id
        raise RuntimeError("could not allocate a job id")

    def get(self, job_id: str) -> dict | None:
        if not self.valid_id(job_id):
            return None
        path = self.result_path(job_id)
        with self._lock(job_id):
            state = read_json(path)
            return copy.deepcopy(state) if isinstance(state, dict) else None

    def save(self, state: dict) -> None:
        job_id = state["id"]
        with self._lock(job_id):
            atomic_write_json(self.result_path(job_id), state)

    def mutate(self, job_id: str, fn):
        with self._lock(job_id):
            state = self.get(job_id)
            if state is None:
                raise KeyError(job_id)
            fn(state)
            state["updated_at"] = now_iso()
            atomic_write_json(self.result_path(job_id), state)
            return copy.deepcopy(state)

    def delete(self, job_id: str) -> bool:
        if not self.valid_id(job_id):
            return False
        job_dir = self.job_dir(job_id)
        with self._lock(job_id):
            if not job_dir.exists():
                return False
            shutil.rmtree(job_dir, ignore_errors=True)
        return True

    def list_states(self) -> list[dict]:
        states = []
        if not self.jobs_dir.is_dir():
            return states
        for child in self.jobs_dir.iterdir():
            if not child.is_dir() or not self.valid_id(child.name):
                continue
            state = read_json(child / "result.json")
            if isinstance(state, dict) and state.get("id"):
                states.append(state)
        states.sort(key=lambda s: s.get("created_at") or "", reverse=True)
        return states

    def cleanup_stale_temp_dirs(self) -> int:
        """Remove upload temp dirs left behind by an interrupted save."""
        count = 0
        for child in self.jobs_dir.glob("upload_*"):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                count += 1
        return count
