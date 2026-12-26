"""Job orchestration: metadata → OCR → geocoding → web search → address candidates."""
from __future__ import annotations

import copy
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from . import config, metadata, ocr_engine, webintel
from .geo import GeoError, GeoService, get_geo
from .hints import HintLocator, empty_feedback, empty_hints, ensure_user_state, normalize_hints
from .location import LocationResolver
from .store import JobStore
from .util import clean_text, now_iso
from . import photo_memory, trace

log = logging.getLogger("geosled.analysis")

SEARCH_ENGINES = ("yandex", "google", "bing")
SEARCH_NAMES = {"yandex": "Яндекс", "google": "Google", "bing": "Bing"}

STAGE_LABELS = {
    "file": "Файл и превью",
    "metadata": "Метаданные и GPS",
    "ocr": "Текст на фото",
    "geo": "Адрес и часовой пояс",
    "search": "Поиск в Яндексе, Google и Bing",
    "location": "Адреса и кандидаты",
}
STAGE_WEIGHTS = {"file": 5, "metadata": 10, "ocr": 25, "geo": 10, "search": 35, "location": 15}


class JobBusyError(RuntimeError):
    pass


def blank_engine(status: str = "not_started") -> dict:
    return {
        "status": status, "error": None, "error_code": None, "tags": [], "results": [],
        "raw_text": "", "raw_links_count": 0, "has_screenshot": False, "started_at": None,
        "finished_at": None, "duration_ms": 0, "searched_at": None,
    }


def blank_search() -> dict:
    return {"status": "not_started", "started_at": None, "finished_at": None,
            "engines": {e: blank_engine() for e in SEARCH_ENGINES}}


def aggregate_search_status(search: dict) -> str:
    engines = search.get("engines") or {}
    states = [e.get("status") for e in engines.values() if isinstance(e, dict)]
    if any(s in ("pending", "running") for s in states):
        return "running"
    if any(s in ("done", "manual") for s in states):
        return "done"
    if any(s == "error" for s in states):
        return "error"
    if all(s == "not_started" for s in states):
        return "not_started"
    return "done"


def search_busy(state: dict) -> bool:
    if state.get("status") in ("queued", "running"):
        return True
    engines = ((state.get("search") or {}).get("engines") or {})
    return any(isinstance(e, dict) and e.get("status") in ("pending", "running") for e in engines.values())


def _recalc_progress(state: dict) -> None:
    stages = state.setdefault("progress", {}).setdefault("stages", [])
    total = sum(s.get("weight", 10) for s in stages) or 1
    complete = sum(s.get("weight", 10) for s in stages if s.get("status") in ("done", "skipped", "error"))
    running = sum(s.get("weight", 10) * 0.35 for s in stages if s.get("status") == "running")
    pct = int(round(min(100.0, (complete + running) * 100.0 / total)))
    if stages and all(s.get("status") in ("done", "skipped", "error") for s in stages):
        pct = 100
    state["progress"]["percent"] = pct
    state["progress"]["current"] = next((s["key"] for s in stages if s.get("status") == "running"), None)


def _set_stage(state: dict, key: str, status: str) -> None:
    for stage in state.setdefault("progress", {}).get("stages", []):
        if stage["key"] == key:
            stage["status"] = status
            break
    _recalc_progress(state)


def _ensure_stage(state: dict, key: str) -> None:
    stages = state.setdefault("progress", {}).setdefault("stages", [])
    if any(s["key"] == key for s in stages):
        _recalc_progress(state)
        return
    stage = {"key": key, "label": STAGE_LABELS[key], "status": "pending", "weight": STAGE_WEIGHTS[key]}
    if key == "search":
        idx = next((i for i, s in enumerate(stages) if s["key"] == "location"), len(stages))
        stages.insert(idx, stage)
    else:
        stages.append(stage)
    _recalc_progress(state)


def _make_stages(search_enabled: bool) -> list[dict]:
    stages = [
        {"key": "file", "label": STAGE_LABELS["file"], "status": "done", "weight": STAGE_WEIGHTS["file"]},
        {"key": "metadata", "label": STAGE_LABELS["metadata"], "status": "pending", "weight": STAGE_WEIGHTS["metadata"]},
        {"key": "ocr", "label": STAGE_LABELS["ocr"], "status": "pending", "weight": STAGE_WEIGHTS["ocr"]},
        {"key": "geo", "label": STAGE_LABELS["geo"], "status": "pending", "weight": STAGE_WEIGHTS["geo"]},
    ]
    if search_enabled:
        stages.append({"key": "search", "label": STAGE_LABELS["search"], "status": "pending",
                       "weight": STAGE_WEIGHTS["search"]})
    stages.append({"key": "location", "label": STAGE_LABELS["location"], "status": "pending",
                   "weight": STAGE_WEIGHTS["location"]})
    return stages


def normalize_legacy_state(state: dict) -> None:
    """Upgrade the previous single-engine reverse-search schema in place."""
    if state.get("schema", 1) >= 2 and isinstance(state.get("search"), dict) and "location" in state:
        # Make sure all three engines exist.
        engines = state.setdefault("search", {}).setdefault("engines", {})
        for e in SEARCH_ENGINES:
            engines.setdefault(e, blank_engine())
        ensure_user_state(state)
        return
    old = state.pop("reverse", None) if isinstance(state.get("reverse"), dict) else None
    search = blank_search()
    if old is not None:
        eng = blank_engine()
        for key in ("error", "error_code", "tags", "results", "raw_text", "raw_links_count",
                    "has_screenshot", "started_at", "finished_at", "duration_ms", "searched_at"):
            if key in old:
                eng[key] = old.get(key)
        eng["status"] = old.get("status") or "not_started"
        search["engines"]["yandex"] = eng
        search["status"] = aggregate_search_status(search)
    state["search"] = search
    stages = state.setdefault("progress", {}).setdefault("stages", [])
    for st in stages:
        if st.get("key") == "reverse":
            st["key"] = "search"
            st["label"] = STAGE_LABELS["search"]
            st["weight"] = STAGE_WEIGHTS["search"]
    if not any(s.get("key") == "search" for s in stages) and any(
            e.get("status") not in (None, "not_started") for e in search["engines"].values()):
        _ensure_stage(state, "search")
    if not any(s.get("key") == "location" for s in stages):
        stages.append({"key": "location", "label": STAGE_LABELS["location"], "status": "pending",
                       "weight": STAGE_WEIGHTS["location"]})
    state.setdefault("location", {"status": "pending", "error": None, "primary": None, "candidates": []})
    state.setdefault("options", {})
    state["options"].setdefault("search_engines", [e for e in SEARCH_ENGINES
                                                   if search["engines"][e].get("status") not in (None, "not_started")])
    state["options"].setdefault("reverse", bool(state["options"]["search_engines"]))
    state["schema"] = 2
    ensure_user_state(state)
    _recalc_progress(state)


class AnalysisService:
    def __init__(self, store: JobStore | None = None, geo: GeoService | None = None,
                 max_parallel: int = 2):
        self.store = store or JobStore()
        self.geo = geo or get_geo()
        self.resolver = LocationResolver(self.geo)
        self.hint_locator = HintLocator(self.resolver, self.geo)
        self._sem = threading.BoundedSemaphore(max_parallel)
        self._threads: dict[str, threading.Thread] = {}
        self._threads_lock = threading.Lock()
        self.auto_enabled = False
        self.recover_interrupted()

    # ------------------------------------------------------------------
    def recover_interrupted(self) -> int:
        count = 0
        for state in self.store.list_states():
            jid = state["id"]
            needs_norm = state.get("schema", 1) < 2 or not isinstance(state.get("search"), dict) or "location" not in state
            if needs_norm:
                try:
                    self.store.mutate(jid, normalize_legacy_state)
                    state = self.store.get(jid) or state
                except Exception:
                    log.exception("could not normalize legacy job %s", jid)
            if ((state.get("automation") or {}).get("status") in ("queued", "running")):
                def interrupt_auto(s: dict) -> None:
                    a = s.setdefault("automation", {"version": 1})
                    a["status"] = "interrupted"
                    a["detail"] = "Автопилот был прерван остановкой приложения. Измените подсказку или повторите поиск."
                    a["finished_at"] = now_iso()
                try:
                    self.store.mutate(jid, interrupt_auto)
                except Exception:
                    pass
            if state.get("status") in ("queued", "running") or any(
                    isinstance(e, dict) and e.get("status") in ("pending", "running")
                    for e in (state.get("search") or {}).get("engines", {}).values()):
                def fix(s: dict) -> None:
                    s["status"] = "error"
                    s["error"] = "Анализ был прерван при закрытии приложения. Запустите проверку ещё раз."
                    for st in s.get("progress", {}).get("stages", []):
                        if st.get("status") in ("pending", "running"):
                            st["status"] = "error"
                    for e in (s.get("search") or {}).get("engines", {}).values():
                        if isinstance(e, dict) and e.get("status") in ("pending", "running"):
                            e["status"] = "error"
                            e["error"] = "Поиск был прерван."
                    _recalc_progress(s)
                try:
                    self.store.mutate(jid, fix)
                    count += 1
                except Exception:
                    pass
        return count

    # ------------------------------------------------------------------
    def new_job(self, file_block: dict, reverse: bool, ocr_lang: str,
                job_id: str | None = None, engines: list[str] | None = None) -> dict:
        job_id = job_id or self.store.new_id()
        wanted = [e for e in (engines or (list(SEARCH_ENGINES) if reverse else [])) if e in SEARCH_ENGINES]
        now = now_iso()
        search = blank_search()
        for e in wanted:
            search["engines"][e]["status"] = "pending"
        if wanted:
            search["status"] = "pending"
        state = {
            "schema": 2, "id": job_id, "created_at": now, "updated_at": now,
            "status": "queued", "error": None, "file": file_block,
            "options": {"reverse": bool(wanted), "ocr_lang": ocr_lang, "search_engines": wanted},
            "metadata": None, "geo": {"status": "pending", "error": None, "address": None},
            "ocr": {"status": "pending", "error": None, "lines": [], "words": [], "dates": [],
                    "lang": ocr_lang, "regions": []},
            "search": search,
            "location": {"status": "pending", "error": None, "primary": None, "candidates": []},
            "hints": empty_hints(), "feedback": empty_feedback(),
            "progress": {"percent": 5, "current": None, "stages": _make_stages(bool(wanted))},
            "timings": {},
        }
        trace.append(state, "upload", "Фото загружено",
                     f"{file_block.get('name')} · {file_block.get('width')}×{file_block.get('height')} · "
                     f"SHA-256 {str(file_block.get('sha256') or '')[:20]}…",
                     {"width": file_block.get("width"), "height": file_block.get("height"),
                      "sha256": str(file_block.get("sha256") or "")[:16]})
        if reverse:
            trace.append(state, "upload", "Запущен обычный обратный поиск",
                         "Yandex / Google / Bing — результаты будут отдельно сверены с панорамами.")
        rec = photo_memory.recall(file_block.get("sha256"))
        if rec:
            fields = rec.get("fields") or {}
            state["hints"] = normalize_hints({**empty_hints(), **fields})
            state["memory_recall"] = {"sha256": file_block.get("sha256"), "fields": fields,
                                      "job_id": rec.get("job_id"), "remembered_at": rec.get("remembered_at"),
                                      "recalled_at": now_iso()}
            trace.append(state, "memory", "Восстановлены ваши прежние подсказки",
                         "Загружен тот же файл (совпал SHA-256). Ваши сохранённые подсказки: "
                         + ", ".join(f"{k}={v}" for k, v in fields.items()),
                         {"job_id": rec.get("job_id")})
        _recalc_progress(state)
        self.store.save(state)
        return self.store.get(job_id)

    def _register_thread(self, job_id: str, target, *args) -> None:
        def runner():
            try:
                target(*args)
            finally:
                with self._threads_lock:
                    self._threads.pop(job_id, None)

        with self._threads_lock:
            old = self._threads.get(job_id)
            if old and old.is_alive():
                return
            t = threading.Thread(target=runner, name=f"geosled-{job_id}", daemon=True)
            self._threads[job_id] = t
        t.start()

    def start_initial(self, job_id: str) -> None:
        self._register_thread(job_id, self._run_initial, job_id)

    # ------------------------------------------------------------------
    def _run_initial(self, job_id: str) -> None:
        with self._sem:
            try:
                self._mark_status(job_id, "running")
                self._stage_metadata(job_id)
                self._stage_ocr(job_id)
                self._stage_geo(job_id)
                self._compute_location_silent(job_id)
                state = self.store.get(job_id)
                if state and state.get("options", {}).get("search_engines"):
                    self._run_search(job_id, list(state["options"]["search_engines"]),
                                     acquire_sem=False, standalone=False)
                self._stage_location(job_id)
                # v1.6: automatic object/segment analysis after the main pipeline;
                # optional failures never break the photo result.
                try:
                    from . import visual_search
                    state_now = self.store.get(job_id) or {}
                    obj = visual_search.analyze_photo_objects(self.store.job_dir(job_id), state_now, job_id=job_id)
                    def attach(s: dict) -> None:
                        s["vision_objects"] = {"status": obj.get("status"), "count": obj.get("count", 0),
                                               "building_regions_are_approximate": True}
                    self.store.mutate(job_id, attach)
                except Exception:
                    log.exception("auto object analysis failed for %s", job_id)
                self._finish(job_id)
                if getattr(self, "auto_enabled", False):
                    try:
                        from . import autopilot
                        autopilot.start(job_id, self, trigger="upload")
                    except Exception:
                        log.exception("could not schedule autopilot for %s", job_id)
            except Exception as exc:
                log.exception("fatal analysis error in %s", job_id)
                self._fail(job_id, f"Внутренняя ошибка анализа: {exc}")

    def _mark_status(self, job_id: str, status: str) -> None:
        self.store.mutate(job_id, lambda s: s.__setitem__("status", status))

    def _finish(self, job_id: str) -> None:
        def finish(s: dict) -> None:
            for st in s.get("progress", {}).get("stages", []):
                if st.get("status") in ("pending", "running"):
                    st["status"] = "skipped"
            s["status"] = "done"
            s["error"] = None
            _recalc_progress(s)
            s["progress"]["percent"] = 100
            try:
                gps = (s.get("geo") or {}).get("status")
                lines = len((s.get("ocr") or {}).get("lines") or [])
                eng = (s.get("search") or {}).get("engines") or {}
                primary = ((s.get("location") or {}).get("primary") or {}).get("display_name")
                trace.append(s, "pipeline", "Обычный анализ завершён",
                             f"GPS: {gps or 'нет'}; OCR строк: {lines}; поисковики: "
                             + (", ".join(f"{k}={v.get('status')}({len(v.get('results') or [])})" for k, v in eng.items()) or "не запускались")
                             + f"; первичный кандидат: {primary or 'не определён'}.", {"gps": gps, "ocr_lines": lines})
            except Exception:
                pass
        self.store.mutate(job_id, finish)

    def _fail(self, job_id: str, message: str) -> None:
        def fail(s: dict) -> None:
            s["status"] = "error"
            s["error"] = clean_text(message, 800)
            for st in s.get("progress", {}).get("stages", []):
                if st.get("status") in ("pending", "running"):
                    st["status"] = "error"
            _recalc_progress(s)
        try:
            self.store.mutate(job_id, fail)
        except Exception:
            log.exception("could not write fatal state for %s", job_id)

    # ------------------------------------------------------------------
    def _stage_metadata(self, job_id: str) -> None:
        self.store.mutate(job_id, lambda s: _set_stage(s, "metadata", "running"))
        try:
            state = self.store.get(job_id)
            meta = metadata.analyze(self.store.job_dir(job_id), state["file"])
            def apply(s: dict) -> None:
                s["metadata"] = meta
                _set_stage(s, "metadata", "done")
            self.store.mutate(job_id, apply)
        except Exception as exc:
            log.exception("metadata stage failed in %s", job_id)
            def fail_stage(s: dict) -> None:
                _set_stage(s, "metadata", "error")
                s["error"] = f"Не удалось прочитать метаданные: {exc}"
            self.store.mutate(job_id, fail_stage)
            raise

    def _stage_ocr(self, job_id: str) -> None:
        self.store.mutate(job_id, lambda s: _set_stage(s, "ocr", "running"))
        state = self.store.get(job_id)
        try:
            result = ocr_engine.analyze(self.store.job_dir(job_id),
                                        self.store.job_dir(job_id) / state["file"]["original"],
                                        state["options"].get("ocr_lang", "rus+eng"))
        except Exception as exc:
            log.exception("ocr stage crashed in %s", job_id)
            result = {"status": "error", "error": f"Ошибка OCR: {exc}", "lines": [], "words": [],
                      "dates": [], "regions": [], "lang": state["options"].get("ocr_lang", "rus+eng")}
        result["regions"] = []
        def apply(s: dict) -> None:
            s["ocr"] = result
            _set_stage(s, "ocr", "done" if result.get("status") == "done" else "error")
        self.store.mutate(job_id, apply)

    def _stage_geo(self, job_id: str) -> None:
        self.store.mutate(job_id, lambda s: _set_stage(s, "geo", "running"))
        state = self.store.get(job_id)
        gps = (state.get("metadata") or {}).get("gps")
        if not gps:
            def skip(s: dict) -> None:
                s["geo"] = {"status": "no_gps", "error": None, "address": None}
                _set_stage(s, "geo", "skipped")
            self.store.mutate(job_id, skip)
            return
        try:
            addr = self.geo.reverse(gps["lat"], gps["lon"])
            def ok(s: dict) -> None:
                s["geo"] = {"status": "ok", "error": None, "address": addr}
                _set_stage(s, "geo", "done")
            self.store.mutate(job_id, ok)
        except GeoError as exc:
            def geo_err(s: dict) -> None:
                s["geo"] = {"status": "error", "error": str(exc), "address": None}
                _set_stage(s, "geo", "error")
            self.store.mutate(job_id, geo_err)
        except Exception:
            log.exception("geo stage failed in %s", job_id)
            def geo_err2(s: dict) -> None:
                s["geo"] = {"status": "error", "error": "Геокодер недоступен.", "address": None}
                _set_stage(s, "geo", "error")
            self.store.mutate(job_id, geo_err2)

    # ------------------------------------------------------------------
    def _compute_location_silent(self, job_id: str) -> None:
        try:
            state = self.store.get(job_id)
            if not state:
                return
            loc = self.hint_locator.resolve(state, use_poi=False)
            self.store.mutate(job_id, lambda s: s.__setitem__("location", loc))
        except Exception:
            log.exception("preliminary location resolve failed for %s", job_id)

    def _stage_location(self, job_id: str) -> None:
        self.store.mutate(job_id, lambda s: _set_stage(s, "location", "running"))
        try:
            state = self.store.get(job_id)
            loc = self.hint_locator.resolve(state or {}, use_poi=True)
            def apply(s: dict) -> None:
                s["location"] = loc
                _set_stage(s, "location", "done")
            self.store.mutate(job_id, apply)
        except Exception as exc:
            log.exception("location stage failed for %s", job_id)
            def fail(s: dict) -> None:
                s["location"] = {"status": "error", "error": f"Не удалось определить адреса: {exc}",
                                 "primary": None, "candidates": [], "updated_at": now_iso()}
                _set_stage(s, "location", "error")
            self.store.mutate(job_id, fail)

    # ------------------------------------------------------------------
    def _run_search(self, job_id: str, engines: list[str], acquire_sem: bool = True,
                    standalone: bool = False) -> None:
        engines = [e for e in engines if e in SEARCH_ENGINES]
        if not engines:
            return
        if acquire_sem:
            self._sem.acquire()
        try:
            start = now_iso()
            def mark(s: dict) -> None:
                _ensure_stage(s, "search")
                _set_stage(s, "search", "running")
                s["status"] = "running"
                s["error"] = None
                sd = s.setdefault("search", blank_search())
                sd["status"] = "running"
                sd["started_at"] = start
                sd["finished_at"] = None
                s.setdefault("options", {})["reverse"] = True
                s["options"]["search_engines"] = list(engines)
                for e in engines:
                    sd.setdefault("engines", {})[e] = blank_engine("pending")
            self.store.mutate(job_id, mark)
            state = self.store.get(job_id)
            job_dir = self.store.job_dir(job_id)
            image_path = job_dir / state["file"]["original"]

            def run_one(engine: str) -> None:
                started_e = now_iso()
                def start_engine(s: dict) -> None:
                    sd = s["search"]
                    sd["status"] = "running"
                    eng = sd["engines"].setdefault(engine, blank_engine())
                    eng["status"] = "running"
                    eng["started_at"] = started_e
                    eng["error"] = None
                self.store.mutate(job_id, start_engine)
                try:
                    if engine == "yandex":
                        res = webintel.run_yandex_reverse(job_dir, image_path)
                    elif engine == "bing":
                        res = webintel.run_bing_reverse(image_path)
                    else:
                        res = webintel.run_google_reverse(image_path)
                    if not isinstance(res, dict):
                        raise webintel.ReverseError("Поиск вернул пустой ответ.", "failed")
                    res.setdefault("status", "done")
                    res["finished_at"] = now_iso()
                    res["started_at"] = started_e
                except webintel.ReverseError as exc:
                    log.warning("%s search failed for %s: %s", engine, job_id, exc)
                    res = blank_engine(exc.code or "error")
                    res.update({"error": str(exc), "error_code": exc.code, "started_at": started_e,
                                "finished_at": now_iso()})
                except Exception as exc:
                    log.exception("%s search crashed for %s", engine, job_id)
                    res = blank_engine("error")
                    res.update({"error": f"Поиск не удался: {exc}", "error_code": "error",
                                "started_at": started_e, "finished_at": now_iso()})
                def done(s: dict) -> None:
                    sd = s["search"]
                    sd.setdefault("engines", {})[engine] = res
                    sd["status"] = aggregate_search_status(sd)
                    _recalc_progress(s)
                self.store.mutate(job_id, done)

            workers = min(3, len(engines))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="geosled-search") as pool:
                list(pool.map(run_one, engines))

            def finish_search(s: dict) -> None:
                sd = s["search"]
                sd["status"] = aggregate_search_status(sd)
                sd["finished_at"] = now_iso()
                any_ok = any(sd["engines"].get(e, {}).get("status") in ("done", "manual") for e in engines)
                _set_stage(s, "search", "done" if any_ok else "error")
            self.store.mutate(job_id, finish_search)
            if not standalone:
                self._compute_location_silent(job_id)
        except Exception as exc:
            log.exception("search coordinator crashed for %s", job_id)
            try:
                def mark_err(s: dict) -> None:
                    sd = s.setdefault("search", blank_search())
                    for e in engines:
                        if sd["engines"].get(e, {}).get("status") in ("pending", "running"):
                            sd["engines"][e]["status"] = "error"
                            sd["engines"][e]["error"] = f"Ошибка поиска: {exc}"
                    sd["status"] = aggregate_search_status(sd)
                    sd["finished_at"] = now_iso()
                    _set_stage(s, "search", "error")
                self.store.mutate(job_id, mark_err)
            except Exception:
                pass
        finally:
            if acquire_sem:
                self._sem.release()
        if standalone:
            try:
                self._stage_location(job_id)
                self._finish(job_id)
                if getattr(self, "auto_enabled", False):
                    try:
                        from . import autopilot
                        autopilot.start(job_id, self, trigger="search")
                    except Exception:
                        log.exception("could not schedule autopilot after search for %s", job_id)
            except Exception:
                log.exception("could not finish standalone search for %s", job_id)

    def start_search(self, job_id: str, engines: list[str] | None = None) -> dict:
        """Run (or retry) selected engines for a finished job."""
        state = self.store.get(job_id)
        if not state:
            raise KeyError(job_id)
        if search_busy(state):
            raise JobBusyError("Поиск уже выполняется — дождитесь результата.")
        chosen = [e for e in (engines or list(SEARCH_ENGINES)) if e in SEARCH_ENGINES]
        if not chosen:
            raise JobBusyError("Не выбрано ни одного поисковика.")
        def claim(s: dict) -> None:
            _ensure_stage(s, "search")
            _set_stage(s, "search", "running")
            sd = s.setdefault("search", blank_search())
            sd["status"] = "running"
            sd["started_at"] = now_iso()
            sd["finished_at"] = None
            for e in chosen:
                sd.setdefault("engines", {})[e] = blank_engine("pending")
            s.setdefault("options", {})["reverse"] = True
            s["options"]["search_engines"] = chosen
            s["status"] = "running"
            s["error"] = None
        self.store.mutate(job_id, claim)
        self._register_thread(job_id, self._run_search, job_id, chosen, True, True)
        return self.store.get(job_id)

    # ------------------------------------------------------------------
    def add_crop_region(self, job_id: str, box: list[float]) -> dict:
        state = self.store.get(job_id)
        if not state:
            raise KeyError(job_id)
        if search_busy(state) and not state.get("ocr", {}).get("lines"):
            raise JobBusyError("Дождитесь завершения первичного анализа.")
        job_dir = self.store.job_dir(job_id)
        lang = state.get("options", {}).get("ocr_lang", "rus+eng")
        region = ocr_engine.analyze_crop(job_dir / state["file"]["preview"], box, lang)
        def apply(s: dict) -> None:
            regions = s.setdefault("ocr", {}).setdefault("regions", [])
            regions.insert(0, region)
            del regions[8:]
        self.store.mutate(job_id, apply)
        return region

    # ------------------------------------------------------------------
    def history(self, limit: int = 80) -> list[dict]:
        return [history_summary(state) for state in self.store.list_states()[:limit]]

    def delete(self, job_id: str) -> bool:
        state = self.store.get(job_id)
        if not state:
            return False
        if search_busy(state):
            raise JobBusyError("Нельзя удалить проверку, пока идёт анализ.")
        return self.store.delete(job_id)


def _short_place(location: dict | None) -> str:
    if not isinstance(location, dict) or not location:
        return ""
    a = (location.get("address") or {})
    if not isinstance(a, dict):
        return ""
    bits = [a.get("city"), a.get("street"), a.get("house")]
    text = ", ".join(x for x in bits if x)
    return clean_text(text or location.get("display_name") or "", 180)


def history_summary(state: dict) -> dict:
    meta = state.get("metadata") or {}
    gps = meta.get("gps")
    taken = meta.get("taken_at") or {}
    geo_addr = ((state.get("geo") or {}).get("address") or {})
    search = state.get("search") or {}
    ocr = state.get("ocr") or {}
    loc = state.get("location") or {}
    primary = loc.get("primary") if isinstance(loc, dict) else None
    place = _short_place(primary) if primary else (geo_addr.get("label") or None)
    if not place and gps:
        place = f"{gps['lat']:.4f}, {gps['lon']:.4f}"
    engine_states = search.get("engines") or {}
    reverse_count = sum(len((e.get("results") or [])) for e in engine_states.values() if isinstance(e, dict))
    if not engine_states and state.get("reverse"):
        reverse_count = len((state.get("reverse") or {}).get("results") or [])
    loc_addr = (primary or {}).get("address") or {}
    return {
        "id": state["id"], "created_at": state.get("created_at"), "updated_at": state.get("updated_at"),
        "status": state.get("status"), "error": state.get("error"),
        "file_name": (state.get("file") or {}).get("name") or "photo",
        "format": (state.get("file") or {}).get("format"),
        "width": (state.get("file") or {}).get("width"),
        "height": (state.get("file") or {}).get("height"),
        "has_gps": bool(gps), "place": place, "date": taken.get("date"), "time": taken.get("time"),
        "reverse_count": reverse_count, "reverse_status": search.get("status") or "not_started",
        "ocr_lines": len(ocr.get("lines") or []),
        "location": {
            "country": loc_addr.get("country") or "", "region": loc_addr.get("region") or "",
            "city": loc_addr.get("city") or "", "street": loc_addr.get("street") or "",
            "house": loc_addr.get("house") or "", "precision": (primary or {}).get("precision") or "",
            "confidence": (primary or {}).get("confidence") or "",
        } if primary else None,
    }
