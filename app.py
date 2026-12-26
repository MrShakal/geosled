"""GeoSled local web application (Flask + waitress).

Run directly for development:
    python app.py --port 8765
The desktop launcher (start.py) starts it hidden and opens an Edge app window.
"""
from __future__ import annotations

import argparse
import copy
import hmac
import json
import logging
import logging.handlers
import os
import re
import secrets
import sys
import threading
import time
from functools import wraps
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from geosled import ai as ai_module, config, imaging, ocr_engine, sun as sun_module
from geosled import photo_view, photo_tools, visual_search, building_search
from geosled import overpass_turbo
from geosled import photo_memory, trace
from geosled.analysis import AnalysisService, JobBusyError, SEARCH_ENGINES, search_busy
from geosled.explore import Explorer
from geosled.geo import GeoError
from geosled.hints import candidate_key, ensure_user_state, normalize_hints
from geosled.evidence_skills import attach_confidence_fields
from geosled.store import JobStore
from geosled.tools import GeoTools, ToolsError, preset_list as tools_preset_list
from geosled.util import clean_text, now_iso, sha256_file

log = logging.getLogger("geosled.app")


def _safe_display_name(name: str | None) -> str:
    raw = (name or "photo").replace("\\", "/").split("/")[-1]
    raw = "".join(ch for ch in raw if ch.isprintable() and ch not in '<>:"|?*')
    raw = raw.strip(" .") or "photo"
    return raw[:240]


def _host_ok(host_header: str) -> bool:
    host = host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header
    return host.strip("[]").lower() in {"127.0.0.1", "localhost", "::1"}


def create_app(service: AnalysisService | None = None, testing: bool = False,
               tools: GeoTools | None = None) -> Flask:
    token = secrets.token_urlsafe(24)
    app = Flask(__name__, template_folder=str(config.TEMPLATE_DIR), static_folder=str(config.STATIC_DIR))
    app.config.update(
        TOKEN=token,
        MAX_CONTENT_LENGTH=config.MAX_UPLOAD_BYTES,
        SERVICE=service,
        TESTING=testing,
        SHUTDOWN_ENABLED=not testing,
        JSON_SORT_KEYS=False,
    )
    app.json.ensure_ascii = False
    app.json.sort_keys = False
    imaging.register_formats()

    if service is None:
        service = AnalysisService()
        app.config["SERVICE"] = service
    # v1.8: autonomous Overpass + blind panorama audit runs after ordinary
    # analysis and after hints/rejections. Tests and explicit E2E runs can
    # disable it with GEOSLED_AUTO_SEARCH=0.
    service.auto_enabled = (not testing) and os.environ.get("GEOSLED_AUTO_SEARCH", "1").strip().lower() not in ("0", "false", "off", "no")
    app.config["TOOLS"] = tools if tools is not None else GeoTools()

    # ------------------------------------------------------------------
    @app.before_request
    def _local_only():
        if not _host_ok(request.host):
            abort(400)
        if request.path.startswith("/api/"):
            # API responses must never be cached by a browser or an intermediary.
            pass

    @app.after_request
    def _security_headers(resp: Response):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob: https://server.arcgisonline.com; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "font-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if request.path.startswith("/api/") and "Cache-Control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def require_token(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            supplied = request.headers.get("X-GeoSled-Token", "")
            expected = app.config["TOKEN"]
            if not supplied or not hmac.compare_digest(supplied, expected):
                return jsonify(ok=False, error="Сессия устарела. Обновите страницу."), 403
            return fn(*args, **kwargs)
        return wrapper

    def api_error(message: str, status: int = 400, **extra):
        body = {"ok": False, "error": message}
        body.update(extra)
        return jsonify(body), status

    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        langs = config.available_ocr_langs()
        return render_template("index.html", token=token, langs=langs, version=config.VERSION)

    @app.get("/favicon.ico")
    def favicon():
        path = config.STATIC_DIR / "img" / "favicon.ico"
        if path.exists():
            return send_file(path, mimetype="image/x-icon")
        abort(404)

    @app.get("/api/health")
    def health():
        tess = ocr_engine.tesseract_info()
        return jsonify({
            "ok": True, "app": config.APP_ID, "name": config.APP_NAME, "version": config.VERSION,
            "time": now_iso(),
            "engines": {
                "tesseract": tess,
                "rapidocr": ocr_engine.rapidocr_info(),
                "node": {"available": bool(config.find_node()), "path": str(config.find_node() or "")},
                "edge": {"available": bool(config.find_edge()), "path": str(config.find_edge() or "")},
                "reverse_script": {"available": bool(config.find_yandex_script()),
                                   "path": str(config.find_yandex_script() or "")},
            },
            "tools": {"overpass": True, "weather": True, "shadow": True,
                      "presets": len(tools_preset_list())},
        })

    @app.get("/api/history")
    def history():
        return jsonify(ok=True, jobs=app.config["SERVICE"].history())

    @app.post("/api/analyze")
    @require_token
    def analyze():
        svc: AnalysisService = app.config["SERVICE"]
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return api_error("Файл не передан.")
        reverse = request.form.get("reverse", "0").lower() in ("1", "true", "on", "yes")
        lang = (request.form.get("lang") or "rus+eng").strip()
        allowed_langs = {x["code"] for x in config.available_ocr_langs()}
        if lang not in allowed_langs:
            lang = "rus+eng" if "rus+eng" in allowed_langs else next(iter(allowed_langs))

        job_id = svc.store.new_id()
        job_dir = svc.store.job_dir(job_id)
        made = False
        try:
            job_dir.mkdir(parents=True, exist_ok=False)
            made = True
            temp_path = job_dir / "upload.bin"
            upload.save(temp_path)
            size = temp_path.stat().st_size
            if size == 0:
                raise ValueError("Файл пустой.")
            if size > config.MAX_UPLOAD_BYTES:
                raise ValueError("Файл больше 100 МБ.")
            original_name = _safe_display_name(upload.filename)
            try:
                file_block = imaging.prepare(job_dir, temp_path, original_name)
            except ValueError as exc:
                try:
                    svc.store.delete(job_id)
                except Exception:
                    pass
                made = False
                return api_error(str(exc) + " Поддерживаются JPG, PNG, WEBP, HEIC, TIFF, BMP и GIF.", 400)
            file_block["sha256"] = sha256_file(job_dir / file_block["original"])
            file_block["size_bytes"] = size
            state = svc.new_job(file_block, reverse, lang, job_id=job_id,
                                engines=list(SEARCH_ENGINES) if reverse else [])
            svc.start_initial(job_id)
            return jsonify(ok=True, job_id=job_id, job=state)
        except RequestEntityTooLarge:
            raise
        except Exception as exc:
            log.exception("upload failed")
            if made:
                try:
                    svc.store.delete(job_id)
                except Exception:
                    pass
            return api_error(f"Не удалось принять фото: {exc}", 500)

    @app.get("/api/jobs/<job_id>")
    def get_job(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        ensure_user_state(state)
        return jsonify(ok=True, job=state, server_time=now_iso())

    @app.post("/api/jobs/<job_id>/search")
    @require_token
    def search_job(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        body = request.get_json(silent=True) or {}
        engines = body.get("engines") if isinstance(body, dict) else None
        if engines is not None and not isinstance(engines, list):
            return api_error("engines должен быть списком.")
        engines = [str(e) for e in (engines or list(SEARCH_ENGINES))]
        try:
            state = svc.start_search(job_id, engines)
            return jsonify(ok=True, job=state)
        except KeyError:
            return api_error("Проверка не найдена.", 404)
        except JobBusyError as exc:
            return api_error(str(exc), 409)
        except Exception as exc:
            log.exception("could not start search for %s", job_id)
            return api_error(f"Не удалось запустить поиск: {exc}", 500)

    @app.post("/api/jobs/<job_id>/reverse")
    @require_token
    def reverse_job_alias(job_id):
        """Backward-compatible alias: run all three search engines."""
        svc: AnalysisService = app.config["SERVICE"]
        try:
            return jsonify(ok=True, job=svc.start_search(job_id, list(SEARCH_ENGINES)))
        except KeyError:
            return api_error("Проверка не найдена.", 404)
        except JobBusyError as exc:
            return api_error(str(exc), 409)
        except Exception as exc:
            log.exception("could not start search for %s", job_id)
            return api_error(f"Не удалось запустить поиск: {exc}", 500)

    # ------------------------------------------------------------------
    # User hints ("I know the city/answer") and "this answer is wrong" feedback.
    def _job_is_busy(state: dict) -> bool:
        return state.get("status") in ("queued", "running") or search_busy(state)

    def _recompute_user_location(svc: AnalysisService, job_id: str) -> dict:
        """Re-run the location resolver with hints/feedback, keeping the job usable on failure."""
        state = svc.store.get(job_id) or {}
        prev_loc = copy.deepcopy(state.get("location") or {})
        try:
            loc = svc.hint_locator.resolve(state, use_poi=True)
        except Exception as exc:
            log.exception("user-hint location failed for %s", job_id)
            loc = prev_loc
            loc["hint_error"] = f"Не удалось пересчитать кандидатов: {exc}. Подсказки сохранены."

        attach_confidence_fields(loc)

        def apply(s: dict) -> None:
            ensure_user_state(s)
            s["location"] = loc
            s["updated_at"] = now_iso()

        return svc.store.mutate(job_id, apply)

    def _maybe_expand(svc: AnalysisService, job_id: str, trigger: str) -> dict:
        """After a rejection or a hint, keep looking for alternatives if few remain."""
        state = svc.store.get(job_id)
        if not state:
            return state
        ensure_user_state(state)
        if app.config.get("TESTING"):
            return state
        fb = state.get("feedback") or {}
        if fb.get("user_confirmed"):
            return state
        cands = (state.get("location") or {}).get("candidates") or []
        if len(cands) > 1:
            return state
        try:
            return Explorer(svc).run_round(job_id, trigger=trigger) or state
        except Exception as exc:
            log.exception("automatic alternative search failed for %s", job_id)
            def note(s: dict) -> None:
                ensure_user_state(s)
                s["feedback"]["search_status"] = "paused"
                s["feedback"]["search_message"] = "Дополнительный поиск не удался: " + str(exc)[:220]
            return svc.store.mutate(job_id, note)

    @app.post("/api/jobs/<job_id>/hints")
    @require_token
    def job_hints(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска, затем примените подсказки.", 409)
        body = request.get_json(silent=True) or {}
        raw = body.get("hints") if isinstance(body, dict) and isinstance(body.get("hints"), dict) else body
        new_hints = normalize_hints(raw)
        reset_rejections = bool(isinstance(body, dict) and body.get("reset_rejections"))
        ensure_user_state(state)
        explicit_answer = bool(new_hints["answer"] or new_hints["street"])

        def store_hints(s: dict) -> None:
            ensure_user_state(s)
            old = s["hints"]
            changed = any((old.get(k) or "") != (new_hints.get(k) or "") for k in new_hints if k != "updated_at")
            s["hints"] = new_hints
            s["hints"]["updated_at"] = now_iso()
            if changed:
                # A changed hint starts a new search direction: drop old
                # alternatives, prior AI conclusions and confirmations.
                s["discovered"] = []
                s["ai"]["analysis"] = None
                s["ai"]["error"] = None
                s["pano_checks"] = {}
                s["overpass_turbo"] = None
                s["feedback"]["user_confirmed"] = None
                s["feedback"]["search_round"] = 0
                s["feedback"]["tried_queries"] = []
                s["feedback"]["search_status"] = "idle"
                s["feedback"]["search_message"] = ""
            if reset_rejections or explicit_answer:
                # A newly supplied exact answer starts a fresh hypothesis:
                # old rejected guesses should not keep hiding the new one.
                s["feedback"]["rejected"] = []
                s["feedback"]["revision"] = int(s["feedback"].get("revision") or 0) + 1
            if explicit_answer:
                s["feedback"]["confirmed"] = {
                    "type": "user_answer",
                    "text": new_hints["answer"] or ", ".join(x for x in (new_hints["street"], new_hints["house"]) if x),
                    "updated_at": now_iso(),
                }
            elif changed:
                s["feedback"]["confirmed"] = None
            s["feedback"]["updated_at"] = now_iso()
            trace.append(s, "hints", "Подсказки пользователя",
                         "; ".join(f"{k}={v}" for k, v in new_hints.items() if k != "updated_at" and v) or "очищены")

        svc.store.mutate(job_id, store_hints)
        if any(new_hints.get(k) for k in ("country", "region", "city", "street", "house", "clue", "answer")):
            photo_memory.remember(state.get("file", {}).get("sha256"), new_hints, job_id=job_id)
        job = _recompute_user_location(svc, job_id)
        if getattr(svc, "auto_enabled", False):
            try:
                from geosled import autopilot
                job = autopilot.start(job_id, svc, trigger="hints") or job
            except Exception:
                log.exception("could not schedule autopilot after hints for %s", job_id)
        else:
            job = _maybe_expand(svc, job_id, "hints")
        return jsonify(ok=True, job=job)

    @app.post("/api/jobs/<job_id>/feedback")
    @require_token
    def job_feedback(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска, затем оцените версию.", 409)
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "reject")
        ensure_user_state(state)
        if action == "reject":
            raw = body.get("candidate") if isinstance(body.get("candidate"), dict) else body
            existing = None
            try:
                lat = float(raw.get("lat"))
                lon = float(raw.get("lon"))
            except (TypeError, ValueError):
                try:
                    cid = str(raw.get("id") or body.get("candidate_id") or "")
                    existing = next((c for c in (state.get("location") or {}).get("candidates") or []
                                     if c.get("id") == cid), None)
                    lat, lon = float(existing["lat"]), float(existing["lon"])
                except Exception:
                    return api_error("Не переданы координаты отклонённой версии.", 400)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return api_error("Координаты отклонённой версии вне диапазона.", 400)
            key = candidate_key({"lat": lat, "lon": lon})
            is_user_answer = bool(raw.get("is_user_answer") or (existing or {}).get("is_user_answer"))
            label = clean_text(raw.get("label") or raw.get("display_name") or (existing or {}).get("display_name") or "", 260)

            def reject(s: dict) -> None:
                ensure_user_state(s)
                rejected = s["feedback"]["rejected"]
                if not any(candidate_key(x) == key for x in rejected):
                    rejected.append({
                        "key": key, "id": str(raw.get("id") or (existing or {}).get("id") or ""),
                        "lat": lat, "lon": lon, "label": label,
                        "is_user_answer": is_user_answer, "rejected_at": now_iso(),
                    })
                    if len(rejected) > 24:
                        del rejected[:-24]
                if is_user_answer:
                    # The user rejects their own answer: clear it so the next
                    # hint/search can produce a different point.
                    for k in ("answer", "street", "house"):
                        s["hints"][k] = ""
                    s["hints"]["updated_at"] = now_iso()
                    s["feedback"]["confirmed"] = None
                uc = s["feedback"].get("user_confirmed")
                if isinstance(uc, dict) and candidate_key(uc) == key:
                    s["feedback"]["user_confirmed"] = None
                    s["feedback"]["search_status"] = "idle"
                s["feedback"]["revision"] = int(s["feedback"].get("revision") or 0) + 1
                s["feedback"]["updated_at"] = now_iso()
                trace.append(s, "feedback", "Пользователь отклонил кандидата", label or f"{key}")

            svc.store.mutate(job_id, reject)
            job = _recompute_user_location(svc, job_id)
            if getattr(svc, "auto_enabled", False):
                try:
                    from geosled import autopilot
                    job = autopilot.start(job_id, svc, trigger="reject") or job
                except Exception:
                    log.exception("could not schedule autopilot after reject for %s", job_id)
            else:
                job = _maybe_expand(svc, job_id, "reject")
            return jsonify(ok=True, job=job)

        if action in ("reset_rejections", "reset_all"):
            def reset(s: dict) -> None:
                ensure_user_state(s)
                s["feedback"]["rejected"] = []
                s["feedback"]["revision"] = int(s["feedback"].get("revision") or 0) + 1
                s["feedback"]["updated_at"] = now_iso()
                if action == "reset_all":
                    s["hints"] = {"answer": "", "country": "", "region": "", "city": "", "street": "",
                                  "house": "", "clue": "", "updated_at": now_iso()}
                    s["feedback"]["confirmed"] = None
                    s["feedback"]["user_confirmed"] = None
                    s["feedback"]["search_round"] = 0
                    s["feedback"]["tried_queries"] = []
                    s["feedback"]["search_status"] = "idle"
                    s["feedback"]["search_message"] = ""
                    s["discovered"] = []
                    s["pano_checks"] = {}
                    s["ai"]["analysis"] = None
                    s["ai"]["error"] = None
                    s["overpass_turbo"] = None

            svc.store.mutate(job_id, reset)
            job = _recompute_user_location(svc, job_id)
            if getattr(svc, "auto_enabled", False):
                try:
                    from geosled import autopilot
                    job = autopilot.start(job_id, svc, trigger="reset-feedback") or job
                except Exception:
                    log.exception("could not schedule autopilot after reset for %s", job_id)
            return jsonify(ok=True, job=job)

        if action == "confirm":
            raw = body.get("candidate") if isinstance(body.get("candidate"), dict) else body
            existing = None
            try:
                lat, lon = float(raw.get("lat")), float(raw.get("lon"))
            except (TypeError, ValueError):
                cid = str(raw.get("id") or body.get("candidate_id") or "")
                existing = next((c for c in (state.get("location") or {}).get("candidates") or []
                                 if c.get("id") == cid), None) or state.get("location", {}).get("primary")
                if not existing:
                    return api_error("Не переданы координаты подтверждённой версии.", 400)
                lat, lon = float(existing["lat"]), float(existing["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return api_error("Координаты подтверждённой версии вне диапазона.", 400)
            key = candidate_key({"lat": lat, "lon": lon})

            def confirm(s: dict) -> None:
                ensure_user_state(s)
                loc = s.setdefault("location", {})
                cands = list(loc.get("candidates") or [])
                hit = next((c for c in cands if candidate_key(c) == key), None)
                if hit is None:
                    hit = copy.deepcopy(existing or raw)
                    hit["lat"], hit["lon"] = lat, lon
                    hit.setdefault("id", "confirmed:" + key)
                    hit.setdefault("display_name", clean_text(raw.get("label") or raw.get("display_name") or "", 420))
                    hit.setdefault("address", raw.get("address") if isinstance(raw.get("address"), dict) else {})
                    hit.setdefault("precision", raw.get("precision") or "city")
                    hit.setdefault("source", "Подтверждено пользователем")
                    hit.setdefault("score", 100)
                    hit.setdefault("confidence", "user")
                    hit.setdefault("evidence", ["Подтверждено пользователем"])
                    hit.setdefault("sources", ["Пользователь"])
                hit["user_confirmed"] = True
                hit["confirmed"] = True
                others = [c for c in cands if candidate_key(c) != key]
                loc["candidates"] = [hit] + others[:7]
                loc["primary"] = hit
                loc["status"] = "done"
                loc["error"] = None
                loc["hint_error"] = None
                s["feedback"]["user_confirmed"] = {
                    "id": hit.get("id"), "lat": lat, "lon": lon,
                    "label": clean_text(raw.get("label") or hit.get("display_name") or "", 300),
                    "display_name": hit.get("display_name") or "",
                    "precision": hit.get("precision") or "",
                    "address": copy.deepcopy(hit.get("address") or {}),
                    "candidate": copy.deepcopy(hit),
                    "confirmed_at": now_iso(),
                }
                s["feedback"]["rejected"] = [r for r in s["feedback"]["rejected"]
                                             if candidate_key(r) != key]
                s["feedback"]["search_status"] = "confirmed"
                s["feedback"]["search_message"] = "Вы подтвердили версию — дальнейший поиск остановлен."
                s["feedback"]["revision"] = int(s["feedback"].get("revision") or 0) + 1
                s["feedback"]["updated_at"] = now_iso()

            job = svc.store.mutate(job_id, confirm)
            attach_confidence_fields((job.get("location") or {}))
            # Store the confidence labels for the primary + alternatives.
            def store_chip(s: dict) -> None:
                loc = s.get("location") or {}
                attach_confidence_fields(loc)
                s["location"] = loc
            job = svc.store.mutate(job_id, store_chip)
            return jsonify(ok=True, job=job)

        if action == "unconfirm":
            def unconfirm(s: dict) -> None:
                ensure_user_state(s)
                s["feedback"]["user_confirmed"] = None
                loc = s.get("location") or {}
                for c in [loc.get("primary")] + list(loc.get("candidates") or []):
                    if not isinstance(c, dict):
                        continue
                    c.pop("user_confirmed", None)
                    c.pop("confirmed", None)
                s["feedback"]["search_status"] = "idle"
                s["feedback"]["search_message"] = "Подтверждение снято. Можно продолжить поиск или подтвердить другую версию."
                s["feedback"]["revision"] = int(s["feedback"].get("revision") or 0) + 1
                s["feedback"]["updated_at"] = now_iso()
            job = svc.store.mutate(job_id, unconfirm)
            def store_chip(s: dict) -> None:
                loc = s.get("location") or {}
                attach_confidence_fields(loc)
                s["location"] = loc
            job = svc.store.mutate(job_id, store_chip)
            return jsonify(ok=True, job=job)

        if action == "search_more":
            try:
                job = Explorer(svc).run_round(job_id, trigger="more")
            except ai_module.AIUnavailable as exc:
                return api_error(str(exc), 503)
            except Exception as exc:
                log.exception("search_more failed for %s", job_id)
                return api_error(f"Не удалось продолжить поиск: {exc}", 500)
            return jsonify(ok=True, job=job or svc.store.get(job_id))
        return api_error("Неизвестное действие обратной связи.", 400)

    # ------------------------------------------------------------------
    # Yandex panorama check + local AI assistant.
    @app.get("/api/ai/status")
    def ai_status():
        try:
            st = ai_module.status(autostart=True)
            return jsonify(ok=True, ai=st)
        except Exception as exc:
            log.exception("ai status failed")
            return jsonify(ok=True, ai={"available": False, "running": False,
                                        "message": f"Локальный ИИ недоступен: {exc}"})

    @app.post("/api/jobs/<job_id>/panorama-check")
    @require_token
    def panorama_check(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска, затем сверяйте панораму.", 409)
        body = request.get_json(silent=True) or {}
        ref = body.get("candidate") if isinstance(body.get("candidate"), dict) else body
        if not isinstance(ref, dict):
            ref = {}
        try:
            job, res = Explorer(svc).check_candidate_panorama(job_id, ref)
        except Exception as exc:
            log.exception("panorama check failed for %s", job_id)
            return api_error(f"Не удалось сверить панораму: {exc}", 500)
        if job is None:
            return api_error("Проверка не найдена.", 404)
        return jsonify(ok=True, job=job, result=res)

    @app.post("/api/jobs/<job_id>/panorama-scan")
    @require_token
    def panorama_scan(job_id):
        """v1.5: compare candidate point with several nearby Yandex panoramas."""
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска.", 409)
        body = request.get_json(silent=True) or {}
        ref = body.get("candidate") if isinstance(body.get("candidate"), dict) else body
        if not isinstance(ref, dict):
            ref = {}
        ensure_user_state(state)
        loc = state.get("location") or {}
        cand = None
        for c in loc.get("candidates") or []:
            if (ref.get("id") and c.get("id") == ref.get("id")) or (
                    ref.get("lat") is not None and ref.get("lon") is not None
                    and candidate_key(c) == candidate_key({"lat": ref.get("lat"), "lon": ref.get("lon")})):
                cand = c
                break
        if cand is None:
            cand = loc.get("primary")
        if cand is None:
            return api_error("Нет кандидата для сверки с панорамами.", 400)
        try:
            res = Explorer(svc)._nearby_pano_scan(state, job_id, cand, compare=True, max_points=6)
        except Exception as exc:
            log.exception("panorama scan failed for %s", job_id)
            return api_error(f"Не удалось проверить окрестные панорамы: {exc}", 500)
        # Persist the panorama map/checks and re-resolve to apply best match score.
        loc2 = svc.hint_locator.resolve(state, use_poi=False)
        Explorer(svc)._apply_pano_fields(state, loc2)
        def save(s: dict) -> None:
            ensure_user_state(s)
            s["panoramas"] = state.get("panoramas") or {}
            s["pano_checks"] = state.get("pano_checks") or {}
            s["location"] = loc2
            if isinstance(state.get("location_checks"), dict):
                s["location_checks"] = state["location_checks"]
        job = svc.store.mutate(job_id, save)
        return jsonify(ok=True, job=job, result=res)

    @app.get("/api/jobs/<job_id>/panorama/<key>/image")
    def panorama_image(job_id, key):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        rec = (state.get("panoramas") or {}).get(key) if isinstance(state.get("panoramas"), dict) else None
        if not isinstance(rec, dict):
            abort(404)
        rel = str(rec.get("image_file") or "")
        if not rel or ".." in Path(rel).parts:
            abort(404)
        job_dir = svc.store.job_dir(job_id).resolve()
        path = (job_dir / rel).resolve()
        if job_dir not in path.parents or not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/jpeg", conditional=True, max_age=3600)

    # ------------------------------------------------------------------
    # v1.6: zoom/upscale, local object detection, building prompt search.
    @app.get("/api/jobs/<job_id>/photo/view")
    def zoomed_photo(job_id):
        """Return a pixel crop (PNG) around normalized image point for deep zoom."""
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        try:
            cx = float(request.args.get("cx", 0.5))
            cy = float(request.args.get("cy", 0.5))
            zoom = float(request.args.get("zoom", 1.0))
            out = photo_view.crop_zoom(svc.store.job_dir(job_id), state.get("file") or {},
                                       cx=max(0, min(1, cx)), cy=max(0, min(1, cy)),
                                       zoom=max(1, min(12, zoom)))
        except Exception as exc:
            return api_error(f"Не удалось увеличить фрагмент: {exc}", 400)
        from io import BytesIO
        return send_file(BytesIO(out["bytes"]), mimetype="image/png", conditional=False, max_age=0)

    @app.post("/api/jobs/<job_id>/photo/upscale")
    @require_token
    def upscale_photo(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        body = request.get_json(silent=True) or {}
        try:
            scale = float(body.get("scale", 2))
        except (TypeError, ValueError):
            scale = 2
        strength = str(body.get("mode") or "auto")
        try:
            result = photo_view.make_upscale(svc.store.job_dir(job_id), state.get("file") or {},
                                              scale=scale, strength=strength)
        except Exception as exc:
            log.exception("upscale failed")
            return api_error(f"Не удалось увеличить резкость: {exc}", 500)
        result["url"] = f"/api/jobs/{job_id}/image/upscale/{Path(result['file']).name}"
        return jsonify(ok=True, result=result)

    @app.get("/api/jobs/<job_id>/image/upscale/<name>")
    def upscale_image(job_id, name):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if not name.endswith(".png") or "/" in name or "\\" in name or ".." in name:
            abort(404)
        path = svc.store.job_dir(job_id) / "views" / name
        if not path.resolve().is_relative_to(svc.store.job_dir(job_id).resolve()) or not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/png", conditional=True, max_age=300)

    @app.get("/api/jobs/<job_id>/objects")
    def photo_objects(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        job_dir = svc.store.job_dir(job_id)
        objects = visual_search.objects_for_job(job_dir)
        if objects is None:
            if state.get("status") in ("queued", "running"):
                return jsonify(ok=True, status="pending", objects=[])
            try:
                objects = visual_search.analyze_photo_objects(job_dir, state, job_id=job_id)
                svc.store.mutate(job_id, lambda s: (s.__setitem__("vision_objects", {"status": "done", "count": objects.get("count", 0)}), s.__setitem__("updated_at", now_iso())))
            except Exception as exc:
                return api_error(f"Анализ объектов не удался: {exc}", 500)
        return jsonify(ok=True, **objects)

    @app.post("/api/jobs/<job_id>/objects")
    @require_token
    def photo_objects_refresh(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        try:
            objects = visual_search.analyze_photo_objects(svc.store.job_dir(job_id), state, job_id=job_id)
            svc.store.mutate(job_id, lambda s: (s.__setitem__("vision_objects", {"status": "done", "count": objects.get("count", 0)}), s.__setitem__("updated_at", now_iso())))
            return jsonify(ok=True, result=objects)
        except Exception as exc:
            log.exception("object analysis failed")
            return api_error(f"Анализ объектов не удался: {exc}", 500)

    @app.post("/api/jobs/<job_id>/buildings/search")
    @require_token
    def building_prompt_search(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        body = request.get_json(silent=True) or {}
        prompt = clean_text(str(body.get("prompt") or ""), 280).strip()
        if len(prompt) < 3:
            return api_error("Опишите здание: цвет, материал, крышу, этажность.", 400)
        try:
            res = visual_search.building_prompt_search(job_id, svc, prompt, max_check=4)
        except Exception as exc:
            log.exception("building prompt search failed for %s", job_id)
            return api_error(f"Поиск здания не удался: {exc}", 500)
        if not res.get("ok"):
            return jsonify(ok=False, error=res.get("error") or "Поиск не удался."), 400
        return jsonify(ok=True, job=res["job"], report=res.get("report") or {})

    @app.get("/api/jobs/<job_id>/buildings/status")
    def building_status(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        return jsonify(ok=True, report=state.get("building_search") or None)

    @app.post("/api/jobs/<job_id>/overpass/auto")
    @require_token
    def overpass_auto(job_id):
        """v1.7: AI writes its own Turbo-style prompts; Overpass geometries are compared."""
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска.", 409)
        body = request.get_json(silent=True) or {}
        city = clean_text(str(body.get("city") or ""), 120).strip() or None
        try:
            radius = int(body.get("radius_m") or 3000)
        except (TypeError, ValueError):
            radius = 3000
        radius = max(300, min(5000, radius))
        try:
            res = overpass_turbo.auto_search(job_id, svc, city=city, radius_m=radius)
        except Exception as exc:
            log.exception("overpass auto search failed for %s", job_id)
            return api_error(f"Автопоиск Overpass не удался: {exc}", 500)
        if not res.get("ok"):
            return jsonify(ok=False, error=res.get("error") or "Автопоиск Overpass не удался."), 400
        return jsonify(ok=True, job=res["job"], report=res.get("report") or {})

    @app.post("/api/jobs/<job_id>/overpass/query")
    @require_token
    def overpass_raw_query(job_id):
        """Run a user/agent-authored Overpass QL (same read-only API as Turbo)."""
        body = request.get_json(silent=True) or {}
        ql = str(body.get("ql") or "").strip()
        if len(ql) < 8:
            return api_error("Пустой Overpass QL.", 400)
        if not re.match(r"^\s*\[?(?:out:json|out:csv)", ql, re.IGNORECASE) and "[out:" not in ql[:120].lower():
            ql = "[out:json][timeout:35];\n" + ql
        result = overpass_turbo.run_query(ql, timeout=55)
        if result.get("status") != "done":
            return api_error(result.get("error") or "Overpass API не ответил.", 502)
        geom = []
        if body.get("parse_buildings"):
            m = re.search(r"around:(\d+),(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)", ql)
            clat, clon = (float(m.group(2)), float(m.group(3))) if m else (59.9, 29.1)
            geom = overpass_turbo.parse_building_geometries(result.get("elements") or [], clat, clon)
        return jsonify(ok=True, count=int(result.get("count") or 0),
                       elements=(result.get("elements") or [])[:400], buildings=geom[:200],
                       turbo_url="https://overpass-turbo.eu/?Q=" + overpass_turbo.quote_plus(ql) + "&R",
                       warning=result.get("warning") or "", cached=bool(result.get("cached")))

    @app.post("/api/jobs/<job_id>/ai/analyze")
    @require_token
    def ai_analyze(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска.", 409)
        st = ai_module.status(autostart=True)
        if not st.get("available"):
            return api_error(st.get("message") or "Локальный ИИ недоступен.", 503)
        try:
            job = Explorer(svc).run_round(job_id, trigger="ai")
        except ai_module.AIUnavailable as exc:
            return api_error(str(exc), 503)
        except ai_module.AIError as exc:
            return api_error(str(exc), 500)
        except Exception as exc:
            log.exception("AI analyze failed for %s", job_id)
            return api_error(f"ИИ-разбор не удался: {exc}", 500)
        return jsonify(ok=True, job=job or svc.store.get(job_id))

    @app.post("/api/jobs/<job_id>/ai/chat")
    @require_token
    def ai_chat(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        if _job_is_busy(state):
            return api_error("Дождитесь завершения анализа или поиска.", 409)
        body = request.get_json(silent=True) or {}
        message = clean_text(str(body.get("message") or ""), 3000).strip()
        if not message:
            return api_error("Напишите сообщение для ИИ.", 400)
        ensure_user_state(state)
        history = list((state.get("ai") or {}).get("chat") or [])
        job_dir = svc.store.job_dir(job_id)
        try:
            res = ai_module.chat(job_dir, state, message, history)
        except ai_module.AIUnavailable as exc:
            return api_error(str(exc), 503)
        except ai_module.AIError as exc:
            return api_error(str(exc), 500)
        except Exception as exc:
            log.exception("AI chat failed for %s", job_id)
            return api_error(f"ИИ не ответил: {exc}", 500)

        def save_msgs(s: dict) -> None:
            ensure_user_state(s)
            chat = s["ai"].setdefault("chat", [])
            now = now_iso()
            chat.append({"role": "user", "content": message[:3000], "at": now})
            chat.append({"role": "assistant", "content": (res.get("reply") or "Готово.")[:6000], "at": now,
                         "queries": res.get("search_queries") or [], "model": res.get("model") or ""})
            if len(chat) > 40:
                del chat[:-40]
            s["ai"]["last_chat_at"] = now

        svc.store.mutate(job_id, save_msgs)
        added = 0
        search_msg = ""
        if res.get("search_queries") and not (state.get("feedback") or {}).get("user_confirmed"):
            before = {candidate_key(c) for c in (state.get("location") or {}).get("candidates") or []}
            try:
                newstate = Explorer(svc).search_queries(job_id, res["search_queries"], label="ИИ-чат")
                if newstate:
                    after = {candidate_key(c) for c in (newstate.get("location") or {}).get("candidates") or []}
                    added = len(after - before)
                    search_msg = (newstate.get("feedback") or {}).get("search_message") or ""
            except Exception as exc:
                log.exception("chat search queries failed for %s", job_id)
                search_msg = f"Поиск по запросам ИИ не удался: {exc}"[:300]

        def mark(s: dict) -> None:
            chat = (s.get("ai") or {}).get("chat") or []
            for m in reversed(chat):
                if m.get("role") == "assistant":
                    m["added"] = added
                    m["search_message"] = search_msg
                    break
        job = svc.store.mutate(job_id, mark)
        return jsonify(ok=True, reply=res.get("reply"), search_queries=res.get("search_queries") or [],
                       added=added, search_message=search_msg, job=job)

    @app.post("/api/jobs/<job_id>/ocr-crop")
    @require_token
    def ocr_crop(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        body = request.get_json(silent=True) or {}
        box = body.get("box")
        if not (isinstance(box, list) and len(box) == 4):
            return api_error("Не задана область для распознавания.")
        try:
            svc.add_crop_region(job_id, box)
            state = svc.store.get(job_id)
            return jsonify(ok=True, job=state)
        except KeyError:
            return api_error("Проверка не найдена.", 404)
        except JobBusyError as exc:
            return api_error(str(exc), 409)
        except ocr_engine.OcrError as exc:
            return api_error(str(exc), 400)
        except Exception as exc:
            log.exception("crop OCR failed for %s", job_id)
            return api_error(f"Не удалось распознать фрагмент: {exc}", 500)

    @app.delete("/api/jobs/<job_id>")
    @require_token
    def delete_job(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        try:
            removed = svc.delete(job_id)
            if not removed:
                return api_error("Проверка не найдена.", 404)
            return jsonify(ok=True)
        except JobBusyError as exc:
            return api_error(str(exc), 409)

    @app.delete("/api/history")
    @require_token
    def clear_history():
        svc: AnalysisService = app.config["SERVICE"]
        removed = skipped = 0
        for state in svc.store.list_states():
            try:
                if svc.delete(state["id"]):
                    removed += 1
            except JobBusyError:
                skipped += 1
            except Exception:
                log.exception("could not delete %s", state.get("id"))
        return jsonify(ok=True, removed=removed, skipped=skipped)

    @app.get("/api/jobs/<job_id>/report")
    def report(job_id):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        ensure_user_state(state)
        text = json.dumps(state, ensure_ascii=False, indent=2)
        resp = Response(text, mimetype="application/json")
        resp.headers["Content-Disposition"] = f'attachment; filename="geosled-{job_id}.json"'
        return resp

    @app.get("/api/jobs/<job_id>/image/<kind>")
    def job_image(job_id, kind):
        svc: AnalysisService = app.config["SERVICE"]
        state = svc.store.get(job_id)
        if not state:
            return api_error("Проверка не найдена.", 404)
        file_block = state.get("file") or {}
        mapping = {
            "preview": (file_block.get("preview"), "image/jpeg"),
            "thumb": (file_block.get("thumb"), "image/jpeg"),
            "original": (file_block.get("original"), "application/octet-stream"),
        }
        if kind == "reverse":
            name, mimetype = ("yandex.png", "image/png")
        elif kind in mapping:
            name, mimetype = mapping[kind]
        else:
            abort(404)
        if not name or "/" in name or "\\" in name:
            abort(404)
        job_dir = svc.store.job_dir(job_id)
        path = (job_dir / name).resolve()
        if job_dir.resolve() not in path.parents or not path.is_file():
            abort(404)
        if name.startswith("original"):
            fmt = (file_block.get("format") or "").upper()
            mimetype = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp",
                        "TIFF": "image/tiff", "BMP": "image/bmp", "GIF": "image/gif",
                        "HEIF": "image/heic"}.get(fmt, "application/octet-stream")
            download = request.args.get("download") == "1"
            return send_file(path, mimetype=mimetype, conditional=True,
                             as_attachment=download, download_name=file_block.get("name") or name,
                             max_age=300)
        return send_file(path, mimetype=mimetype, conditional=True, max_age=3600)

    @app.get("/api/geocode")
    def geocode():
        svc: AnalysisService = app.config["SERVICE"]
        q = request.args.get("q", "")
        try:
            results = svc.geo.search(q, 6)
            return jsonify(ok=True, query=q, results=results)
        except GeoError as exc:
            return api_error(str(exc), 502)
        except Exception as exc:
            log.exception("geocode failed")
            return api_error(f"Ошибка поиска по карте: {exc}", 500)

    @app.get("/api/sun")
    def sun():
        svc: AnalysisService = app.config["SERVICE"]
        # Accept a job id to get coordinates/timezone defaults for convenience,
        # but require explicit lat/lon/date in the query for the calculation itself.
        try:
            lat = float(request.args.get("lat"))
            lon = float(request.args.get("lon"))
        except (TypeError, ValueError):
            return api_error("Укажите координаты для расчёта солнца.", 400)
        date_s = request.args.get("date", "")
        time_s = request.args.get("time") or None
        tz = request.args.get("tz") or None
        try:
            data = sun_module.calculate(lat, lon, date_s, time_s, tz)
            return jsonify(ok=True, sun=data)
        except ValueError as exc:
            return api_error(str(exc), 400)
        except Exception as exc:
            log.exception("sun calculation failed")
            return api_error(f"Не удалось рассчитать положение Солнца: {exc}", 500)

    # ------------------------------------------------------------------
    # GEOINT verification tools (all read-only, server-side network calls).
    @app.get("/api/tools/presets")
    def tools_presets():
        return jsonify(ok=True, presets=tools_preset_list())

    def _tool_error(exc: Exception, where: str):
        if isinstance(exc, ToolsError):
            msg = str(exc)
            status = 400 if any(x in msg for x in (
                "должны", "диапазона", "Укажите", "Введите", "Неизвестный", "больше нуля",
                "Проверьте", "доступен", "будущих дат", "каждому", "слово")) else 502
            return api_error(msg, status)
        if isinstance(exc, ValueError):
            return api_error(str(exc), 400)
        log.exception("%s failed", where)
        return api_error(f"Ошибка инструмента: {exc}", 500)

    @app.get("/api/tools/overpass")
    def tool_overpass():
        tools: GeoTools = app.config["TOOLS"]
        try:
            data = tools.overpass(
                request.args.get("lat"), request.args.get("lon"),
                radius=int(request.args.get("radius", 500)),
                preset=request.args.get("preset", "worship"),
                q=request.args.get("q", ""),
                limit=int(request.args.get("limit", 50)),
            )
            return jsonify(ok=True, result=data)
        except Exception as exc:
            return _tool_error(exc, "overpass")

    @app.get("/api/tools/weather")
    def tool_weather():
        tools: GeoTools = app.config["TOOLS"]
        try:
            data = tools.weather(
                request.args.get("lat"), request.args.get("lon"),
                request.args.get("date", ""), request.args.get("time") or None,
            )
            return jsonify(ok=True, result=data)
        except Exception as exc:
            return _tool_error(exc, "weather")

    @app.get("/api/tools/point")
    def tool_point():
        tools: GeoTools = app.config["TOOLS"]
        try:
            data = tools.point_info(request.args.get("lat"), request.args.get("lon"))
            return jsonify(ok=True, result=data)
        except Exception as exc:
            return _tool_error(exc, "point info")

    @app.get("/api/tools/measure")
    def tool_measure():
        tools: GeoTools = app.config["TOOLS"]
        try:
            data = tools.measure(
                request.args.get("lat1"), request.args.get("lon1"),
                request.args.get("lat2"), request.args.get("lon2"),
            )
            return jsonify(ok=True, result=data)
        except Exception as exc:
            return _tool_error(exc, "measure")

    @app.get("/api/tools/shadow")
    def tool_shadow():
        try:
            lat = float(request.args.get("lat"))
            lon = float(request.args.get("lon"))
            height = float(request.args.get("height"))
            shadow = float(request.args.get("shadow"))
            az_raw = request.args.get("azimuth")
            azimuth = float(az_raw) if az_raw not in (None, "") else None
            data = sun_module.shadow_check(
                lat, lon, request.args.get("date", ""), height, shadow,
                time_str=request.args.get("time") or None,
                azimuth=azimuth, tz_name=request.args.get("tz") or None,
            )
            return jsonify(ok=True, result=data)
        except (TypeError, ValueError) as exc:
            return api_error(str(exc) or "Проверьте параметры расчёта тени.", 400)
        except Exception as exc:
            log.exception("shadow check failed")
            return api_error(f"Не удалось проверить тень: {exc}", 500)

    @app.post("/api/shutdown")
    @require_token
    def shutdown():
        if not app.config.get("SHUTDOWN_ENABLED"):
            return jsonify(ok=True, disabled=True)
        def stop_soon():
            time.sleep(0.45)
            os._exit(0)
        threading.Thread(target=stop_soon, name="geosled-shutdown", daemon=True).start()
        return jsonify(ok=True)

    # ------------------------------------------------------------------
    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_exc):
        if request.path.startswith("/api/"):
            return api_error("Файл больше 100 МБ. Уменьшите фото или выберите другой файл.", 413)
        return "Файл слишком большой", 413

    @app.errorhandler(404)
    def not_found(_exc):
        if request.path.startswith("/api/"):
            return api_error("Не найдено.", 404)
        return "Не найдено", 404

    @app.errorhandler(500)
    def server_error(_exc):
        if request.path.startswith("/api/"):
            return api_error("Внутренняя ошибка приложения. Подробности — в журнале.", 500)
        return "Ошибка приложения", 500

    return app


def configure_logging(verbose: bool = False) -> None:
    config.ensure_dirs()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            config.LOG_DIR / "geosled.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except Exception:
        pass
    if sys.stderr is not None and verbose:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root.addHandler(stream)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="GeoSled local server")
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--open", action="store_true", help="open the default browser after start")
    args = parser.parse_args(argv)
    config.ensure_dirs()
    configure_logging(args.verbose)
    JobStore().cleanup_stale_temp_dirs()
    app = create_app()
    log.info("GeoSled %s started on http://%s:%s", config.VERSION, args.host, args.port)
    try:
        threading.Thread(target=ai_module.warmup, name="geosled-ai-warmup", daemon=True).start()
    except Exception:
        log.exception("could not schedule AI warmup")
    if args.open:
        import webbrowser

        def _open():
            time.sleep(0.8)
            webbrowser.open(f"http://{args.host}:{args.port}/")
        threading.Thread(target=_open, daemon=True).start()
    try:
        from waitress import serve

        serve(app, host=args.host, port=args.port, threads=8, ident="GeoSled")
    except OSError as exc:
        log.error("server could not bind: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
