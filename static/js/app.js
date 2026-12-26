(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const TOKEN = ($('meta[name="geosled-token"]') || {}).content || "";
  const LANG_LABELS = {};
  $$("#langSelect option").forEach((o) => { LANG_LABELS[o.value] = o.textContent; });
  const L = window.L;

  const el = {
    home: $("#homeView"), analysis: $("#analysisView"), dropzone: $("#dropzone"), brandLink: $("#brandLink"),
    fileInput: $("#fileInput"), pickFileBtn: $("#pickFileBtn"), uploadingOverlay: $("#uploadingOverlay"),
    uploadingName: $("#uploadingName"), reverseToggle: $("#reverseToggle"), langSelect: $("#langSelect"),
    jobTitle: $("#jobTitle"), jobSubtitle: $("#jobSubtitle"), downloadReportBtn: $("#downloadReportBtn"),
    deleteJobBtn: $("#deleteJobBtn"), progressPanel: $("#progressPanel"), progressTitle: $("#progressTitle"),
    progressPercent: $("#progressPercent"), progressBar: $("#progressBar"), progressStages: $("#progressStages"),
    progressNote: $("#progressNote"), fatalPanel: $("#fatalPanel"), workspace: $("#workspace"),
    photoPreview: $("#photoPreview"), photoEmpty: $("#photoEmpty"), photoStage: $("#photoStage"), photoName: $("#photoName"),
    photoFormatChip: $("#photoFormatChip"), photoDetails: $("#photoDetails"), photoHash: $("#photoHash"),
    openOriginalBtn: $("#openOriginalBtn"), cropOverlay: $("#cropOverlay"), cropSelection: $("#cropSelection"),
    cropToolbar: $("#cropToolbar"), cropHint: $("#cropHint"), cropTip: $("#cropTip"),
    cropRunBtn: $("#cropRunBtn"), cropCancelBtn: $("#cropCancelBtn"), mapSearchForm: $("#mapSearchForm"),
    mapSearchInput: $("#mapSearchInput"), mapSearchResults: $("#mapSearchResults"), map: $("#map"),
    mapLegend: $("#mapLegend"), mapCandidateActions: $("#mapCandidateActions"), summaryTop: $("#summaryTop"),
    summaryBottom: $("#summaryBottom"), ocrContent: $("#ocrContent"), internetContent: $("#internetContent"),
    dataContent: $("#dataContent"), sunForm: $("#sunForm"), sunDate: $("#sunDate"), sunTime: $("#sunTime"),
    sunLat: $("#sunLat"), sunLon: $("#sunLon"), sunHint: $("#sunHint"), sunResults: $("#sunResults"),
    historyList: $("#historyList"), historyCount: $("#historyCount"), drawer: $("#historyDrawer"),
    drawerBackdrop: $("#drawerBackdrop"), modalBackdrop: $("#modalBackdrop"), aboutModal: $("#aboutModal"),
    menuPopover: $("#menuPopover"), menuBtn: $("#menuBtn"), toastRegion: $("#toastRegion"),
    homeRecent: $("#homeRecent"), homeRecentList: $("#homeRecentList"), shutdownOverlay: $("#shutdownOverlay"),
    clearHistoryBtn: $("#clearHistoryBtn"), historyBtn: $("#historyBtn"), ocrCountBadge: $("#ocrCountBadge"), webCountBadge: $("#webCountBadge"),
    tabSummary: $("#tab-summary"), tabText: $("#tab-text"), tabInternet: $("#tab-internet"),
    tabSun: $("#tab-sun"), tabVerify: $("#tab-verify"), tabAi: $("#tab-ai"), tabData: $("#tab-data"),
    verifyContent: $("#verifyContent"), aiContent: $("#aiContent"), cropOcrBtn: $("#cropOcrBtn"),
    objectOverlay: $("#objectOverlay"), photoViewerToolbar: $("#photoViewerToolbar"), photoZoomLabel: $("#photoZoomLabel"),
    objectOverlayToggle: $("#objectOverlayToggle"), objectSummary: $("#objectSummary"), photoFrame: $("#photoFrame"),
  };

  const S = {
    currentJob: null,
    currentJobId: null,
    jobs: [],
    activeTab: "summary",
    pollTimer: null,
    pollSeq: 0,
    pollErrors: 0,
    signature: "",
    wasBusy: false,
    map: null,
    tileLayer: null,
    markers: null,
    primaryMarker: null,
    candidateMarker: null,
    mapJobId: null,
    mapCenteredGps: null,
    mapCenteredAuto: null,
    mapLayer: "map",
    mapLabelLayer: null,
    geoResults: [],
    geoSelection: null,
    geoSearchSeq: 0,
    sunInitJobId: null,
    sunAutoTried: false,
    lastSun: null,
    verify: null,
    hintDraft: null,
    hintBusy: null,
    aiDraft: "",
    aiBusy: false,
    aiInfo: null,
    aiInfoLoading: false,
    aiPendingText: "",
    crop: { active: false, dragging: false, start: null, box: null, busy: false },
    photoView: { zoom: 1, cx: 0.5, cy: 0.5, objects: [], objectsLoading: false, upscaleBusy: false, upscaledUrl: "", upscaledJobId: "" },
    buildingPrompt: "",
    buildingBusy: false,
    overpassBusy: false,
    uploadBusy: false,
    historyBusy: false,
    exifFilterValue: "",
  };

  // ------------------------------------------------------------------ utilities

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function icon(name, cls = "icon") {
    return `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function safeExternalUrl(url) {
    try {
      const u = new URL(url, location.origin);
      if (u.protocol === "http:" || u.protocol === "https:") return u.href;
    } catch (_) { /* ignore */ }
    return "#";
  }

  function humanSize(bytes) {
    let v = Number(bytes) || 0;
    const units = ["Б", "КБ", "МБ", "ГБ"];
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    const digits = i === 0 ? 0 : 1;
    return v.toFixed(digits).replace(".", ",") + " " + units[i];
  }

  function pad2(n) { return String(n).padStart(2, "0"); }

  function localDateIso(d = new Date()) {
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }

  function parseDateOnly(raw) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(raw || ""));
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0);
  }

  function formatDateRu(raw, opts = {}) {
    const s = String(raw || "");
    const d = parseDateOnly(s);
    if (d) {
      try {
        let out = d.toLocaleDateString("ru-RU", {
          day: "numeric", month: "long", year: "numeric", ...(opts.weekday ? { weekday: "long" } : {}),
        });
        return out.replace(/\s*г\.$/, "").replace(",", opts.weekdayComma ? "," : "");
      } catch (_) { /* ignore */ }
    }
    return s || "—";
  }

  function formatDateShort(raw) {
    if (!raw) return "";
    const s = String(raw);
    const iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (iso) return `${iso[3]}.${iso[2]}.${iso[1]}`;
    return s;
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    try {
      return d.toLocaleString("ru-RU", {
        day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
      });
    } catch (_) { return d.toLocaleString(); }
  }

  function formatSeconds(ms) {
    const sec = Math.max(0, Math.round(Number(ms || 0) / 1000));
    if (sec < 60) return `${sec} с`;
    return `${Math.floor(sec / 60)} мин ${sec % 60} с`;
  }

  function coords(lat, lon, digits = 6) {
    return `${Number(lat).toFixed(digits)}, ${Number(lon).toFixed(digits)}`;
  }

  function offsetLabel(offset) {
    if (!offset) return "";
    return "UTC" + offset;
  }

  const SEARCH_ENGINES = ["yandex", "google", "bing"];
  const SEARCH_NAMES = { yandex: "Яндекс", google: "Google", bing: "Bing" };

  function searchOf(job) {
    return (job && job.search) || { engines: {}, status: "not_started" };
  }

  function engineState(job, engine) {
    return ((searchOf(job).engines) || {})[engine] || { status: "not_started", tags: [], results: [] };
  }

  function searchResultsAll(job) {
    let n = 0;
    for (const e of SEARCH_ENGINES) n += (engineState(job, e).results || []).length;
    return n;
  }

  function searchRunning(job) {
    return SEARCH_ENGINES.some((e) => ["pending", "running"].includes(engineState(job, e).status));
  }

  function jobBusy(job) {
    if (!job) return false;
    return ["queued", "running"].includes(job.status) || searchRunning(job);
  }
  function autoActive(job) {
    return !!job && ["queued", "running"].includes((job.automation || {}).status);
  }

  function logLength(job) { return Array.isArray(job.decision_log) ? job.decision_log.length : 0; }

  function signatureOf(job) {
    if (!job) return "";
    return JSON.stringify({
      id: job.id, status: job.status, error: job.error,
      stages: (job.progress && job.progress.stages || []).map((x) => x.key + ":" + x.status),
      percent: job.progress && job.progress.percent,
      hasMeta: !!job.metadata, geo: job.geo && job.geo.status,
      ocr: job.ocr && [job.ocr.status, job.ocr.error, job.ocr.engine,
        (job.ocr.lines || []).length, (job.ocr.regions || []).length, job.ocr.lang],
      search: SEARCH_ENGINES.map((e) => {
        const x = engineState(job, e);
        return [e, x.status, x.error, (x.results || []).length, (x.tags || []).length, x.started_at,
          x.result_url ? 1 : 0];
      }),
      loc: job.location && [job.location.status, job.location.primary && job.location.primary.id,
        (job.location.candidates || []).length, job.location.updated_at],
      automation: job.automation && [job.automation.status, job.automation.stage, job.automation.detail,
        job.automation.candidates_checked, job.automation.candidates_total, job.automation.finished_at],
      panoAudit: job.pano_audit && [job.pano_audit.checked_count, job.pano_audit.generated_at],
      trace: [logLength(job), job.decision_log && job.decision_log.length ? job.decision_log[job.decision_log.length - 1].at : null],
      taken: job.metadata && job.metadata.taken_at && [job.metadata.taken_at.date, job.metadata.taken_at.time],
    });
  }

  async function api(path, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.method && opts.method !== "GET") opts.headers["X-GeoSled-Token"] = TOKEN;
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (_) {
      throw new Error("Нет связи с локальным сервером. Возможно, приложение было закрыто.");
    }
    let data = null;
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok || (data && data.ok === false)) {
      const err = new Error((data && data.error) || `Ошибка ${res.status}`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function toast(message, kind = "info", ms = 3600) {
    const node = document.createElement("div");
    node.className = `toast toast-${kind}`;
    node.setAttribute("role", kind === "error" ? "alert" : "status");
    node.innerHTML = `${icon(kind === "error" ? "alert" : kind === "success" ? "check" : "info")}<span>${esc(message)}</span>`;
    el.toastRegion.appendChild(node);
    requestAnimationFrame(() => node.classList.add("show"));
    setTimeout(() => {
      node.classList.remove("show");
      setTimeout(() => node.remove(), 260);
    }, ms);
  }

  async function copyText(text, okMessage = "Скопировано") {
    try {
      await navigator.clipboard.writeText(String(text));
      toast(okMessage, "success", 1800);
      return true;
    } catch (_) {
      try {
        const ta = document.createElement("textarea");
        ta.value = String(text);
        ta.style.position = "fixed"; ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand("copy");
        ta.remove();
        if (ok) { toast(okMessage, "success", 1800); return true; }
      } catch (__) { /* ignore */ }
      toast("Не удалось скопировать — выделите текст вручную.", "error");
      return false;
    }
  }

  function osmUrl(lat, lon) {
    return `https://www.openstreetmap.org/?mlat=${encodeURIComponent(lat)}&mlon=${encodeURIComponent(lon)}#map=17/${encodeURIComponent(lat)}/${encodeURIComponent(lon)}`;
  }

  function yandexMapUrl(lat, lon) {
    return `https://yandex.ru/maps/?pt=${encodeURIComponent(lon)},${encodeURIComponent(lat)}&z=17&l=map`;
  }

  function yandexSearchUrl(text) {
    return "https://yandex.ru/search/?text=" + encodeURIComponent(text);
  }

  function addUnique(arr, value) {
    if (value && !arr.includes(value)) arr.push(value);
    return arr;
  }

  // ------------------------------------------------------------------ upload

  function chooseFile(file) {
    if (!file || S.uploadBusy) return;
    if (Number(file.size) > 100 * 1024 * 1024) {
      toast("Файл больше 100 МБ. Выберите фото меньше.", "error");
      return;
    }
    uploadFile(file);
  }

  async function uploadFile(file) {
    S.uploadBusy = true;
    el.uploadingName.textContent = `${file.name || "фото"} · ${humanSize(file.size)}`;
    el.uploadingOverlay.classList.remove("hidden");
    el.pickFileBtn.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file, file.name || "photo");
      fd.append("reverse", el.reverseToggle.checked ? "1" : "0");
      fd.append("lang", el.langSelect.value || "rus+eng");
      const data = await api("/api/analyze", { method: "POST", body: fd });
      S.uploadBusy = false;
      el.uploadingOverlay.classList.add("hidden");
      el.pickFileBtn.disabled = false;
      await loadHistory();
      openJob(data.job_id);
    } catch (err) {
      S.uploadBusy = false;
      el.uploadingOverlay.classList.add("hidden");
      el.pickFileBtn.disabled = false;
      toast(err.message || "Не удалось загрузить фото.", "error", 6000);
    }
  }

  let dragDepth = 0;
  function bindUpload() {
    el.pickFileBtn.addEventListener("click", (e) => { e.stopPropagation(); el.fileInput.click(); });
    el.fileInput.addEventListener("change", () => {
      const f = el.fileInput.files && el.fileInput.files[0];
      el.fileInput.value = "";
      if (f) chooseFile(f);
    });
    el.dropzone.addEventListener("click", (e) => {
      if (e.target.closest("button, input, select, label, a, .switch-row, .lang-select")) return;
      el.fileInput.click();
    });
    // The pick button and the whole card both accept drag/drop.
    el.dropzone.addEventListener("dragenter", (e) => {
      e.preventDefault(); dragDepth++; el.dropzone.classList.add("drag-over");
    });
    el.dropzone.addEventListener("dragover", (e) => {
      e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    });
    el.dropzone.addEventListener("dragleave", (e) => {
      e.preventDefault(); dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) el.dropzone.classList.remove("drag-over");
    });
    el.dropzone.addEventListener("drop", (e) => {
      e.preventDefault(); dragDepth = 0; el.dropzone.classList.remove("drag-over");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length) chooseFile(files[0]);
    });
    // Dropping a file anywhere outside the card should not navigate away from the app.
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", (e) => {
      if (e.target.closest && e.target.closest("#dropzone")) return;
      e.preventDefault();
    });
    document.addEventListener("paste", (e) => {
      const t = e.target;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (const item of items) {
        if (item.kind === "file" && String(item.type).startsWith("image/")) {
          const f = item.getAsFile();
          if (f) { e.preventDefault(); chooseFile(f); return; }
        }
      }
    });
  }

  // ------------------------------------------------------------------ polling / loading

  function stopPolling() {
    if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
    S.pollSeq += 1;
  }

  function schedulePoll(ms = 850) {
    if (S.pollTimer) clearTimeout(S.pollTimer);
    const seq = S.pollSeq;
    S.pollTimer = setTimeout(() => pollJob(seq), ms);
  }

  async function pollJob(seq) {
    if (seq !== S.pollSeq || !S.currentJobId) return;
    const id = S.currentJobId;
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(id)}`);
      if (seq !== S.pollSeq || id !== S.currentJobId) return;
      S.pollErrors = 0;
      applyJob(data.job, { fromPoll: true });
    } catch (err) {
      if (seq !== S.pollSeq) return;
      S.pollErrors += 1;
      if (S.pollErrors === 1) toast(err.message || "Не удалось обновить статус.", "error");
      if (S.currentJobId) schedulePoll(Math.min(4000, 900 * S.pollErrors));
    }
  }

  function applyJob(job, { fromPoll = false } = {}) {
    if (!job) return;
    S.currentJob = job;
    const sig = signatureOf(job);
    const changed = sig !== S.signature;
    const busy = jobBusy(job) || autoActive(job);
    if (changed || !fromPoll) {
      S.signature = sig;
      renderAll(job);
    } else {
      updateLiveBits(job);
    }
    if (S.wasBusy && !busy) {
      // A finished or failed run changed the archive card; refresh it quietly.
      loadHistory();
    }
    S.wasBusy = busy;
    if (busy) schedulePoll(850);
    else if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
  }

  async function openJob(jobId) {
    stopPolling();
    S.currentJobId = jobId;
    S.currentJob = null;
    S.signature = "";
    S.wasBusy = false;
    S.pollErrors = 0;
    S.geoResults = []; S.geoSelection = null; S.geoSearchSeq++;
    S.sunInitJobId = null; S.sunAutoTried = false; S.lastSun = null;
    S.verify = null;
    S.hintDraft = null; S.hintBusy = null;
    S.aiDraft = ""; S.aiBusy = false;
    S.aiPendingText = "";
    S.photoView = { zoom: 1, cx: 0.5, cy: 0.5, objects: [], objectsLoading: false, upscaleBusy: false, upscaledUrl: "", upscaledJobId: "" };
    if (el.objectOverlay) el.objectOverlay.classList.add("hidden");
    if (el.objectOverlayToggle) el.objectOverlayToggle.checked = false;
    if (el.photoZoomLabel) el.photoZoomLabel.textContent = "100%";
    if (el.objectSummary) { el.objectSummary.classList.add("hidden"); el.objectSummary.innerHTML = ""; }
    S.exifFilterValue = "";
    exitCropMode(true);
    closeDrawer();
    el.home.classList.add("hidden");
    el.analysis.classList.remove("hidden");
    el.workspace.classList.remove("hidden");
    el.progressPanel.classList.add("hidden");
    el.fatalPanel.classList.add("hidden");
    el.jobTitle.textContent = "Анализ фото";
    el.jobSubtitle.textContent = "";
    el.photoPreview.removeAttribute("src");
    el.photoPreview.classList.remove("loaded");
    el.photoEmpty.classList.remove("hidden");
    el.summaryTop.innerHTML = "";
    el.summaryBottom.innerHTML = "";
    el.ocrContent.innerHTML = "";
    el.internetContent.innerHTML = "";
    el.dataContent.innerHTML = "";
    el.sunResults.innerHTML = "";
    el.verifyContent.innerHTML = "";
    el.aiContent.innerHTML = "";
    if (el.mapSearchInput) el.mapSearchInput.value = "";
    el.mapSearchResults.innerHTML = "";
    el.mapCandidateActions.innerHTML = "";
    if (S.map) {
      S.map.eachLayer((layer) => { if (layer instanceof L.Marker) S.map.removeLayer(layer); });
      S.primaryMarker = null; S.candidateMarker = null;
      S.mapJobId = null;
      S.mapCenteredGps = null;
      S.mapCenteredAuto = null;
    }
    setActiveTab("summary", { skipScroll: true });
    try { history.replaceState(null, "", "#job=" + encodeURIComponent(jobId)); } catch (_) { /* ignore */ }
    window.scrollTo({ top: 0, behavior: "instant" });
    const seq = S.pollSeq;
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
      if (seq !== S.pollSeq) return;
      applyJob(data.job, { fromPoll: false });
    } catch (err) {
      if (seq !== S.pollSeq) return;
      showFatal(err.message || "Проверка не найдена.");
      toast(err.message || "Не удалось открыть проверку.", "error");
    }
  }

  function goHome(updateHash = true) {
    stopPolling();
    S.currentJob = null; S.currentJobId = null; S.signature = ""; S.wasBusy = false;
    S.verify = null;
    S.hintDraft = null; S.hintBusy = null;
    S.aiDraft = ""; S.aiBusy = false;
    S.aiPendingText = "";
    exitCropMode(true);
    el.analysis.classList.add("hidden");
    el.home.classList.remove("hidden");
    if (updateHash) {
      try { history.replaceState(null, "", location.pathname + location.search); } catch (_) { /* ignore */ }
    }
    closeDrawer();
    window.scrollTo({ top: 0, behavior: "instant" });
    loadHistory();
  }

  // ------------------------------------------------------------------ render all

  function renderAll(job) {
    if (!job) return;
    const f = job.file || {};
    const meta = job.metadata;
    el.jobTitle.textContent = f.name || "Фото";
    el.jobSubtitle.textContent = [
      f.format, f.width && f.height ? `${f.width}×${f.height}` : "", humanSize(f.size_bytes),
      "проверка " + formatDateTime(job.created_at),
    ].filter(Boolean).join(" · ");
    el.downloadReportBtn.href = `/api/jobs/${encodeURIComponent(job.id)}/report`;
    el.photoName.textContent = f.name || "photo";
    el.photoFormatChip.textContent = f.format || "";
    el.photoFormatChip.classList.toggle("hidden", !f.format);
    el.photoDetails.textContent = [f.width && f.height ? `${f.width} × ${f.height} px` : "", humanSize(f.size_bytes),
      f.frames && f.frames > 1 ? `${f.frames} кадров (показан первый)` : ""].filter(Boolean).join(" · ");
    if (f.sha256) {
      el.photoHash.textContent = f.sha256.slice(0, 14) + "…";
      el.photoHash.parentElement.title = "SHA-256: " + f.sha256;
    } else {
      el.photoHash.textContent = "—";
    }
    // The preview file is written once when the job is created; keep the URL
    // stable so stage updates do not cause the image to flicker/reload.
    const previewUrl = `/api/jobs/${encodeURIComponent(job.id)}/image/preview`;
    const useUpscale = S.photoView.upscaledJobId === job.id && S.photoView.upscaledUrl;
    const displayUrl = useUpscale ? S.photoView.upscaledUrl : previewUrl;
    if (el.photoPreview.getAttribute("src") !== displayUrl) {
      el.photoEmpty.classList.remove("hidden");
      el.photoPreview.classList.remove("loaded");
      el.photoPreview.onload = () => {
        el.photoEmpty.classList.add("hidden");
        el.photoPreview.classList.add("loaded");
        if (S.map) S.map.invalidateSize();
        renderObjectOverlay();
      };
      el.photoPreview.onerror = () => {
        el.photoEmpty.querySelector("span").textContent = "Превью недоступно";
      };
      el.photoPreview.src = displayUrl;
    }
    renderPhotoViewer(job);
    el.openOriginalBtn.href = `/api/jobs/${encodeURIComponent(job.id)}/image/original`;

    renderProgress(job);
    renderFatal(job);
    if (job.status === "error" && !meta) {
      el.workspace.classList.add("workspace-hidden");
    } else {
      el.workspace.classList.remove("workspace-hidden");
    }

    const ocrLineCount = (job.ocr && job.ocr.lines ? job.ocr.lines.length : 0)
      + ((job.ocr && job.ocr.regions) ? job.ocr.regions.reduce((n, r) => n + (r.lines || []).length, 0) : 0);
    el.ocrCountBadge.textContent = String(ocrLineCount);
    el.ocrCountBadge.classList.toggle("has-value", ocrLineCount > 0);
    const webCount = searchResultsAll(job);
    el.webCountBadge.textContent = webCount > 0 ? String(webCount) : "";
    el.webCountBadge.classList.toggle("has-value", webCount > 0);
    el.webCountBadge.classList.toggle("running-dot", searchRunning(job));

    renderLocationTab(job);
    renderOcrTab(job);
    renderSearchTab(job);
    renderDataTab(job);

    if (job.metadata && S.sunInitJobId !== job.id) {
      S.sunInitJobId = job.id;
      S.sunAutoTried = false;
      S.lastSun = null;
      initSunForm(job);
    }
    renderVerifyTab(job);
    renderAiTab(job);

    if (S.activeTab === "summary") {
      ensureMap();
      syncMap();
    }
    if (S.activeTab === "sun" && !S.sunAutoTried && S.sunInitJobId === job.id) {
      maybeAutoSun();
    }
  }

  function updateLiveBits(job) {
    if (job.progress) {
      el.progressPercent.textContent = `${job.progress.percent || 0}%`;
      el.progressBar.style.width = `${job.progress.percent || 0}%`;
    }
    $$(".search-elapsed").forEach((node) => {
      const t = new Date(node.dataset.start || "").getTime();
      if (Number.isFinite(t)) node.textContent = formatSeconds(Date.now() - t);
    });
  }

  function renderProgress(job) {
    const busy = jobBusy(job);
    if (!busy) {
      el.progressPanel.classList.add("hidden");
      if (S.pollTimer && !busy) { clearTimeout(S.pollTimer); S.pollTimer = null; }
      return;
    }
    el.progressPanel.classList.remove("hidden");
    const stages = (job.progress && job.progress.stages) || [];
    const percent = (job.progress && job.progress.percent) || 0;
    el.progressPercent.textContent = `${percent}%`;
    el.progressBar.style.width = `${percent}%`;
    const current = stages.find((s) => s.status === "running");
    let title = "Идёт анализ…";
    if (job.status === "queued") title = "Проверка в очереди…";
    else if (current) title = current.label + "…";
    else if (searchRunning(job)) title = "Поиск по картинке…";
    el.progressTitle.textContent = title;
    el.progressNote.textContent = (current && current.key === "search") || searchRunning(job)
      ? "Яндекс, Google и Bing опрашиваются параллельно; обычно это занимает 20–60 секунд. Быстрые результаты уже доступны на других вкладках."
      : "Метаданные, OCR и геокодирование выполняются на этом компьютере.";
    el.progressStages.innerHTML = stages.map((s, i) => {
      let mark = String(i + 1);
      if (s.status === "done") mark = icon("check");
      else if (s.status === "error") mark = icon("alert");
      else if (s.status === "skipped") mark = "–";
      else if (s.status === "running") mark = '<span class="spinner spinner-tiny"></span>';
      return `<li class="stage stage-${esc(s.status)}" ${s.status === "running" ? 'aria-current="step"' : ""}>
        <span class="stage-marker">${mark}</span><span class="stage-name">${esc(s.label)}</span></li>`;
    }).join("");
  }

  function showFatal(message) {
    el.fatalPanel.innerHTML = `<div class="fatal-icon">${icon("alert")}</div><div><h3>Не удалось завершить проверку</h3><p>${esc(message)}</p></div><button class="btn btn-light" data-action="go-home" type="button">Новая проверка</button>`;
    el.fatalPanel.classList.remove("hidden");
  }

  function renderFatal(job) {
    if (job.status === "error" && job.error && job.metadata) {
      el.fatalPanel.innerHTML = `<div class="fatal-icon">${icon("alert")}</div><div><h3>Анализ завершился с ошибкой</h3><p>${esc(job.error)}</p></div>`;
      el.fatalPanel.classList.remove("hidden");
    } else if (!(job.status === "error" && !job.metadata)) {
      el.fatalPanel.classList.add("hidden");
    }
  }

  // ------------------------------------------------------------------ summary tab

  function sourceBadge(source) {
    const s = String(source || "");
    if (/GPS-время/i.test(s)) return `<span class="source-pill source-amber">GPS · UTC</span>`;
    if (/EXIF/i.test(s)) return `<span class="source-pill source-green">${esc(s.replace("EXIF ", ""))}</span>`;
    if (/имя файла/i.test(s)) return `<span class="source-pill source-grey">Имя файла</span>`;
    if (/OCR/i.test(s)) return `<span class="source-pill source-orange">OCR</span>`;
    return `<span class="source-pill source-grey">${esc(s || "Источник")}</span>`;
  }

  function renderSummary(job) {
    const meta = job.metadata;
    if (!meta) {
      if (job.status === "error") {
        el.summaryTop.innerHTML = "";
        el.summaryBottom.innerHTML = "";
      } else {
        el.summaryTop.innerHTML = `
          <div class="verdict-grid">
            <article class="verdict-card skeleton-card"><div class="skeleton-line w35"></div><div class="skeleton-line w80 tall"></div><div class="skeleton-line w60"></div></article>
            <article class="verdict-card skeleton-card"><div class="skeleton-line w35"></div><div class="skeleton-line w80 tall"></div><div class="skeleton-line w60"></div></article>
          </div>`;
        el.summaryBottom.innerHTML = "";
      }
      return;
    }
    const gps = meta.gps;
    const address = job.geo && job.geo.address;
    const taken = meta.taken_at;
    const warnings = meta.warnings || [];

    let placeHtml;
    if (gps) {
      const placeTitle = address && address.label ? address.label : coords(gps.lat, gps.lon, 5);
      const placeDetail = address && address.display_name ? address.display_name : "";
      const geoError = job.geo && job.geo.status === "error"
        ? `<p class="inline-warning">${icon("alert")}${esc(job.geo.error || "Адрес по координатам не получен.")}</p>` : "";
      placeHtml = `
        <article class="verdict-card verdict-place has-fact">
          <div class="verdict-kicker"><span class="verdict-icon">${icon("pin")}</span><span>МЕСТО</span><span class="spacer"></span><span class="source-pill source-green">EXIF GPS</span></div>
          <h3 class="verdict-title">${esc(placeTitle)}</h3>
          ${placeDetail ? `<p class="verdict-detail">${esc(placeDetail)}</p>` : ""}
          <div class="coord-row"><code>${esc(coords(gps.lat, gps.lon))}</code>
            <button class="mini-btn" data-action="copy-coords" type="button">${icon("copy")}<span>Копировать</span></button></div>
          ${geoError}
          <div class="verdict-actions">
            <a class="btn btn-small btn-primary" href="${osmUrl(gps.lat, gps.lon)}" target="_blank" rel="noopener">${icon("map")}OpenStreetMap</a>
            <a class="btn btn-small btn-light" href="${yandexMapUrl(gps.lat, gps.lon)}" target="_blank" rel="noopener">Яндекс.Карты${icon("external")}</a>
          </div>
        </article>`;
    } else {
      const hasReverseMaybe = webCount(job) > 0;
      placeHtml = `
        <article class="verdict-card verdict-place is-empty">
          <div class="verdict-kicker"><span class="verdict-icon">${icon("pin")}</span><span>МЕСТО</span><span class="spacer"></span><span class="source-pill source-grey">GPS не найден</span></div>
          <h3 class="verdict-title">Координат в файле нет</h3>
          <p class="verdict-detail">${hasReverseMaybe ? "В файле нет GPS, но в интернете есть совпадения. Проверьте первоисточник и подпись к фото." : "Место можно установить по вывескам, адресам, обратному поиску и деталям кадра."}</p>
          <div class="verdict-actions">
            <button class="btn btn-small btn-primary" data-action="go-tab" data-tab="text" type="button">${icon("search")}Текст на фото</button>
            <button class="btn btn-small btn-light" data-action="go-tab" data-tab="internet" type="button">Интернет-поиск</button>
          </div>
        </article>`;
    }

    let timeHtml;
    if (taken) {
      const dateText = formatDateRu(taken.date);
      const d = parseDateOnly(taken.date);
      const weekday = d ? d.toLocaleDateString("ru-RU", { weekday: "long" }) : "";
      const tzBits = [];
      if (taken.timezone) tzBits.push(taken.timezone);
      if (taken.offset) tzBits.push(offsetLabel(taken.offset));
      const tzLine = tzBits.length ? tzBits.map(esc).join(" · ") : "часовой пояс неизвестен";
      timeHtml = `
        <article class="verdict-card verdict-time has-fact">
          <div class="verdict-kicker"><span class="verdict-icon">${icon("clock")}</span><span>ДАТА СЪЁМКИ</span><span class="spacer"></span>${sourceBadge(taken.source)}</div>
          <p class="weekday">${esc(weekday)}</p>
          <h3 class="verdict-title date-title">${esc(dateText)}</h3>
          <div class="time-line"><span class="time-big">${esc(taken.time || "—")}</span>
            <span class="time-meta"><span>${tzLine}</span>${taken.timezone_inferred ? '<span class="tiny-note">пояс определён по координатам</span>' : ""}</span></div>
          ${taken.utc ? `<div class="utc-line">UTC: <code>${esc(String(taken.utc).replace("T", " ").replace("Z", ""))}</code></div>` : ""}
          <p class="verdict-foot">${taken.timezone_inferred ? "В EXIF не было часового пояса — он вычислен по GPS-координатам." : "Источник: " + esc(taken.source)}</p>
        </article>`;
    } else {
      let hint = "";
      const fnHint = (meta.date_hints || [])[0];
      if (fnHint) hint = `В имени файла встречается дата ${esc(formatDateShort(fnHint.date))} — это лишь подсказка.`;
      else if (meta.dates && meta.dates.length) hint = "Есть только дата изменения файла — она не равна дате съёмки.";
      timeHtml = `
        <article class="verdict-card verdict-time is-empty">
          <div class="verdict-kicker"><span class="verdict-icon">${icon("clock")}</span><span>ДАТА СЪЁМКИ</span><span class="spacer"></span><span class="source-pill source-grey">Нет в EXIF</span></div>
          <h3 class="verdict-title">Дата не сохранилась</h3>
          <p class="verdict-detail">В файле нет DateTimeOriginal. ${hint || "Посмотрите OCR, имя файла и даты публикаций в интернете — но это косвенные признаки."}</p>
          <div class="verdict-actions"><button class="btn btn-small btn-light" data-action="go-tab" data-tab="data" type="button">${icon("file")}Все даты из файла</button></div>
        </article>`;
    }

    const warningHtml = warnings.length ? `
      <div class="warning-strip">
        <span class="warning-strip-icon">${icon("alert")}</span>
        <div><strong>На что обратить внимание</strong><ul>${warnings.slice(0, 3).map((w) => `<li>${esc(w)}</li>`).join("")}</ul>${warnings.length > 3 ? `<button class="link-btn" data-action="go-tab" data-tab="data" type="button">Ещё ${warnings.length - 3} замечания — в разделе «Данные»</button>` : ""}</div>
      </div>` : "";

    el.summaryTop.innerHTML = `<div class="verdict-grid">${placeHtml}${timeHtml}</div>${warningHtml}`;

    // --- camera mini card
    const cam = meta.camera || {};
    const cameraName = [cam.make, cam.model].filter(Boolean).join(" ").trim();
    const settings = meta.settings || {};
    const settingBits = [settings.aperture, settings.shutter, settings.iso ? "ISO " + settings.iso : "",
      settings.focal_mm != null ? (String(settings.focal_mm).replace(".", ",") + " мм") : "",
      settings.focal_35_mm ? ("≈ " + settings.focal_35_mm + " мм в 35-мм экв.") : ""].filter(Boolean);
    const cameraCard = `
      <article class="card insight-card">
        <div class="card-head compact"><div><span class="kicker">ИЗ ФАЙЛА</span><h3>Камера и параметры</h3></div>${icon("camera", "icon card-watermark")}</div>
        ${cameraName ? `<p class="camera-name">${esc(cameraName)}</p>` : `<p class="muted">Модель камеры не указана.</p>`}
        ${settingBits.length ? `<div class="chips">${settingBits.map((x) => `<span class="chip">${esc(x)}</span>`).join("")}</div>` : ""}
        <dl class="kv-list compact-list">
          ${cam.lens ? `<div><dt>Объектив</dt><dd>${esc(cam.lens)}</dd></div>` : ""}
          <div><dt>EXIF-полей</dt><dd>${Number(meta.exif_count) || 0}</dd></div>
          ${cam.software ? `<div><dt>Обработка</dt><dd>${esc(cam.software)}</dd></div>` : ""}
          ${meta.file_times && meta.file_times.created ? `<div><dt>Файл создан</dt><dd>${esc(formatDateTime(meta.file_times.created))}</dd></div>` : ""}
        </dl>
      </article>`;

    // --- OCR mini card
    const ocr = job.ocr || {};
    const ocrLines = (ocr.lines || []).filter((l) => l.text);
    let ocrCardBody;
    if (ocr.status === "error") {
      ocrCardBody = `<p class="muted">${esc(ocr.error || "OCR недоступен.")}</p>`;
    } else if (ocr.status === "pending" || ocr.status === "running" || !ocr.status) {
      ocrCardBody = `<p class="muted">Распознаём надписи на фото…</p>`;
    } else if (!ocrLines.length) {
      ocrCardBody = `<p class="muted">Текст на фото не распознан. Мелкие вывески можно выделить вручную на вкладке «Текст».</p>`;
    } else {
      ocrCardBody = `<div class="quote-list">${ocrLines.slice(0, 3).map((l) =>
        `<div class="quote-row"><span class="quote-mark">“</span><span>${esc(l.text)}</span></div>`).join("")}</div>
        <p class="tiny-note">${ocrLines.length} ${pluralLines(ocrLines.length)} · Tesseract · ${esc(ocr.lang || "")}</p>`;
    }
    const ocrCard = `
      <article class="card insight-card">
        <div class="card-head compact"><div><span class="kicker">ЛОКАЛЬНЫЙ OCR</span><h3>Текст на фото</h3></div>${icon("image", "icon card-watermark")}</div>
        ${ocrCardBody}
        <button class="text-link card-link" data-action="go-tab" data-tab="text" type="button">Открыть текст${ocrLines.length ? ` · ${ocrLines.length}` : ""}${icon("arrow-right")}</button>
      </article>`;

    // --- Internet mini card
    const rev = job.reverse || {};
    const revStatus = reverseStatus(job);
    let webCardBody;
    if (revStatus === "done") {
      const n = (rev.results || []).length;
      const tags = rev.tags || [];
      const top = (rev.results || [])[0];
      webCardBody = `<p class="camera-name">${n ? `Ссылок из выдачи: ${n}` : "Совпадений не найдено"}</p>
        ${top ? `<p class="web-mini-title">${esc(top.title || top.domain)}</p><p class="tiny-note">${esc(top.domain)}${top.published ? " · " + esc(top.published) : ""}</p>` : ""}
        ${tags.length ? `<div class="chips">${tags.slice(0, 3).map((t) => `<span class="chip chip-orange">${esc(t)}</span>`).join("")}</div>` : ""}`;
    } else if (revStatus === "running" || revStatus === "pending") {
      webCardBody = `<p class="muted"><span class="spinner spinner-tiny"></span> Яндекс.Картинки обрабатывают запрос…</p><p class="tiny-note">Обычно 60–120 секунд. Результаты появятся автоматически.</p>`;
    } else if (revStatus === "not_started") {
      webCardBody = `<p class="muted">Обратный поиск выключен. Включите его, чтобы найти страницы с этим или похожим снимком.</p>`;
    } else {
      webCardBody = `<p class="muted">${esc(rev.error || "Обратный поиск не удался.")}</p>`;
    }
    const webAction = revStatus === "not_started" || ["error", "captcha", "failed", "timeout", "missing_node", "missing_edge"].includes(revStatus)
      ? `<button class="btn btn-small btn-primary" data-action="go-tab" data-tab="internet" type="button">${icon("globe")}${revStatus === "not_started" ? "Открыть веб-поиск" : "Повторить поиск"}</button>`
      : `<button class="text-link card-link" data-action="go-tab" data-tab="internet" type="button">${revStatus === "done" ? "Все совпадения" : "Подробнее"}${icon("arrow-right")}</button>`;
    const webCard = `
      <article class="card insight-card insight-wide">
        <div class="card-head compact"><div><span class="kicker">ИНТЕРНЕТ</span><h3>Обратный поиск и подписи</h3></div>${icon("globe", "icon card-watermark")}</div>
        <div class="web-mini-row"><div>${webCardBody}</div><div class="web-mini-action">${webAction}</div></div>
      </article>`;

    // --- other dates trail
    const extras = collectDateExtras(job);
    const trail = extras.length ? `
      <article class="card trail-card">
        <div class="card-head compact"><div><span class="kicker">ДОПОЛНИТЕЛЬНЫЕ ДАТЫ</span><h3>Это не дата съёмки, а другие следы</h3></div>${icon("calendar", "icon card-watermark")}</div>
        <div class="trail-list">${extras.slice(0, 6).map((x) =>
          `<div class="trail-item"><span class="trail-source">${esc(x.source)}</span><span class="trail-value">${esc(x.value)}</span><span class="trail-note">${esc(x.note || "")}</span></div>`).join("")}</div>
      </article>` : "";

    el.summaryBottom.innerHTML = `
      <div class="insight-grid">${cameraCard}${ocrCard}${webCard}</div>
      ${trail}`;
  }

  function pluralLines(n) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return "строка";
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return "строки";
    return "строк";
  }

  function collectDateExtras(job) {
    const meta = job.metadata || {};
    const taken = meta.taken_at || {};
    const out = [];
    const add = (source, value, note = "") => {
      if (!value) return;
      if (taken.date && String(value).includes(taken.date) && /EXIF/.test(source)) return;
      if (out.some((x) => x.source === source && x.value === value)) return;
      out.push({ source, value, note });
    };
    for (const d of meta.dates || []) {
      if (d === taken || (d.source === taken.source && d.date === taken.date && d.time === taken.time)) continue;
      if (d.source === "Имя файла") continue;
      add(d.source || "EXIF", `${formatDateShort(d.date)}${d.time ? " " + String(d.time).slice(0, 5) : ""}`,
        d.kind === "modified" ? "дата изменения файла" : d.kind === "gps_utc" ? "время в UTC" : "");
    }
    for (const h of meta.date_hints || []) add("Имя файла", formatDateShort(h.date) + (h.time ? " " + String(h.time).slice(0, 5) : ""), "подсказка из названия");
    for (const m of (job.ocr && job.ocr.dates) || []) {
      if (m.kind === "date") add("Текст на фото", formatDateShort(m.normalized || m.raw), "OCR · не дата съёмки");
    }
    for (const engine of SEARCH_ENGINES) {
      for (const r of engineState(job, engine).results || []) {
        for (const dt of r.dates || []) add(r.domain ? "Страница в сети · " + r.domain : "Страница в сети", dt, "дата публикации или упоминание");
      }
    }
    return out;
  }

  // ------------------------------------------------------------------ new location summary

  function candidateAddressLine(c) {
    const a = (c && c.address) || {};
    return [a.country, a.region, a.district, a.city, a.street, a.house].filter(Boolean).join(", ");
  }

  function precisionLabel(p) {
    return { gps: "координаты EXIF", house: "дом", street: "улица", city: "город",
      region: "регион", country: "страна", exact: "точка" }[p] || "место";
  }

  function locationTitle(c) {
    const a = (c && c.address) || {};
    return [a.street, a.house].filter(Boolean).join(", ") || a.city || a.region || a.country || "Координаты";
  }

  function locationSubtitle(c) {
    const a = (c && c.address) || {};
    if (a.street || a.house) return [a.city, a.region, a.country].filter(Boolean).join(" · ");
    if (a.city && a.region && a.city !== a.region) return [a.region, a.country].filter(Boolean).join(" · ");
    return [a.country, c && c.display_name].filter(Boolean).join(" · ");
  }

  function candidateToSelection(c, autoLocation = false) {
    const a = (c && c.address) || {};
    return {
      id: c.id || `loc:${c.lat},${c.lon}`, name: locationTitle(c), display_name: candidateAddressLine(c),
      lat: c.lat, lon: c.lon, type_label: precisionLabel(c.precision), address: a,
      autoLocation: autoLocation, locationPrecision: c.precision || "",
    };
  }

  const HINT_KEYS = ["answer", "country", "region", "city", "street", "house", "clue"];

  function hintDraftFor(job) {
    const h = job.hints || {};
    if (S.hintDraft && S.hintDraft.jobId === job.id) return S.hintDraft;
    const draft = { jobId: job.id };
    HINT_KEYS.forEach((k) => { draft[k] = h[k] || ""; });
    return draft;
  }

  function hintSummaryText(hints) {
    const h = hints || {};
    const labels = { answer: "ответ", country: "страна", region: "регион", city: "город",
      street: "улица", house: "дом", clue: "ориентир" };
    return HINT_KEYS.filter((k) => (h[k] || "").trim())
      .map((k) => `${labels[k]} «${h[k].trim()}»`).join(" · ");
  }

  function hintsCardHtml(job, loc, hints, draft, rejected) {
    const busy = S.hintBusy;
    const feedback = job.feedback || {};
    const confirmed = feedback.user_confirmed;
    const active = hintSummaryText(hints);
    const st = busy === "hints" ? `<span class="spinner spinner-tiny"></span> Применяем подсказки и ищем варианты…`
      : busy === "reject" ? `<span class="spinner spinner-tiny"></span> Исключаем версию и запускаем ИИ-поиск…`
      : busy === "more" ? `<span class="spinner spinner-tiny"></span> Ищем ещё варианты с ИИ, OSM и панорамами…`
      : busy === "pano" || busy === "pano-scan" ? `<span class="spinner spinner-tiny"></span> Сверяем с Яндекс.Панорамами и ИИ…`
      : busy === "reset" ? `<span class="spinner spinner-tiny"></span> Пересчитываем без подсказок…`
      : "";
    const disabled = busy ? " disabled" : "";
    const searchMsg = feedback.search_message || "";
    const round = Number(feedback.search_round) || 0;
    const canSearchMore = !confirmed && !busy;
    const field = (key, label, placeholder, extraClass = "", small = "") => `<label class="vfield ${extraClass}"><span>${esc(label)}${small ? ` <small>${esc(small)}</small>` : ""}</span><input data-hint="${key}" id="hint-${key}" type="text" maxlength="300" autocomplete="off" placeholder="${esc(placeholder)}" value="${esc(draft[key] || "")}"${disabled}></label>`;
    return `<section class="card hints-card" id="hintsCard">
      <div class="card-head compact">
        <div><span class="kicker">ПОДСКАЗКИ И ОБРАТНАЯ СВЯЗЬ</span><h3>Я знаю место — помочь приложению</h3></div>
        <span class="badge">${confirmed ? "версия подтверждена" : active ? "подсказки активны" : rejected.length ? "есть исключённые" : "необязательно"}</span>
      </div>
      <p class="vf-card-desc">Если вы знаете город, область, адрес или ориентир — укажите здесь. Приложение отфильтрует неподходящие версии и заново поищет по OCR, Яндекс.Картам и OpenStreetMap. Кнопка «Ответ неверный» исключает версию и тоже запускает новый поиск.</p>
      <form id="hintsForm" class="hints-form" autocomplete="off">
        ${field("answer", "Точный ответ", "например: ул. Ленина, 1, Примерск — или 55.7500, 37.6200", "hint-answer", "адрес, место или координаты")}
        <div class="hint-grid">
          ${field("country", "Страна", "напр., Россия")}
          ${field("region", "Регион / область", "напр., Ленинградская область")}
          ${field("city", "Город / посёлок", "напр., Примерск")}
          ${field("street", "Улица", "напр., Ленина")}
          ${field("house", "Дом", "напр., 13")}
          ${field("clue", "Ориентир / что ещё известно", "бар у дороги, церковь, номер дома…", "hint-clue")}
        </div>
        <div class="hints-actions">
          <button class="btn btn-primary btn-small" type="submit"${disabled}>${icon("check")}Применить подсказки</button>
          <button class="btn btn-light btn-small" type="button" data-action="search-more"${canSearchMore ? "" : " disabled"}>${icon("compass")}Искать ещё варианты</button>
          <button class="btn btn-light btn-small" type="button" data-action="hints-reset"${disabled}>${icon("refresh")}Сбросить всё</button>
          ${rejected.length ? `<button class="btn btn-ghost btn-small" type="button" data-action="reset-rejections"${disabled}>${icon("refresh")}Вернуть исключённые (${rejected.length})</button>` : ""}
          <span class="tiny-note hints-status" id="hintsStatus" role="status">${st}</span>
        </div>
      </form>
      ${loc.hint_error ? `<div class="hints-error">${icon("alert")}<span>${esc(loc.hint_error)}</span></div>` : ""}
      ${searchMsg ? `<div class="ai-search-status${feedback.search_status === "confirmed" ? " confirmed" : ""}">${icon(feedback.search_status === "confirmed" ? "check" : "compass")}<div><strong>${feedback.search_status === "confirmed" ? "Поиск остановлен" : "Поиск вариантов" + (round ? " · раунд " + round : "")}</strong><p>${esc(searchMsg)}</p></div></div>` : ""}
      ${active ? `<div class="hints-active">${icon("check")}<span>Учтено: ${esc(active)}</span></div>` : ""}
      ${rejected.length ? `<p class="tiny-note hints-rejected">${icon("x")}Исключено вами версий: ${rejected.length}. Их можно вернуть кнопкой «Вернуть исключённые».</p>` : ""}
    </section>`;
  }

  function panoScanHtml(job, cand) {
    let pc = ((job.pano_checks || {})[candidateKeySimple(cand)] || {});
    if (!pc || !Array.isArray(pc.scan)) {
      // Coordinate keys are stored at 5 decimals. If a legacy location or a
      // tiny floating point difference missed the direct key, pick a check
      // attached to this job whose lat/lon is within ~25 m of the candidate.
      const checks = job.pano_checks || {};
      // Only use another check when the candidate has no direct key. The
      // latitude of a city-level check can be hundreds of km away, which is
      // still the correct check for this job; never use it for a different
      // candidate that has its own direct key.
      // Use the newest scan-check record only when this job's direct key
      // is missing. It is still the same job/verification; this covers
      // legacy jobs created before coordinate-key checks existed.
      let best = null, bestStamp = "";
      Object.keys(checks).forEach((k) => {
        const rec = checks[k] || {};
        if (!Array.isArray(rec.scan)) return;
        const stamp = String(rec.checked_at || "");
        if (!best || stamp >= bestStamp) { best = rec; bestStamp = stamp; }
      });
      if (best) pc = best;
    }
    const scan = Array.isArray(pc.scan) ? pc.scan.filter((x) => x && x.pano_key) : [];
    if (!scan.length) return "";
    const rows = scan.map((x) => {
      const score = x.score != null ? `${Math.round(Number(x.score))}%` : "—";
      const cls = x.quality === "strong" || x.quality === "plausible" ? "good" : x.quality === "mismatch" ? "warn" : "info";
      const label = x.quality === "strong" ? "совпадает" : x.quality === "plausible" ? "похоже" : x.quality === "mismatch" ? "не совпало" : "неясно";
      return `<li class="pano-scan-row pano-${cls}"><a href="/api/jobs/${encodeURIComponent(job.id)}/panorama/${encodeURIComponent(x.pano_key)}/image" target="_blank" rel="noopener"><img src="/api/jobs/${encodeURIComponent(job.id)}/panorama/${encodeURIComponent(x.pano_key)}/image" alt="" loading="lazy"></a><div><strong>${esc(x.name || "Панорама")}</strong> <span class="pano-scan-score">${score} · ${esc(label)}</span><p class="tiny-note">${esc(x.summary || x.error || "")}</p><p class="tiny-note">${x.distance_m != null ? `${Math.round(Number(x.distance_m))} м от точки` : ""}${x.captured_at ? " · " + esc(String(x.captured_at).slice(0, 10)) : ""}</p></div></li>`;
    }).join("");
    const nh = pc.night_height || (job.night_height_check && job.night_height_check.evidence) || {};
    let heightHtml = "";
    if (nh.checked) {
      const ev = (nh.evidence || []).map((x) => esc(x)).join(" · ");
      heightHtml = `<div class="pano-height-note">${icon("camera")}<span><b>Проверка вида с высоты (OSM):</b> ${ev}${nh.playground_count ? ` · детских площадок рядом: ${Number(nh.playground_count)}` : ""}. Это вспомогательная улика, не доказательство места съёмки.</span></div>`;
    }
    return `<div class="pano-scan"><span class="kicker">ОКРЕСТНЫЕ ПАНОРАМЫ · ${scan.length}</span><div class="pano-scan-list">${rows}</div>${heightHtml}<p class="tiny-note">Проверены разные ближайшие панорамы (не только одна). Лучшее ИИ-совпадение поднято в карточку; это гипотеза, не доказательство.</p></div>`;
  }
  function candidateKeySimple(c) {
    if (!c || c.lat == null || c.lon == null) return "";
    // Must match Python int(x*100000), do not use Math.round.
    // Python int(float*100000) truncates; JS float multiplication can round
    // the border value down (60.358439 * 100000 = 6035843.899…): add an epsilon.
    const latKey = Math.floor(Math.round(Number(c.lat) * 1e9) / 1e4);
    const lonKey = Math.floor(Math.round(Number(c.lon) * 1e9) / 1e4);
    return `${latKey},${lonKey}`;
  }

  function panoBlockHtml(job, cand) {
    if (!cand || !cand.pano_id) return "";
    const pano = (job.panoramas || {})[cand.pano_id];
    if (!pano) return "";
    const match = cand.pano_match || pano.ai_match || null;
    const score = match && Number.isFinite(Number(match.score)) ? Number(match.score) : null;
    const verdictClass = match ? (match.same_place === true || (score != null && score >= 60) ? "good" : "warn") : "info";
    const verdictText = !match
      ? (pano.ai_error ? `ИИ-сверка не выполнена: ${esc(pano.ai_error)}` : "Панорама загружена. ИИ-сверка ещё не выполнялась — нажмите «Сверить с панорамой».")
      : (match.same_place === true
          ? `ИИ считает, что место совпадает: ${score != null ? score + "%" : ""}`
          : `ИИ не уверен в совпадении: ${score != null ? score + "%" : "нет оценки"}`);
    const imageUrl = `/api/jobs/${encodeURIComponent(job.id)}/panorama/${encodeURIComponent(cand.pano_id)}/image`;
    const page = safeExternalUrl(pano.page_url || "");
    return `<div class="pano-box">
      <div class="pano-head">
        <div><span class="kicker">ЯНДЕКС.ПАНОРАМЫ · СВЕРКА</span><h3>${esc(pano.name || "Уличная панорама")}</h3>
          <p class="tiny-note">Ближайшая панорама Яндекс.Карт — ${Number(pano.distance_m || 0).toLocaleString("ru-RU", { maximumFractionDigits: 0 })} м от точки${pano.captured_at ? " · снята " + esc(String(pano.captured_at).slice(0, 10)) : ""}.</p></div>
        <span class="pano-verdict pano-${verdictClass}">${match ? esc(verdictText) : "панорама загружена"}</span>
      </div>
      <div class="pano-body">
        <a class="pano-image" href="${imageUrl}" target="_blank" rel="noopener"><img src="${imageUrl}" alt="Яндекс.Панорама рядом с ${esc(cand.display_name || cand.address?.city || "точкой")}" loading="lazy"></a>
        <div class="pano-side">
          ${match ? `<div class="pano-ai">
            <strong>${esc(match.summary || verdictText)}</strong>
            ${(match.matches || []).length ? `<p class="tiny-note"><b>Совпало:</b> ${esc((match.matches || []).join("; "))}</p>` : ""}
            ${(match.differences || []).length ? `<p class="tiny-note"><b>Не совпало:</b> ${esc((match.differences || []).join("; "))}</p>` : ""}
            <p class="tiny-note">Оценка ИИ — вспомогательная гипотеза, а не доказательство. Сравните панораму и фото сами.</p>
          </div>` : `<p class="tiny-note">${esc(verdictText)}</p>`}
          ${page && page !== "#" ? `<a class="btn btn-light btn-small" href="${esc(page)}" target="_blank" rel="noopener">${icon("external")}Открыть в Яндекс.Картах</a>` : ""}
          <p class="tiny-note">Панорама: «${esc(pano.panorama_id || "")}» · сохранена локально в папке проверки.</p>
        </div>
      </div>
    </div>`;
  }

  function renderLocationTab(job) {
    const meta = job.metadata;
    const loc = job.location || {};
    const primary = loc.primary || null;
    const hints = job.hints || {};
    const feedbackState = job.feedback || {};
    const rejected = Array.isArray(feedbackState.rejected) ? feedbackState.rejected : [];
    const userConfirmed = feedbackState.user_confirmed || null;
    const hintDraft = hintDraftFor(job);
    if (!meta && !primary) {
      el.summaryTop.innerHTML = `
        <article class="loc-card loc-empty skeleton-card">
          <div class="skeleton-line w35"></div><div class="skeleton-line w70 tall"></div>
          <div class="skeleton-line w55"></div><div class="address-fields">${[1, 2, 3, 4, 5].map(() =>
            '<div class="address-field skeleton-field"></div>').join("")}</div>
        </article>`;
      el.summaryBottom.innerHTML = "";
      return;
    }
    const taken = meta && meta.taken_at;
    const a = (primary && primary.address) || {};
    let mainHtml = "";

    if (primary) {
      const isGps = !!primary.is_gps;
      const isUserAnswer = !!primary.is_user_answer;
      const isConfirmed = !!(userConfirmed && Math.abs(Number(primary.lat) - Number(userConfirmed.lat)) < 0.00002
        && Math.abs(Number(primary.lon) - Number(userConfirmed.lon)) < 0.00002);
      const fields = [
        ["Страна", a.country], ["Регион / область", a.region], ["Город", a.city],
        ["Улица", a.street], ["Дом", a.house],
      ];
      const pIndex = Math.max(0, (loc.candidates || []).findIndex((c) => c.id === primary.id));
      const gpsPoint = meta && meta.gps;
      const lat = primary.lat, lon = primary.lon;
      const confChip = primary.confidence_label || "";
      const badge = isConfirmed
        ? `<span class="source-pill source-verified">${icon("check")} Подтверждено вами</span>`
        : isGps
        ? `<span class="source-pill source-green">${icon("pin")} EXIF GPS</span>`
        : isUserAnswer
          ? `<span class="source-pill source-user">${icon("check")} Ваш ответ</span>`
          : `<span class="source-pill source-amber">${icon("info")} Кандидат</span>`;
      const fullAddress = candidateAddressLine(primary);
      const evidence = (primary.evidence || []).filter(Boolean).slice(0, 3);
      const hintNote = (hints && (hints.city || hints.region || hints.country || hints.clue) && primary.hint_matched)
        ? " Версия найдена с учётом вашей подсказки." : "";
      const caveatText = isConfirmed
        ? "Вы подтвердили эту версию — поиск остановлен. Это ваша оценка; при желании подтверждение можно снять."
        : isUserAnswer
        ? "Это ваш ответ: координаты подставлены по нему, а не выведены приложением. Сверьте точку на карте и по панораме."
        : `Это кандидат по открытым данным, а не подтверждённое место.${hintNote} Проверьте источник и альтернативы ниже${lat && lon ? " — точку можно открыть на карте" : ""}.`;
      const confLine = confChip && !isConfirmed && !isGps && !isUserAnswer
        ? `<div class="loc-confidence-line"><span class="confidence-chip confidence-${esc(primary.confidence_level || "lookup")}">${esc(confChip)}</span>${primary.confidence_note ? `<span class="tiny-note">${esc(primary.confidence_note)}</span>` : ""}</div>` : "";
      mainHtml = `
        <section class="loc-card ${isGps || isConfirmed ? "loc-verified" : "loc-candidate"}${isConfirmed ? " loc-user-confirmed" : ""}">
          <div class="loc-head">
            <div class="loc-heading-wrap">
              <span class="kicker">ГДЕ СДЕЛАНО ФОТО</span>
              <h2 class="loc-heading">${esc(locationTitle(primary))}</h2>
              <p class="loc-sub">${esc(locationSubtitle(primary))}</p>
            </div>
            <div class="loc-head-right">
              ${badge}
              ${confChip ? `<span class="badge confidence-badge confidence-${esc(primary.confidence_level || "lookup")}">${esc(confChip)}</span>` : ""}
              <span class="badge">${esc(precisionLabel(primary.precision))}</span>
            </div>
          </div>
          <div class="address-fields">
            ${fields.map(([label, value]) => `<div class="address-field${value ? "" : " empty"}"><span>${esc(label)}</span><strong>${esc(value || "—")}</strong></div>`).join("")}
          </div>
          ${!isGps ? `<p class="loc-caveat${isConfirmed ? " loc-caveat-ok" : ""}">${icon(isConfirmed ? "check" : "alert")}${esc(caveatText)}</p>` : ""}
          ${confLine}
          <div class="loc-foot">
            <ul class="loc-evidence">${evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>
            <div class="loc-actions">
              <button class="btn btn-small btn-primary" data-action="copy-address" type="button">${icon("copy")}Копировать адрес</button>
              ${lat && lon ? `<button class="btn btn-small btn-light" data-action="focus-location" data-index="${pIndex}" type="button">${icon("map")}Показать на карте</button>` : ""}
              ${lat && lon ? `<a class="btn btn-small btn-light" href="${osmUrl(lat, lon)}" target="_blank" rel="noopener">OSM${icon("external")}</a>` : ""}
              ${lat && lon ? `<a class="btn btn-small btn-light" href="${yandexMapUrl(lat, lon)}" target="_blank" rel="noopener">Яндекс.Карты${icon("external")}</a>` : ""}
              ${lat && lon ? `<button class="btn btn-small btn-light" data-action="check-panorama" data-index="${pIndex}" data-id="${esc(primary.id || "")}" data-lat="${esc(lat || "")}" data-lon="${esc(lon || "")}" data-label="${esc(fullAddress || locationTitle(primary))}" type="button">${icon("compass")}Сверить с панорамой</button>` : ""}
              ${lat && lon ? `<button class="btn btn-small btn-light" data-action="scan-panoramas" data-index="${pIndex}" data-id="${esc(primary.id || "")}" data-lat="${esc(lat || "")}" data-lon="${esc(lon || "")}" data-label="${esc(fullAddress || locationTitle(primary))}" type="button">${icon("search")}Проверить окрестные панорамы</button>` : ""}
              ${!isConfirmed ? `<button class="btn btn-small btn-confirm" data-action="confirm-candidate" data-index="${pIndex}" data-id="${esc(primary.id || "")}" data-lat="${esc(lat || "")}" data-lon="${esc(lon || "")}" data-label="${esc(fullAddress || locationTitle(primary))}" type="button">${icon("check")}Ответ верный</button>` : `<button class="btn btn-small btn-light" data-action="unconfirm-candidate" type="button">${icon("refresh")}Снять подтверждение</button>`}
              ${!isGps ? `<button class="btn btn-small btn-reject" data-action="reject-candidate" data-index="${pIndex}" data-id="${esc(primary.id || "")}" data-lat="${esc(lat || "")}" data-lon="${esc(lon || "")}" data-label="${esc(fullAddress || locationTitle(primary))}" data-user-answer="${isUserAnswer ? "1" : "0"}" type="button">${icon("alert")}Ответ неверный</button>` : ""}
            </div>
          </div>
          ${fullAddress ? `<p class="loc-fulladdress">${esc(fullAddress)}</p>` : ""}
          ${panoBlockHtml(job, primary)}
          ${panoScanHtml(job, primary)}
        </section>`;
    } else {
      const pending = loc.status === "pending" || jobBusy(job);
      const err = loc.error ? `<p class="loc-empty-error">${esc(loc.error)}</p>` : "";
      const allRejected = !pending && !err && rejected.length > 0;
      mainHtml = `
        <section class="loc-card loc-empty">
          <div class="loc-head">
            <div class="loc-heading-wrap"><span class="kicker">ГДЕ СДЕЛАНО ФОТО</span>
              <h2 class="loc-heading">${pending ? "Определяем адрес…" : allRejected ? "Все известные версии исключены" : "Место пока не определено"}</h2>
              <p class="loc-sub">${pending ? "Собираем подсказки из OCR, поиска и координат." : allRejected ? "Укажите город, область или ориентир в подсказках ниже — приложение выполнит новый поиск." : "Недостаточно надёжных признаков для адреса. Укажите город/область в подсказках ниже или попробуйте распознать текст и запустить поиск по картинке."}</p>
            </div>
            ${pending ? '<span class="spinner"></span>' : ""}
          </div>
          ${err}
          ${loc.message && !pending ? `<p class="loc-empty-error">${esc(loc.message)}</p>` : ""}
          ${!pending ? `<div class="loc-actions">
            <button class="btn btn-small btn-primary" data-action="go-tab" data-tab="internet" type="button">${icon("globe")}Запустить поиск</button>
            <button class="btn btn-small btn-light" data-action="go-tab" data-tab="text" type="button">${icon("image")}Выделить текст на фото</button>
          </div>` : ""}
        </section>`;
    }

    const candidates = Array.isArray(loc.candidates) ? loc.candidates : [];
    const others = candidates.map((c, i) => ({ c, i })).filter(({ c }) => !primary || c.id !== primary.id);
    let altsHtml = "";
    if (others.length) {
      altsHtml = `<section class="loc-alts">
        <div class="loc-alts-head"><span class="kicker">АЛЬТЕРНАТИВНЫЕ ВЕРСИИ</span><span class="tiny-note">${others.length} ${others.length === 1 ? "кандидат" : "кандидата"} · нажмите, чтобы проверить на карте</span></div>
        <div class="loc-alts-list">${others.slice(0, 5).map(({ c, i }) => {
          const addr = c.address || {};
          return `<div class="loc-alt-wrap">
            <button class="loc-alt" data-action="focus-location" data-index="${i}" type="button">
              <span class="loc-alt-icon">${icon("pin")}</span>
              <span class="loc-alt-copy"><strong>${esc(locationTitle(c))}</strong><small>${esc([addr.city, addr.region].filter(Boolean).join(" · ") || locationSubtitle(c))}</small><em>${esc((c.evidence || [])[0] || c.source || "кандидат")}</em></span>
              <span class="loc-alt-meta"><b>${esc(precisionLabel(c.precision))}</b><small>оценка ${Number(c.score) || 0}</small></span>
            </button>
            <button class="loc-alt-confirm" data-action="confirm-candidate" data-index="${i}" data-id="${esc(c.id || "")}" data-lat="${esc(c.lat)}" data-lon="${esc(c.lon)}" data-label="${esc([locationTitle(c), addr.city, addr.region].filter(Boolean).join(", "))}" type="button" title="Ответ верный — подтвердить версию" aria-label="Ответ верный: ${esc(locationTitle(c))}">${icon("check")}</button>
            <button class="loc-alt-reject" data-action="reject-candidate" data-index="${i}" data-id="${esc(c.id || "")}" data-lat="${esc(c.lat)}" data-lon="${esc(c.lon)}" data-label="${esc([locationTitle(c), addr.city, addr.region].filter(Boolean).join(", "))}" data-user-answer="${c.is_user_answer ? "1" : "0"}" type="button" title="Ответ неверный — исключить версию" aria-label="Ответ неверный: ${esc(locationTitle(c))}">${icon("x")}</button>
          </div>`;
        }).join("")}</div>
      </section>`;
    }
    const hintsHtml = jobBusy(job) ? "" : hintsCardHtml(job, loc, hints, hintDraft, rejected);
    // v1.8: manual prompt/search cards removed. The same pipeline is now
    // completely automatic; this is a read-only status/report panel.
    const overpassHtml = autoOverpassCardHtml(job);
    const traceHtml = decisionLogHtml(job);
    el.summaryTop.innerHTML = mainHtml + altsHtml + hintsHtml + overpassHtml + traceHtml;

    // --- compact date card
    let dateCard;
    if (taken) {
      const tz = [taken.timezone, taken.offset ? offsetLabel(taken.offset) : ""].filter(Boolean).join(" · ");
      dateCard = `<article class="card insight-card date-insight">
        <div class="card-head compact"><div><span class="kicker">ДАТА СЪЁМКИ</span><h3>${esc(formatDateRu(taken.date))}</h3></div>${icon("clock", "icon card-watermark")}</div>
        <p class="date-mini-time">${esc(taken.time || "—")}${tz ? ` <span>${esc(tz)}</span>` : ""}</p>
        <p class="tiny-note">${esc(taken.source || "EXIF")}${taken.timezone_inferred ? " · часовой пояс определён по координатам" : ""}</p>
      </article>`;
    } else {
      dateCard = `<article class="card insight-card date-insight">
        <div class="card-head compact"><div><span class="kicker">ДАТА СЪЁМКИ</span><h3>В файле не указана</h3></div>${icon("clock", "icon card-watermark")}</div>
        <p class="tiny-note">Это не мешает искать место. Все даты из OCR, имени файла и веб-страниц собраны во вкладке «Метаданные».</p>
      </article>`;
    }

    // --- OCR card
    const ocr = job.ocr || {};
    const ocrLines = (ocr.lines || []).filter((l) => l.text);
    let ocrBody;
    if (ocr.status === "error") ocrBody = `<p class="muted">${esc(ocr.error || "OCR недоступен.")}</p>`;
    else if (!ocr.status || ocr.status === "pending") ocrBody = `<p class="muted">Распознаём надписи на фото…</p>`;
    else if (!ocrLines.length) ocrBody = `<p class="muted">Текст на фото не распознан. Мелкие вывески можно выделить вручную.</p>`;
    else {
      ocrBody = `<div class="quote-list">${ocrLines.slice(0, 2).map((l) =>
        `<div class="quote-row"><span class="quote-mark">“</span><span>${esc(l.text)}</span></div>`).join("")}</div>
        <p class="tiny-note">${ocrLines.length} ${pluralLines(ocrLines.length)} · ${esc(ocr.engine || "OCR")}</p>`;
    }
    const ocrCard = `<article class="card insight-card">
      <div class="card-head compact"><div><span class="kicker">ТЕКСТ НА ФОТО</span><h3>Что прочитали</h3></div>${icon("image", "icon card-watermark")}</div>
      ${ocrBody}
      <button class="text-link card-link" data-action="go-tab" data-tab="text" type="button">Открыть текст${ocrLines.length ? ` · ${ocrLines.length}` : ""}${icon("arrow-right")}</button>
    </article>`;

    // --- search card (all three engines)
    const engineRows = SEARCH_ENGINES.map((engine) => {
      const e = engineState(job, engine);
      let value, cls = "";
      if (["pending", "running"].includes(e.status)) { value = "ищет…"; cls = "running"; }
      else if (e.status === "done") { value = `${(e.results || []).length} ссылок`; }
      else if (e.status === "manual") { value = "результат готов"; cls = "manual"; }
      else if (e.status === "error") { value = "ошибка"; cls = "error"; }
      else { value = "не запускался"; cls = "idle"; }
      return `<div class="search-mini-row"><span class="search-mini-name"><i class="engine-dot engine-${engine}"></i>${esc(SEARCH_NAMES[engine])}</span><span class="search-mini-val ${cls}">${esc(value)}</span></div>`;
    }).join("");
    const anySearch = SEARCH_ENGINES.some((e) => engineState(job, e).status !== "not_started");
    const searchCard = `<article class="card insight-card insight-wide">
      <div class="card-head compact"><div><span class="kicker">ПОИСК ПО КАРТИНКЕ</span><h3>Яндекс · Google Lens · Bing</h3></div>${icon("globe", "icon card-watermark")}</div>
      <div class="search-mini-grid">${engineRows}</div>
      <div class="web-mini-row"><span class="tiny-note">${anySearch ? "Ссылки, подписи и адреса-кандидаты — во вкладке «Поиск»." : "Поиск ещё не запускался. Его можно включить здесь."}</span>
        <button class="btn btn-small ${anySearch ? "btn-light" : "btn-primary"}" data-action="go-tab" data-tab="internet" type="button">${icon("globe")}Открыть поиск</button></div>
    </article>`;

    el.summaryBottom.innerHTML = `<div class="insight-grid">${dateCard}${ocrCard}${searchCard}</div>`;
  }

  // ------------------------------------------------------------------ hints & "answer is wrong"

  function buildingPromptCardHtml(job) {
    const bs = job.building_search || null;
    const busy = S.buildingBusy;
    const examples = "Например: многоэтажный дом из красного кирпича с зелёной крышей";
    return `<section class="card building-search-card" id="buildingSearchCard">
      <div class="card-head compact"><div><span class="kicker">ПОИСК ЗДАНИЯ ПО ОПИСАНИЮ · OSM + ИИ + ПАНОРАМЫ</span><h3>Опишите дом словами</h3></div><span class="badge">${bs ? "есть отчёт" : "v1.6"}</span></div>
      <p class="vf-card-desc">Опишите признаки дома как человеку: материал, этажность, цвет крыши, тип. Приложение запросит кандидатов в OpenStreetMap через Overpass, проверит известные теги, сравнит локальный ИИ-разбор с фото, а затем посмотрит ближайшие панорамы и оценит сходство. OSM часто не содержит цвет крыши/кирпич — тогда это честно указано, а не выдумано.</p>
      <form id="buildingPromptForm" class="hints-form" autocomplete="off">
        <label class="vfield"><span>Описание здания <small>промпт</small></span><input id="buildingPromptInput" data-building-prompt="1" type="text" maxlength="280" placeholder="${esc(examples)}" value="${esc(S.buildingPrompt || "")}"${busy ? " disabled" : ""}></label>
        <div class="hints-actions"><button class="btn btn-primary btn-small" type="submit"${busy ? " disabled" : ""}>${busy ? '<span class="spinner spinner-tiny"></span> Ищем в OSM и панорамах…' : icon("search") + "Найти здание по описанию"}</button><span class="tiny-note">Нужен город в подсказках или уже определённый город.</span></div>
      </form>
      ${bs ? buildingPromptReportHtml(bs) : ""}
    </section>`;
  }
  function buildingPromptReportHtml(bs) {
    if (!bs) return "";
    const ranked = Array.isArray(bs.ranked) ? bs.ranked : [];
    const attrs = bs.attributes_in_osm || {};
    const rows = ranked.map((r, idx) => {
      const pano = (bs.panoramas || []).find((x) => x.candidate_id === r.id) || {};
      return `<li class="building-rank-row"><strong>${idx + 1}. ${esc(r.name || r.id)}</strong><span class="tiny-note"> OSM: ${Number(r.osm_score || 0).toFixed(2)} · визуал: ${Number(r.visual_score || 0).toFixed(2)}${pano.ai_match && pano.ai_match.score != null ? " · панорама: " + Number(pano.ai_match.score) + "%" : ""}</span><p class="tiny-note">${r.matched && r.matched.length ? esc(r.matched.join("; ")) : "В OSM нет подтверждённых признаков материала/крыши"}</p>${(r.contradictions || []).length ? `<p class="tiny-note building-contra">Противоречит: ${esc(r.contradictions.join("; "))}</p>` : ""}</li>`;
    }).join("");
    return `<div class="building-report"><p class="tiny-note">OSM-зданий в радиусе ${esc(String(bs.radius_m || 3000))} м: ${esc(String(bs.raw_buildings || 0))}${bs.truncated ? " (лимит запроса)" : ""}. Известные теги: этажность — ${esc(String(attrs["building:levels"] || 0))}/${esc(String(bs.raw_buildings || 0))}, материал — ${esc(String(attrs["building:material"] || 0))}/${esc(String(bs.raw_buildings || 0))}, цвет крыши — ${esc(String(attrs["roof:colour"] || 0))}/${esc(String(bs.raw_buildings || 0))}.</p>${rows ? `<ol class="building-rank-list">${rows}</ol>` : `<p class="tiny-note">Кандидатов нет — уточните город или описание.</p>`}<p class="tiny-note">Это гипотезы по описанию; проверяйте панораму и детали. Нажмите «Ответ верный» у подходящей карточки в «Альтернативных версиях» или спросите ИИ.</p></div>`;
  }
  async function searchBuildingByPrompt() {
    const job = S.currentJob; if (!job || S.buildingBusy) return;
    const prompt = String(S.buildingPrompt || "").trim();
    if (prompt.length < 3) { toast("Опишите здание: например, «здания из красного кирпича с зелёной крышей».", "info", 4000); return; }
    S.buildingBusy = true; renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/buildings/search`, { method: "POST", body: { prompt } });
      S.buildingBusy = false; S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const n = (data.report && data.report.ranked ? data.report.ranked.length : 0);
      toast(n ? `Найдено зданий: ${n}; проверьте карточки и панораму.` : "Домов не найдено.", n ? "success" : "info", 5000);
      loadHistory();
    } catch (e) { S.buildingBusy = false; if (S.currentJob === job) renderLocationTab(job); toast(e.message || "Поиск здания не удался.", "error", 5000); }
  }

  function decisionLogHtml(job) {
    const log = Array.isArray(job.decision_log) ? job.decision_log : [];
    if (!log.length) return "";
    const stageLabels = { upload: "загрузка", memory: "память", pipeline: "обычный анализ", automation: "автопилот", scope: "область поиска", scene: "описание фото", overpass: "Overpass Turbo", groups: "группы домов", panorama: "панорамы", decision: "итог", hints: "подсказка", feedback: "ваше действие" };
    const rows = log.map((e) => `<li class="trace-row trace-${esc(e.stage || "")}"><span class="trace-time">${esc(String(e.at || "").slice(11, 19))}</span><span class="trace-stage">${esc(stageLabels[e.stage] || e.stage || "")}</span><strong>${esc(e.title || "")}</strong>${e.detail ? `<p>${esc(e.detail)}</p>` : ""}</li>`).join("");
    return `<details class="card trace-card" id="decisionLogCard" open><summary><span class="kicker">ПУТЬ РЕШЕНИЯ</span><strong>Что сделала программа от загрузки до ответа</strong><span class="tiny-note">шагов: ${log.length}</span></summary><ol class="trace-list">${rows}</ol><p class="tiny-note">Это журнал фактических шагов и проверок, а не скрытые рассуждения модели. Каждый балл и вердикт панорамы — оценка локального ИИ; окончательную проверку делайте по фото и панораме.</p></details>`;
  }
  function autoOverpassCardHtml(job) {
    const a = job.automation || null; const rep = job.overpass_turbo || null;
    if (!a && !rep) return "";
    const active = ["queued", "running"].includes(a && a.status);
    const statusLine = a
      ? `${active ? '<span class="spinner spinner-tiny"></span> ' : ""}${esc(a.detail || a.status || "")}${a.trigger === "hints" ? " · запущено после ввода подсказки" : a.trigger === "reject" ? " · пересчёт после отклонения" : a.trigger === "upload" ? " · запущено автоматически после загрузки" : ""}`
      : "";
    const count = a && a.candidates_total ? ` · проверено ${Number(a.candidates_checked || 0)} из ${Number(a.candidates_total)}` : "";
    return `<section class="card overpass-card" id="autopilotCard">
      <div class="card-head compact"><div><span class="kicker">АВТОПОИСК · OVERPASS + ПАНОРАМЫ</span><h3>Работает сам, без кнопок</h3></div><span class="badge">v1.8</span></div>
      <p class="vf-card-desc">После загрузки, подсказки или отклонения версии приложение само: выделяет отдельные объекты на фото (вывески магазинов, вывески по OCR, фасады и высотки) → отправляет приоритетные кропы в Яндекс.Картинки → из найденного адреса или города строит кандидата → слепо сверяет его с несколькими ближайшими панорамами. Если объектный адрес не подтверждён панорамой, автоматически запускается Overpass-поиск по зданиям. Сильное совпадение становится ответом; несовпадение — кандидат скрывается.</p>
      ${a ? `<div class="auto-status ${active ? "active" : esc(a.status || "")}">${statusLine}${count}${a.finished_at ? ` <span class="tiny-note">· ${esc(a.finished_at.slice(11, 19))}</span>` : ""}</div>` : ""}
      ${rep ? overpassTurboReportHtml(rep) : (active ? '<p class="tiny-note">Ждём первые результаты автопилота…</p>' : "")}
    </section>`;
  }
  function overpassTurboCardHtml(job) {
    const rep = job.overpass_turbo || null;
    const busy = S.overpassBusy;
    const city = (job.hints || {}).city || "";
    return `<section class="card overpass-card" id="overpassTurboCard">
      <div class="card-head compact"><div><span class="kicker">OVERPASS TURBO · АВТОНОМНЫЙ ПОИСК ПО СЦЕНЕ</span><h3>ИИ сам описывает здания и пишет запрос</h3></div><span class="badge">v1.7</span></div>
      <p class="vf-card-desc">После нажатия кнопки локальный ИИ сам перечислит здания/башни на фото, их этажность, цвет фасада и крыши. Приложение само составит несколько запросов в синтаксисе Overpass Turbo Wizard и Overpass QL (строгий → без цветов → по этажности → все здания), получит <b>геометрию контуров</b> (out geom), сравнит число и расположение группы, этажность и известные OSM-теги, затем проверит найденные группы по ближайшим Яндекс.Панорамам.</p>
      <div class="hints-actions"><button class="btn btn-primary btn-small" data-action="overpass-auto" type="button"${busy ? " disabled" : ""}>${busy ? '<span class="spinner spinner-tiny"></span> Смотрю фото, спрашиваю Overpass…' : icon("compass") + "Автопоиск по зданиям на фото"}</button><span class="tiny-note">${city ? "Город из подсказки: " + esc(city) : "Укажите город в подсказках — без него нельзя ограничить поиск."}</span></div>
      ${rep ? overpassTurboReportHtml(rep) : ""}
    </section>`;
  }
  function overpassTurboReportHtml(rep) {
    const sc = rep.scene || {}; const obs = Array.isArray(sc.buildings) ? sc.buildings : [];
    const vs = (rep.plan || {}).variants || [];
    const matLabels = { brick: "кирпич", panel: "панели", plaster: "штукатурка", concrete: "бетон", wood: "дерево", other: "другое" };
    const obsHtml = obs.map((b) => `<li><b>Здание ${esc(String(b.order))}</b> · ${esc(b.horizontal || "")} · этажей (оценка ИИ): ${esc(String(b.floors || "не определено"))} · фасад: ${esc(b.facade_colour || "—")} ${esc(matLabels[b.facade_material] || b.facade_material || "")} · крыша: ${esc(b.roof_colour || "—")} ${esc(b.roof_shape || "")}<br><span class="tiny-note">${esc(b.description || b.features || "")}</span></li>`).join("");
    const qstate = (v) => v.status === "done" ? "найдено " + Number(v.count || 0) : (v.status === "skipped" ? "не запускался — кандидатов уже достаточно" : "ошибка");
    const qrows = vs.map((v) => `<details class="overpass-query"><summary><b>${esc(v.name || "")}</b> · ${qstate(v)}${v.cached ? " · кэш" : ""} <span class="tiny-note">${esc(v.wizard || "")}</span></summary><pre>${esc(v.ql || "")}</pre>${v.error ? `<p class="tiny-note building-contra">${esc(v.error)}</p>` : ""}<a class="btn btn-light btn-small" href="${esc(v.turbo_url || "#")}" target="_blank" rel="noopener">${icon("external")}Открыть этот запрос в Overpass Turbo</a></details>`).join("");
    const qualityLabels = { strong: "сильное совпадение", plausible: "частичное совпадение", mismatch: "не совпало", weak: "неуверенно", unknown: "нет уверенного вердикта", error: "ошибка проверки" };
    const tcs = (rep.top_candidates || []).slice(0, 8);
    const finalRows = tcs.map((c, i) => {
      const pano = c.pano_best_score != null ? `панорама ${esc(String(c.pano_best_score))}% · ${esc(qualityLabels[c.pano_quality] || c.pano_quality || "не проверено")}` : "панорама не дала вердикта";
      return `<li class="building-rank-row"><strong>${i + 1}. ${esc(c.display_name || c.id || "")}</strong><span class="tiny-note"> · балл ${esc(String(c.score || 0))} · ${pano}</span></li>`;
    }).join("");
    return `<div class="building-report overpass-report"><p class="tiny-note"><b>Автоописание сцены:</b> ${esc(rep.prompt || "")}</p><p class="tiny-note"><b>Профиль сцены:</b> зданий — ${esc(String(sc.count || obs.length || 0))}; ${esc(sc.arrangement || "")} · город ${esc(rep.city || "")} · радиус ${esc(String(rep.radius_m || 0))} м · контуров OSM: ${esc(String(rep.buildings_parsed || 0))}.</p>${obsHtml ? `<details class="overpass-query"><summary>Оценка зданий локальным ИИ (может ошибаться на 1–2 этажа) — открыть</summary><ol class="building-rank-list">${obsHtml}</ol></details>` : ""}<p class="tiny-note">Цвета/материал в OSM чаще всего не указаны — они не считаются совпавшими. Первичная оценка этажей по фото приблизительна; точнее — контуры OSM, единая этажность группы и слепая сверка с несколькими панорамами.</p>${finalRows ? `<h4 class="ai-subhead">Кандидаты после панорамной проверки</h4><ol class="building-rank-list">${finalRows}</ol>` : "<p class=\"tiny-note\">Панорамная проверка не дала кандидатов.</p>"}${qrows ? `<details class="overpass-query"><summary>Запросы, написанные программой (${qrows ? vs.length : 0}) — открыть</summary>${qrows}</details>` : ""}</div>`;
  }

  async function runOverpassAuto() {
    const job = S.currentJob; if (!job || S.overpassBusy) return;
    S.overpassBusy = true; renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/overpass/auto`, { method: "POST", body: {} });
      S.overpassBusy = false; S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const r = data.report || {}; const n = (r.top_candidates || []).length;
      toast(n ? `Overpass: найдено групп — ${n}; проверьте геометрию, панорамы и карточки.` : "Overpass-контуры найдены, но группу по фото выделить не удалось.", n ? "success" : "info", 5600);
      loadHistory();
    } catch (e) { S.overpassBusy = false; if (S.currentJob === job) renderLocationTab(job); toast(e.message || "Автопоиск Overpass не удался.", "error", 6500); }
  }

  async function submitHints() {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    const draft = hintDraftFor(job);
    const payload = {};
    HINT_KEYS.forEach((k) => { payload[k] = String(draft[k] || "").trim(); });
    S.hintBusy = "hints";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/hints`, {
        method: "POST", body: payload,
      });
      S.hintBusy = null;
      S.hintDraft = null;
      S.geoSelection = null;
      S.geoResults = [];
      renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const err = data.job.location && data.job.location.hint_error;
      if (err) toast(err, "info", 6500);
      else {
        const sm = data.job.feedback && data.job.feedback.search_message;
        toast(sm || "Подсказки применены — кандидаты пересчитаны.", "success", 6500);
      }
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось применить подсказки.", "error", 5500);
    }
  }

  async function rejectCandidateFromEl(actionEl) {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    const candidates = (job.location && job.location.candidates) || [];
    const idx = Number(actionEl.dataset.index);
    let c = Number.isInteger(idx) ? candidates[idx] : null;
    let lat = Number(actionEl.dataset.lat);
    let lon = Number(actionEl.dataset.lon);
    if (!c && actionEl.dataset.id) c = candidates.find((x) => x.id === actionEl.dataset.id) || null;
    if (c) { lat = Number(c.lat); lon = Number(c.lon); }
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) { toast("Не удалось определить координаты версии.", "error"); return; }
    const candidate = {
      id: (c && c.id) || actionEl.dataset.id || "",
      lat, lon,
      label: (c && (candidateAddressLine(c) || c.display_name || locationTitle(c))) || actionEl.dataset.label || "",
      is_user_answer: !!(c && c.is_user_answer) || actionEl.dataset.userAnswer === "1",
    };
    const oldPrimary = job.location && job.location.primary;
    S.hintBusy = "reject";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "reject", candidate },
      });
      S.hintBusy = null;
      S.geoSelection = null;
      S.geoResults = [];
      renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const prim = data.job.location && data.job.location.primary;
      const sm = data.job.feedback && data.job.feedback.search_message;
      if (sm) toast(sm, data.job.feedback.search_status === "found" ? "success" : "info", 7000);
      else if (prim) toast("Версия исключена. Показана следующая точка-кандидат.", "success", 4200);
      else toast("Версия исключена. Добавьте город, область или ориентир — приложение выполнит новый поиск.", "info", 6500);
      loadHistory();
      void oldPrimary;
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось исключить версию.", "error", 5500);
    }
  }

  async function confirmCandidateFromEl(actionEl) {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    const candidates = (job.location && job.location.candidates) || [];
    const idx = Number(actionEl.dataset.index);
    let c = Number.isInteger(idx) ? candidates[idx] : null;
    let lat = Number(actionEl.dataset.lat), lon = Number(actionEl.dataset.lon);
    if (!c && actionEl.dataset.id) c = candidates.find((x) => x.id === actionEl.dataset.id) || null;
    if (c) { lat = Number(c.lat); lon = Number(c.lon); }
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) { toast("Не удалось определить координаты версии.", "error"); return; }
    const candidate = {
      id: (c && c.id) || actionEl.dataset.id || "", lat, lon,
      label: (c && (candidateAddressLine(c) || c.display_name || locationTitle(c))) || actionEl.dataset.label || "",
    };
    S.hintBusy = "confirm";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "confirm", candidate },
      });
      S.hintBusy = null;
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      toast("Ответ подтверждён. Поиск остановлен — вы отметили эту версию как верную.", "success", 4800);
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось подтвердить версию.", "error", 5000);
    }
  }

  async function unconfirmCandidate() {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    S.hintBusy = "reset";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "unconfirm" },
      });
      S.hintBusy = null;
      applyJob(data.job, { fromPoll: false });
      toast("Подтверждение снято. Поиск снова можно продолжать.", "info", 3600);
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось снять подтверждение.", "error", 5000);
    }
  }

  async function searchMoreVariants() {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    S.hintBusy = "more";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "search_more" },
      });
      S.hintBusy = null;
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const fb = data.job.feedback || {};
      toast(fb.search_message || "Поиск дополнительных версий завершён.", fb.search_status === "found" ? "success" : "info", 7000);
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось продолжить поиск.", "error", 6000);
    }
  }

  async function checkCandidatePanorama(actionEl) {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    const candidates = (job.location && job.location.candidates) || [];
    const idx = Number(actionEl.dataset.index);
    let c = Number.isInteger(idx) ? candidates[idx] : null;
    if (!c && actionEl.dataset.id) c = candidates.find((x) => x.id === actionEl.dataset.id) || null;
    const lat = c ? Number(c.lat) : Number(actionEl.dataset.lat);
    const lon = c ? Number(c.lon) : Number(actionEl.dataset.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    S.hintBusy = "pano";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/panorama-check`, {
        method: "POST", body: { candidate: { id: (c && c.id) || actionEl.dataset.id || "", lat, lon,
          label: (c && candidateAddressLine(c)) || actionEl.dataset.label || "" } },
      });
      S.hintBusy = null;
      S.aiDraft = S.aiDraft || "";
      applyJob(data.job, { fromPoll: false });
      const res = data.result || {};
      if (res.available) {
        const m = res.ai_match || {};
        toast(m.summary ? `Панорама загружена. ИИ: ${m.summary}` : `Панорама «${res.name || ""}» загружена. Сравните её с фото.`, "success", 6500);
      } else {
        toast(res.message || "Рядом с этой точкой не нашлось подходящей панорамы.", "info", 5500);
      }
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось сверить панораму.", "error", 5500);
    }
  }

  async function scanNearbyPanoramas(actionEl) {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    const candidates = (job.location && job.location.candidates) || [];
    const idx = Number(actionEl.dataset.index);
    let c = Number.isInteger(idx) ? candidates[idx] : null;
    if (!c && actionEl.dataset.id) c = candidates.find((x) => x.id === actionEl.dataset.id) || null;
    const lat = c ? Number(c.lat) : Number(actionEl.dataset.lat), lon = c ? Number(c.lon) : Number(actionEl.dataset.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    S.hintBusy = "pano-scan";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/panorama-scan`, { method: "POST",
        body: { candidate: { id: (c && c.id) || actionEl.dataset.id || "", lat, lon,
          label: (c && candidateAddressLine(c)) || actionEl.dataset.label || "" } } });
      S.hintBusy = null; S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const res = data.result || {}; const arr = res.checked || [];
      const strong = arr.filter((x) => x.quality === "strong" || x.quality === "plausible").length;
      if (strong) toast(`Проверено панорам: ${arr.length}; есть совпадение ${strong}. Сравните сами и подтвердите версию, если она верна.`, "success", 7000);
      else toast(res.message || `Проверено панорам: ${arr.length}; уверенного совпадения нет.`, "info", 6500);
      loadHistory();
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось проверить окрестные панорамы.", "error", 6500);
    }
  }

  async function resetRejections() {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    S.hintBusy = "reset";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "reset_rejections" },
      });
      S.hintBusy = null;
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      toast("Исключённые версии возвращены.", "success", 3000);
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось вернуть исключённые версии.", "error", 5000);
    }
  }

  async function resetAllUserState() {
    const job = S.currentJob;
    if (!job || S.hintBusy) return;
    S.hintBusy = "reset";
    renderLocationTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/feedback`, {
        method: "POST", body: { action: "reset_all" },
      });
      S.hintBusy = null;
      S.hintDraft = null;
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      toast("Подсказки и исключённые версии сброшены. Выполнен обычный поиск.", "success", 3600);
    } catch (err) {
      S.hintBusy = null;
      if (S.currentJob === job) renderLocationTab(job);
      toast(err.message || "Не удалось сбросить подсказки.", "error", 5000);
    }
  }

  // ------------------------------------------------------------------ local AI chat

  function aiAnalysisHtml(a) {
    if (!a) return "";
    const guesses = (a.place_guesses || []).filter((g) => g && (g.city || g.region || g.place));
    const signs = (a.signs || []).filter(Boolean);
    const list = (items) => (items || []).length
      ? `<ul class="ai-list">${items.slice(0, 8).map((x) => `<li>${esc(String(x))}</li>`).join("")}</ul>` : "";
    return `<section class="card ai-analysis">
      <div class="card-head compact">
        <div><span class="kicker">ЛОКАЛЬНЫЙ ИИ · РАЗБОР ФОТО</span><h3>Что увидела модель</h3></div>
        <span class="badge">${icon("compass")}${esc(a.model || "qwen3-vl")}</span>
      </div>
      <p class="ai-summary">${esc(a.summary || "Модель не дала описания.")}</p>
      ${list(a.clues) ? `<h4 class="ai-subhead">Визуальные улики</h4>${list(a.clues)}` : ""}
      ${signs.length ? `<div class="ai-chips">${signs.slice(0, 12).map((s) => `<span class="ai-chip">${esc(s)}</span>`).join("")}</div>` : ""}
      ${guesses.length ? `<h4 class="ai-subhead">Гипотезы места</h4>
        <div class="ai-guesses">${guesses.slice(0, 4).map((g) => `<div class="ai-guess"><strong>${esc([g.place, g.city, g.region, g.country].filter(Boolean).join(" · ") || "место не указано")}</strong>${g.confidence ? ` <span class="ai-conf">${Number(g.confidence)}%</span>` : ""}<p class="tiny-note">${esc(g.why || "")}</p></div>`).join("")}</div>` : ""}
      ${(a.search_queries || []).length ? `<h4 class="ai-subhead">Поисковые запросы ИИ</h4><div class="ai-chips">${a.search_queries.map((q) => `<span class="ai-chip ai-chip-query">${icon("search")}${esc(q)}</span>`).join("")}</div>` : ""}
      ${(a.next_steps || []).length ? `<h4 class="ai-subhead">Что проверить дальше</h4>${list(a.next_steps)}` : ""}
      <p class="tiny-note ai-disclaimer">Это версии локальной vision-модели. Они могут быть ошибочными; подтверждайте место по панораме, карте и деталям фото.</p>
    </section>`;
  }

  function renderAiTab(job) {
    if (!el.aiContent) return;
    if (!job) { el.aiContent.innerHTML = ""; return; }
    const ai = job.ai || {};
    const analysis = ai.analysis || null;
    const chat = Array.isArray(ai.chat) ? ai.chat : [];
    const busy = !!S.aiBusy;
    const info = S.aiInfo;
    let statusHtml;
    if (info && info.available) {
      statusHtml = `<span class="ai-online">${icon("check")} Локальный ИИ готов: ${esc(info.model || "")}${info.gpu ? " · " + esc(info.gpu) : ""}</span>`;
    } else if (info) {
      statusHtml = `<span class="ai-offline">${icon("alert")} ${esc(info.message || "Локальный ИИ недоступен.")}</span>`;
    } else if (S.aiInfoLoading) {
      statusHtml = `<span class="ai-checking"><span class="spinner spinner-tiny"></span> Проверяем локальную модель…</span>`;
    } else {
      statusHtml = `<span class="ai-checking">Локальный ИИ: проверяем при открытии вкладки…</span>`;
    }
    const quick = ["Опиши, что видно на фото", "Где это может быть? Предложи версии", "Что проверить на панораме?", "Придумай поисковые запросы для этого места"];
    const messages = [];
    for (const m of chat) {
      if (!m || !m.content) continue;
      const isUser = m.role === "user";
      const qs = Array.isArray(m.queries) && m.queries.length
        ? `<div class="ai-msg-queries">${m.queries.map((q) => `<span class="ai-chip ai-chip-query">${icon("search")}${esc(q)}</span>`).join("")}</div>` : "";
      const added = (m.role === "assistant" && Number(m.added) > 0)
        ? `<p class="tiny-note ai-msg-added">${icon("pin")}По запросам добавлено новых версий: ${Number(m.added)}. Откройте вкладку «Место».</p>` : "";
      const when = m.at ? String(m.at).slice(11, 16) : "";
      messages.push(`<div class="ai-msg ${isUser ? "ai-msg-user" : "ai-msg-ai"}">
        <div class="ai-msg-head"><span>${isUser ? "Вы" : "ИИ-помощник"}</span>${when ? `<span class="tiny-note">${esc(when)}</span>` : ""}</div>
        <div class="ai-msg-text">${esc(m.content)}</div>${qs}${added}
      </div>`);
    }
    if (busy && S.aiPendingText) {
      messages.push(`<div class="ai-msg ai-msg-user"><div class="ai-msg-head"><span>Вы</span></div><div class="ai-msg-text">${esc(S.aiPendingText)}</div></div>`);
      messages.push(`<div class="ai-msg ai-msg-ai ai-msg-thinking"><span class="spinner spinner-tiny"></span> ${S.aiBusy === "analyze" ? "Локальный ИИ разбирает фото, затем проверит запросы и панорамы…" : "Локальный ИИ думает на вашем компьютере…"}</div>`);
    }
    const welcome = messages.length ? "" : `<div class="ai-welcome">
      <div class="ai-welcome-icon">${icon("compass")}</div>
      <h3>Поговорите с ИИ о месте съёмки</h3>
      <p>Он видит текущее фото, OCR, подсказки и все найденные версии. Спросите, что видно на снимке, какая церковь или памятник в кадре, где это может быть, или попросите проверить конкретную версию. Если в ответе ИИ предложит поисковые запросы, приложение сразу проверит их в Яндекс.Картах и геокодере.</p>
    </div>`;
    el.aiContent.innerHTML = `
      <section class="card ai-hero">
        <div class="card-head compact">
          <div><span class="kicker">ЛОКАЛЬНЫЙ ИИ · БЕЗ ОБЛАКА</span><h3>ИИ-помощник ГеоСледа</h3></div>
          ${statusHtml}
        </div>
        <p class="vf-card-desc">Модель qwen3-vl работает на вашем компьютере через Ollama (видеокарта RTX 3070; при нехватке памяти — процессор). Фото и переписка остаются локально. ИИ разбирает снимок, предлагает ориентиры и запросы, а приложение проверяет их по Яндекс.Картам, OpenStreetMap и панорамам. <strong>Ничего не подтверждается автоматически: последнее слово за вами.</strong></p>
        <div class="ai-actions">
          <button class="btn btn-primary btn-small" data-action="ai-analyze" type="button"${busy ? " disabled" : ""}>${icon("compass")}${busy === "analyze" ? "ИИ анализирует…" : (analysis ? "ИИ-разбор и новые варианты" : "ИИ-разбор фото и поиск")}</button>
          <span class="tiny-note">${analysis ? "Разбор сохранён в этой проверке; повторный запуск продолжит поиск с новыми подсказками." : "Первый запуск загружает модель — может занять 1–2 минуты. Следующие ответы быстрее."}</span>
        </div>
      </section>
      ${aiAnalysisHtml(analysis)}
      <section class="card ai-chat">
        <div class="card-head compact"><div><span class="kicker">ЧАТ С ИИ</span><h3>Спросите о фото, месте или следующем шаге</h3></div><span class="badge">${icon("shield")}локально</span></div>
        <div class="ai-messages" id="aiMessages">${welcome}${messages.join("")}</div>
        <form id="aiChatForm" class="ai-chat-form" autocomplete="off">
          <textarea id="aiInput" rows="2" maxlength="3000" placeholder="Например: что это за церковь слева? Где это может быть? (Enter — отправить, Shift+Enter — новая строка)"${busy ? " disabled" : ""}>${esc(S.aiDraft || "")}</textarea>
          <button class="btn btn-primary" type="submit"${busy ? " disabled" : ""}>${busy && S.aiBusy !== "analyze" ? "Думает…" : "Отправить"} ${icon("arrow-right")}</button>
        </form>
        <div class="ai-quick">${quick.map((q) => `<button class="ai-chip ai-chip-button" type="button" data-action="ai-prompt" data-text="${esc(q)}"${busy ? " disabled" : ""}>${esc(q)}</button>`).join("")}</div>
        <p class="tiny-note">Фото прикладывается к каждому сообщению. Локальная модель может ошибаться и не знает всех адресов — проверяйте её версии. Она не может менять файлы на компьютере, только предлагать запросы, которые приложение ищет в картах.</p>
      </section>`;
    requestAnimationFrame(scrollAiToBottom);
  }

  function scrollAiToBottom() {
    const box = $("#aiMessages");
    if (box) box.scrollTop = box.scrollHeight;
  }

  async function ensureAiStatus(force = false) {
    if (S.aiInfoLoading) return;
    if (S.aiInfo && !force) return;
    S.aiInfoLoading = true;
    renderAiTab(S.currentJob);
    try {
      const data = await api("/api/ai/status");
      S.aiInfo = data.ai || { available: false, message: "Локальный ИИ недоступен." };
    } catch (err) {
      S.aiInfo = { available: false, message: err.message || "Не удалось проверить локальный ИИ." };
    } finally {
      S.aiInfoLoading = false;
      if (S.currentJob && S.activeTab === "ai") renderAiTab(S.currentJob);
    }
  }

  async function runAiAnalysis() {
    const job = S.currentJob;
    if (!job || S.aiBusy) return;
    S.aiBusy = "analyze";
    S.hintBusy = null;
    S.aiPendingText = "Разбери фото и проверь новые зацепки.";
    renderAiTab(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/ai/analyze`, { method: "POST", body: {} });
      S.aiBusy = false; S.aiPendingText = "";
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      const fb = data.job.feedback || {};
      const n = Array.isArray(data.job.discovered) ? data.job.discovered.length : 0;
      toast(fb.search_message || (n ? `ИИ-разбор готов; в поиске участвует версий: ${n}.` : "ИИ-разбор готов."), fb.search_status === "found" ? "success" : "info", 7000);
      loadHistory();
      requestAnimationFrame(scrollAiToBottom);
    } catch (err) {
      S.aiBusy = false; S.aiPendingText = "";
      if (S.currentJob === job) renderAiTab(job);
      toast(err.message || "ИИ-разбор не удался.", "error", 6500);
    }
  }

  async function sendAiMessage(text) {
    const job = S.currentJob;
    const msg = String(text == null ? S.aiDraft : text).trim();
    if (!job || !msg || S.aiBusy) return;
    S.aiBusy = "chat";
    S.aiPendingText = msg;
    S.aiDraft = "";
    renderAiTab(job);
    requestAnimationFrame(scrollAiToBottom);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/ai/chat`, {
        method: "POST", body: { message: msg },
      });
      S.aiBusy = false; S.aiPendingText = "";
      S.geoSelection = null; S.geoResults = []; renderGeoResults();
      applyJob(data.job, { fromPoll: false });
      if (data.search_queries && data.search_queries.length) {
        toast(data.added ? `ИИ предложил запросы; добавлено новых версий: ${data.added}.` : (data.search_message || "ИИ проверил запросы; новых версий нет."), data.added ? "success" : "info", 6500);
      }
      loadHistory();
      requestAnimationFrame(scrollAiToBottom);
    } catch (err) {
      S.aiBusy = false; S.aiPendingText = "";
      S.aiDraft = msg;
      if (S.currentJob === job) renderAiTab(job);
      toast(err.message || "ИИ не ответил.", "error", 6500);
    }
  }

  // ------------------------------------------------------------------ OCR tab

  function ocrLineActions(source, index, lineIndex) {
    return `<button class="mini-icon-btn" data-action="copy-ocr-line" data-source="${source}" data-index="${index}" data-line="${lineIndex}" type="button" title="Скопировать строку" aria-label="Скопировать строку">${icon("copy")}</button>
      <button class="mini-icon-btn" data-action="search-ocr-line" data-source="${source}" data-index="${index}" data-line="${lineIndex}" type="button" title="Найти эту строку в OpenStreetMap" aria-label="Найти строку на карте">${icon("pin")}</button>
      <a class="mini-icon-btn" data-ocr-external data-source="${source}" data-index="${index}" data-line="${lineIndex}" href="#" target="_blank" rel="noopener" title="Найти в Яндексе" aria-label="Найти строку в Яндексе">${icon("globe")}</a>`;
  }

  function ocrLinesHtml(lines, source, sourceIndex = 0) {
    return `<div class="ocr-lines">${lines.map((l, lineIndex) => {
      const conf = Math.round(Number(l.conf) || 0);
      const dial = [];
      for (let k = 0; k < 5; k++) dial.push(`<i class="${k < Math.round(conf / 20) ? "on" : ""}"></i>`);
      return `<div class="ocr-line">
        <div class="ocr-conf" title="Уверенность OCR: ${conf}%"><span class="conf-number">${conf}</span><span class="conf-unit">%</span><span class="conf-dial">${dial.join("")}</span></div>
        <div class="ocr-line-text">${esc(l.text)}</div>
        <div class="ocr-line-actions">${ocrLineActions(source, sourceIndex, lineIndex)}</div>
      </div>`;
    }).join("")}</div>`;
  }

  function renderOcrTab(job) {
    const ocr = job.ocr || {};
    const lines = ocr.lines || [];
    const regions = ocr.regions || [];
    if (!ocr.status || ocr.status === "pending") {
      el.ocrContent.innerHTML = `<div class="empty-state"><span class="spinner"></span><h3>Распознаём текст…</h3><p>Обычно занимает несколько секунд.</p></div>`;
      return;
    }
    const lang = ocr.lang || (job.options && job.options.ocr_lang) || "rus+eng";
    let html = "";
    if (ocr.status === "error") {
      html += `<div class="notice notice-error">${icon("alert")}<div><h3>OCR не сработал</h3><p>${esc(ocr.error || "OCR-движки недоступны.")}</p><p class="tiny-note">Проверьте установку RapidOCR/Tesseract или укажите путь к Tesseract в переменной GEOSLED_TESSERACT.</p></div></div>`;
    }
    html += `<div class="ocr-meta"><span class="badge">${icon("camera")}${esc(ocr.engine || "OCR")}</span>
      <span class="badge">${esc(LANG_LABELS[lang] || lang)}</span>
      <span class="ocr-stat">${lines.length} ${pluralLines(lines.length)}${ocr.duration_ms ? " · " + (Number(ocr.duration_ms) / 1000).toFixed(1).replace(".", ",") + " с" : ""}</span></div>`;
    if (ocr.status !== "error") {
      const dates = (ocr.dates || []).filter((d) => d.normalized);
      if (dates.length) {
        html += `<div class="mention-row"><span class="mention-label">${icon("calendar")}Похоже на дату или время</span>
          <div class="chips">${dates.map((d) => `<button class="chip chip-click" data-action="copy-plain" data-text="${esc(d.kind === "date" ? formatDateShort(d.normalized) : d.normalized)}" type="button" title="Скопировать">${esc(d.kind === "date" ? formatDateShort(d.normalized) : d.normalized)}</button>`).join("")}</div>
          <span class="tiny-note">Это надпись на фото, а не обязательно дата съёмки.</span></div>`;
      }
      if (lines.length) {
        html += ocrLinesHtml(lines, "full");
      } else {
        html += `<div class="empty-state soft"><span class="empty-art">${icon("search")}</span><h3>Текст не распознан</h3><p>На этом снимке движки не нашли надёжных слов. Мелкие вывески можно выделить вручную и распознать крупнее.</p>
          <button class="btn btn-primary" data-action="crop-start" type="button">${icon("search")}Выделить область на фото</button></div>`;
      }
      html += `<p class="ocr-footnote">${icon("info")}RapidOCR и Tesseract могут ошибаться в похожих буквах и цифрах. Проверяйте названия по карте. Для мелкого текста выделите крупный фрагмент.</p>`;
    }
    if (regions.length) {
      html += `<section class="region-section"><div class="section-line mini"><div><span class="kicker">РУЧНОЕ ВЫДЕЛЕНИЕ</span><h3>Распознанные фрагменты</h3></div></div>`;
      regions.forEach((r, ri) => {
        const rlines = r.lines || [];
        html += `<article class="region-card">
          <header><div><strong>Фрагмент ${ri + 1}</strong><span class="tiny-note">${Math.round((r.box[2] - r.box[0]) * 100)}% × ${Math.round((r.box[3] - r.box[1]) * 100)}% кадра · ${Math.round(Number(r.duration_ms) || 0)} мс</span></div>
            <span class="badge">${esc(r.engine || LANG_LABELS[r.lang] || r.lang || "")}</span></header>
          ${rlines.length ? ocrLinesHtml(rlines, "region", ri) : `<p class="muted">В этом фрагменте текст не распознан. Попробуйте выделить его крупнее или с другим языком.</p>`}
        </article>`;
      });
      html += `</section>`;
    }
    el.ocrContent.innerHTML = html;
    updateOcrExternalLinks(regions, lines);
  }

  function updateOcrExternalLinks(regions, lines) {
    const rows = $$(".ocr-line", el.ocrContent);
    // First the full block, then one block per region; data-source tells which array.
    for (const row of rows) {
      const btn = $("[data-action='search-ocr-line']", row);
      const ext = $("[data-ocr-external]", row);
      if (!btn || !ext) continue;
      const src = ext.dataset.source || "full";
      const idx = Number(ext.dataset.index || 0);
      const lineIndex = Number(ext.dataset.line || 0);
      let text = "";
      if (src === "full") text = (lines[lineIndex] || {}).text || "";
      else {
        const region = regions[idx];
        if (region && region.lines) text = (region.lines[lineIndex] || {}).text || "";
      }
      ext.href = text ? yandexSearchUrl(text) : "#";
    }
  }

  function getOcrLine(src, index, lineIndex) {
    const ocr = (S.currentJob && S.currentJob.ocr) || {};
    if (src === "full") return (ocr.lines || [])[lineIndex] || null;
    const region = (ocr.regions || [])[Number(index)];
    return region ? (region.lines || [])[lineIndex] || null : null;
  }

  // ------------------------------------------------------------------ internet tab

  function webCount(job) {
    const r = job && job.reverse;
    return r ? (r.results || []).length + (r.tags || []).length : 0;
  }

  const OTHER_SOURCES = [
    ["Google Lens", "https://lens.google.com/", "Если не сработал Яндекс"],
    ["Bing Visual Search", "https://www.bing.com/visualsearch", "Альтернативный reverse search"],
    ["TinEye", "https://tineye.com/", "Поиск точных копий"],
    ["Яндекс.Картинки вручную", "https://yandex.ru/images/", "Загрузить фото вручную"],
  ];

  function otherSourcesHtml() {
    return `<div class="source-links">${OTHER_SOURCES.map(([name, url, note]) =>
      `<a class="source-link" href="${url}" target="_blank" rel="noopener">${icon("external")}<span><strong>${esc(name)}</strong><small>${esc(note)}</small></span></a>`).join("")}</div>`;
  }

  function webPrivacyCallout() {
    return `<div class="privacy-callout"><span class="privacy-callout-icon">${icon("globe")}</span><div><strong>Что произойдёт</strong><p>Копия этого изображения будет отправлена на серверы Яндекса для поиска по картинке. Это единственный шаг, где сам снимок покидает компьютер. Метаданные и OCR уже выполнены локально. Не включайте поиск для конфиденциальных снимков.</p></div></div>`;
  }

  function renderInternetTab(job) {
    const rev = job.reverse || {};
    const status = reverseStatus(job);
    const busy = ["pending", "running"].includes(status) || job.status === "queued";
    let html = `
      <div class="panel-head">
        <div><span class="kicker">ОТКРЫТЫЕ ИСТОЧНИКИ</span><h2>Что есть в интернете</h2><p>Яндекс.Умная камера ищет страницы с этим или похожим изображением. Найденные подписи и даты публикации помогают проверить версию о месте.</p></div>
        ${status === "done" ? `<button class="btn btn-light" data-action="start-reverse" type="button">${icon("refresh")}Повторить</button>` : ""}
      </div>`;
    if (status === "not_started") {
      html += `<div class="web-intro card">
        <div class="web-intro-art">${icon("globe")}<span></span></div>
        <h3>Обратный поиск выключен для этого снимка</h3>
        <p>Приложение отправит копию фото в Яндекс.Картинки, дождётся выдачи и разберёт ссылки: заголовки, описания и даты публикации. Обратный поиск бесплатный и не требует API-ключа.</p>
        ${webPrivacyCallout()}
        <div class="web-intro-actions">
          <button class="btn btn-primary" data-action="start-reverse" type="button">${icon("globe")}Запустить поиск в Яндексе</button>
          <span class="tiny-note">Обычно занимает 60–120 секунд. Другие вкладки останутся доступны.</span>
        </div>
        <div class="web-alt"><span>Другие сервисы — вручную</span>${otherSourcesHtml()}</div>
      </div>`;
    } else if (status === "running" || status === "pending" || job.status === "queued") {
      html += `<div class="web-running card">
        <div class="radar-loader"><span></span><span></span><span></span>${icon("search")}</div>
        <h3>Яндекс ищет совпадения…</h3>
        <p>Открываем Умную камеру, загружаем копию фото и ждём страницу с результатами. Обычно это занимает от минуты до двух.</p>
        <div class="web-running-meta"><span class="pulse-dot"></span><span>Поиск идёт</span><span>·</span><span id="reverseElapsed">0 с</span></div>
        <p class="tiny-note">Можно перейти на «Сводку», «Текст» или «Солнце» — результаты появятся здесь автоматически.</p>
        <div class="web-alt"><span>Пока идёт поиск, можно проверить вручную</span>${otherSourcesHtml()}</div>
      </div>`;
    } else if (["error", "failed", "timeout", "captcha", "missing_node", "missing_edge", "missing_script"].includes(status)) {
      const isCaptcha = status === "captcha";
      html += `<div class="web-error card">
        <span class="web-error-icon">${icon("alert")}</span>
        <h3>${isCaptcha ? "Яндекс попросил подтвердить, что вы не робот" : "Обратный поиск не удался"}</h3>
        <p>${esc(rev.error || "Сервис временно недоступен.")}</p>
        <div class="web-error-actions"><button class="btn btn-primary" data-action="start-reverse" type="button">${icon("refresh")}Попробовать ещё раз</button><button class="btn btn-light" data-action="go-tab" data-tab="summary" type="button">Вернуться к сводке</button></div>
        <div class="web-alt"><span>Если автоматика недоступна, откройте один из сервисов и загрузите фото вручную</span>${otherSourcesHtml()}</div>
      </div>`;
    } else if (status === "done") {
      const tags = rev.tags || [];
      const results = rev.results || [];
      html += `<div class="web-summary">
        <div class="web-stat"><span class="web-stat-label">Ссылок из выдачи</span><strong>${results.length}</strong></div>
        <div class="web-stat"><span class="web-stat-label">Подписей-гипотез</span><strong>${tags.length}</strong></div>
        <div class="web-stat"><span class="web-stat-label">Время поиска</span><strong>${rev.duration_ms ? formatSeconds(rev.duration_ms) : "—"}</strong></div>
        <span class="source-pill source-green web-done-pill">${icon("check")}Поиск завершён</span>
      </div>`;
      if (tags.length) {
        html += `<section class="web-section card">
          <div class="card-head compact"><div><span class="kicker">ОПИСАНИЕ ОТ ЯНДЕКСА</span><h3>«Кажется, на изображении…»</h3></div>${icon("globe", "icon card-watermark")}</div>
          <div class="tag-cloud">${tags.map((t, i) => `<button class="tag-pill" data-action="search-tag" data-index="${i}" type="button">${esc(t)}${icon("search")}</button>`).join("")}</div>
          <p class="tiny-note">Это предположения модели о содержании кадра, а не координаты. Нажмите на подпись, чтобы поискать её в OpenStreetMap.</p>
        </section>`;
      }
      html += `<section class="web-section">
        <div class="section-line mini"><div><span class="kicker">ССЫЛКИ ИЗ ВЫДАЧИ</span><h3>${results.length ? "Страницы и профили из выдачи" : "Страницы с совпадениями"}</h3></div><span class="tiny-note">Не все ссылки относятся к этому снимку · открываются в новой вкладке</span></div>`;
      if (results.length) {
        html += `<div class="result-list">${results.map((r, i) => {
          const u = safeExternalUrl(r.url);
          const title = r.title || r.domain || "Без названия";
          const dates = (r.dates || []).slice(0, 4);
          return `<article class="result-card">
            <div class="result-num">${String(i + 1).padStart(2, "0")}</div>
            <div class="result-body">
              <div class="result-domain">${icon("globe")}${esc(r.domain || "")}${r.published ? `<span class="result-pub">${icon("calendar")}${esc(r.published)}</span>` : ""}</div>
              <h4><a href="${u}" target="_blank" rel="noopener noreferrer">${esc(title)}${icon("external")}</a></h4>
              ${r.description ? `<p>${esc(r.description)}</p>` : ""}
              ${dates.length ? `<div class="result-dates">${dates.map((d) => `<span class="date-chip">${esc(d)}</span>`).join("")}</div>` : ""}
              <div class="result-link">${esc(r.domain || "")}</div>
            </div>
          </article>`;
        }).join("")}</div>`;
      } else {
        html += `<div class="empty-state soft"><span class="empty-art">${icon("globe")}</span><h3>Совпадений не найдено</h3><p>Для нового, изменённого или приватного фото выдача часто пустая. Это не значит, что место определить нельзя: используйте OCR, детали кадра и карты.</p></div>`;
      }
      html += `</section>`;
      html += `<details class="raw-details"><summary>${icon("file")}Текст выдачи Яндекса и скриншот<span class="details-hint">для ручной проверки</span></summary>
        ${rev.has_screenshot ? `<div class="reverse-shot"><img loading="lazy" src="/api/jobs/${encodeURIComponent(job.id)}/image/reverse?t=${encodeURIComponent(job.updated_at || "")}" alt="Скриншот выдачи Яндекса"></div>` : ""}
        <pre>${esc((rev.raw_text || "").trim() || "Текст выдачи не сохранён.")}</pre>
      </details>`;
      html += `<div class="web-alt web-alt-bottom"><span>Проверить другими сервисами</span>${otherSourcesHtml()}</div>`;
    }
    el.internetContent.innerHTML = html;
    updateLiveBits(job);
  }

  // ------------------------------------------------------------------ three-engine search tab

  const MANUAL_SEARCH_SOURCES = [
    ["Яндекс.Картинки вручную", "https://yandex.ru/images/", "Открыть сервис и загрузить фото"],
    ["Google Lens вручную", "https://lens.google.com/", "Если ссылка на результат не открылась"],
    ["Bing Images вручную", "https://www.bing.com/images/", "Запасной вариант"],
    ["TinEye", "https://tineye.com/", "Поиск точных копий"],
  ];

  function manualSourcesHtml() {
    return `<div class="source-links">${MANUAL_SEARCH_SOURCES.map(([name, url, note]) =>
      `<a class="source-link" href="${url}" target="_blank" rel="noopener">${icon("external")}<span><strong>${esc(name)}</strong><small>${esc(note)}</small></span></a>`).join("")}</div>`;
  }

  function searchStatusText(status) {
    return {
      not_started: "не запускался", pending: "в очереди", running: "ищет…", done: "готово",
      manual: "результат в браузере", error: "ошибка",
    }[status] || status || "не запускался";
  }

  function searchStatusClass(status) {
    return { done: "source-green", manual: "source-amber", error: "source-orange",
      running: "source-amber", pending: "source-grey" }[status] || "source-grey";
  }

  function engineResultCards(results) {
    if (!results || !results.length) return "";
    return `<div class="result-list">${results.slice(0, 12).map((r, i) => {
      const u = safeExternalUrl(r.url);
      const dates = (r.dates || []).slice(0, 4);
      return `<article class="result-card">
        <div class="result-num">${String(i + 1).padStart(2, "0")}</div>
        <div class="result-body">
          <div class="result-domain">${icon("globe")}${esc(r.domain || "")}${r.published ? `<span class="result-pub">${icon("calendar")}${esc(r.published)}</span>` : ""}</div>
          <h4><a href="${u}" target="_blank" rel="noopener noreferrer">${esc(r.title || r.domain || "Без названия")}${icon("external")}</a></h4>
          ${r.description ? `<p>${esc(r.description)}</p>` : ""}
          ${dates.length ? `<div class="result-dates">${dates.map((d) => `<span class="date-chip">${esc(d)}</span>`).join("")}</div>` : ""}
          <div class="result-link">${esc(r.source_domain || r.domain || "")}</div>
        </div>
      </article>`;
    }).join("")}</div>`;
  }

  function engineTagsHtml(tags, engine, heading = "Подписи-гипотезы") {
    if (!tags || !tags.length) return "";
    return `<div class="engine-tags"><h4>${esc(heading)}</h4>
      <div class="tag-cloud">${tags.map((t, i) => `<button class="tag-pill" data-action="search-tag" data-engine="${engine}" data-index="${i}" type="button">${esc(t)}${icon("search")}</button>`).join("")}</div>
      <p class="tiny-note">Это догадки поисковика о содержании изображения, а не координаты и не адрес. Нажмите на подпись, чтобы поискать её в OpenStreetMap.</p></div>`;
  }

  function engineRawHtml(job, engine, e) {
    const hasDetails = (e.raw_text || "").trim() || (engine === "yandex" && e.has_screenshot);
    if (!hasDetails) return "";
    return `<details class="raw-details"><summary>${icon("file")}Сырой текст выдачи${engine === "yandex" && e.has_screenshot ? " и скриншот" : ""}<span class="details-hint">для ручной проверки</span></summary>
      ${engine === "yandex" && e.has_screenshot ? `<div class="reverse-shot"><img loading="lazy" src="/api/jobs/${encodeURIComponent(job.id)}/image/reverse?t=${encodeURIComponent(job.updated_at || "")}" alt="Скриншот выдачи Яндекса"></div>` : ""}
      <pre>${esc((e.raw_text || "").trim() || "Текст выдачи не сохранён.")}</pre></details>`;
  }

  function renderSearchEngineBlock(job, engine) {
    const e = engineState(job, engine);
    const status = e.status || "not_started";
    const isBusy = ["pending", "running"].includes(status);
    const globalBusy = jobBusy(job);
    const name = SEARCH_NAMES[engine];
    const canRun = !globalBusy || isBusy;
    const intro = {
      yandex: "Умная камера ищет страницы с этим или похожим изображением. Лучше всего работает с российскими кадрами; возвращает теги, ссылки и скриншот выдачи.",
      google: "Google Lens загружает снимок и создаёт ссылку на визуальный поиск. Google часто требует открыть результат в обычном браузере, поэтому кнопка ниже откроет его в новой вкладке.",
      bing: "Bing Visual Search определяет объект на снимке и отдаёт связанные страницы. Название объекта — догадка Bing, а не адрес.",
    }[engine];
    let body = "";
    if (status === "not_started") {
      body = `<p class="engine-desc">${esc(intro)}</p>
        <button class="btn btn-primary" data-action="start-search" data-engine="${engine}" type="button" ${globalBusy ? "disabled" : ""}>${icon("globe")}Запустить ${esc(name)}</button>`;
    } else if (isBusy) {
      const start = e.started_at || searchOf(job).started_at || "";
      body = `<div class="engine-running"><span class="spinner"></span><div><strong>${engine === "yandex" ? "Яндекс обрабатывает снимок…" : engine === "google" ? "Google Lens загружает снимок…" : "Bing ищет совпадения…"}</strong>
        <p>${engine === "yandex" ? "Обычно 20–60 секунд. Остальные поисковики работают параллельно." : engine === "google" ? "Обычно несколько секунд." : "Обычно несколько секунд."}</p>
        ${start ? `<p class="engine-elapsed"><span class="pulse-dot"></span>прошло <span class="search-elapsed" data-start="${esc(start)}">…</span></p>` : ""}</div></div>`;
    } else if (status === "done") {
      const tags = e.tags || [];
      const results = e.results || [];
      const extraBits = [];
      if (engine === "bing" && e.query) extraBits.push(`<p class="engine-recognized">${icon("search")}Bing понял изображение как: <strong>${esc(e.query)}</strong></p>`);
      if (engine === "yandex" && results.length) extraBits.push(`<p class="tiny-note">Ссылки из выдачи могут относиться к похожим кадрам. Все адреса-кандидаты проверяются во вкладке «Место».</p>`);
      body = `${extraBits.join("")}
        <div class="engine-result-count"><span class="badge">${results.length} ${results.length === 1 ? "ссылка" : "ссылок"}</span><span class="tiny-note">${engine === "bing" ? "Веб-результаты Bing по распознанному объекту" : "Возможные страницы из выдачи"}</span></div>
        ${engineTagsHtml(tags, engine, engine === "bing" ? "Как Bing понял снимок" : "Подписи-гипотезы")}
        ${results.length ? engineResultCards(results) : `<div class="empty-state soft engine-empty"><span class="empty-art">${icon("globe")}</span><h3>Совпадений не найдено</h3><p>Для нового, изменённого или приватного фото выдача часто пустая. Используйте текст с фото, карту и детали кадра.</p></div>`}
        ${engineRawHtml(job, engine, e)}
        <div class="engine-actions"><button class="btn btn-small btn-light" data-action="start-search" data-engine="${engine}" type="button" ${globalBusy ? "disabled" : ""}>${icon("refresh")}Повторить ${esc(name)}</button></div>`;
    } else if (status === "manual") {
      const u = safeExternalUrl(e.result_url || "https://lens.google.com/");
      body = `<div class="google-manual">
        <div class="google-manual-icon">${icon("search")}</div>
        <div><h4>Google Lens принял снимок</h4><p>Google отдаёт результаты только в интерактивной странице и часто блокирует автоматический разбор. Нажмите кнопку — результаты откроются в вашем браузере. Если Google попросит подтвердить, что вы не робот, просто пройдите проверку там.</p></div>
      </div>
      <div class="engine-actions"><a class="btn btn-primary" href="${u}" target="_blank" rel="noopener noreferrer">${icon("external")}Открыть результаты Google</a>
      <a class="btn btn-light" href="https://lens.google.com/" target="_blank" rel="noopener">Google Lens вручную</a>
      <button class="btn btn-small btn-light" data-action="start-search" data-engine="google" type="button" ${globalBusy ? "disabled" : ""}>${icon("refresh")}Загрузить заново</button></div>`;
    } else {
      body = `<div class="engine-error">${icon("alert")}<div><strong>${esc(name)} не дал результатов</strong><p>${esc(e.error || "Сервис временно недоступен.")}</p></div></div>
        <div class="engine-actions"><button class="btn btn-primary" data-action="start-search" data-engine="${engine}" type="button" ${globalBusy ? "disabled" : ""}>${icon("refresh")}Попробовать ещё раз</button></div>
        ${engine === "google" ? `<p class="tiny-note">Можно открыть <a href="https://lens.google.com/" target="_blank" rel="noopener">Google Lens</a> в браузере и загрузить фото вручную.</p>` : ""}`;
    }
    return `<section class="engine-card engine-card-${engine}" data-engine="${engine}">
      <header class="engine-head">
        <div class="engine-title"><span class="engine-logo engine-logo-${engine}">${engine === "yandex" ? "Я" : engine === "google" ? "G" : "b"}</span>
          <div><h3>${esc(name)}</h3><p>${engine === "yandex" ? "Умная камера" : engine === "google" ? "Google Lens" : "Visual Search"}</p></div></div>
        <span class="source-pill ${searchStatusClass(status)}">${isBusy ? '<span class="spinner spinner-tiny"></span>' : ""}${esc(searchStatusText(status))}</span>
      </header>
      <div class="engine-body">${body}</div>
    </section>`;
  }

  function renderSearchTab(job) {
    const busy = jobBusy(job);
    const anyStarted = SEARCH_ENGINES.some((e) => engineState(job, e).status !== "not_started");
    const html = `
      <div class="panel-head">
        <div><span class="kicker">ПОИСК ПО КАРТИНКЕ</span><h2>Яндекс, Google и Bing</h2>
        <p>Три независимых визуальных поиска. Каждый загружает копию изображения в свой сервис. Ссылки, подписи и даты помогают собрать адрес-кандидат; это не подтверждение места.</p></div>
        ${!busy ? `<button class="btn btn-light" data-action="start-search" data-engine="all" type="button">${icon("refresh")}${anyStarted ? "Искать во всех трёх" : "Запустить все три"}</button>` : ""}
      </div>
      <div class="search-privacy-banner">${icon("info")}<span>При включённом поиске фото отправляется в выбранные сервисы. Это локальное приложение для личного использования: ваши файлы и история не публикуются в интернете.</span></div>
      ${SEARCH_ENGINES.map((engine) => renderSearchEngineBlock(job, engine)).join("")}
      <div class="web-alt web-alt-bottom"><span>Если автоматический поиск не сработал — откройте сервис вручную</span>${manualSourcesHtml()}</div>`;
    el.internetContent.innerHTML = html;
    updateLiveBits(job);
  }

  // ------------------------------------------------------------------ data tab

  function renderDataTab(job) {
    const meta = job.metadata;
    const f = job.file || {};
    if (!meta) {
      el.dataContent.innerHTML = `<div class="empty-state soft"><span class="spinner"></span><h3>Читаем метаданные…</h3></div>`;
      return;
    }
    const cam = meta.camera || {};
    const settings = meta.settings || {};
    const warnings = meta.warnings || [];
    const ext = (s) => `<span class="ext">${esc(s ?? "—")}</span>`;
    const cameraRows = [
      ["Производитель", cam.make], ["Модель", cam.model], ["Объектив", cam.lens],
      ["Программа обработки", cam.software], ["Автор", cam.artist], ["Авторское право", cam.copyright],
    ].filter(([, v]) => v).map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${ext(v)}</dd></div>`).join("") || `<p class="muted">Камера в метаданных не указана.</p>`;
    const settingRows = [
      ["Диафрагма", settings.aperture], ["Выдержка", settings.shutter], ["ISO", settings.iso],
      ["Фокусное расстояние", settings.focal_mm != null ? String(settings.focal_mm).replace(".", ",") + " мм" : null],
      ["35-мм эквивалент", settings.focal_35_mm ? "≈ " + settings.focal_35_mm + " мм" : null],
    ].filter(([, v]) => v != null).map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("") || `<p class="muted">Параметры съёмки не указаны.</p>`;
    const dateBits = [];
    for (const d of meta.dates || []) {
      dateBits.push(`<div class="date-record"><span class="date-record-source">${esc(d.source || "EXIF")}</span><strong>${esc(formatDateShort(d.date))}${d.time ? " · " + esc(d.time) : ""}</strong>${d.kind === "modified" ? '<span class="tiny-note">дата изменения файла, не съёмки</span>' : ""}${d.kind === "gps_utc" ? '<span class="tiny-note">UTC</span>' : ""}</div>`);
    }
    if (meta.file_times && meta.file_times.created) {
      dateBits.push(`<div class="date-record"><span class="date-record-source">Файловая система</span><strong>${esc(formatDateTime(meta.file_times.created))}</strong><span class="tiny-note">создан / изменён на диске</span></div>`);
    }
    const fields = meta.fields || [];
    const exifRows = fields.map((x) => `<tr data-exif-row data-filter="${esc((x.group + " " + x.label + " " + x.key + " " + x.value).toLowerCase())}"><td><span class="group-tag">${esc(x.group)}</span></td><td><strong>${esc(x.label)}</strong><small>${esc(x.key)}</small></td><td>${esc(x.value)}</td></tr>`).join("");
    const warningHtml = warnings.length ? `<div class="card warnings-card"><div class="card-head compact"><div><span class="kicker">ИНТЕРПРЕТАЦИЯ</span><h3>Что важно знать</h3></div>${icon("alert", "icon card-watermark")}</div><ul class="warning-list">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>` : "";
    const toc = job.ocr || {};
    const extraDates = collectDateExtras(job);
    const extraDatesHtml = extraDates.length ? `<div class="date-extras"><h4>Дополнительные даты и совпадения</h4>${extraDates.slice(0, 12).map((x) =>
      `<div class="date-extra-row"><span>${esc(x.source)}</span><strong>${esc(x.value)}</strong><small>${esc(x.note || "")}</small></div>`).join("")}</div>` : "";
    const engineStats = SEARCH_ENGINES.map((e) => `${SEARCH_NAMES[e]}: ${searchStatusText(engineState(job, e).status)}`).join(" · ");
    const searchErrors = SEARCH_ENGINES.map((e) => {
      const x = engineState(job, e);
      return x.error ? `${SEARCH_NAMES[e]}: ${x.error}` : "";
    }).filter(Boolean).join(" | ") || "—";
    const infoRows = [
      ["ID проверки", job.id], ["Создано", formatDateTime(job.created_at)], ["Обновлено", formatDateTime(job.updated_at)],
      ["SHA-256", f.sha256 || "—"], ["Формат", f.format], ["Размер", `${f.width || "?"} × ${f.height || "?"} px · ${humanSize(f.size_bytes)}`],
      ["Ориентация", "исправлена по EXIF для превью"],
      ["OCR", `${toc.engine || "OCR"}${toc.duration_ms ? " · " + formatSeconds(toc.duration_ms) : ""}`],
      ["Поиск по картинке", engineStats],
      ["Карта", "Esri (схема / спутник)"],
    ].map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("");
    el.dataContent.innerHTML = `
      <div class="panel-head">
        <div><span class="kicker">МЕТАДАННЫЕ</span><h2>Файл, EXIF и служебные данные</h2><p>Вся информация из файла собрана здесь. Её отсутствие — нормально для фото из мессенджеров; на поиск места это не влияет.</p></div>
        <a class="btn btn-light" href="/api/jobs/${encodeURIComponent(job.id)}/report" download>${icon("file")}Скачать JSON</a>
      </div>
      ${warningHtml}
      <div class="data-grid">
        <article class="card data-card"><div class="card-head compact"><div><span class="kicker">КАМЕРА</span><h3>Устройство и авторство</h3></div>${icon("camera", "icon card-watermark")}</div><dl class="kv-list">${cameraRows}</dl></article>
        <article class="card data-card"><div class="card-head compact"><div><span class="kicker">ЭКСПОЗИЦИЯ</span><h3>Параметры съёмки</h3></div>${icon("compass", "icon card-watermark")}</div><dl class="kv-list">${settingRows}</dl></article>
        <article class="card data-card data-wide"><div class="card-head compact"><div><span class="kicker">ВРЕМЯ</span><h3>Даты и часовые пояса</h3></div>${icon("clock", "icon card-watermark")}</div><div class="date-records">${dateBits.join("") || '<p class="muted">Дат в метаданных нет.</p>'}</div>${extraDatesHtml}</article>
        <article class="card data-card data-wide"><div class="card-head compact"><div><span class="kicker">ЦЕЛОСТНОСТЬ</span><h3>Файл и служебные сведения</h3></div>${icon("info", "icon card-watermark")}</div><dl class="kv-list data-file-list">${infoRows}</dl></article>
      </div>
      <div class="card exif-card">
        <div class="card-head compact"><div><span class="kicker">СЫРЫЕ ПОЛЯ</span><h3>EXIF, XMP и метаданные контейнера</h3></div><span class="badge">${fields.length} полей</span></div>
        ${fields.length ? `
          <div class="exif-tools"><div class="search-field small">${icon("search")}<input id="exifFilter" type="search" placeholder="Фильтр по полям: GPS, дата, объектив…" value="${esc(S.exifFilterValue)}" aria-label="Фильтр EXIF"></div><span class="tiny-note" id="exifCount">${fields.length} из ${fields.length}</span></div>
          <div class="exif-table-wrap"><table class="exif-table"><thead><tr><th>Группа</th><th>Поле</th><th>Значение</th></tr></thead><tbody>${exifRows}</tbody></table></div>
          <p class="tiny-note" id="exifEmpty" ${fields.length ? 'hidden' : ''}>Ничего не найдено — измените запрос.</p>` : `<p class="muted">В файле нет читаемых EXIF/XMP-полей. Это обычное дело для изображений из мессенджеров и скриншотов.</p>`}
      </div>
      <details class="raw-details"><summary>${icon("info")}Диагностика и сырой текст OCR<span class="details-hint">для отладки</span></summary>
        <dl class="kv-list diagnostic-list">
          <div><dt>Версия приложения</dt><dd>${esc(document.body.dataset.version || "")}</dd></div>
          <div><dt>Язык OCR</dt><dd>${esc(toc.lang || "")}</dd></div>
          <div><dt>Ошибка OCR</dt><dd>${esc(toc.error || "—")}</dd></div>
          <div><dt>Ошибки поиска</dt><dd>${esc(searchErrors)}</dd></div>
        </dl>
        <pre>${esc((toc.lines || []).map((l) => l.text).join("\n") || "Текст не распознан.")}</pre>
      </details>`;
    const filter = $("#exifFilter");
    if (filter) {
      const applyFilter = () => {
        S.exifFilterValue = filter.value;
        const q = filter.value.trim().toLowerCase();
        let shown = 0;
        $$("[data-exif-row]", el.dataContent).forEach((tr) => {
          const visible = !q || (tr.dataset.filter || "").includes(q);
          tr.hidden = !visible;
          if (visible) shown++;
        });
        const c = $("#exifCount"); if (c) c.textContent = `${shown} из ${fields.length}`;
        const empty = $("#exifEmpty"); if (empty) empty.hidden = shown !== 0;
      };
      filter.addEventListener("input", applyFilter);
      applyFilter();
    }
  }

  // ------------------------------------------------------------------ tabs

  function setActiveTab(tab, { skipScroll = false } = {}) {
    const allowed = ["summary", "text", "internet", "sun", "verify", "ai", "data"];
    if (!allowed.includes(tab)) return;
    const previous = S.activeTab;
    S.activeTab = tab;
    $$(".tab").forEach((btn) => {
      const on = btn.dataset.tab === tab;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    const panels = { summary: el.tabSummary, text: el.tabText, internet: el.tabInternet, sun: el.tabSun,
                     verify: el.tabVerify, ai: el.tabAi, data: el.tabData };
    for (const [k, panel] of Object.entries(panels)) panel.classList.toggle("active", k === tab);
    if (tab === "summary") {
      ensureMap();
      requestAnimationFrame(() => { if (S.map) { S.map.invalidateSize(); syncMap(); } });
    }
    if (tab === "sun") {
      maybeAutoSun();
    }
    if (tab === "verify" && S.currentJob) {
      renderVerifyTab(S.currentJob);
    }
    if (tab === "ai" && S.currentJob) {
      renderAiTab(S.currentJob);
      ensureAiStatus();
      scrollAiToBottom();
    }
    if (!skipScroll && previous !== tab) {
      // Scroll to the start of the new panel, not to the sticky tab bar
      // (scrollIntoView on a sticky element is a no-op when it is visible).
      const panel = panels[tab];
      if (panel) {
        const offset = window.innerWidth < 760 ? 96 : 108;
        const top = panel.getBoundingClientRect().top + window.scrollY - offset;
        window.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
      }
    }
  }

  // ------------------------------------------------------------------ map & geocode

  const MAP_STYLES = {
    map: {
      url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
      options: { maxZoom: 19 },
      attribution: "© Esri — Sources: Esri, HERE, Garmin, USGS, Intermap, INCREMENT P, NRCan, Esri Japan, METI, Esri China (Hong Kong), Esri Korea, Esri (Thailand), NGCC, © OpenStreetMap contributors, and the GIS User Community",
    },
    satellite: {
      url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      options: { maxZoom: 19 },
      labels: "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}",
      attribution: "© Esri — Source: Esri, Vantor, Earthstar Geographics, and the GIS User Community",
    },
  };

  function applyMapLayer(kind) {
    if (!MAP_STYLES[kind]) return;
    S.mapLayer = kind;
    $$(".map-layer").forEach((b) => b.classList.toggle("active", b.dataset.layer === kind));
    const attr = $("#mapAttribution");
    if (attr) attr.textContent = MAP_STYLES[kind].attribution;
    if (!S.map) return;
    try {
      if (S.tileLayer) S.map.removeLayer(S.tileLayer);
      if (S.mapLabelLayer) { S.map.removeLayer(S.mapLabelLayer); S.mapLabelLayer = null; }
      const def = MAP_STYLES[kind];
      // Esri ArcGIS Online tiles work without a key for this lightweight local
      // app. OpenStreetMap's volunteer tile servers blocked it, and CARTO's
      // free raster endpoint now returns "API KEY REQUIRED" placeholder tiles.
      S.tileLayer = L.tileLayer(def.url, def.options).addTo(S.map);
      if (def.labels) {
        S.mapLabelLayer = L.tileLayer(def.labels, { maxZoom: 19, opacity: 0.9 }).addTo(S.map);
      }
      // Keep attribution visible in our footer (the built-in control is disabled).
      S.tileLayer.bringToBack();
    } catch (_) { /* keep existing layer if a provider constructor fails */ }
  }

  function ensureMap() {
    if (S.map || !L) return;
    try {
      S.map = L.map("map", {
        zoomControl: true, attributionControl: false, minZoom: 2, worldCopyJump: true,
        preferCanvas: true,
      });
      S.markers = L.layerGroup().addTo(S.map);
      S.map.setView([48, 25], 3);
      S.map.createPane("pinPane");
      S.map.getPane("pinPane").style.zIndex = "650";
      S.map.getPane("pinPane").style.pointerEvents = "none";
      applyMapLayer(S.mapLayer);
    } catch (err) {
      S.map = null;
    }
  }

  function markerIcon(kind) {
    return L.divIcon({
      className: "geosled-marker",
      html: `<span class="map-pin map-pin-${kind}"><span></span></span>`,
      iconSize: [38, 48], iconAnchor: [19, 45], popupAnchor: [0, -40],
    });
  }

  function clearMapMarkers() {
    if (!S.map || !S.markers) return;
    S.markers.clearLayers();
    S.primaryMarker = null; S.candidateMarker = null;
  }

  function syncMap() {
    ensureMap();
    if (!S.map || !S.currentJob) return;
    const job = S.currentJob;
    clearMapMarkers();
    const gps = job.metadata && job.metadata.gps;
    const primaryLoc = job.location && job.location.primary;
    if (!gps && primaryLoc && primaryLoc.lat != null && primaryLoc.lon != null) {
      if (!S.geoSelection || S.geoSelection.autoLocation) {
        S.geoSelection = candidateToSelection(primaryLoc, true);
      }
    } else if (S.geoSelection && S.geoSelection.autoLocation) {
      S.geoSelection = null;
    }
    if (gps) {
      const p = L.latLng(gps.lat, gps.lon);
      const addr = job.geo && job.geo.address;
      const popup = `<strong>Координаты из EXIF GPS</strong><br>${esc(coords(gps.lat, gps.lon))}${addr && addr.label ? "<br>" + esc(addr.label) : ""}`;
      S.primaryMarker = L.marker(p, { icon: markerIcon("primary"), pane: "pinPane", keyboard: false });
      S.primaryMarker.bindPopup(popup).addTo(S.markers);
    }
    if (S.geoSelection) {
      const g = S.geoSelection;
      const p = L.latLng(g.lat, g.lon);
      S.candidateMarker = L.marker(p, { icon: markerIcon("candidate"), pane: "pinPane", keyboard: false });
      const popupTitle = g.autoLocation ? "Кандидат по открытым данным" : "Проверочная точка";
      const popupNote = g.autoLocation ? "Это кандидат, а не координаты из файла." : "Это результат поиска OSM, не координаты из файла.";
      S.candidateMarker.bindPopup(`<strong>${popupTitle}</strong><br>${esc(g.name || "")}${g.display_name ? "<br>" + esc(g.display_name) : ""}<br>${esc(coords(g.lat, g.lon))}<br><span class="popup-note">${popupNote}</span>`).addTo(S.markers);
    }
    const verifyOsm = (S.verify && S.verify.jobId === job.id && S.verify.osmResults
      && Array.isArray(S.verify.osmResults.results)) ? S.verify.osmResults.results : [];
    if (verifyOsm.length) {
      verifyOsm.forEach((o) => {
        if (o.lat == null || o.lon == null) return;
        const mk = L.circleMarker([o.lat, o.lon], {
          radius: 6, color: "#1f4437", weight: 2, fillColor: "#f2c45e", fillOpacity: 0.95,
        });
        mk.bindTooltip(`${o.name || "Объект OSM"} · ${Math.round(Number(o.distance_m) || 0)} м`, {
          direction: "top", offset: [0, -4], opacity: 0.96,
        });
        mk.bindPopup(`<strong>${esc(o.name || "Объект OSM")}</strong><br>${esc(o.category || "")}<br>${esc(coords(o.lat, o.lon))} · ${Math.round(Number(o.distance_m) || 0)} м от точки<br><span class="popup-note">Источник: OpenStreetMap / Overpass.</span>`);
        mk.addTo(S.markers);
      });
    }
    const gpsKey = gps ? `${gps.lat},${gps.lon}` : null;
    let centeredOnGps = false;
    if (gps && S.mapCenteredGps !== gpsKey) {
      // Metadata arrives after the first job render; do not get stuck on the
      // initial world view. Center again only when the GPS key changes.
      S.map.setView([gps.lat, gps.lon], 15);
      S.mapCenteredGps = gpsKey;
      centeredOnGps = true;
    } else if (!gps && S.geoSelection && S.geoSelection.autoLocation) {
      const autoKey = `${S.geoSelection.lat},${S.geoSelection.lon}`;
      if (S.mapCenteredAuto !== autoKey) {
        S.map.setView([S.geoSelection.lat, S.geoSelection.lon], 14);
        S.mapCenteredAuto = autoKey;
      }
    } else if (!gps && S.mapJobId !== job.id) {
      S.map.setView([48, 25], 3);
    }
    S.mapJobId = job.id;
    if (centeredOnGps && S.primaryMarker) S.primaryMarker.openPopup();
    const legendBits = [];
    if (gps) legendBits.push("зелёная метка — координаты из EXIF GPS");
    if (S.geoSelection) legendBits.push(S.geoSelection.autoLocation
      ? "оранжевая метка — адрес-кандидат по открытым данным"
      : "оранжевая метка — проверочная точка из поиска OSM");
    if (verifyOsm.length) legendBits.push(`жёлтые точки — ${verifyOsm.length} объектов OSM рядом`);
    if (!legendBits.length) legendBits.push("Введите адрес или место выше, чтобы поставить проверочную точку.");
    el.mapLegend.textContent = legendBits.join(" · ");
    renderCandidateActions();
    requestAnimationFrame(() => { if (S.map) S.map.invalidateSize(); });
  }

  function renderCandidateActions() {
    if (!S.geoSelection) { el.mapCandidateActions.innerHTML = ""; return; }
    const g = S.geoSelection;
    const kicker = g.autoLocation ? "КАНДИДАТ ПО ОТКРЫТЫМ ДАННЫМ · НЕ ИЗ EXIF" : "ПРОВЕРОЧНАЯ ТОЧКА · НЕ ИЗ EXIF";
    const addressLine = g.display_name || "";
    el.mapCandidateActions.innerHTML = `<div class="candidate-chip">
      <span class="candidate-pin">${icon("pin")}</span>
      <div class="candidate-copy"><span class="candidate-kicker">${kicker}</span><strong>${esc(g.name || addressLine || "Место")}</strong><small>${esc(addressLine ? addressLine : coords(g.lat, g.lon))}${g.type_label ? " · " + esc(g.type_label) : ""}</small></div>
      <div class="candidate-actions">
        <button class="mini-btn" data-action="copy-candidate" type="button">${icon("copy")}<span>Координаты</span></button>
        <button class="mini-btn" data-action="use-candidate-sun" type="button">${icon("sun")}<span>Солнце</span></button>
        <a class="mini-btn" href="${osmUrl(g.lat, g.lon)}" target="_blank" rel="noopener">${icon("external")}<span>OSM</span></a>
      </div></div>`;
  }

  function parseCoordsQuery(q) {
    const m = /^\s*(-?\d{1,3}(?:[.,]\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:[.,]\d+)?)\s*$/.exec(q);
    if (!m) return null;
    const lat = Number(m[1].replace(",", ".")), lon = Number(m[2].replace(",", "."));
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
    return { lat, lon };
  }

  function renderGeoResults() {
    if (!S.geoResults.length) { el.mapSearchResults.innerHTML = ""; return; }
    const chosen = S.geoSelection;
    el.mapSearchResults.innerHTML = `<div class="geo-results-head"><span>Найдено в OpenStreetMap: ${S.geoResults.length}</span><span class="tiny-note">нажмите, чтобы поставить точку</span></div>` +
      S.geoResults.map((g, i) => {
        const active = chosen && chosen.id && g.id === chosen.id;
        return `<button class="geo-result${active ? " selected" : ""}" data-action="pick-geo" data-index="${i}" type="button">
          <span class="geo-result-icon">${icon("pin")}</span><span class="geo-result-copy"><strong>${esc(g.name || g.display_name)}</strong><small>${esc(g.display_name)}</small></span>
          <span class="geo-result-type">${esc(g.type_label || "")}</span></button>`;
      }).join("");
  }

  async function runGeocode(rawQuery, { quiet = false } = {}) {
    const q = String(rawQuery || "").trim();
    if (q.length < 2) { toast("Введите название места, адрес или координаты.", "error"); return; }
    const parsed = parseCoordsQuery(q);
    if (parsed) {
      S.geoResults = [{ id: "manual:coords", name: `${parsed.lat.toFixed(5)}, ${parsed.lon.toFixed(5)}`, display_name: "Координаты введены вручную", lat: parsed.lat, lon: parsed.lon, type_label: "координаты", address: {} }];
      S.geoSelection = S.geoResults[0];
      renderGeoResults();
      if (S.map) { S.map.setView([parsed.lat, parsed.lon], 15); syncMap(); }
      return;
    }
    const seq = ++S.geoSearchSeq;
    S.geoResults = []; S.geoSelection = null;
    el.mapSearchResults.innerHTML = `<div class="geo-loading"><span class="spinner spinner-tiny"></span>Ищем в OpenStreetMap…</div>`;
    if (S.map) syncMap();
    try {
      const data = await api(`/api/geocode?q=${encodeURIComponent(q)}`);
      if (seq !== S.geoSearchSeq) return;
      S.geoResults = data.results || [];
      if (!S.geoResults.length) {
        el.mapSearchResults.innerHTML = `<div class="geo-empty">${icon("search")}<span>Ничего не найдено. Уточните запрос: добавьте город, улицу или страну.</span></div>`;
        return;
      }
      renderGeoResults();
    } catch (err) {
      if (seq !== S.geoSearchSeq) return;
      el.mapSearchResults.innerHTML = `<div class="geo-empty error">${icon("alert")}<span>${esc(err.message || "Поиск по карте недоступен.")}</span></div>`;
      if (!quiet) toast(err.message || "Поиск по карте недоступен.", "error");
    }
  }

  function pickGeo(index) {
    const g = S.geoResults[Number(index)];
    if (!g) return;
    S.geoSelection = g;
    renderGeoResults();
    if (S.map) S.map.setView([g.lat, g.lon], Math.max(14, S.map.getZoom() || 14));
    syncMap();
    const act = el.mapCandidateActions;
    if (act) act.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  // ------------------------------------------------------------------ sun tab

  function initSunForm(job) {
    const meta = job.metadata;
    const gps = meta && meta.gps;
    const taken = meta && meta.taken_at;
    el.sunDate.value = (taken && taken.date) || localDateIso();
    el.sunTime.value = taken && taken.time ? String(taken.time).slice(0, 5) : "";
    el.sunLat.value = gps ? String(gps.lat) : "";
    el.sunLon.value = gps ? String(gps.lon) : "";
    el.sunResults.innerHTML = `<div class="empty-state soft sun-placeholder"><span class="empty-art">${icon("sun")}</span><h3>Свет можно проверить</h3><p>Заполните дату, время и координаты — ГеоСлед покажет, где было солнце, куда падала тень и какова её длина.</p></div>`;
    if (!meta) {
      el.sunHint.textContent = "";
      return;
    }
    const notes = [];
    if (taken && taken.date) notes.push("Дата съёмки подставлена из EXIF.");
    else notes.push("Дата съёмки не найдена — выбрана сегодняшняя; измените её на предполагаемую.");
    if (gps) notes.push("Координаты подставлены из EXIF GPS.");
    else notes.push("Координат в файле нет — введите широту и долготу вручную или выберите точку на вкладке «Сводка».");
    if (taken && !taken.time) notes.push("Время съёмки не найдено — укажите его вручную, чтобы проверить азимут тени.");
    el.sunHint.innerHTML = `${icon("info")}<span>${notes.map(esc).join(" ")}</span>`;
  }

  function maybeAutoSun() {
    if (S.sunAutoTried || !S.currentJob || !S.currentJob.metadata) return;
    if (el.sunLat.value && el.sunLon.value && el.sunDate.value) {
      S.sunAutoTried = true;
      runSun({ auto: true });
    }
  }

  function sunFormPayload() {
    const date = el.sunDate.value;
    const lat = el.sunLat.value.trim().replace(",", ".");
    const lon = el.sunLon.value.trim().replace(",", ".");
    const time = el.sunTime.value;
    if (!date) throw new Error("Укажите дату.");
    if (!lat || !lon) throw new Error("Укажите широту и долготу.");
    return { date, lat, lon, time };
  }

  async function runSun({ auto = false } = {}) {
    let payload;
    try { payload = sunFormPayload(); }
    catch (err) { if (!auto) toast(err.message, "error"); return; }
    const params = new URLSearchParams({ date: payload.date, lat: payload.lat, lon: payload.lon });
    if (payload.time) params.set("time", payload.time);
    const seq = (S.sunSeq = (S.sunSeq || 0) + 1);
    el.sunResults.innerHTML = `<div class="empty-state soft"><span class="spinner"></span><h3>Считаем положение Солнца…</h3></div>`;
    try {
      const data = await api(`/api/sun?${params.toString()}`);
      if (seq !== S.sunSeq) return;
      S.lastSun = data.sun;
      renderSun(data.sun);
    } catch (err) {
      if (seq !== S.sunSeq) return;
      el.sunResults.innerHTML = `<div class="notice notice-error">${icon("alert")}<div><h3>Расчёт не удался</h3><p>${esc(err.message || "Проверьте дату и координаты.")}</p></div></div>`;
      if (!auto) toast(err.message || "Расчёт не удался.", "error");
    }
  }

  function formatDayLength(min) {
    if (min == null) return "—";
    const m = Math.round(min);
    return `${Math.floor(m / 60)} ч ${m % 60} мин`;
  }

  function dialPoint(cx, cy, radius, azimuthDeg) {
    const a = (Number(azimuthDeg) || 0) * Math.PI / 180;
    return [cx + radius * Math.sin(a), cy - radius * Math.cos(a)];
  }

  function sunDialSvg(sun) {
    const cx = 160, cy = 160;
    const s = sun.sun || {};
    let ticks = "";
    for (let deg = 0; deg < 360; deg += 15) {
      const major = deg % 90 === 0;
      const mid = deg % 45 === 0;
      const [x1, y1] = dialPoint(cx, cy, 116, deg);
      const [x2, y2] = dialPoint(cx, cy, major ? 101 : mid ? 106 : 110, deg);
      ticks += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" class="dial-tick${major ? " major" : ""}"/>`;
    }
    let cardinals = "";
    for (const [deg, label] of [[0, "С"], [90, "В"], [180, "Ю"], [270, "З"]]) {
      const [x, y] = dialPoint(cx, cy, 133, deg);
      cardinals += `<text x="${x.toFixed(1)}" y="${(y + 4).toFixed(1)}" text-anchor="middle" class="dial-cardinal">${label}</text>`;
    }
    let shadow = "", sunMark = "", origin = `<circle cx="${cx}" cy="${cy}" r="4" fill="#f8f4ea" stroke="#1f4437" stroke-width="2"/>`;
    if (s.azimuth != null) {
      const [sx, sy] = dialPoint(cx, cy, 84, s.azimuth);
      const [hx, hy] = dialPoint(cx, cy, 55, s.shadow_azimuth != null ? s.shadow_azimuth : (s.azimuth + 180) % 360);
      if (s.shadow_azimuth != null) {
        shadow = `<line x1="${cx}" y1="${cy}" x2="${hx.toFixed(1)}" y2="${hy.toFixed(1)}" class="dial-shadow" marker-end="url(#shadowArrow)"/>`;
      }
      const below = s.above_horizon === false;
      sunMark = `<g class="${below ? "dial-sun-below" : ""}"><circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="20" class="dial-sun-glow"/><circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="8" class="dial-sun-dot"/></g>`;
    }
    return `<svg viewBox="0 0 320 320" class="sun-dial-svg" role="img" aria-label="Компас: азимут солнца ${esc(s.azimuth ?? "—")} градусов">
      <defs><marker id="shadowArrow" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 8 5 L 0 9 z" fill="#c7772c"/></marker>
      <radialGradient id="dialHalo" cx="50%" cy="50%" r="50%"><stop offset="0%" stop-color="#f7d577" stop-opacity=".28"/><stop offset="100%" stop-color="#f7d577" stop-opacity="0"/></radialGradient></defs>
      <circle cx="${cx}" cy="${cy}" r="148" fill="url(#dialHalo)"/>
      <circle cx="${cx}" cy="${cy}" r="116" class="dial-ring"/><circle cx="${cx}" cy="${cy}" r="76" class="dial-ring thin"/><circle cx="${cx}" cy="${cy}" r="30" class="dial-ring thin"/>
      ${ticks}${shadow}${cardinals}${origin}${sunMark}
    </svg>`;
  }

  function sunCurveSvg(sun) {
    const curve = sun.curve || [];
    if (!curve.length) return "";
    const W = 860, plotL = 54, plotR = 832, plotT = 22, plotB = 202;
    const H = 242;
    const xFor = (minutes) => plotL + (minutes / 1440) * (plotR - plotL);
    const yFor = (el) => plotT + ((90 - Math.max(-90, Math.min(90, el))) / 180) * (plotB - plotT);
    const parseTime = (t) => { const [h, m] = String(t).split(":").map(Number); return (h || 0) * 60 + (m || 0); };
    let grid = "";
    for (const elv of [-60, -30, 0, 30, 60]) {
      const y = yFor(elv);
      grid += `<line x1="${plotL}" y1="${y.toFixed(1)}" x2="${plotR}" y2="${y.toFixed(1)}" class="${elv === 0 ? "curve-horizon" : "curve-grid"}"/>
        <text x="${plotL - 10}" y="${(y + 4).toFixed(1)}" text-anchor="end" class="curve-axis-label">${elv > 0 ? "+" : ""}${elv}°</text>`;
    }
    for (const h of [0, 6, 12, 18, 24]) {
      const x = xFor(h * 60);
      grid += `<line x1="${x.toFixed(1)}" y1="${plotT}" x2="${x.toFixed(1)}" y2="${plotB}" class="curve-grid vertical"/>
        <text x="${x.toFixed(1)}" y="${plotB + 22}" text-anchor="middle" class="curve-axis-label">${pad2(h)}:00</text>`;
    }
    const pts = curve.map((p) => [xFor(parseTime(p.time)), yFor(p.elevation), p]);
    const line = "M " + pts.map(([x, y]) => `${x.toFixed(1)} ${y.toFixed(1)}`).join(" L ");
    const area = line + ` L ${xFor(1440).toFixed(1)} ${yFor(0).toFixed(1)} L ${xFor(0).toFixed(1)} ${yFor(0).toFixed(1)} Z`;
    let marker = "";
    if (sun.sun) {
      const minutes = parseTime(sun.time || "12:00");
      const x = xFor(minutes), y = yFor(sun.sun.elevation);
      marker = `<line x1="${x.toFixed(1)}" y1="${plotT}" x2="${x.toFixed(1)}" y2="${plotB}" class="curve-time-line"/>
        <circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="12" class="curve-sun-glow"/><circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" class="curve-sun-dot"/>`;
    }
    return `<svg viewBox="0 0 ${W} ${H}" class="sun-curve-svg" role="img" aria-label="График высоты солнца за сутки">
      <defs><linearGradient id="curveFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stop-color="#f3c669" stop-opacity=".55"/><stop offset="100%" stop-color="#f3c669" stop-opacity="0"/></linearGradient></defs>
      ${grid}${area ? `<path d="${area}" fill="url(#curveFill)"/>` : ""}<path d="${line}" class="curve-line"/>${marker}
    </svg>`;
  }

  function renderSun(sun) {
    if (!sun) return;
    const s = sun.sun;
    const dateLabel = formatDateRu(sun.date, { weekday: true });
    let dayFacts = `<div class="sun-dayfacts">
      <div><span>Восход</span><strong>${esc(sun.sunrise || "—")}</strong></div>
      <div><span>Закат</span><strong>${esc(sun.sunset || "—")}</strong></div>
      <div><span>Солнечный полдень</span><strong>${esc(sun.solar_noon || "—")}</strong></div>
      <div><span>Длина дня</span><strong>${formatDayLength(sun.day_length_min)}</strong></div>
    </div>`;
    let html = "";
    if (sun.polar) {
      const text = sun.polar_kind === "day" ? "Полярный день: солнце не заходит за горизонт."
        : sun.polar_kind === "night" ? "Полярная ночь: солнце не поднимается над горизонтом."
          : "В этот день солнце почти не заходит — световой режим полярных широт.";
      html += `<div class="notice notice-warm">${icon("sun")}<div><h3>${esc(text)}</h3><p>Восход и закат для этой даты не определены. Ниже показан суточный ход высоты солнца.</p></div></div>`;
    }
    html += `<div class="sun-summary-grid">`;
    html += `<article class="card sun-dial-card">
      <div class="card-head compact"><div><span class="kicker">${esc(sun.date)}</span><h3>${s && sun.time ? "Солнце в " + esc(sun.time) : "Компас"}</h3></div><span class="badge">${esc(sun.timezone)} · ${esc(offsetLabel(sun.offset))}</span></div>`;
    if (s) {
      html += `<div class="dial-wrap">${sunDialSvg(sun)}</div>
        <div class="dial-legend"><span><i class="legend-dot legend-sun"></i>Солнце</span><span><i class="legend-line"></i>Направление тени</span></div>
        ${s.above_horizon ? "" : `<p class="inline-warning">${icon("info")}В это время солнце под горизонтом — теней на открытой местности быть не может.</p>`}`;
    } else {
      html += `<div class="dial-empty">${icon("clock")}<span>Время не указано — показать азимут и тень нельзя.</span></div>`;
    }
    html += `</article><div class="sun-facts">`;
    if (s) {
      const shadowLabel = s.shadow_azimuth_label ? `на ${esc(s.shadow_azimuth_label)}` : "—";
      html += `
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("compass")}</span><span class="sun-fact-label">Азимут Солнца</span><strong>${esc(s.azimuth)}°</strong><small>${esc(s.azimuth_label || "")}</small></article>
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("sun")}</span><span class="sun-fact-label">Высота над горизонтом</span><strong>${esc(s.elevation)}°</strong><small>${s.above_horizon ? "солнце видно" : "солнце под горизонтом"}</small></article>
        <article class="card sun-fact sun-fact-shadow"><span class="sun-fact-icon">${icon("arrow-right")}</span><span class="sun-fact-label">Тень падает</span><strong>${s.shadow_azimuth != null ? esc(s.shadow_azimuth) + "°" : "—"}</strong><small>${shadowLabel}</small></article>
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("pin")}</span><span class="sun-fact-label">Длина тени</span><strong>${s.shadow_length_ratio != null ? esc(String(s.shadow_length_ratio).replace(".", ",")) + "×" : "—"}</strong><small>${s.shadow_length_ratio != null ? "высоты объекта" : "нет данных"}</small></article>`;
    } else {
      html += `<article class="card sun-fact"><span class="sun-fact-icon">${icon("sun")}</span><span class="sun-fact-label">Восход</span><strong>${esc(sun.sunrise || "—")}</strong><small>местное время</small></article>
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("sun")}</span><span class="sun-fact-label">Закат</span><strong>${esc(sun.sunset || "—")}</strong><small>местное время</small></article>
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("clock")}</span><span class="sun-fact-label">Длина дня</span><strong>${formatDayLength(sun.day_length_min)}</strong><small>${esc(sun.timezone)}</small></article>
        <article class="card sun-fact"><span class="sun-fact-icon">${icon("compass")}</span><span class="sun-fact-label">Полдень</span><strong>${esc(sun.solar_noon || "—")}</strong><small>местное время</small></article>`;
    }
    html += `</div></div>`;
    html += `<article class="card sun-curve-card">
      <div class="card-head compact"><div><span class="kicker">${esc(dateLabel)}</span><h3>Ход солнца за сутки</h3></div><span class="badge">высота, °</span></div>
      <div class="curve-wrap">${sunCurveSvg(sun)}</div>
      ${dayFacts}
    </article>`;
    html += `<article class="card sun-advice">
      <span class="sun-advice-icon">${icon("info")}</span>
      <div><h3>Как проверить версию</h3>
        <ol>
          <li>Оцените на фото направление тени: от объекта к его тёмному концу. Например, если тень уходит на северо-восток, солнце должно быть на юго-западе.</li>
          <li>Сравните с рассчитанным азимутом Солнца и направлением тени выше. Учитывайте, что направление «верх» на снимке не равно северу.</li>
          <li>Длинная тень при низком солнце и короткая в полдень помогают отсечь неподходящее время или дату. Совпадение света — лишь один признак, не доказательство места.</li>
        </ol>
        <p class="tiny-note">Часовой пояс: ${esc(sun.timezone)}. Расчёт по координатам ${esc(coords(sun.lat, sun.lon, 5))}; часовой пояс определяется по координатам. В приграничных районах и в дни перевода часов возможна погрешность.</p>
      </div>
    </article>`;
    el.sunResults.innerHTML = html;
  }

  // ------------------------------------------------------------------ GEOINT verification
  // Evidence checks that turn a "candidate" into a testable hypothesis:
  // shadow/time geometry, weather archive, nearby OSM objects via Overpass,
  // coordinates/UTM/measurement and panorama/historical links.

  const VERIFY_PRESETS = [
    ["worship", "Церкви и храмы"], ["rail", "Железная дорога"], ["bridge", "Мосты и путепроводы"],
    ["tower", "Вышки связи"], ["power", "ЛЭП и энергетика"], ["water", "Вода и водобашни"],
    ["industrial", "Промзона и трубы"], ["transport", "Остановки и транспорт"],
    ["education", "Школы и детсады"], ["shop", "Магазины и кафе"],
    ["landmark", "Памятники и ориентиры"], ["name", "По названию в OSM"],
  ];

  function vNum(value, digits = 1) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "—";
    return n.toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function vDist(meters) {
    const n = Number(meters);
    if (!Number.isFinite(n)) return "—";
    if (Math.abs(n) < 1000) return `${Math.round(n)} м`;
    return `${(n / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} км`;
  }

  function verifyPointKey(p) {
    if (!p || p.lat == null || p.lon == null) return "";
    return `${Number(p.lat).toFixed(6)},${Number(p.lon).toFixed(6)}`;
  }

  function verifyCandidateShort(c) {
    const a = (c && c.address) || {};
    const bits = [a.street, a.house].filter(Boolean).join(", ");
    return bits || a.city || (c && c.display_name) || "кандидат";
  }

  function verifyPointFromCandidate(c, kind = "candidate") {
    const a = (c && c.address) || {};
    const detail = c.display_name || [a.country, a.region, a.city, a.street, a.house].filter(Boolean).join(", ");
    return {
      lat: Number(c.lat), lon: Number(c.lon), kind,
      label: verifyCandidateShort(c),
      detail: detail || coords(c.lat, c.lon),
    };
  }

  function verifyPointFromGps(gps) {
    return {
      lat: Number(gps.lat), lon: Number(gps.lon), kind: "gps", label: "Координаты из EXIF GPS",
      detail: `Координаты из файла: ${coords(gps.lat, gps.lon)}. Их можно проверить по тени, погоде и объектам рядом.`,
    };
  }

  function freshVerifyState(job) {
    const meta = job.metadata || {};
    const taken = meta.taken_at || {};
    const primary = job.location && job.location.primary;
    let point = null;
    let pick = null;
    if (primary) { point = verifyPointFromCandidate(primary, "primary"); pick = "primary"; }
    else if (meta.gps) { point = verifyPointFromGps(meta.gps); pick = "gps"; }
    return {
      jobId: job.id, point, pointPick: pick, mapPoint: null,
      date: taken.date || localDateIso(), time: taken.time ? String(taken.time).slice(0, 5) : "",
      _dateTouched: false, _timeTouched: false,
      shadowInputs: { height: "", shadow: "", azimuth: "" },
      shadow: null, shadowBusy: false, shadowError: null,
      weather: null, weatherBusy: false, weatherError: null,
      osmPreset: "worship", osmRadius: "500", osmQuery: "",
      osmResults: null, osmBusy: false, osmError: null,
      pointInfo: null, pointInfoKey: "", pointInfoBusy: false, pointInfoError: null,
      measureB: { lat: "", lon: "" }, measure: null, measureBusy: false, measureError: null,
    };
  }

  function resetVerifyDerived(v) {
    if (!v) return;
    v.pointInfo = null; v.pointInfoKey = ""; v.pointInfoBusy = false; v.pointInfoError = null;
    v.shadow = null; v.shadowBusy = false; v.shadowError = null;
    v.weather = null; v.weatherBusy = false; v.weatherError = null;
    v.osmResults = null; v.osmBusy = false; v.osmError = null;
    v.measure = null; v.measureBusy = false; v.measureError = null;
    v._runSeq = (v._runSeq || 0) + 1;
  }

  function ensureVerifyState(job) {
    if (!job) return null;
    const meta = job.metadata || {};
    const taken = meta.taken_at || {};
    const primary = job.location && job.location.primary;
    let v = S.verify;
    if (!v || v.jobId !== job.id) {
      v = freshVerifyState(job);
      S.verify = v;
    }
    if (!v.point) {
      if (primary) { v.point = verifyPointFromCandidate(primary, "primary"); v.pointPick = "primary"; }
      else if (meta.gps) { v.point = verifyPointFromGps(meta.gps); v.pointPick = "gps"; }
    } else if (v.pointPick === "primary" && primary) {
      const np = verifyPointFromCandidate(primary, "primary");
      if (verifyPointKey(np) !== verifyPointKey(v.point) || np.detail !== v.point.detail) {
        v.point = np;
        resetVerifyDerived(v);
      }
    } else if (v.pointPick === "gps" && meta.gps) {
      const np = verifyPointFromGps(meta.gps);
      if (verifyPointKey(np) !== verifyPointKey(v.point)) { v.point = np; resetVerifyDerived(v); }
    }
    if (v.pointPick === "gps" && primary) {
      const np = verifyPointFromCandidate(primary, "primary");
      if (verifyPointKey(np) === verifyPointKey(v.point)) {
        v.point = np;
        v.pointPick = "primary";
      }
    }
    if (!v._dateTouched) v.date = taken.date || v.date || localDateIso();
    if (!v._timeTouched) v.time = taken.time ? String(taken.time).slice(0, 5) : (v.time || "");
    return v;
  }

  function verifyPointByValue(job, value) {
    const v = S.verify;
    if (value === "primary") {
      const c = job.location && job.location.primary;
      return c ? verifyPointFromCandidate(c, "primary") : null;
    }
    if (value === "gps") {
      const g = job.metadata && job.metadata.gps;
      return g ? verifyPointFromGps(g) : null;
    }
    if (value === "map") return v && v.mapPoint ? Object.assign({}, v.mapPoint) : null;
    if (value && value.startsWith("cand:")) {
      const i = Number(value.slice(5));
      const c = ((job.location && job.location.candidates) || [])[i];
      return c ? verifyPointFromCandidate(c, "candidate") : null;
    }
    return null;
  }

  function pickVerifyPoint(value) {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || v.pointPick === value) return;
    const p = verifyPointByValue(job, value);
    if (!p) return;
    v.point = p;
    v.pointPick = value;
    resetVerifyDerived(v);
    renderVerifyTab(job);
  }

  function useVerifyMapPoint() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job) return;
    const g = S.geoSelection;
    if (!g || g.lat == null || g.lon == null) {
      toast("Сначала выберите точку на вкладке «Место»: адрес или кандидата на карте.", "info");
      return;
    }
    v.mapPoint = {
      lat: Number(g.lat), lon: Number(g.lon), kind: "map",
      label: g.name || "Точка с карты", detail: g.display_name || coords(g.lat, g.lon),
    };
    v.point = Object.assign({}, v.mapPoint);
    v.pointPick = "map";
    resetVerifyDerived(v);
    setActiveTab("verify");
    renderVerifyTab(job);
  }

  function useVerifyMeasureMapPoint() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job) return;
    const g = S.geoSelection;
    if (!g || g.lat == null || g.lon == null) {
      toast("Сначала выберите вторую точку на вкладке «Место».", "info");
      return;
    }
    v.measureB = { lat: String(Number(g.lat).toFixed(6)), lon: String(Number(g.lon).toFixed(6)) };
    v.measure = null; v.measureError = null;
    renderVerifyTab(job);
  }

  async function loadVerifyPointInfo(force = false) {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || !v.point) return;
    const key = verifyPointKey(v.point);
    if (!force && v.pointInfo && v.pointInfoKey === key) return;
    if (v.pointInfoBusy) return;
    if (!force && v.pointInfoError && v.pointInfoKey === key) return;
    v.pointInfoBusy = true;
    v.pointInfoError = null;
    if (force) { v.pointInfo = null; v.pointInfoKey = ""; }
    renderVerifyTab(job);
    try {
      const data = await api(`/api/tools/point?lat=${encodeURIComponent(v.point.lat)}&lon=${encodeURIComponent(v.point.lon)}`);
      if (S.verify !== v) return;
      v.pointInfo = data.result || {};
      v.pointInfoKey = key;
    } catch (err) {
      if (S.verify !== v) return;
      v.pointInfoError = err.message || "Не удалось получить координаты точки.";
      v.pointInfoKey = key;
    } finally {
      if (S.verify === v) {
        v.pointInfoBusy = false;
        if (S.currentJob === job) renderVerifyTab(job);
      }
    }
  }

  async function runVerifyShadow() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || !v.point || v.shadowBusy) return;
    const h = String(v.shadowInputs.height || "").trim().replace(",", ".");
    const l = String(v.shadowInputs.shadow || "").trim().replace(",", ".");
    const az = String(v.shadowInputs.azimuth || "").trim().replace(",", ".");
    if (!v.date) { toast("Укажите дату съёмки или проверки.", "error"); return; }
    if (!h || !l) { toast("Введите высоту объекта H и длину тени L.", "error"); return; }
    const params = new URLSearchParams({
      lat: String(v.point.lat), lon: String(v.point.lon), date: v.date, height: h, shadow: l,
    });
    if (v.time) params.set("time", v.time);
    if (az) params.set("azimuth", az);
    v.shadowBusy = true; v.shadowError = null;
    renderVerifyTab(job);
    try {
      const data = await api(`/api/tools/shadow?${params.toString()}`);
      if (S.verify !== v) return;
      v.shadow = data.result || null;
    } catch (err) {
      if (S.verify !== v) return;
      v.shadowError = err.message || "Не удалось проверить тень.";
      v.shadow = null;
    } finally {
      if (S.verify === v) {
        v.shadowBusy = false;
        if (S.currentJob === job) renderVerifyTab(job);
      }
    }
  }

  async function runVerifyWeather() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || !v.point || v.weatherBusy) return;
    if (!v.date) { toast("Укажите дату, за которую проверить погоду.", "error"); return; }
    const params = new URLSearchParams({
      lat: String(v.point.lat), lon: String(v.point.lon), date: v.date,
    });
    if (v.time) params.set("time", v.time);
    v.weatherBusy = true; v.weatherError = null;
    renderVerifyTab(job);
    try {
      const data = await api(`/api/tools/weather?${params.toString()}`);
      if (S.verify !== v) return;
      v.weather = data.result || null;
    } catch (err) {
      if (S.verify !== v) return;
      v.weatherError = err.message || "Не удалось получить погоду.";
      v.weather = null;
    } finally {
      if (S.verify === v) {
        v.weatherBusy = false;
        if (S.currentJob === job) renderVerifyTab(job);
      }
    }
  }

  async function runVerifyOsm() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || !v.point || v.osmBusy) return;
    const q = String(v.osmQuery || "").trim();
    if (v.osmPreset === "name" && !q) { toast("Для поиска по названию введите слово или название.", "error"); return; }
    const params = new URLSearchParams({
      lat: String(v.point.lat), lon: String(v.point.lon),
      radius: String(Number(v.osmRadius) || 500), preset: v.osmPreset, limit: "60",
    });
    if (q) params.set("q", q);
    v.osmBusy = true; v.osmError = null;
    renderVerifyTab(job);
    try {
      const data = await api(`/api/tools/overpass?${params.toString()}`);
      if (S.verify !== v) return;
      v.osmResults = data.result || null;
    } catch (err) {
      if (S.verify !== v) return;
      v.osmError = err.message || "Не удалось получить объекты OSM.";
      v.osmResults = null;
    } finally {
      if (S.verify === v) {
        v.osmBusy = false;
        if (S.currentJob === job) {
          renderVerifyTab(job);
          if (S.activeTab === "summary") syncMap();
        }
      }
    }
  }

  async function runVerifyMeasure() {
    const v = S.verify;
    const job = S.currentJob;
    if (!v || !job || !v.point || v.measureBusy) return;
    const latB = String(v.measureB.lat || "").trim().replace(",", ".");
    const lonB = String(v.measureB.lon || "").trim().replace(",", ".");
    if (!latB || !lonB) { toast("Введите широту и долготу второй точки B.", "error"); return; }
    v.measureBusy = true; v.measureError = null;
    renderVerifyTab(job);
    try {
      const params = new URLSearchParams({
        lat1: String(v.point.lat), lon1: String(v.point.lon), lat2: latB, lon2: lonB,
      });
      const data = await api(`/api/tools/measure?${params.toString()}`);
      if (S.verify !== v) return;
      v.measure = data.result || null;
    } catch (err) {
      if (S.verify !== v) return;
      v.measureError = err.message || "Не удалось измерить расстояние.";
      v.measure = null;
    } finally {
      if (S.verify === v) {
        v.measureBusy = false;
        if (S.currentJob === job) renderVerifyTab(job);
      }
    }
  }

  function verifyShadowResult(v) {
    if (v.shadowBusy) return `<div class="vresult vresult-loading"><span class="spinner"></span><span>Считаем тень по минутам…</span></div>`;
    if (v.shadowError) return `<div class="notice notice-error">${icon("alert")}<div><h3>Тень не проверена</h3><p>${esc(v.shadowError)}</p></div></div>`;
    if (!v.shadow) {
      return `<p class="vf-prompt">${icon("info")}<span>Введите H и L. Если время указано — сравним с расчётом на этот час. Если время пустое — покажем интервалы, когда такая тень возможна.</span></p>`;
    }
    const r = v.shadow;
    const tc = r.time_check;
    const inp = r.input || {};
    const level = r.verdict_level || "info";
    const markIcon = level === "good" ? "check" : level === "bad" ? "alert" : "info";
    const timeWord = r.time ? `в ${esc(r.time)}` : "интервалы";
    let html = `<div class="vresult vresult-${esc(level)}">
      <div class="vresult-verdict">${icon(markIcon)}<p>${esc(r.verdict)}</p></div>
      <div class="vresult-meta">${esc(formatDateRu(r.date, { weekday: true }))} · ${timeWord} · ${esc(r.timezone)} · допуск ±${vNum(inp.tolerance_deg, 0)}°</div>
      <div class="vstats">
        <div><span>Измерено по тени</span><strong>${vNum(inp.observed_elevation_deg)}°</strong><small>H / L = ${esc(inp.height)} / ${esc(inp.shadow)}</small></div>`;
    if (tc) {
      html += `<div><span>Расчётная высота Солнца</span><strong>${vNum(tc.sun_elevation_deg)}°</strong><small>расхождение ${vNum(tc.elevation_diff_deg)}°</small></div>
        <div><span>Тень в это время</span><strong>${tc.predicted_shadow_ratio != null ? "× " + vNum(tc.predicted_shadow_ratio, 2) : "—"}</strong><small>${tc.shadow_azimuth_deg != null ? "падает на " + vNum(tc.shadow_azimuth_deg) + "° (" + esc(tc.shadow_azimuth_label) + ")" : "солнце под горизонтом"}</small></div>`;
      if (tc.observed_azimuth_deg != null && tc.azimuth_diff_deg != null) {
        html += `<div><span>Азимут тени</span><strong>${vNum(tc.observed_azimuth_deg)}°</strong><small>расч. ${vNum(tc.shadow_azimuth_deg)}° · Δ ${vNum(tc.azimuth_diff_deg)}°</small></div>`;
      }
    }
    html += `</div>`;
    if (r.windows && r.windows.length) {
      html += `<div class="vwindows"><h4>${tc ? "Где ещё такая тень в этот день" : "Когда возможна такая тень"}</h4>`;
      r.windows.forEach((w) => {
        const match = w.azimuth_match === true;
        html += `<div class="vwindow${match ? " match" : ""}">
          <strong>${esc(w.start)}–${esc(w.end)}</strong>
          <span>высота ${vNum(w.sun_elevation_deg)}°</span>
          <span>тень → ${vNum(w.shadow_azimuth_deg)}° (${esc(w.shadow_azimuth_label)})</span>
          ${w.azimuth_diff_deg != null ? `<span>Δ азимута ${vNum(w.azimuth_diff_deg)}°</span>` : ""}
          ${match ? `<span class="vbadge">совпадает по азимуту</span>` : ""}
        </div>`;
      });
      html += `</div>`;
    } else if (!tc) {
      html += `<p class="tiny-note">В этот день на этой широте нет интервалов с нужной высотой Солнца.</p>`;
    }
    html += `<details class="vdetails"><summary>Как считается и что учесть</summary><ul class="vnotes">${(r.notes || []).map((n) => `<li>${esc(n)}</li>`).join("")}</ul></details></div>`;
    return html;
  }

  function verifyWeatherResult(v) {
    if (v.weatherBusy) return `<div class="vresult vresult-loading"><span class="spinner"></span><span>Запрашиваем погоду за дату…</span></div>`;
    if (v.weatherError) return `<div class="notice notice-error">${icon("alert")}<div><h3>Погода не загружена</h3><p>${esc(v.weatherError)}</p></div></div>`;
    if (!v.weather) return `<p class="vf-prompt">${icon("info")}<span>Погода помогает проверить снег, лёд, облачность и осадки на снимке. Архив доступен с задержкой несколько дней; для свежих дат используется смоделированный прогноз.</span></p>`;
    const r = v.weather;
    const sel = r.selected;
    const day = r.day || {};
    let html = `<div class="vresult vresult-info">
      <div class="vresult-meta">${esc(formatDateRu(r.date, { weekday: true }))} · ${esc(r.timezone || "часовой пояс места")}${r.time ? ` · время ${esc(r.time)}` : " · без времени — сводка за сутки"}</div>`;
    if (sel) {
      html += `<div class="vweather-now">
        <div class="vweather-temp">${vNum(sel.temperature_c)}°</div>
        <div class="vweather-main"><strong>${esc(sel.weather_label)}</strong><small>${esc(sel.time)} · ближайший час${r.time ? " к " + esc(r.time) : ""} · ощущается ${vNum(sel.apparent_c)}°</small></div>
      </div>
      <div class="vstats">
        <div><span>Осадки</span><strong>${vNum(sel.precipitation_mm)} мм</strong><small>снег за час ${vNum(sel.snowfall_cm)} см</small></div>
        <div><span>Снежный покров</span><strong>${sel.snow_depth_cm != null ? vNum(sel.snow_depth_cm) + " см" : "—"}</strong><small>модель высоты снега</small></div>
        <div><span>Облачность</span><strong>${vNum(sel.cloud_cover_pct, 0)}%</strong><small>0 — ясно, 100 — сплошная</small></div>
        <div><span>Ветер</span><strong>${vNum(sel.wind_kmh, 0)} км/ч</strong><small>порывы до ${vNum(sel.gust_kmh, 0)} км/ч</small></div>
        <div><span>Влажность</span><strong>${vNum(sel.humidity_pct, 0)}%</strong><small>${esc(sel.weather_label)}</small></div>
      </div>`;
    }
    html += `<div class="vdayfacts">
      <div><span>За сутки</span><strong>${vNum(day.temp_min_c)}…${vNum(day.temp_max_c)}°C</strong></div>
      <div><span>Осадки</span><strong>${vNum(day.precipitation_total_mm)} мм</strong></div>
      <div><span>Снег</span><strong>${vNum(day.snowfall_total_cm)} см</strong></div>
      <div><span>Покров макс.</span><strong>${day.snow_depth_max_cm != null ? vNum(day.snow_depth_max_cm) + " см" : "—"}</strong></div>
      <div><span>Облачность</span><strong>${vNum(day.cloud_mean_pct, 0)}%</strong></div>
      <div><span>Ветер макс.</span><strong>${vNum(day.wind_max_kmh, 0)} км/ч</strong></div>
    </div>`;
    const hours = (r.hours || []).filter((h) => Number(h.time.slice(0, 2)) % 3 === 0);
    if (hours.length) {
      html += `<details class="vdetails"><summary>Погода по часам (каждые 3 часа)</summary>
        <div class="vhourly-wrap"><table class="vhourly"><thead><tr><th>Час</th><th>t°</th><th>Осадки</th><th>Снег</th><th>Облака</th><th>Ветер</th></tr></thead><tbody>` +
        hours.map((h) => `<tr><td>${esc(h.time)}</td><td>${vNum(h.temperature_c)}°</td><td>${vNum(h.precipitation_mm)} мм</td><td>${vNum(h.snowfall_cm)} см</td><td>${vNum(h.cloud_cover_pct, 0)}%</td><td>${vNum(h.wind_kmh, 0)} км/ч</td></tr>`).join("") +
        `</tbody></table></div></details>`;
    }
    html += `<p class="vsource">${esc(r.source_label || "")}. ${esc(r.note || "")}${r.cached ? " <em>(из локального кеша)</em>" : ""}</p>`;
    if (r.warning) html += `<p class="inline-warning">${icon("info")}${esc(r.warning)}</p>`;
    html += `</div>`;
    return html;
  }

  function verifyOsmResult(v) {
    if (v.osmBusy) return `<div class="vresult vresult-loading"><span class="spinner"></span><span>Спрашиваем Overpass API… публичные серверы иногда отвечают 10–30 секунд.</span></div>`;
    if (v.osmError) return `<div class="notice notice-error">${icon("alert")}<div><h3>Overpass не ответил</h3><p>${esc(v.osmError)}</p></div></div>`;
    if (!v.osmResults) return `<p class="vf-prompt">${icon("info")}<span>Выберите набор объектов и радиус. Overpass найдёт в OpenStreetMap церкви, железную дорогу, вышки, мосты, магазины и другие ориентиры рядом с точкой — это один из самых сильных независимых признаков.</span></p>`;
    const r = v.osmResults;
    const items = r.results || [];
    let html = `<div class="osm-meta"><span>${icon("map")}Найдено: <strong>${items.length}</strong>${r.truncated ? " (лимит)" : ""} · радиус ${vNum(r.radius, 0)} м · ${esc(r.preset_label || "")}${r.cached ? " · из кеша" : ""}</span>
      <span class="osm-meta-btns"><button class="mini-btn" type="button" data-action="verify-osm-show-map">${icon("map")}<span>Показать все на карте</span></button><button class="mini-btn" type="button" data-action="verify-osm-clear">${icon("x")}<span>Очистить</span></button></span></div>`;
    if (r.stale && r.warning) html += `<p class="inline-warning">${icon("info")}${esc(r.warning)}</p>`;
    if (!items.length) {
      html += `<div class="vempty-inline">${icon("search")}<div><strong>Ничего не найдено в радиусе ${vNum(r.radius, 0)} м.</strong><p>Увеличьте радиус, выберите другой набор или проверьте, что в этой стране OSM достаточно подробен. Отсутствие объекта в OSM не доказывает, что его нет в реальности.</p></div></div>`;
    } else {
      const osmItemHtml = (o, i) => {
        const tags = o.tags || {};
        const tagBits = Object.entries(tags).filter(([k]) => !["name", "name:ru", "name:en"].includes(k)).slice(0, 5)
          .map(([k, val]) => `<span class="vtag">${esc(k)}: ${esc(val)}</span>`).join("");
        return `<div class="osm-item">
          <span class="osm-num">${i + 1}</span>
          <div class="osm-copy"><strong>${esc(o.name || "Объект OSM")}</strong>
            <small>${esc(o.category || "")} · ${vDist(o.distance_m)} от точки · ${esc(o.osm_type)}/${esc(o.osm_id)}</small>
            <div class="osm-tags">${tagBits}</div></div>
          <div class="osm-actions"><button class="mini-btn" type="button" data-action="verify-osm-focus" data-index="${i}">${icon("pin")}<span>На карте</span></button><a class="mini-btn" href="${esc(safeExternalUrl(o.osm_url))}" target="_blank" rel="noopener">${icon("external")}<span>OSM</span></a></div>
        </div>`;
      };
      const firstPart = items.slice(0, 12);
      const restPart = items.slice(12);
      html += `<div class="osm-list">${firstPart.map((o) => osmItemHtml(o, items.indexOf(o))).join("")}</div>`;
      if (restPart.length) {
        html += `<details class="vdetails osm-more"><summary>Показать остальные ${restPart.length} объектов</summary><div class="osm-list">${restPart.map((o) => osmItemHtml(o, items.indexOf(o))).join("")}</div></details>`;
      }
    }
    html += `<p class="vsource">Источник: ${esc(r.source || "OpenStreetMap")}${r.endpoint ? " · " + esc(r.endpoint) : ""}. Объекты OSM могут отсутствовать или быть устаревшими — проверяйте по панораме и снимку.</p>`;
    return html;
  }

  function verifyCoordsResult(v) {
    if (v.pointInfoBusy) return `<div class="vresult vresult-loading"><span class="spinner"></span><span>Считаем координаты, UTM и высоту…</span></div>`;
    if (v.pointInfoError) return `<div class="notice notice-error">${icon("alert")}<div><h3>Координаты не получены</h3><p>${esc(v.pointInfoError)}</p><button class="btn btn-light btn-small" type="button" data-action="verify-retry-point">${icon("refresh")}Повторить</button></div></div>`;
    const info = v.pointInfo;
    if (!info) return `<p class="vf-prompt">${icon("info")}<span>Координаты в десятичном виде, DMS и UTM пригодятся для GeoHack, GIS и ручного ввода в другие карты.</span></p>`;
    const copy = (text, label) => `<button class="mini-btn" type="button" data-action="copy-plain" data-text="${esc(text)}">${icon("copy")}<span>${esc(label)}</span></button>`;
    const utm = info.utm || null;
    return `<div class="vcoord-grid">
      <div class="vcoord-item"><span>Десятичные градусы</span><strong class="mono">${esc(info.decimal || "")}</strong>${copy(info.decimal || "", "Копировать")}</div>
      <div class="vcoord-item"><span>Градусы · минуты · секунды</span><strong>${esc(info.dms_text || "")}</strong>${copy(info.dms_text || "", "Копировать")}</div>
      <div class="vcoord-item"><span>UTM</span><strong class="mono">${utm ? esc(utm.text || "") : "—"}</strong>${utm ? copy(utm.text || "", "Копировать") : ""}</div>
      <div class="vcoord-item"><span>Высота (DEM)</span><strong>${info.elevation_m != null ? vNum(info.elevation_m, 0) + " м" : "нет данных"}</strong><small>${esc(info.elevation_note || "")}</small></div>
      <div class="vcoord-item"><span>Часовой пояс</span><strong>${esc(info.timezone || "не определён")}</strong><small>по координатам; проверяйте на границах</small></div>
    </div>`;
  }

  function verifyMeasureResult(v) {
    if (v.measureBusy) return `<div class="vresult vresult-loading"><span class="spinner"></span><span>Считаем геодезическое расстояние…</span></div>`;
    if (v.measureError) return `<div class="notice notice-error">${icon("alert")}<div><h3>Не удалось измерить</h3><p>${esc(v.measureError)}</p></div></div>`;
    if (!v.measure) return `<p class="vf-prompt">${icon("info")}<span>Вторая точка пригодится, чтобы оценить ширину улицы, расстояние до перекрёстка или до ориентира. Азимут — от точки проверки к точке B.</span></p>`;
    const m = v.measure;
    return `<div class="vresult vresult-info">
      <div class="vstats">
        <div><span>Расстояние</span><strong>${vDist(m.distance_m)}</strong><small>≈ ${vNum(m.distance_m, 0)} м по WGS84</small></div>
        <div><span>Азимут A → B</span><strong>${vNum(m.bearing_deg)}°</strong><small>${esc(m.bearing_label || "")}</small></div>
        <div><span>Обратный азимут</span><strong>${vNum(m.back_bearing_deg)}°</strong><small>${esc(m.back_bearing_label || "")}</small></div>
      </div>
      <p class="tiny-note">A: ${esc(coords(m.lat1, m.lon1))} · B: ${esc(coords(m.lat2, m.lon2))}</p>
    </div>`;
  }

  function verifyLinkGroups(lat, lon, date, time) {
    const la = Number(lat), lo = Number(lon);
    const latS = la.toFixed(6), lonS = lo.toFixed(6);
    const d = /^\d{4}-\d{2}-\d{2}$/.test(String(date || "")) ? date : localDateIso();
    const t = /^\d{2}:\d{2}$/.test(String(time || "")) ? time : "12:00";
    const lonW = lo - 0.02, lonE = lo + 0.02, latS2 = la - 0.016, latN2 = la + 0.016;
    const ns = la >= 0 ? "N" : "S", ew = lo >= 0 ? "E" : "W";
    const latAbs = Math.abs(la).toFixed(6), lonAbs = Math.abs(lo).toFixed(6);
    return [
      { title: "Карты", items: [
        ["Яндекс.Карты", `https://yandex.ru/maps/?ll=${lo.toFixed(6)}%2C${la.toFixed(6)}&z=16`],
        ["Google Maps", `https://www.google.com/maps/@${latS},${lonS},17z`],
        ["2ГИС", `https://2gis.ru/geo/${lonS},${latS}?m=${lonS}%2C${latS}%2F17`],
        ["OpenStreetMap", `https://www.openstreetmap.org/?mlat=${latS}&mlon=${lonS}#map=17/${latS}/${lonS}`],
        ["F4map 3D", `https://f4map.com/?lat=${latS}&lon=${lonS}&zoom=17`],
        ["Wikimapia", `http://wikimapia.org/#lang=ru&lat=${latS}&lon=${lonS}&z=16&m=b`],
        ["GeoHack", `https://geohack.toolforge.org/geohack.php?language=ru&params=${latAbs}_${ns}_${lonAbs}_${ew}_type:landmark`],
      ]},
      { title: "Панорамы и камеры", items: [
        ["Яндекс.Панорамы", `https://yandex.ru/maps/?ll=${lo.toFixed(6)}%2C${la.toFixed(6)}&z=17&l=stv%2Csta&panorams_direction=0`],
        ["Google Street View", `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${latS},${lonS}`],
        ["Mapillary", `https://www.mapillary.com/app/?lat=${latS}&lng=${lonS}&z=15.5`],
        ["KartaView", `https://kartaview.org/map/@${latS},${lonS},16z`],
      ]},
      { title: "Спутник и исторические снимки", items: [
        ["Google Earth", `https://earth.google.com/web/@${latS},${lonS},100a,800d,30y,0h,0t,0r`],
        ["Esri Wayback", `https://livingatlas.arcgis.com/wayback/#ext=${lonW.toFixed(3)},${latS2.toFixed(3)},${lonE.toFixed(3)},${latN2.toFixed(3)}`],
        ["NASA Worldview", `https://worldview.earthdata.nasa.gov/?v=${lonW.toFixed(3)},${latS2.toFixed(3)},${lonE.toFixed(3)},${latN2.toFixed(3)}&t=${d}`],
      ]},
      { title: "Свет, тени и время", items: [
        ["SunCalc", `https://www.suncalc.org/#/${latS},${lonS},17/${d}/${t}/1/0`],
        ["Shademap", `https://shademap.app/@${latS},${lonS},17z`],
        ["Shadow Finder (Bellingcat)", "https://colab.research.google.com/github/bellingcat/ShadowFinder/blob/main/ShadowFinder.ipynb"],
      ]},
    ];
  }

  function verifyLinksCard(v) {
    const groups = verifyLinkGroups(v.point.lat, v.point.lon, v.date, v.time);
    return `<article class="card vf-card vf-links-card">
      <div class="card-head compact"><div><span class="kicker">РУЧНАЯ СВЕРКА</span><h3>Карты, панорамы и исторические снимки</h3></div><span class="badge">открываются в браузере</span></div>
      <p class="vf-card-desc">Ссылки построены для выбранной точки и даты. Панорамы Google/Яндекс/Mapillary и архивные снимки — независимые источники: сравните фасад, крышу, дорожные знаки, остановки и ограждения. Совпадение ракурса важнее общего «похоже».</p>
      ${groups.map((g) => `<div class="vlink-group"><h4>${esc(g.title)}</h4><div class="vlinks">${g.items.map(([label, url]) => `<a class="vlink" href="${esc(safeExternalUrl(url))}" target="_blank" rel="noopener">${icon("external")}<span>${esc(label)}</span></a>`).join("")}</div></div>`).join("")}
      <p class="tiny-note">Переход по ссылке открывает внешний сервис в вашем браузере; приложение не отправляет туда ваши файлы и историю. Для Google Earth, Street View и Mapillary может понадобиться вход или VPN.</p>
    </article>`;
  }

  function verifyMethodCard() {
    return `<article class="card vf-method">
      <span class="kicker">ПОРЯДОК ПРОВЕРКИ</span>
      <h3>Как превратить кандидата в доказанную версию</h3>
      <ol class="vsteps">
        <li><strong>Два независимых признака.</strong> Место подтверждают не «похожий дом», а совпадение разных деталей: формы дороги и развязки, вывески, остановки, ограды, типа фонарей, рельефа. Один признак — только гипотеза.</li>
        <li><strong>Тень и время.</strong> Измерьте H и L объекта и направление тени. Если расчётная высота Солнца расходится больше чем на 5° — версия или время неверны; если совпадает — это независимая проверка.</li>
        <li><strong>OSM-объекты рядом.</strong> Сверьте набор объектов в радиусе 150–800 м с тем, что видно на фото: церкви, ЖД, вышки, мосты, промтрубы, остановки. Отсутствие объекта в OSM — не доказательство, но редкое сочетание резко сужает поиск.</li>
        <li><strong>Фасад и панорама.</strong> Откройте панорамы и исторические снимки, сравните архитектуру, окна, балконы, крышу, входы и дорожные знаки. Проверьте ракурс и сезон.</li>
        <li><strong>Погода и дата.</strong> Снег, лёд, листва и облачность на фото должны согласовываться с архивом за эту дату в этой точке. Модель погоды — вспомогательный фильтр, а не приговор.</li>
        <li><strong>Зафиксируйте доказательство.</strong> Перед выводом запишите, какие детали совпали на панораме, а какие — нет. Если совпал один признак, оставляйте несколько кандидатов и пометку «гипотеза».</li>
      </ol>
      <p class="vsource">Методика собрана из практических руководств по GEOINT: архитектура и улики важнее одного OCR; Overpass/OSM и панорамы — основные инструменты проверки; тени и погода — независимые фильтры времени. Не публикуйте координаты как факт без двух независимых совпадений.</p>
    </article>`;
  }

  function renderVerifyContext(job, v) {
    const primary = job.location && job.location.primary;
    const cands = (job.location && job.location.candidates) || [];
    const gps = job.metadata && job.metadata.gps;
    const opts = [];
    if (primary) opts.push({ value: "primary", label: "Основной: " + verifyCandidateShort(primary) });
    cands.forEach((c, i) => {
      if (primary && c.id === primary.id) return;
      opts.push({ value: `cand:${i}`, label: (i === 0 ? "Кандидат: " : "Альтернатива: ") + verifyCandidateShort(c) });
    });
    if (gps && !(primary && verifyPointKey(verifyPointFromGps(gps)) === verifyPointKey(verifyPointFromCandidate(primary)))) {
      opts.push({ value: "gps", label: "EXIF GPS: " + coords(gps.lat, gps.lon) });
    }
    if (v.mapPoint) opts.push({ value: "map", label: "Точка с карты: " + (v.mapPoint.label || coords(v.mapPoint.lat, v.mapPoint.lon)) });
    if (!opts.some((o) => o.value === v.pointPick)) {
      opts.push({ value: v.pointPick || "map", label: "Текущая точка: " + (v.point.label || coords(v.point.lat, v.point.lon)) });
    }
    return `<div class="verify-context">
      <div class="vctx-main">
        <span class="kicker">ТОЧКА ПРОВЕРКИ</span>
        <div class="vctx-controls">
          <select id="verifyPointSelect" data-vf="point" aria-label="Точка проверки">${opts.map((o) => `<option value="${esc(o.value)}"${o.value === v.pointPick ? " selected" : ""}>${esc(o.label)}</option>`).join("")}</select>
          <button class="btn btn-light btn-small" type="button" data-action="verify-use-map">${icon("pin")}С выбранной на карте</button>
        </div>
        <p class="vctx-detail">${esc(v.point.detail || v.point.label || coords(v.point.lat, v.point.lon))}</p>
      </div>
      <div class="vctx-datetime">
        <label class="vfield"><span>Дата проверки</span><input id="verifyDate" data-vf="date" type="date" value="${esc(v.date || "")}"></label>
        <label class="vfield"><span>Время (местное)</span><input id="verifyTime" data-vf="time" type="time" step="60" value="${esc(v.time || "")}"></label>
      </div>
    </div>
    <p class="tiny-note verify-ctx-note">${icon("info")}Точка — координаты кандидата или GPS. Дата и время подставлены из EXIF; измените их, если проверяете другую версию. Пустое время включает интервалы и суточную сводку.</p>`;
  }

  function renderVerifyTab(job) {
    if (!job || !el.verifyContent) return;
    const v = ensureVerifyState(job);
    if (!v) return;
    if (!v.point) {
      el.verifyContent.innerHTML = `<div class="card vf-empty">
        <span class="kicker">НУЖНА ТОЧКА</span>
        <h3>Сначала выберите кандидата или точку на карте</h3>
        <p>Когда появится адрес-кандидат из OCR, поиска или геокодера, он подставится сюда автоматически. Можно также найти адрес на вкладке «Место», выбрать точку на карте и нажать кнопку ниже.</p>
        <button class="btn btn-primary" type="button" data-action="verify-use-map">${icon("pin")}Взять выбранную на карте точку</button>
      </div>`;
      return;
    }
    const inp = v.shadowInputs;
    const content = `${renderVerifyContext(job, v)}
      <div class="verify-grid">
        <article class="card vf-card">
          <div class="card-head compact"><div><span class="kicker">ХРОНОЛОКАЦИЯ · ТЕНЬ</span><h3>Свет и тень</h3></div><button class="mini-btn" type="button" data-action="verify-to-sun">${icon("sun")}<span>Полный график</span></button></div>
          <p class="vf-card-desc">Измерьте на фото высоту объекта H (от земли до верха) и длину тени L в одних единицах. Приложение переведёт их в высоту Солнца и сравнит с расчётом для этой точки.</p>
          <form id="verifyShadowForm" class="vform" autocomplete="off">
            <div class="vform-row">
              <label class="vfield"><span>Высота объекта H</span><input data-vf="height" id="verifyHeight" type="number" step="any" min="0.01" inputmode="decimal" placeholder="например, 2.5" value="${esc(inp.height)}"></label>
              <label class="vfield"><span>Длина тени L</span><input data-vf="shadow" id="verifyShadow" type="number" step="any" min="0.01" inputmode="decimal" placeholder="например, 3.2" value="${esc(inp.shadow)}"></label>
              <label class="vfield"><span>Азимут тени, ° <small>необяз.</small></span><input data-vf="azimuth" id="verifyAzimuth" type="number" step="any" min="0" max="360" inputmode="decimal" placeholder="куда падает тень" value="${esc(inp.azimuth)}"></label>
            </div>
            <div class="vform-foot"><button class="btn btn-primary btn-small" type="submit"${v.shadowBusy ? " disabled" : ""}>${icon("sun")}Проверить тень</button><span class="tiny-note">Азимут — куда падает тень, от севера по часовой. H/L в любых одинаковых единицах.</span></div>
          </form>
          <div id="verifyShadowResult">${verifyShadowResult(v)}</div>
        </article>
        <article class="card vf-card">
          <div class="card-head compact"><div><span class="kicker">КЛИМАТ · ДАТА</span><h3>Погода за дату</h3></div><span class="badge">Open-Meteo</span></div>
          <p class="vf-card-desc">Снежный покров, осадки и облачность помогают отсечь неверную дату или регион. Для недавних дат используется смоделированный прогноз — он помечен отдельно.</p>
          <form id="verifyWeatherForm" class="vform" autocomplete="off">
            <div class="vform-foot"><button class="btn btn-light btn-small" type="submit"${v.weatherBusy ? " disabled" : ""}>${icon("calendar")}Проверить погоду на ${esc(v.date || "дату")}${v.time ? " в " + esc(v.time) : ""}</button><span class="tiny-note">Архив с задержкой несколько дней; модель, не станция.</span></div>
          </form>
          <div id="verifyWeatherResult">${verifyWeatherResult(v)}</div>
        </article>
      </div>
      <article class="card vf-card" id="verifyOsmCard">
        <div class="card-head compact"><div><span class="kicker">OPENSTREETMAP · OVERPASS</span><h3>Объекты OSM рядом</h3></div><span class="badge">радиус до 3 км</span></div>
        <p class="vf-card-desc">Не ищите «просто дом» — ищите сочетание: церковь у ЖД, вышка связи, мост, труба, остановка. Overpass вернёт объекты по тегам и имени; затем сверьте их с панорамой и спутником.</p>
        <form id="verifyOsmForm" class="vform" autocomplete="off">
          <div class="vform-row osm-controls">
            <label class="vfield"><span>Что искать</span><select data-vf="osmPreset" id="verifyOsmPreset">${VERIFY_PRESETS.map(([id, label]) => `<option value="${id}"${v.osmPreset === id ? " selected" : ""}>${esc(label)}</option>`).join("")}</select></label>
            <label class="vfield short"><span>Радиус, м</span><input data-vf="osmRadius" id="verifyOsmRadius" type="number" min="10" max="3000" step="10" value="${esc(v.osmRadius)}"></label>
            <label class="vfield grow"><span>Название содержит <small>необязательно</small></span><input data-vf="osmQuery" id="verifyOsmQuery" type="search" maxlength="80" placeholder="церковь, Забыли штопор…" value="${esc(v.osmQuery)}"></label>
            <button class="btn btn-primary btn-small" type="submit"${v.osmBusy ? " disabled" : ""}>${icon("search")}Найти в OSM</button>
          </div>
        </form>
        <div id="verifyOsmResult">${verifyOsmResult(v)}</div>
      </article>
      <div class="verify-grid">
        <article class="card vf-card">
          <div class="card-head compact"><div><span class="kicker">ГЕОДЕЗИЯ</span><h3>Координаты точки</h3></div><span class="badge">WGS84</span></div>
          <div id="verifyCoordsResult">${verifyCoordsResult(v)}</div>
        </article>
        <article class="card vf-card">
          <div class="card-head compact"><div><span class="kicker">МАСШТАБ</span><h3>Расстояние и азимут</h3></div><span class="badge">WGS84 geodesic</span></div>
          <form id="verifyMeasureForm" class="vform" autocomplete="off">
            <div class="vform-row">
              <label class="vfield"><span>Широта точки B</span><input data-vf="measureBLat" id="verifyMeasureLat" type="number" step="any" min="-90" max="90" inputmode="decimal" placeholder="59.927900" value="${esc(v.measureB.lat)}"></label>
              <label class="vfield"><span>Долгота точки B</span><input data-vf="measureBLon" id="verifyMeasureLon" type="number" step="any" min="-180" max="180" inputmode="decimal" placeholder="29.104600" value="${esc(v.measureB.lon)}"></label>
            </div>
            <div class="vform-foot"><button class="btn btn-light btn-small" type="submit"${v.measureBusy ? " disabled" : ""}>${icon("compass")}Измерить</button><button class="btn btn-ghost btn-small" type="button" data-action="verify-measure-from-map">${icon("pin")}Из выбранной на карте</button></div>
          </form>
          <div id="verifyMeasureResult">${verifyMeasureResult(v)}</div>
        </article>
      </div>
      ${verifyLinksCard(v)}
      ${verifyMethodCard()}`;
    el.verifyContent.innerHTML = content;
    const key = verifyPointKey(v.point);
    if (v.pointInfoKey !== key && !v.pointInfoBusy && !(v.pointInfoError && v.pointInfoKey === key)) {
      loadVerifyPointInfo();
    }
  }

  function onVerifyField(evt) {
    const node = evt.target && evt.target.closest ? evt.target.closest("[data-vf]") : null;
    const v = S.verify;
    if (!node || !v) return;
    const f = node.getAttribute("data-vf");
    if (f === "point") {
      if (evt.type === "change") pickVerifyPoint(node.value);
      return;
    }
    if (f === "date") { v.date = node.value; v._dateTouched = true; return; }
    if (f === "time") { v.time = node.value; v._timeTouched = true; return; }
    if (f === "height" || f === "shadow" || f === "azimuth") { v.shadowInputs[f] = node.value; return; }
    if (f === "osmPreset") { v.osmPreset = node.value; return; }
    if (f === "osmRadius") { v.osmRadius = node.value; return; }
    if (f === "osmQuery") { v.osmQuery = node.value; return; }
    if (f === "measureBLat") { v.measureB.lat = node.value; return; }
    if (f === "measureBLon") { v.measureB.lon = node.value; return; }
  }

  // ------------------------------------------------------------------ v1.6 photo viewer / local objects

  function renderPhotoViewer(job) {
    const v = S.photoView;
    if (el.photoZoomLabel) el.photoZoomLabel.textContent = `${Math.round(v.zoom * 100)}%`;
    if (!job || !job.id) return;
    if (el.objectSummary) {
      const objs = Array.isArray(v.objects) ? v.objects : [];
      if (objs.length) {
        const counts = {};
        objs.forEach((o) => { let k = o.label || o.class || "объект"; if (k === "building") k = "здание/фасад"; else if (k === "traffic light") k = "светофор"; else if (k === "stop sign") k = "дорожный знак"; counts[k] = (counts[k] || 0) + 1; });
        el.objectSummary.classList.remove("hidden");
        el.objectSummary.innerHTML = `${icon("search")} Найдено объектов автоматически: ${objs.length} — ${esc(Object.entries(counts).map(([k, n]) => `${k} ×${n}`).join(", "))}`;
      } else if (v.objectsLoading) {
        el.objectSummary.classList.remove("hidden"); el.objectSummary.innerHTML = '<span class="spinner spinner-tiny"></span> Распознаём объекты локально…';
      } else { el.objectSummary.classList.add("hidden"); }
    }
    renderObjectOverlay();
    if (v.objectsLoadedJob !== job.id && !v.objectsLoading) {
      v.objectsLoading = true;
      loadPhotoObjects(job).catch(() => {});
    }
  }
  function renderObjectOverlay() {
    const cv = el.objectOverlay, img = el.photoPreview;
    if (!cv) return;
    const show = el.objectOverlayToggle && el.objectOverlayToggle.checked;
    if (!show || !(S.photoView.objects || []).length || !img.complete || !img.naturalWidth) { cv.classList.add("hidden"); return; }
    const rect = img.getBoundingClientRect();
    cv.width = Math.max(1, Math.round(rect.width)); cv.height = Math.max(1, Math.round(rect.height));
    cv.style.width = rect.width + "px"; cv.style.height = rect.height + "px";
    cv.classList.remove("hidden");
    const ctx = cv.getContext("2d"); ctx.clearRect(0, 0, cv.width, cv.height);
    const nw = img.naturalWidth, nh = img.naturalHeight;
    for (const o of S.photoView.objects) {
      if (!o.box) continue;
      const [bx0, by0, bx1, by1] = o.box;
      const x0 = bx0 / nw * cv.width, y0 = by0 / nh * cv.height, x1 = bx1 / nw * cv.width, y1 = by1 / nh * cv.height;
      const color = o.class === "building" ? "#48b27b" : (["car", "truck", "bus"].includes(o.class) ? "#ffb45f" : "#6ec5ff");
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.setLineDash(o.approx ? [5, 4] : []);
      ctx.strokeRect(x0, y0, x1 - x0, y1 - y0); ctx.setLineDash([]);
      ctx.font = "600 12px sans-serif";
      const text = `${o.label || o.class}${o.confidence ? " " + Math.round(o.confidence * 100) + "%" : ""}`;
      ctx.fillStyle = "rgba(10,24,18,.85)"; ctx.fillRect(x0, Math.max(0, y0 - 19), ctx.measureText(text).width + 8, 18); ctx.fillStyle = color; ctx.fillText(text, x0 + 4, Math.max(13, y0 - 5));
    }
  }
  async function loadPhotoObjects(job) {
    const v = S.photoView; v.objectsLoading = true; renderPhotoViewer(job);
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/objects`);
      if (S.currentJobId !== job.id) return;
      v.objects = Array.isArray(data.objects) ? data.objects : ((data.result && data.result.objects) || []);
      v.objectsLoadedJob = job.id;
    } catch (_) { v.objects = []; v.objectsLoadedJob = job.id; }
    finally { v.objectsLoading = false; if (S.currentJobId === job.id) renderPhotoViewer(job); }
  }
  let zoomTimer = null;
  function renderPhotoZoom() {
    const v = S.photoView, img = el.photoPreview, job = S.currentJob;
    if (!job || !img || !v.upscaledUrl || v.zoom <= 1) { clearTimeout(zoomTimer); return; }
    if (el.photoZoomLabel) el.photoZoomLabel.textContent = `${Math.round(v.zoom * 100)}%`;
    clearTimeout(zoomTimer);
    zoomTimer = setTimeout(() => {
      if (!S.currentJob || S.photoView.zoom <= 1) return;
      const p = new URLSearchParams({ cx: String(v.cx), cy: String(v.cy), zoom: String(v.zoom) });
      img.src = `/api/jobs/${encodeURIComponent(job.id)}/photo/view?${p.toString()}`;
    }, 100);
  }
  function zoomPhoto(factor) {
    const v = S.photoView;
    if (!v.upscaledUrl) { toast("Масштаб доступен после «Улучшить (×2)»: сначала откройте увеличенный просмотр.", "info", 4000); return; }
    const next = Math.max(1, Math.min(12, v.zoom * factor));
    if (Math.abs(next - 1) < 0.01) { resetPhotoView(); return; }
    v.zoom = next; renderPhotoZoom();
  }
  function resetPhotoView() {
    const v = S.photoView; v.zoom = 1; v.cx = .5; v.cy = .5; clearTimeout(zoomTimer);
    if (el.photoZoomLabel) el.photoZoomLabel.textContent = "100%";
    const img = el.photoPreview, job = S.currentJob;
    if (job && img) { img.src = (v.upscaledJobId === job.id && v.upscaledUrl) ? v.upscaledUrl : `/api/jobs/${encodeURIComponent(job.id)}/image/preview`; }
    renderObjectOverlay();
  }
  async function upscaleCurrentPhoto() {
    const job = S.currentJob, v = S.photoView; if (!job || v.upscaleBusy) return;
    v.upscaleBusy = true; const b = $("#photoUpscaleBtn"); if (b) { b.disabled = true; b.textContent = "Улучшаем…"; }
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.id)}/photo/upscale`, { method: "POST", body: { scale: 2, mode: "fast" } });
      if (S.currentJobId !== job.id) return;
      v.upscaledUrl = data.result.url; v.upscaledJobId = job.id; v.zoom = 1; v.cx = .5; v.cy = .5;
      el.photoPreview.src = v.upscaledUrl;
      if (el.photoZoomLabel) el.photoZoomLabel.textContent = "100%";
      toast("Изображение увеличено ×2. Теперь работают +/− и клик по фото для приближения. Детали не выдумываются.", "success", 4600);
    } catch (e) { toast(e.message || "Не удалось увеличить фото.", "error", 5000); }
    finally { v.upscaleBusy = false; if (b) { b.disabled = false; b.textContent = "Улучшить (×2)"; } }
  }

  // ------------------------------------------------------------------ crop OCR

  function updateCropSelectionStyle() {
    const b = S.crop.box;
    if (!b) { el.cropSelection.style.display = "none"; return; }
    el.cropSelection.style.display = "block";
    el.cropSelection.style.left = (b[0] * 100) + "%";
    el.cropSelection.style.top = (b[1] * 100) + "%";
    el.cropSelection.style.width = ((b[2] - b[0]) * 100) + "%";
    el.cropSelection.style.height = ((b[3] - b[1]) * 100) + "%";
  }

  function startCropMode() {
    if (!S.currentJob || !S.currentJob.metadata) { toast("Сначала дождитесь загрузки фото.", "error"); return; }
    if (!el.photoPreview.complete || !el.photoPreview.naturalWidth) { toast("Превью ещё загружается — попробуйте через секунду.", "error"); return; }
    S.crop.active = true; S.crop.dragging = false; S.crop.start = null; S.crop.box = null; S.crop.busy = false;
    el.cropOverlay.classList.remove("hidden");
    el.cropToolbar.classList.remove("hidden");
    el.cropTip.classList.add("hidden");
    el.cropHint.textContent = "Протяните рамку по тексту на фото";
    el.cropRunBtn.disabled = true;
    el.cropRunBtn.textContent = "Распознать";
    el.cropSelection.style.display = "none";
    el.photoPreview.classList.add("is-cropping");
    if (S.activeTab !== "text" && window.innerWidth >= 980) {
      // keep the photo visible; the user is probably on another tab but asked to crop
    }
    const rect = el.photoStage.getBoundingClientRect();
    if (rect.top < 80 || rect.bottom > window.innerHeight) {
      el.photoStage.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function exitCropMode(silent = false) {
    S.crop.active = false; S.crop.dragging = false; S.crop.start = null; S.crop.box = null; S.crop.busy = false;
    el.cropOverlay.classList.add("hidden");
    el.cropToolbar.classList.add("hidden");
    el.cropTip.classList.add("hidden");
    el.cropSelection.style.display = "none";
    el.photoPreview.classList.remove("is-cropping");
    el.cropRunBtn.disabled = true;
    el.cropRunBtn.textContent = "Распознать";
    if (!silent) { /* nothing else */ }
  }

  function cropPoint(evt) {
    const r = el.cropOverlay.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    return [
      Math.max(0, Math.min(1, (evt.clientX - r.left) / r.width)),
      Math.max(0, Math.min(1, (evt.clientY - r.top) / r.height)),
    ];
  }

  function finishCropSelection() {
    S.crop.dragging = false;
    const b = S.crop.box;
    if (!b) return;
    const valid = (b[2] - b[0]) >= 0.008 && (b[3] - b[1]) >= 0.005;
    el.cropRunBtn.disabled = !valid || S.crop.busy;
    if (valid) {
      el.cropHint.textContent = "Рамка готова — нажмите «Распознать»";
      el.cropTip.classList.remove("hidden");
    } else {
      el.cropHint.textContent = "Рамка слишком мала — выделите фрагмент крупнее";
    }
  }

  async function runCropOcr() {
    if (!S.currentJob || !S.crop.box || S.crop.busy) return;
    const b = S.crop.box;
    if ((b[2] - b[0]) < 0.008 || (b[3] - b[1]) < 0.005) { toast("Выделите фрагмент крупнее.", "error"); return; }
    S.crop.busy = true;
    el.cropRunBtn.disabled = true;
    el.cropRunBtn.textContent = "Распознаём…";
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(S.currentJobId)}/ocr-crop`, {
        method: "POST", body: { box: b.map((v) => Number(v.toFixed(5))) },
      });
      S.crop.busy = false;
      exitCropMode(true);
      if (data.job) {
        S.currentJob = data.job;
        S.signature = signatureOf(data.job);
        renderAll(data.job);
        if (jobBusy(data.job) || autoActive(data.job)) schedulePoll(850);
      }
      setActiveTab("text");
      const region = data.job && data.job.ocr && data.job.ocr.regions && data.job.ocr.regions[0];
      const n = region ? (region.lines || []).length : 0;
      if (n) toast(`Фрагмент распознан: ${n} ${pluralLines(n)}.`, "success");
      else toast("В выделенном фрагменте текст не распознан. Попробуйте выделить крупнее.", "info", 4800);
      const target = $(".region-card", el.ocrContent);
      if (target) target.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      S.crop.busy = false;
      el.cropRunBtn.disabled = false;
      el.cropRunBtn.textContent = "Распознать";
      toast(err.message || "Не удалось распознать фрагмент.", "error", 5500);
    }
  }

  // ------------------------------------------------------------------ history drawer

  async function loadHistory() {
    if (S.historyBusy) return;
    S.historyBusy = true;
    try {
      const data = await api("/api/history");
      S.jobs = data.jobs || [];
      el.historyCount.textContent = String(S.jobs.length);
      renderHomeRecent();
      renderHistory();
    } catch (err) {
      // Keep any previously loaded history; only show the error if the drawer is open.
      if (!el.drawer.classList.contains("open")) return;
      el.historyList.innerHTML = `<div class="drawer-empty">${icon("alert")}<p>${esc(err.message || "Не удалось загрузить историю.")}</p></div>`;
    } finally {
      S.historyBusy = false;
    }
  }

  function jobStatusLabel(job) {
    if (job.status === "queued" || job.status === "running") return "анализ…";
    if (job.status === "error") return "ошибка";
    if (job.reverse_status === "running" || job.reverse_status === "pending") return "веб-поиск…";
    return "готово";
  }

  function historySubtitle(job) {
    const bits = [];
    if (job.date) bits.push(formatDateShort(job.date));
    if (job.place) bits.push(job.place);
    else if (job.has_gps) bits.push("есть GPS");
    else bits.push(job.file_name || "фото");
    return bits.join(" · ");
  }

  function historyPlaceTitle(job) {
    if (job.place) return job.place;
    if (job.has_gps) return "Координаты из GPS";
    if (job.reverse_count > 0) return "Есть совпадения в сети";
    return "Место не определено";
  }

  function renderHomeRecent() {
    const jobs = S.jobs.slice(0, 3);
    if (!jobs.length || !el.homeRecent) { el.homeRecent && el.homeRecent.classList.add("hidden"); return; }
    el.homeRecent.classList.remove("hidden");
    el.homeRecentList.innerHTML = jobs.map((j) => {
      const st = jobStatusLabel(j);
      const running = st === "анализ…" || st === "веб-поиск…";
      return `<button class="recent-card" data-action="open-job" data-id="${esc(j.id)}" type="button">
        <div class="recent-thumb"><img src="/api/jobs/${esc(j.id)}/image/thumb" alt="" loading="lazy"><span class="recent-status ${running ? "running" : ""}">${running ? '<span class="spinner spinner-tiny"></span>' : ""}${esc(st)}</span></div>
        <div class="recent-body"><span class="recent-when">${esc(formatDateTime(j.created_at))}</span><h3>${esc(historyPlaceTitle(j))}</h3><p>${esc(j.date ? formatDateRu(j.date) : (j.file_name || "фото"))}</p><span class="recent-file">${esc(j.file_name || "")}</span></div>
        <span class="recent-arrow">${icon("arrow-right")}</span></button>`;
    }).join("");
  }

  function renderHistory() {
    if (!S.jobs.length) {
      el.historyList.innerHTML = `<div class="drawer-empty"><span class="drawer-empty-art">${icon("history")}</span><h3>Пока пусто</h3><p>Здесь появятся выполненные проверки: миниатюра, место, дата и число веб-совпадений.</p></div>`;
      el.clearHistoryBtn.disabled = true;
      return;
    }
    el.clearHistoryBtn.disabled = false;
    el.historyList.innerHTML = S.jobs.map((j) => {
      const st = jobStatusLabel(j);
      const running = j.status === "queued" || j.status === "running";
      const meta = [j.date ? formatDateRu(j.date) : "", j.has_gps ? "GPS" : "", j.ocr_lines ? `OCR ${j.ocr_lines}` : "", j.reverse_count ? `Интернет ${j.reverse_count}` : ""].filter(Boolean).join(" · ");
      return `<div class="history-item${j.id === S.currentJobId ? " current" : ""}">
        <button class="history-open" data-action="open-job" data-id="${esc(j.id)}" type="button">
          <span class="history-thumb"><img src="/api/jobs/${esc(j.id)}/image/thumb" alt="" loading="lazy"></span>
          <span class="history-copy"><span class="history-top"><strong>${esc(historyPlaceTitle(j))}</strong><span class="history-status ${running ? "running" : ""}">${running ? '<span class="spinner spinner-tiny"></span>' : ""}${esc(st)}</span></span>
          <span class="history-sub">${esc(meta || (j.place || "Без метаданных"))}</span><span class="history-when">${esc(formatDateTime(j.created_at))}</span></span>
        </button>
        <button class="history-del" data-action="delete-job" data-id="${esc(j.id)}" type="button" aria-label="Удалить проверку" title="Удалить проверку">${icon("trash")}</button>
      </div>`;
    }).join("");
  }

  function openDrawer() {
    closeMenu();
    loadHistory();
    el.drawer.classList.add("open");
    el.drawer.setAttribute("aria-hidden", "false");
    el.drawerBackdrop.classList.remove("hidden");
    document.body.classList.add("no-scroll");
    setTimeout(() => { const b = $("#drawerCloseBtn"); if (b) b.focus(); }, 60);
  }

  function closeDrawer() {
    el.drawer.classList.remove("open");
    el.drawer.setAttribute("aria-hidden", "true");
    if (el.aboutModal.classList.contains("hidden")) {
      el.drawerBackdrop.classList.add("hidden");
      document.body.classList.remove("no-scroll");
    }
  }

  async function deleteJob(jobId, { confirmText = "Удалить эту проверку и все её файлы?" } = {}) {
    if (!window.confirm(confirmText)) return false;
    try {
      await api(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
      if (S.currentJobId === jobId) goHome();
      await loadHistory();
      toast("Проверка удалена.", "success", 2000);
      return true;
    } catch (err) {
      toast(err.message || "Не удалось удалить проверку.", "error", 4500);
      return false;
    }
  }

  async function clearHistory() {
    if (!S.jobs.length) return;
    if (!window.confirm("Удалить все завершённые проверки? Фото и отчёты будут стёрты с диска без возможности восстановления.")) return;
    try {
      const data = await api("/api/history", { method: "DELETE" });
      if (S.currentJobId && !S.jobs.find((j) => j.id === S.currentJobId && (j.status === "queued" || j.status === "running"))) {
        // If the currently open job was deleted, go back home.
        const stillThere = (await api("/api/history")).jobs.some((j) => j.id === S.currentJobId);
        if (!stillThere) goHome();
      }
      await loadHistory();
      toast(data.skipped ? `Удалено: ${data.removed}. Активные проверки (${data.skipped}) оставлены.` : `Удалено проверок: ${data.removed}.`, "success", 3200);
    } catch (err) {
      toast(err.message || "Не удалось очистить историю.", "error");
    }
  }

  // ------------------------------------------------------------------ about / menu / shutdown

  function openAbout() {
    closeMenu(); closeDrawer();
    el.aboutModal.classList.remove("hidden");
    el.modalBackdrop.classList.remove("hidden");
    document.body.classList.add("no-scroll");
    setTimeout(() => { const b = $("#aboutCloseBtn"); if (b) b.focus(); }, 60);
  }

  function closeAbout() {
    el.aboutModal.classList.add("hidden");
    el.modalBackdrop.classList.add("hidden");
    if (!el.drawer.classList.contains("open")) document.body.classList.remove("no-scroll");
  }

  function closeMenu() {
    el.menuPopover.classList.add("hidden");
    el.menuBtn.setAttribute("aria-expanded", "false");
  }

  function toggleMenu(evt) {
    evt.stopPropagation();
    const willOpen = el.menuPopover.classList.contains("hidden");
    if (willOpen) {
      const r = el.menuBtn.getBoundingClientRect();
      el.menuPopover.style.top = `${Math.round(r.bottom + 8)}px`;
      el.menuPopover.style.right = `${Math.max(12, Math.round(window.innerWidth - r.right))}px`;
      el.menuPopover.classList.remove("hidden");
      el.menuBtn.setAttribute("aria-expanded", "true");
    } else closeMenu();
  }

  async function shutdownApp() {
    if (!window.confirm("Завершить работу ГеоСлед? Локальный сервер остановится, открытые проверки прервутся. Незавершённые файлы можно будет удалить.")) return;
    try {
      await api("/api/shutdown", { method: "POST" });
      el.shutdownOverlay.classList.remove("hidden");
      document.body.classList.add("no-scroll");
      setTimeout(() => { try { window.close(); } catch (_) { /* ignore */ } }, 900);
    } catch (err) {
      toast(err.message || "Не удалось завершить работу.", "error");
    }
  }

  // ------------------------------------------------------------------ global click delegation

  async function handleAction(actionEl, evt) {
    const action = actionEl.dataset.action;
    if (!action) return;
    if (action === "open-job") { openJob(actionEl.dataset.id); return; }
    if (action === "delete-job") { evt.stopPropagation(); await deleteJob(actionEl.dataset.id); return; }
    if (action === "go-home") { goHome(); return; }
    if (action === "go-tab") { setActiveTab(actionEl.dataset.tab); const tabs = $(".tabs-wrap"); if (tabs) tabs.scrollIntoView({ behavior: "smooth", block: "start" }); return; }
    if (action === "copy-coords") {
      const g = S.currentJob && S.currentJob.metadata && S.currentJob.metadata.gps;
      if (g) copyText(`${g.lat}, ${g.lon}`, "Координаты скопированы");
      return;
    }
    if (action === "copy-candidate") {
      if (S.geoSelection) copyText(`${S.geoSelection.lat}, ${S.geoSelection.lon}`, "Координаты точки скопированы");
      return;
    }
    if (action === "copy-plain") { copyText(actionEl.dataset.text || "", "Скопировано"); return; }
    if (action === "copy-address") {
      const loc = (S.currentJob && S.currentJob.location) || {};
      const primary = loc.primary;
      if (!primary) { toast("Адрес-кандидат пока не определён.", "info"); return; }
      copyText(candidateAddressLine(primary) || primary.display_name || "", "Адрес скопирован");
      return;
    }
    if (action === "focus-location") {
      const c = ((S.currentJob && S.currentJob.location && S.currentJob.location.candidates) || [])[Number(actionEl.dataset.index)];
      if (!c || c.lat == null || c.lon == null) return;
      S.geoSelection = candidateToSelection(c, false);
      S.geoResults = [];
      renderGeoResults();
      renderCandidateActions();
      if (S.map) S.map.setView([c.lat, c.lon], 15);
      setActiveTab("summary");
      syncMap();
      setTimeout(() => { const card = $("#mapCard"); if (card) card.scrollIntoView({ behavior: "smooth", block: "start" }); }, 80);
      return;
    }
    if (action === "reject-candidate") { rejectCandidateFromEl(actionEl); return; }
    if (action === "confirm-candidate") { confirmCandidateFromEl(actionEl); return; }
    if (action === "unconfirm-candidate") { unconfirmCandidate(); return; }
    if (action === "photo-zoom-in") { zoomPhoto(1.5); return; }
    if (action === "photo-zoom-out") { zoomPhoto(1/1.5); return; }
    if (action === "photo-zoom-fit") { resetPhotoView(); return; }
    if (action === "photo-upscale") { upscaleCurrentPhoto(); return; }
    if (action === "overpass-auto") { runOverpassAuto(); return; }
    if (action === "check-panorama") { checkCandidatePanorama(actionEl); return; }
    if (action === "scan-panoramas") { scanNearbyPanoramas(actionEl); return; }
    if (action === "search-more") { searchMoreVariants(); return; }
    if (action === "ai-analyze") { runAiAnalysis(); return; }
    if (action === "ai-prompt") {
      S.aiDraft = actionEl.dataset.text || "";
      const inp = $("#aiInput");
      if (inp) { inp.value = S.aiDraft; inp.focus(); }
      return;
    }
    if (action === "reset-rejections") { resetRejections(); return; }
    if (action === "hints-reset") { resetAllUserState(); return; }
    if (action === "map-layer") { applyMapLayer(actionEl.dataset.layer); return; }
    if (action === "pick-geo") { pickGeo(actionEl.dataset.index); return; }
    if (action === "use-candidate-sun") {
      if (!S.geoSelection) return;
      el.sunLat.value = String(S.geoSelection.lat);
      el.sunLon.value = String(S.geoSelection.lon);
      el.sunHint.innerHTML = `${icon("info")}<span>Подставлены координаты проверочной точки из OpenStreetMap. Это гипотеза, а не координаты из файла.</span>`;
      S.sunAutoTried = true;
      setActiveTab("sun");
      runSun({ auto: true });
      return;
    }
    if (action === "verify-use-map") { useVerifyMapPoint(); return; }
    if (action === "verify-retry-point") { loadVerifyPointInfo(true); return; }
    if (action === "verify-to-sun") {
      const v = S.verify;
      if (!v || !v.point) return;
      el.sunLat.value = String(v.point.lat);
      el.sunLon.value = String(v.point.lon);
      if (v.date) el.sunDate.value = v.date;
      el.sunTime.value = v.time || "";
      el.sunHint.innerHTML = `${icon("info")}<span>Подставлены точка и дата из вкладки «Проверка». Это проверочная гипотеза, а не координаты из EXIF.</span>`;
      S.sunAutoTried = true;
      setActiveTab("sun");
      runSun({ auto: true });
      return;
    }
    if (action === "verify-osm-show-map") {
      const v = S.verify;
      const results = (v && v.osmResults && v.osmResults.results) || [];
      if (!results.length) return;
      // Keep the map's candidate chip consistent with the point whose OSM
      // objects are being shown. For EXIF GPS no extra candidate pin is needed.
      const job = S.currentJob;
      const gps = job && job.metadata && job.metadata.gps;
      const onGps = gps && Math.abs(Number(gps.lat) - Number(v.point.lat)) < 1e-6
        && Math.abs(Number(gps.lon) - Number(v.point.lon)) < 1e-6;
      S.geoResults = [];
      S.geoSelection = onGps ? null : {
        id: "verify:" + verifyPointKey(v.point), lat: Number(v.point.lat), lon: Number(v.point.lon),
        name: v.point.label || "Точка проверки", display_name: v.point.detail || coords(v.point.lat, v.point.lon),
        autoLocation: false, type_label: "точка проверки",
      };
      renderGeoResults();
      renderCandidateActions();
      setActiveTab("summary");
      requestAnimationFrame(() => {
        if (!S.map) return;
        const pts = results.map((o) => [Number(o.lat), Number(o.lon)]);
        if (v.point) pts.push([Number(v.point.lat), Number(v.point.lon)]);
        try { S.map.fitBounds(L.latLngBounds(pts).pad(0.18), { maxZoom: 17 }); } catch (_) { /* ignore */ }
        syncMap();
        setTimeout(() => { const card = $("#mapCard"); if (card) card.scrollIntoView({ behavior: "smooth", block: "start" }); }, 90);
      });
      return;
    }
    if (action === "verify-osm-focus") {
      const v = S.verify;
      const results = (v && v.osmResults && v.osmResults.results) || [];
      const o = results[Number(actionEl.dataset.index)];
      if (!o || o.lat == null || o.lon == null) return;
      S.geoSelection = {
        id: o.id, lat: Number(o.lat), lon: Number(o.lon), name: o.name || "Объект OSM",
        display_name: [o.category, coords(o.lat, o.lon)].filter(Boolean).join(" · "),
        autoLocation: false, type_label: o.category || "объект OSM",
      };
      S.geoResults = [];
      renderGeoResults();
      setActiveTab("summary");
      if (S.map) S.map.setView([o.lat, o.lon], 16);
      syncMap();
      setTimeout(() => { const card = $("#mapCard"); if (card) card.scrollIntoView({ behavior: "smooth", block: "start" }); }, 90);
      return;
    }
    if (action === "verify-osm-clear") {
      const v = S.verify;
      if (v) { v.osmResults = null; v.osmError = null; }
      if (S.currentJob) renderVerifyTab(S.currentJob);
      if (S.activeTab === "summary") syncMap();
      return;
    }
    if (action === "verify-measure-from-map") { useVerifyMeasureMapPoint(); return; }
    if (action === "copy-ocr-line" || action === "search-ocr-line") {
      const line = getOcrLine(actionEl.dataset.source, Number(actionEl.dataset.index), Number(actionEl.dataset.line));
      if (!line) return;
      if (action === "copy-ocr-line") copyText(line.text, "Строка скопирована");
      else {
        setActiveTab("summary");
        el.mapSearchInput.value = line.text;
        const card = $("#mapCard");
        if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
        runGeocode(line.text);
      }
      return;
    }
    if (action === "search-tag") {
      const engine = actionEl.dataset.engine || "yandex";
      const tag = (engineState(S.currentJob, engine).tags || [])[Number(actionEl.dataset.index)];
      if (!tag) return;
      setActiveTab("summary");
      el.mapSearchInput.value = tag;
      const card = $("#mapCard");
      if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
      runGeocode(tag);
      return;
    }
    if (action === "start-search") {
      if (!S.currentJobId) return;
      if (S.currentJob && jobBusy(S.currentJob)) return;
      const engine = actionEl.dataset.engine || "all";
      const engines = engine === "all" ? SEARCH_ENGINES.slice() : [engine];
      if (!engines.every((e) => SEARCH_ENGINES.includes(e))) return;
      actionEl.disabled = true;
      try {
        const data = await api(`/api/jobs/${encodeURIComponent(S.currentJobId)}/search`, {
          method: "POST", body: { engines },
        });
        applyJob(data.job, { fromPoll: false });
        schedulePoll(850);
        setActiveTab("internet");
      } catch (err) {
        actionEl.disabled = false;
        toast(err.message || "Не удалось запустить поиск.", "error");
      }
      return;
    }
    if (action === "crop-start") { startCropMode(); return; }
  }

  // ------------------------------------------------------------------ event binding

  function bindEvents() {
    bindUpload();
    el.brandLink && el.brandLink.addEventListener("click", (e) => { e.preventDefault(); goHome(); });
    $("#backHomeBtn").addEventListener("click", () => goHome());
    el.deleteJobBtn.addEventListener("click", () => { if (S.currentJobId) deleteJob(S.currentJobId); });
    el.historyBtn.addEventListener("click", openDrawer);
    $("#homeHistoryBtn").addEventListener("click", openDrawer);
    $("#drawerCloseBtn").addEventListener("click", closeDrawer);
    el.drawerBackdrop.addEventListener("click", closeDrawer);
    el.clearHistoryBtn.addEventListener("click", clearHistory);
    el.menuBtn.addEventListener("click", toggleMenu);
    el.menuPopover.addEventListener("click", (e) => {
      const b = e.target.closest(".menu-item");
      if (!b) return;
      if (b.id === "menuHistoryBtn") openDrawer();
      else if (b.id === "menuAboutBtn") openAbout();
      else if (b.id === "menuShutdownBtn") shutdownApp();
      closeMenu();
    });
    $("#menuHistoryBtn").addEventListener("click", openDrawer);
    $("#menuAboutBtn").addEventListener("click", openAbout);
    $("#menuShutdownBtn").addEventListener("click", shutdownApp);
    $("#menuPopover").addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", (e) => {
      if (!e.target.closest("#menuPopover") && !e.target.closest("#menuBtn")) closeMenu();
      const actionEl = e.target.closest("[data-action]");
      if (actionEl) { handleAction(actionEl, e); return; }
      const tabBtn = e.target.closest(".tab");
      if (tabBtn) setActiveTab(tabBtn.dataset.tab);
    });
    $("#aboutCloseBtn").addEventListener("click", closeAbout);
    $("#aboutCloseBtn2").addEventListener("click", closeAbout);
    el.modalBackdrop.addEventListener("click", closeAbout);
    $("#menuAboutBtn").addEventListener("click", openAbout);
    $("#privacyLink").addEventListener("click", openAbout);
    $("#footerAboutBtn").addEventListener("click", openAbout);
    $("#aboutShutdownBtn").addEventListener("click", shutdownApp);
    el.shutdownCloseBtn;
    $("#shutdownCloseBtn").addEventListener("click", () => {
      window.close();
      setTimeout(() => { try { window.open("", "_self"); window.close(); } catch (_) {} }, 250);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!el.aboutModal.classList.contains("hidden")) closeAbout();
        else if (el.drawer.classList.contains("open")) closeDrawer();
        else if (!el.menuPopover.classList.contains("hidden")) closeMenu();
        else if (S.crop.active) exitCropMode();
      }
    });
    el.mapSearchForm.addEventListener("submit", (e) => { e.preventDefault(); runGeocode(el.mapSearchInput.value); });
    el.sunForm.addEventListener("submit", (e) => { e.preventDefault(); S.sunAutoTried = true; runSun(); });
    if (el.summaryTop) {
      el.summaryTop.addEventListener("submit", (e) => {
        if (e.target && e.target.id === "hintsForm") { e.preventDefault(); submitHints(); }
        else if (e.target && e.target.id === "buildingPromptForm") { e.preventDefault(); searchBuildingByPrompt(); }
      });
      el.summaryTop.addEventListener("input", (e) => {
        const node = e.target && e.target.closest ? e.target.closest("[data-hint]") : null;
        if (node && S.currentJob) {
          const draft = hintDraftFor(S.currentJob);
          draft[node.dataset.hint] = node.value;
          S.hintDraft = draft;
        }
        if (e.target && e.target.dataset && e.target.dataset.buildingPrompt) S.buildingPrompt = e.target.value;
      });
    }
    if (el.verifyContent) {
      el.verifyContent.addEventListener("submit", (e) => {
        const form = e.target && e.target.closest ? e.target.closest("form") : null;
        if (!form) return;
        if (form.id === "verifyShadowForm") { e.preventDefault(); runVerifyShadow(); }
        else if (form.id === "verifyWeatherForm") { e.preventDefault(); runVerifyWeather(); }
        else if (form.id === "verifyOsmForm") { e.preventDefault(); runVerifyOsm(); }
        else if (form.id === "verifyMeasureForm") { e.preventDefault(); runVerifyMeasure(); }
      });
      el.verifyContent.addEventListener("input", onVerifyField);
      el.verifyContent.addEventListener("change", onVerifyField);
    }
    if (el.aiContent) {
      el.aiContent.addEventListener("submit", (e) => {
        if (e.target && e.target.id === "aiChatForm") {
          e.preventDefault();
          const inp = $("#aiInput");
          sendAiMessage(inp ? inp.value : S.aiDraft);
        }
      });
      el.aiContent.addEventListener("input", (e) => {
        if (e.target && e.target.id === "aiInput") S.aiDraft = e.target.value;
      });
      el.aiContent.addEventListener("keydown", (e) => {
        if (e.target && e.target.id === "aiInput" && e.key === "Enter" && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          sendAiMessage(e.target.value);
        }
      });
    }
    if (el.objectOverlayToggle) el.objectOverlayToggle.addEventListener("change", renderObjectOverlay);
    if (el.photoStage) el.photoStage.addEventListener("click", (e) => {
      if (!S.photoView.upscaledUrl || S.photoView.zoom <= 1 || S.crop.active) return;
      const r = el.photoPreview.getBoundingClientRect();
      if (!r.width || !r.height) return;
      S.photoView.cx = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
      S.photoView.cy = Math.max(0, Math.min(1, (e.clientY - r.top) / r.height));
      renderPhotoZoom();
    });
    el.cropOcrBtn.addEventListener("click", startCropMode);
    $("#cropOcrBtn2").addEventListener("click", startCropMode);
    el.cropCancelBtn.addEventListener("click", () => exitCropMode());
    el.cropRunBtn.addEventListener("click", runCropOcr);
    el.cropOverlay.addEventListener("pointerdown", (e) => {
      if (!S.crop.active || S.crop.busy || (e.button != null && e.button !== 0)) return;
      e.preventDefault();
      S.crop.dragging = true; S.crop.start = cropPoint(e); S.crop.box = [S.crop.start[0], S.crop.start[1], S.crop.start[0], S.crop.start[1]];
      try { el.cropOverlay.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      el.cropRunBtn.disabled = true;
      el.cropHint.textContent = "Отпустите кнопку мыши, чтобы зафиксировать рамку";
      updateCropSelectionStyle();
    });
    el.cropOverlay.addEventListener("pointermove", (e) => {
      if (!S.crop.dragging || !S.crop.active) return;
      const p = cropPoint(e); if (!p || !S.crop.start) return;
      S.crop.box = [Math.min(S.crop.start[0], p[0]), Math.min(S.crop.start[1], p[1]), Math.max(S.crop.start[0], p[0]), Math.max(S.crop.start[1], p[1])];
      updateCropSelectionStyle();
    });
    const finishPointer = (e) => {
      if (!S.crop.dragging) return;
      try { el.cropOverlay.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      finishCropSelection();
    };
    el.cropOverlay.addEventListener("pointerup", finishPointer);
    el.cropOverlay.addEventListener("pointercancel", finishPointer);
    window.addEventListener("resize", () => { if (S.map) S.map.invalidateSize(); });
    window.addEventListener("popstate", () => {
      const m = /^#job=([a-f0-9]+)/.exec(location.hash);
      if (m) { if (m[1] !== S.currentJobId) openJob(m[1]); }
      else if (S.currentJobId) goHome(false);
    });
  }

  async function init() {
    bindEvents();
    await loadHistory();
    const m = /^#job=([a-f0-9]+)/.exec(location.hash);
    if (m) {
      // Deep link to an existing local job, e.g. after F5.
      try {
        await api(`/api/jobs/${encodeURIComponent(m[1])}`);
        openJob(m[1]);
      } catch (_) {
        try { history.replaceState(null, "", location.pathname); } catch (__) { /* ignore */ }
      }
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
