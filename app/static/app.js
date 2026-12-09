"use strict";

// Feature inits are independent; each bails out quietly if its DOM hooks are
// absent, so this one file can serve every page.
document.addEventListener("DOMContentLoaded", () => {
  initToast();
  initThemeToggle();
  initNavigationReset();
  initFilterDetails();
  initTabs();
  initAutoSubmit();
  initConfirmForms();
  initSourceSiteGuess();
  initSkillPreview();
  initOcr();
  initRawTextCounter();
  initGapChips();
  initCopyButtons();
  initFormErrors();
  initPrint();
});

// --- shared helpers -------------------------------------------------------

const MSG = {
  analyzing: "분석 중...",
  // constants.py의 EMPTY_REQUIRED_SKILLS / EMPTY_PREFERRED_SKILLS와 동일하게 유지.
  noRequiredSkills: "인식된 필수 스킬 없음",
  noPreferredSkills: "인식된 우대 스킬 없음",
  ocrOne: "인식 중...",
  ocrBatch: (i, n) => `이미지 ${i}/${n} 처리 중...`,
  ocrDoneOne: "텍스트 추출 완료",
  ocrDoneBatch: (n) => `${n}개 이미지 텍스트 추출 완료`,
  ocrFailed: "텍스트 추출에 실패했습니다.",
  ocrNoText: "텍스트를 찾지 못했습니다.",
  ocrBusy: "이미지 텍스트 추출이 진행 중입니다. 끝난 뒤 다시 시도해주세요.",
  ocrNoFile: "텍스트를 추출할 이미지 파일을 먼저 선택해주세요.",
  ocrPartial: (n, ok, failed) => `${n}개 중 ${ok}개 완료 (실패: ${failed})`,
  ocrAllFailed: (failed) => `텍스트 추출에 실패했습니다 (${failed})`,
  ocrImageName: (i) => `이미지 ${i}`,
  autoFilled: (n) => `원문에서 ${n}개 항목을 채웠습니다 — 저장 전에 확인하세요.`,
  detectingSource: "감지 중...",
  copied: "복사됨 ✓",
  copiedToast: "클립보드에 복사했습니다.",
  copyFailed: "복사 실패",
  copyFailedToast: "복사하지 못했습니다. 텍스트를 직접 선택해 복사해 주세요.",
  requestFailed: "요청을 처리하지 못했습니다. 잠시 후 다시 시도해주세요.",
  darkMode: "다크 모드",
  networkError: "서버에 연결하지 못했습니다. JobFit 서버가 실행 중인지 확인해주세요.",
};

// Toast lifetimes. Errors linger longer so they can be read; any toast can be
// dismissed early by clicking it.
const TOAST_MS = { success: 2500, error: 6000, flash: 3000 };

const REDUCED_MOTION = window.matchMedia("(prefers-reduced-motion: reduce)");

// Fade `el` out after `delay` ms, then remove it (300ms matches the .toast
// opacity transition in style.css). Shared by the server flash and showError.
// Skips the fade when the user prefers reduced motion.
function fadeOutAndRemove(el, delay) {
  setTimeout(() => {
    if (REDUCED_MOTION.matches) {
      el.remove();
      return;
    }
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 300);
  }, delay);
}

// Transient client-side toast. Lands in #toast-region (a persistent aria-live
// region in base.html) so screen readers announce it; falls back to prepending
// into #main-content on the off chance the region is missing.
function showToast(text, kind) {
  const el = document.createElement("div");
  el.className = "toast toast-" + (kind || "success");
  el.setAttribute("role", kind === "error" ? "alert" : "status");
  el.textContent = text;
  const region = document.getElementById("toast-region");
  (region || document.getElementById("main-content") || document.body).prepend(el);
  el.addEventListener("click", () => el.remove());
  fadeOutAndRemove(el, kind === "error" ? TOAST_MS.error : TOAST_MS.success);
}

function showError(text) {
  showToast(text, "error");
}

// Put a button into a loading state: disabled, aria-busy, spinner + label swap.
// Returns a function that restores it.
function setButtonBusy(btn, busyLabel) {
  if (!btn) return () => {};
  const prevHTML = btn.innerHTML;
  const wasDisabled = btn.disabled;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.innerHTML =
    '<span class="spinner" aria-hidden="true"></span>' +
    (busyLabel != null ? busyLabel : btn.textContent);
  return () => {
    btn.innerHTML = prevHTML;
    btn.disabled = wasDisabled;
    btn.removeAttribute("aria-busy");
  };
}

// FastAPI's `detail` is a (Korean) string for HTTPException but a list of
// English {loc, msg, ...} objects for request-validation 422s — show only the
// former; anything else gets the generic message.
function errorDetail(data) {
  const detail = data && data.detail;
  return typeof detail === "string" && detail ? detail : MSG.requestFailed;
}

// fetch() that turns network failures (server stopped, etc.) into a Korean
// message instead of the browser's "Failed to fetch".
async function fetchOrExplain(url, options) {
  try {
    return await fetch(url, options);
  } catch (e) {
    throw new Error(MSG.networkError);
  }
}

async function postForm(url, params) {
  const res = await fetchOrExplain(url, { method: "POST", body: new URLSearchParams(params) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(errorDetail(data));
  return data;
}

// --- features -----------------------------------------------------------

function initToast() {
  const toast = document.getElementById("toast");
  if (!toast) return;
  const url = new URL(window.location.href);
  url.searchParams.delete("msg");
  window.history.replaceState({}, "", url);
  toast.addEventListener("click", () => toast.remove());
  // An error flash stays until dismissed — it may explain why a save failed.
  if (!toast.classList.contains("toast-error")) fadeOutAndRemove(toast, TOAST_MS.flash);
}

// Back/forward restores a page from the bfcache exactly as it was left — with
// the top progress bar from an auto-submit still running. Clear it.
function initNavigationReset() {
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) document.body.classList.remove("is-navigating");
  });
}

// Job-list filters render <details open> so they work without JS; on narrow
// screens collapse them (unless a filter is active) to save space, and reopen
// when the viewport widens (the summary toggle is hidden there).
function initFilterDetails() {
  const details = document.querySelector("details[data-collapse-mobile]");
  if (!details) return;
  const wide = window.matchMedia("(min-width: 701px)");
  if (!wide.matches && !details.hasAttribute("data-has-active")) details.open = false;
  wide.addEventListener("change", (e) => {
    if (e.matches) details.open = true;
  });
}

function initThemeToggle() {
  const root = document.documentElement;
  const isDark = () => root.getAttribute("data-theme") === "dark";
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
  const themeToggle = document.getElementById("theme-toggle");

  const sync = () => {
    if (!themeToggle) return;
    themeToggle.textContent = isDark() ? "☀️" : "🌙";
    themeToggle.setAttribute("aria-pressed", String(isDark()));
    // Fixed label + aria-pressed: a toggle button announces its state once
    // ("다크 모드, 눌림") instead of a label that flips along with it.
    themeToggle.setAttribute("aria-label", MSG.darkMode);
  };

  // While the user has made no explicit choice, follow the OS as it changes.
  systemDark.addEventListener("change", (e) => {
    if (root.hasAttribute("data-theme-auto")) {
      root.setAttribute("data-theme", e.matches ? "dark" : "light");
      sync();
    }
  });

  sync();
  if (!themeToggle) return;
  themeToggle.addEventListener("click", () => {
    const next = isDark() ? "light" : "dark";
    root.setAttribute("data-theme", next);
    root.removeAttribute("data-theme-auto");
    try {
      localStorage.setItem("theme", next);
    } catch (e) {
      /* private mode / storage disabled — toggle still works for this page */
    }
    sync();
  });
}

function initTabs() {
  const tabButtons = Array.from(document.querySelectorAll(".tab-btn[data-tab]"));
  if (!tabButtons.length) return;

  const select = (btn, { focus = false } = {}) => {
    tabButtons.forEach((b) => {
      const on = b === btn;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      const panel = document.getElementById(b.dataset.tab);
      if (panel) {
        panel.classList.toggle("active", on);
        panel.hidden = !on;
      }
    });
    if (focus) btn.focus();
  };

  tabButtons.forEach((btn, i) => {
    btn.addEventListener("click", () => select(btn));
    btn.addEventListener("keydown", (e) => {
      const keys = { ArrowRight: 1, ArrowLeft: -1, Home: "first", End: "last" };
      if (!(e.key in keys)) return;
      e.preventDefault();
      let next;
      if (keys[e.key] === "first") next = tabButtons[0];
      else if (keys[e.key] === "last") next = tabButtons[tabButtons.length - 1];
      else next = tabButtons[(i + keys[e.key] + tabButtons.length) % tabButtons.length];
      select(next, { focus: true });
    });
  });

  // Normalise initial roving-tabindex state from whichever tab is active.
  const active = tabButtons.find((b) => b.classList.contains("active")) || tabButtons[0];
  select(active);
}

// Progressive enhancement for filter/status <select>s: submit on change so the
// paired submit button (kept in the markup for no-JS use) isn't needed.
function initAutoSubmit() {
  document.querySelectorAll("[data-autosubmit]").forEach((el) => {
    el.addEventListener("change", () => {
      if (!el.form) return;
      // form.submit() skips constraint validation — e.g. a `required` picker
      // switched back to its placeholder must not navigate.
      if (!el.form.checkValidity()) return;
      // The change triggers a full-page GET; show a top progress bar so the
      // wait isn't a dead moment.
      document.body.classList.add("is-navigating");
      el.form.submit();
    });
  });
}

function initConfirmForms() {
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
}

function initSourceSiteGuess() {
  const urlEl = document.getElementById("url");
  const sourceSiteEl = document.getElementById("source_site");
  if (!urlEl || !sourceSiteEl) return;

  let sourceSiteTouched = false;
  sourceSiteEl.addEventListener("input", () => { sourceSiteTouched = true; });
  sourceSiteEl.addEventListener("change", () => { sourceSiteTouched = true; });

  const statusEl = document.getElementById("source-site-status");
  // `change` and `blur` both fire after one edit — only ask once per value.
  let lastGuessedUrl = urlEl.value.trim();
  const guessSource = async () => {
    const url = urlEl.value.trim();
    if (sourceSiteTouched || !url || url === lastGuessedUrl) return;
    lastGuessedUrl = url;
    if (statusEl) statusEl.textContent = MSG.detectingSource;
    try {
      const data = await postForm("/jobs/guess-source", { url: urlEl.value });
      if (statusEl) statusEl.textContent = "";
      if (!data.source_site) return;
      sourceSiteEl.value = data.source_site;
      sourceSiteEl.classList.add("field-flash");
      setTimeout(() => sourceSiteEl.classList.remove("field-flash"), 700);
    } catch (e) {
      // A failed source guess is a convenience miss, not worth interrupting the
      // user — they can still type the site in by hand.
      if (statusEl) statusEl.textContent = "";
    }
  };

  urlEl.addEventListener("change", guessSource);
  urlEl.addEventListener("blur", guessSource);
}

// Set by initSkillPreview so OCR can re-run the preview after appending text.
let runSkillPreview = null;

function initSkillPreview() {
  const previewBtn = document.getElementById("preview-btn");
  const rawTextEl = document.getElementById("raw_text");
  if (!previewBtn || !rawTextEl) return;

  // Fields the user has typed/selected into by hand are never overwritten by an
  // auto-guess, even if they later clear them back out. Fields that already
  // hold a value (the edit form, or a re-rendered form after a failed save) are
  // left alone too — only empty fields, or ones this preview filled itself, get
  // a guess.
  const autoFillIds = [
    "title", "company", "address", "position", "experience_level",
    "employment_type", "remote_policy", "deadline", "salary_text",
  ];
  const touched = new Set();
  const autoFilled = new Set();
  autoFillIds.forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", () => touched.add(id));
    el.addEventListener("change", () => touched.add(id));
  });

  const runPreview = async () => {
    const rawText = rawTextEl.value;
    if (!rawText.trim() || previewBtn.disabled) return;
    const restore = setButtonBusy(previewBtn, MSG.analyzing);
    try {
      const data = await postForm("/jobs/preview", { raw_text: rawText });
      const required = data.required_skills || [];
      const preferred = data.preferred_skills || [];
      document.getElementById("preview-required").textContent =
        required.length ? required.join(", ") : MSG.noRequiredSkills;
      document.getElementById("preview-preferred").textContent =
        preferred.length ? preferred.join(", ") : MSG.noPreferredSkills;
      document.getElementById("preview-result").hidden = false;

      const filled = [];
      autoFillIds.forEach((id) => {
        if (touched.has(id)) return;
        const value = data[id];
        if (!value) return;
        const el = document.getElementById(id);
        if (!el) return;
        if (el.value && !autoFilled.has(id)) return;
        if (el.tagName === "SELECT" && !Array.from(el.options).some((o) => o.value === value)) {
          // e.g. an experience range like "3년 이상" that isn't a preset option
          // — add it so the guess isn't silently dropped.
          el.add(new Option(value, value, true, true));
        }
        el.value = value;
        el.classList.add("field-flash");
        setTimeout(() => el.classList.remove("field-flash"), 900);
        autoFilled.add(id);
        filled.push(id);
      });
      if (filled.length) showToast(MSG.autoFilled(filled.length));
    } catch (e) {
      showError(e.message || MSG.requestFailed);
    } finally {
      restore();
    }
  };

  previewBtn.addEventListener("click", runPreview);
  runSkillPreview = runPreview;

  // Paste-and-go: auto-fill as soon as the posting text lands, no extra click.
  rawTextEl.addEventListener("paste", (event) => {
    const items = event.clipboardData ? Array.from(event.clipboardData.items) : [];
    const imageFiles = items
      .filter((item) => item.type.startsWith("image/"))
      .map((item) => item.getAsFile())
      .filter(Boolean);
    if (imageFiles.length) {
      // A pasted screenshot has no text payload to fall through to, so route it
      // to OCR instead of letting the browser paste it as an object/blob.
      event.preventDefault();
      runOcrFiles(imageFiles);
      return;
    }
    setTimeout(runPreview, 0);
  });
}

// Networking only — no DOM updates — so runOcrFiles can process a batch one at a
// time without each call fighting over the shared status text.
async function ocrOneFile(file) {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetchOrExplain("/jobs/ocr", { method: "POST", body: formData });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" && data.detail ? data.detail : MSG.ocrFailed);
  const extracted = (data.text || "").trim();
  if (!extracted) throw new Error(MSG.ocrNoText);
  return extracted;
}

// One OCR batch at a time: a second run (e.g. pasting a screenshot mid-batch)
// would capture the busy button as its "restore" state and leave it disabled.
let ocrRunning = false;

async function runOcrFiles(files) {
  const rawTextEl = document.getElementById("raw_text");
  const ocrStatusEl = document.getElementById("ocr-status");
  const ocrBtn = document.getElementById("ocr-btn");
  if (!rawTextEl || !ocrStatusEl) return;
  if (!files.length) {
    showError(MSG.ocrNoFile);
    return;
  }
  if (ocrRunning) {
    showError(MSG.ocrBusy);
    return;
  }
  ocrRunning = true;
  const restoreOcrBtn = setButtonBusy(ocrBtn, MSG.ocrOne);

  const extractedTexts = [];
  const failed = [];
  try {
    for (let i = 0; i < files.length; i++) {
      ocrStatusEl.textContent =
        files.length > 1 ? MSG.ocrBatch(i + 1, files.length) : MSG.ocrOne;
      try {
        extractedTexts.push(await ocrOneFile(files[i]));
      } catch (e) {
        failed.push(files[i].name || MSG.ocrImageName(i + 1));
      }
    }

    if (extractedTexts.length) {
      const combined = extractedTexts.join("\n\n");
      rawTextEl.value = rawTextEl.value.trim()
        ? `${rawTextEl.value}\n\n${combined}`
        : combined;
      rawTextEl.dispatchEvent(new Event("input"));
    }

    if (!failed.length) {
      ocrStatusEl.textContent =
        files.length > 1 ? MSG.ocrDoneBatch(files.length) : MSG.ocrDoneOne;
    } else if (extractedTexts.length) {
      ocrStatusEl.textContent = MSG.ocrPartial(files.length, extractedTexts.length, failed.join(", "));
    } else {
      ocrStatusEl.textContent = "";
      showError(MSG.ocrAllFailed(failed.join(", ")));
    }

    if (extractedTexts.length && runSkillPreview) runSkillPreview();
  } finally {
    restoreOcrBtn();
    ocrRunning = false;
  }
}

function initOcr() {
  const ocrBtn = document.getElementById("ocr-btn");
  const ocrFileEl = document.getElementById("ocr-file");
  if (!ocrBtn || !ocrFileEl) return;
  ocrBtn.addEventListener("click", async () => {
    const files = Array.from(ocrFileEl.files);
    await runOcrFiles(files);
    // Clear the picker so pressing the button again doesn't re-append the
    // same text (unless the run was refused because one was already going).
    if (files.length && !ocrRunning) ocrFileEl.value = "";
  });
}

function initRawTextCounter() {
  const rawTextEl = document.getElementById("raw_text");
  const rawTextCountEl = document.getElementById("raw-text-count");
  if (!rawTextEl || !rawTextCountEl) return;
  const updateCount = () => {
    rawTextCountEl.textContent = rawTextEl.value.length
      ? `${rawTextEl.value.length}자 입력됨`
      : "";
  };
  updateCount();
  rawTextEl.addEventListener("input", updateCount);
}

// Profile page: copy a generated section's text to the clipboard.
function initCopyButtons() {
  const buttons = document.querySelectorAll(".copy-btn[data-copy-target]");
  if (!buttons.length) return;
  buttons.forEach((btn) => {
    const defaultText = btn.textContent;
    btn.addEventListener("click", async () => {
      const target = document.getElementById(btn.dataset.copyTarget);
      if (!target) return;
      const text = target.textContent;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          // execCommand fallback for non-secure contexts (e.g. a LAN-IP http:// host).
          const range = document.createRange();
          range.selectNodeContents(target);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          document.execCommand("copy");
          sel.removeAllRanges();
        }
        btn.textContent = MSG.copied;
        showToast(MSG.copiedToast);
      } catch (e) {
        btn.textContent = MSG.copyFailed;
        showError(MSG.copyFailedToast);
      }
      setTimeout(() => { btn.textContent = defaultText; }, 1500);
    });
  });
}

// Tailor workspace: clicking a missing-skill chip adds it to the skills input.
function initGapChips() {
  const chips = document.querySelectorAll(".gap-chip");
  if (!chips.length) return;
  chips.forEach((chip) => {
    chip.addEventListener("click", () => {
      const input = document.querySelector('input[name="skills_text"]');
      if (!input) return;
      // Strip the "+ " or "≈ " prefix the chip renders.
      const skill = chip.textContent.replace(/^[+≈]\s*/, "").trim();
      const current = input.value.split(",").map((s) => s.trim()).filter(Boolean);
      if (!current.includes(skill)) current.push(skill);
      input.value = current.join(", ");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    });
  });
}

// After a failed form POST the server re-renders with .field-error marks; pull
// focus to the first one so the user isn't left staring at an unchanged page.
function initFormErrors() {
  const first = document.querySelector(".field-error, [aria-invalid='true']");
  if (!first) return;
  const target = first.matches("input, select, textarea")
    ? first
    : first.querySelector("input, select, textarea") || first;
  target.focus({ preventScroll: true });
  target.scrollIntoView({
    block: "center",
    behavior: REDUCED_MOTION.matches ? "auto" : "smooth",
  });
}

// Print: [data-print] buttons call window.print(); closed <details> (checklist,
// 원문) are opened for the printout and closed again afterwards so the screen
// state is unchanged. Also covers Ctrl+P, which fires the same events.
function initPrint() {
  document.querySelectorAll("[data-print]").forEach((btn) => {
    btn.addEventListener("click", () => window.print());
  });
  let opened = [];
  window.addEventListener("beforeprint", () => {
    opened = Array.from(document.querySelectorAll("main details:not([open])"));
    opened.forEach((d) => { d.open = true; });
  });
  window.addEventListener("afterprint", () => {
    opened.forEach((d) => { d.open = false; });
    opened = [];
  });
}
