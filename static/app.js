/* Quran Fix Workbench — Frontend Controller */
(() => {
  "use strict";

  const state = {
    modeInfo: null,
    surahs: [],
    surahByNum: {},
    marked: null,
    cacheStatus: { cached_count: 0, total_surahs: 114 },

    sidebarTab: "marked",      // "marked" | "all"
    markedFilter: "remaining", // "remaining" | "fixed" | "false_report" | "all"
    sidebarSearch: "",
    expandedSurahs: new Set(),

    currentSurah: 4,
    currentAyah: 10,
    ayahData: null,            // response from /api/ayah/{s}/{a}
    savedText: "",
    baseText: "",

    pdfMode: "translation",    // "translation" | "both" | "full"
    cropPad: "normal",         // "tight" | "normal" | "generous"
    diffOverlay: false,
    zoomMode: "fit",           // "fit" | "pct"
    zoomPct: 100,
    fullPageNum: 1,
    fullPageLayout: null,

    theme: localStorage.getItem("qfw_theme") || "paper",
    layout: localStorage.getItem("qfw_layout") || "stacked",
    dvFont: localStorage.getItem("qfw_dv_font") || "tharujamaanu",
    diffAssistOpen: true,
    loadToken: 0,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "dataset") Object.assign(node.dataset, v);
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  let toastTimer = null;
  function showToast(msg, duration = 2400) {
    const t = $("toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, duration);
  }

  function showError(msg) {
    $("errorBannerText").textContent = msg;
    $("errorBanner").hidden = false;
  }

  function hideError() {
    $("errorBanner").hidden = true;
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const ct = res.headers.get("content-type") || "";
    const data = ct.includes("application/json") ? await res.json() : await res.text();
    if (!res.ok) {
      const msg = typeof data === "object" && data && data.error ? data.error : `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return data;
  }

  // Theme & layout
  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("qfw_theme", theme);
  }

  function applyLayout(layout) {
    state.layout = layout;
    document.documentElement.dataset.layout = layout;
    localStorage.setItem("qfw_layout", layout);
    $("btnLayoutStacked").classList.toggle("active", layout === "stacked");
    $("btnLayoutSplit").classList.toggle("active", layout === "split");
  }

  function applyDvFont(font) {
    state.dvFont = font === "faruma" ? "faruma" : "tharujamaanu";
    document.documentElement.dataset.dvFont = state.dvFont;
    localStorage.setItem("qfw_dv_font", state.dvFont);
    document.querySelectorAll("[data-dv-font]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.dvFont === state.dvFont);
    });
  }

  // Queue helpers
  function getActiveQueue() {
    if (state.sidebarTab === "marked" && state.marked) {
      const items = [];
      for (const sEntry of state.marked.surahs) {
        for (const aEntry of sEntry.ayahs) {
          if (state.markedFilter === "all" || aEntry.status === state.markedFilter) {
            items.push({ surah: sEntry.surah, ayah: aEntry.ayah, status: aEntry.status });
          }
        }
      }
      return items;
    }
    // In All Surahs mode, step sequentially through current surah
    const meta = state.surahByNum[state.currentSurah];
    if (!meta) return [];
    return Array.from({ length: meta.ayah_count }, (_, i) => ({
      surah: state.currentSurah,
      ayah: i + 1,
      status: "all",
    }));
  }

  function getAdjacentQueueItem(delta) {
    const queue = getActiveQueue();
    if (!queue.length) return null;
    const idx = queue.findIndex((it) => it.surah === state.currentSurah && it.ayah === state.currentAyah);
    if (idx >= 0) {
      const target = idx + delta;
      if (target >= 0 && target < queue.length) return queue[target];
      return null;
    }
    // Current verse not in active filter — pick first item when stepping forward
    return delta > 0 ? queue[0] : queue[queue.length - 1];
  }

  function updateQueuePosition() {
    const queue = getActiveQueue();
    const idx = queue.findIndex((it) => it.surah === state.currentSurah && it.ayah === state.currentAyah);
    $("queuePosLabel").textContent = idx >= 0 ? `${idx + 1} of ${queue.length}` : queue.length ? `${queue.length} in queue` : "";
    $("btnPrevVerse").disabled = !getAdjacentQueueItem(-1);
    $("btnNextVerse").disabled = !getAdjacentQueueItem(1);
  }

  // Progress & mode UI
  function renderProgress() {
    if (!state.marked) return;
    const { fixed, total, percent } = state.marked;
    $("progressBarFill").style.width = `${Math.min(100, Math.max(0, percent))}%`;
    $("progressText").textContent = `${fixed}/${total} · ${percent.toFixed(1)}%`;
  }

  function renderModeInfo() {
    if (!state.modeInfo) return;
    const badge = $("modeBadge");
    if (state.modeInfo.mode === "repo") {
      const br = state.modeInfo.git && state.modeInfo.git.branch ? ` · ${state.modeInfo.git.branch}` : "";
      badge.textContent = `Repo${br}`;
      badge.classList.add("mode-repo");
    } else {
      badge.textContent = state.modeInfo.has_standalone_draft ? "Standalone (Draft)" : "Standalone";
      badge.classList.remove("mode-repo");
    }
    $("cacheFootText").textContent = `${state.cacheStatus.cached_count}/${state.cacheStatus.total_surahs} PDFs cached`;
  }

  // Sidebar rendering
  function renderSidebar() {
    const container = $("sidebarList");
    container.textContent = "";
    const q = state.sidebarSearch.trim().toLowerCase();

    if (state.sidebarTab === "marked") {
      $("filterRow").hidden = false;
      if (!state.marked) return;

      let shownCount = 0;
      for (const sEntry of state.marked.surahs) {
        const meta = state.surahByNum[sEntry.surah];
        if (!meta) continue;
        if (q) {
          const hay = `${meta.number} ${meta.english_name} ${meta.arabic_name}`.toLowerCase();
          if (!hay.includes(q)) continue;
        }
        const filteredAyahs = sEntry.ayahs.filter(
          (a) => state.markedFilter === "all" || a.status === state.markedFilter
        );
        if (!filteredAyahs.length) continue;
        shownCount += filteredAyahs.length;

        const isExpanded = state.expandedSurahs.has(sEntry.surah) || sEntry.surah === state.currentSurah || !!q;
        const header = el(
          "button",
          {
            type: "button",
            class: `surah-group-header${sEntry.surah === state.currentSurah ? " active-surah" : ""}`,
            "aria-expanded": isExpanded ? "true" : "false",
            onclick: () => {
              if (state.expandedSurahs.has(sEntry.surah)) state.expandedSurahs.delete(sEntry.surah);
              else state.expandedSurahs.add(sEntry.surah);
              renderSidebar();
            },
          },
          [
            el("span", { class: "surah-group-title" }, [
              el("span", { class: "surah-num tabular", text: String(meta.number) }),
              el("span", { text: meta.english_name }),
            ]),
            el("span", {
              class: "surah-count tabular",
              text: `${sEntry.fixed}/${sEntry.total}`,
            }),
          ]
        );

        const groupChildren = [header];
        if (isExpanded) {
          const grid = el(
            "div",
            { class: "ayah-chip-grid" },
            filteredAyahs.map((aItem) => {
              const isCurrent = sEntry.surah === state.currentSurah && aItem.ayah === state.currentAyah;
              return el("button", {
                type: "button",
                class: `ayah-chip status-${aItem.status}${isCurrent ? " current" : ""}`,
                text: String(aItem.ayah),
                title: `${meta.number}:${aItem.ayah} (${aItem.status.replace("_", " ")})`,
                onclick: () => loadAyah(sEntry.surah, aItem.ayah),
              });
            })
          );
          groupChildren.push(grid);
        }
        container.append(el("div", { class: "surah-group" }, groupChildren));
      }

      if (!shownCount) {
        container.append(
          el("div", { class: "sidebar-empty" }, [
            el("p", { text: "No marked verses match this filter." }),
            el("button", {
              type: "button",
              class: "mini-btn",
              text: "Show all marked",
              onclick: () => {
                state.markedFilter = "all";
                state.sidebarSearch = "";
                $("sidebarSearch").value = "";
                syncFilterPills();
                renderSidebar();
              },
            }),
          ])
        );
      }
    } else {
      $("filterRow").hidden = true;
      for (const meta of state.surahs) {
        if (q) {
          const hay = `${meta.number} ${meta.english_name} ${meta.arabic_name}`.toLowerCase();
          if (!hay.includes(q)) continue;
        }
        const isCurrent = meta.number === state.currentSurah;
        container.append(
          el(
            "button",
            {
              type: "button",
              class: `surah-row-btn${isCurrent ? " current" : ""}`,
              onclick: () => loadAyah(meta.number, 1),
            },
            [
              el("span", { class: "surah-group-title" }, [
                el("span", { class: "surah-num tabular", text: String(meta.number) }),
                el("span", { text: meta.english_name }),
              ]),
              el("span", { class: "surah-group-title" }, [
                meta.cached ? el("span", { class: "cache-dot", title: "PDF cached locally" }) : null,
                el("span", { class: "surah-count tabular", text: `${meta.ayah_count}` }),
              ]),
            ]
          )
        );
      }
    }
    updateQueuePosition();
  }

  function syncFilterPills() {
    document.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.filter === state.markedFilter);
    });
  }

  function syncModeButtons() {
    document.querySelectorAll(".pdf-toolbar [data-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === state.pdfMode);
    });
    const isFull = state.pdfMode === "full";
    $("cropControls").hidden = isFull;
    $("fullPageControls").hidden = !isFull;
    $("pageAyahStrip").hidden = !isFull;
  }

  function syncPadButtons() {
    document.querySelectorAll("[data-pad]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.pad === state.cropPad);
    });
  }

  function syncZoomUI() {
    $("zoomLabel").textContent = state.zoomMode === "fit" ? "Fit" : `${state.zoomPct}%`;
    $("btnZoomFit").classList.toggle("active", state.zoomMode === "fit");
    applyZoomToImages();
  }

  function applyZoomToImages() {
    document.querySelectorAll(".slice-card, .fullpage-stage").forEach((card) => {
      const img = card.querySelector("img");
      if (!img) return;
      if (state.zoomMode === "fit") {
        card.classList.add("fit-width");
        img.style.width = "";
      } else {
        card.classList.remove("fit-width");
        const baseW = card.classList.contains("fullpage-stage") ? 720 : 760;
        img.style.width = `${Math.round((baseW * state.zoomPct) / 100)}px`;
      }
    });
  }

  // Dirty guard
  function isEditorDirty() {
    if (!state.ayahData) return false;
    return $("verseEditor").value.trim() !== state.savedText.trim();
  }

  function updateDirtyUI() {
    const dirty = isEditorDirty();
    $("dirtyBadge").hidden = !dirty;
    renderLiveEditDiff();
  }

  // Diff rendering
  function renderDiffAssist(diffInfo) {
    const summaryEl = $("diffSummary");
    const tokensEl = $("diffTokens");
    tokensEl.textContent = "";
    if (!diffInfo) {
      summaryEl.textContent = "";
      return;
    }
    summaryEl.textContent = diffInfo.summary || "";
    const tokens = diffInfo.master_tokens || [];
    for (const tok of tokens) {
      if (tok.kind === "diff") {
        tokensEl.append(el("span", { class: "tok-diff", text: tok.text }));
      } else if (tok.kind === "arabic") {
        tokensEl.append(el("span", { class: "tok-arabic", lang: "ar", dir: "rtl", text: tok.text }));
      } else {
        tokensEl.append(document.createTextNode(tok.text));
      }
    }
  }

  function renderLiveEditDiff() {
    const current = $("verseEditor").value;
    const base = state.baseText;
    const box = $("liveEditDiff");
    const target = $("liveEditDiffTokens");
    if (!state.ayahData || current === base) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    target.textContent = "";
    // Quick client-side word diff (matches server word diff visually)
    const a = base.split(/\s+/).filter(Boolean);
    const b = current.split(/\s+/).filter(Boolean);
    const ops = computeWordDiffClient(a, b);
    ops.forEach((op, idx) => {
      if (idx > 0) target.append(document.createTextNode(" "));
      if (op.op === "delete") target.append(el("span", { class: "tok-del", text: op.text }));
      else if (op.op === "insert") target.append(el("span", { class: "tok-ins", text: op.text }));
      else target.append(document.createTextNode(op.text));
    });
  }

  // Simple LCS-based word diff for live client preview
  function computeWordDiffClient(a, b) {
    const n = a.length;
    const m = b.length;
    if (n * m > 25000) {
      return [
        { op: "delete", text: a.join(" ") },
        { op: "insert", text: b.join(" ") },
      ];
    }
    const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const out = [];
    let i = 0;
    let j = 0;
    const push = (op, word) => {
      if (out.length && out[out.length - 1].op === op) out[out.length - 1].text += ` ${word}`;
      else out.push({ op, text: word });
    };
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        push("equal", a[i]);
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        push("delete", a[i]);
        i++;
      } else {
        push("insert", b[j]);
        j++;
      }
    }
    while (i < n) push("delete", a[i++]);
    while (j < m) push("insert", b[j++]);
    return out;
  }

  // PDF rendering
  function renderPdfView() {
    if (!state.ayahData) return;
    syncModeButtons();
    syncPadButtons();
    const { surah, ayah } = state.ayahData.verse;
    const pdf = state.ayahData.pdf;
    const content = $("pdfContent");
    content.textContent = "";

    const firstPage = state.pdfMode === "both" ? pdf.both_pages[0] : pdf.pages[0];
    $("openPdfLink").href = `${pdf.pdf_url}#page=${firstPage || 1}`;
    const mushafText = (pdf.mushaf_pages || []).filter(Boolean).join("–");
    const pagesText = (pdf.pages || []).join("–");
    $("pdfPageMeta").textContent = mushafText
      ? `PDF p.${pagesText} of ${pdf.total_pdf_pages} · Mushaf p.${mushafText}`
      : `PDF p.${pagesText} of ${pdf.total_pdf_pages}`;

    if (state.pdfMode === "full") {
      renderFullPage(surah, state.fullPageNum);
      return;
    }

    const slices = state.pdfMode === "both" ? pdf.both_slices : pdf.dhivehi_slices;
    const overlayFlag = state.diffOverlay ? "1" : "0";
    const dpi = pdf.dpi || 220;

    slices.forEach((sl, idx) => {
      if (idx > 0) {
        content.append(el("div", { class: "page-divider tabular", text: `Page break → PDF p.${sl.page}` }));
      }
      const img = el("img", {
        src: `/api/crop/${surah}/${ayah}/${idx}?mode=${state.pdfMode}&pad=${state.cropPad}&dpi=${dpi}&overlay=${overlayFlag}&v=${state.loadToken}`,
        alt: `Cropped PDF for ${surah}:${ayah} (page ${sl.page})`,
        loading: "eager",
      });
      img.addEventListener("error", () => {
        showError(`Could not load PDF crop image for ${surah}:${ayah} (page ${sl.page}).`);
      });

      const card = el("div", { class: `slice-card${state.zoomMode === "fit" ? " fit-width" : ""}` }, [
        img,
        el("div", { class: "slice-foot tabular" }, [
          el("span", { text: `PDF p.${sl.page}` }),
          el("button", {
            type: "button",
            text: `Open full page ${sl.page}`,
            onclick: () => {
              state.pdfMode = "full";
              state.fullPageNum = sl.page;
              renderPdfView();
            },
          }),
        ]),
      ]);
      content.append(card);
    });
    applyZoomToImages();
  }

  async function renderFullPage(surah, page) {
    const token = state.loadToken;
    const total = state.ayahData ? state.ayahData.pdf.total_pdf_pages : 1;
    const clampedPage = Math.max(1, Math.min(total, page));
    state.fullPageNum = clampedPage;
    $("pageJumpInput").value = String(clampedPage);
    $("pageJumpInput").max = String(total);
    $("pageTotalLabel").textContent = `/ ${total}`;
    $("btnPrevPage").disabled = clampedPage <= 1;
    $("btnNextPage").disabled = clampedPage >= total;

    const content = $("pdfContent");
    content.textContent = "";

    const img = el("img", {
      src: `/api/pdf/${surah}/page/${clampedPage}?dpi=180&highlight_ayah=${state.currentAyah}`,
      alt: `Surah ${surah} PDF page ${clampedPage}`,
    });
    const bboxLayer = el("div", { class: "bbox-layer" });
    const stage = el("div", { class: `fullpage-stage${state.zoomMode === "fit" ? " fit-width" : ""}` }, [
      img,
      bboxLayer,
    ]);
    content.append(stage);
    applyZoomToImages();

    const strip = $("pageAyahStrip");
    strip.textContent = "Loading page layout...";

    try {
      const layout = await apiFetch(`/api/pdf/${surah}/page/${clampedPage}/layout`);
      if (token !== state.loadToken || state.pdfMode !== "full" || state.fullPageNum !== clampedPage) return;
      state.fullPageLayout = layout;
      strip.textContent = "";
      strip.append(el("span", { text: layout.mushaf_page ? `Mushaf p.${layout.mushaf_page} · Ayahs:` : "Ayahs on page:" }));

      for (const blk of layout.ayah_blocks) {
        const label = blk.combined_ayahs.length > 1
          ? `${blk.combined_ayahs[0]}–${blk.combined_ayahs[blk.combined_ayahs.length - 1]}`
          : String(blk.ayah);
        const isCurrent = blk.combined_ayahs.includes(state.currentAyah);

        strip.append(
          el("button", {
            type: "button",
            class: `mini-btn tabular${isCurrent ? " active" : ""}`,
            text: label,
            onclick: () => loadAyah(surah, blk.ayah),
          })
        );

        for (const box of blk.dhivehi_boxes) {
          const hit = el(
            "button",
            {
              type: "button",
              class: `bbox-hit${isCurrent ? " is-current" : ""}`,
              title: `Jump to ${surah}:${label}`,
              "aria-label": `Select ayah ${surah}:${label}`,
              onclick: () => loadAyah(surah, blk.ayah),
            },
            [el("span", { class: "bbox-tag", text: `${surah}:${label}` })]
          );
          hit.style.left = `${box.x0 * 100}%`;
          hit.style.top = `${box.y0 * 100}%`;
          hit.style.width = `${(box.x1 - box.x0) * 100}%`;
          hit.style.height = `${(box.y1 - box.y0) * 100}%`;
          bboxLayer.append(hit);
        }
      }
      if (!layout.ayah_blocks.length) {
        strip.append(el("span", { class: "muted", text: "No ayah translation markers on this page." }));
      }
    } catch (err) {
      strip.textContent = `Could not load page overlay: ${err.message}`;
    }
  }

  // Prefetch next item in queue for snappy transitions
  function prefetchNext() {
    const next = getAdjacentQueueItem(1);
    if (!next) return;
    fetch(`/api/ayah/${next.surah}/${next.ayah}?pad=${state.cropPad}&dpi=220`).catch(() => {});
    const preImg = new Image();
    preImg.src = `/api/crop/${next.surah}/${next.ayah}/0?mode=${state.pdfMode === "both" ? "both" : "translation"}&pad=${state.cropPad}&dpi=220`;
  }

  // Load a verse
  async function loadAyah(surah, ayah, opts = {}) {
    if (!opts.skipDirtyCheck && isEditorDirty()) {
      const ok = window.confirm("You have unsaved edits for this verse. Discard them and continue?");
      if (!ok) return;
    }
    hideError();
    const token = ++state.loadToken;
    state.currentSurah = surah;
    state.currentAyah = ayah;
    $("falseReportBar").hidden = true;
    const isCached = Boolean(state.surahByNum[surah] && state.surahByNum[surah].cached);
    $("pdfContent").textContent = "";
    $("pdfContent").append(
      el("div", { class: "skeleton-crop" }),
      el("p", {
        class: "muted",
        text: isCached
          ? `Loading crop for ${surah}:${ayah}…`
          : `Downloading & indexing Surah ${surah} PDF from presidency.gov.mv (first visit only)…`,
      })
    );

    try {
      const data = await apiFetch(`/api/ayah/${surah}/${ayah}?pad=${state.cropPad}&dpi=220`);
      if (token !== state.loadToken) return;
      state.ayahData = data;
      state.savedText = data.verse.current_text;
      state.baseText = data.verse.base_text;
      state.fullPageNum = data.pdf.pages[0] || 1;

      // Mark surah cached locally if it just finished downloading
      if (state.surahByNum[surah] && !state.surahByNum[surah].cached) {
        state.surahByNum[surah].cached = true;
        state.cacheStatus.cached_count = state.surahs.filter((s) => s.cached).length;
        renderModeInfo();
      }

      renderVerseHeaderAndEditor(data);
      renderDiffAssist(data.diff_assist);
      renderPdfView();
      renderSidebar();
      prefetchNext();
    } catch (err) {
      if (token !== state.loadToken) return;
      $("pdfContent").textContent = "";
      showError(`Failed to load ${surah}:${ayah}: ${err.message}`);
    }
  }

  function renderVerseHeaderAndEditor(data) {
    const { verse, surah_meta, pdf } = data;
    $("verseTitle").textContent = `Surah ${verse.surah}:${verse.ayah}`;
    $("surahSubtitle").textContent = `${surah_meta.english_name} · ${surah_meta.arabic_name}`;

    // Combined badge & paired sync checkbox
    if (pdf.combined_ayahs && pdf.combined_ayahs.length > 1) {
      const lo = pdf.combined_ayahs[0];
      const hi = pdf.combined_ayahs[pdf.combined_ayahs.length - 1];
      $("combinedBadge").textContent = `Combined in PDF: ${lo}–${hi}`;
      $("combinedBadge").hidden = false;
      const others = pdf.combined_ayahs.filter((n) => n !== verse.ayah);
      $("pairedSyncText").textContent = `Also update paired ayah ${verse.surah}:${others.join(", ")}`;
      $("chkApplyPaired").checked = true;
      $("pairedSyncWrap").hidden = false;
    } else {
      $("combinedBadge").hidden = true;
      $("pairedSyncWrap").hidden = true;
    }

    $("interpolatedBadge").hidden = !pdf.interpolated;

    const sb = $("statusBadge");
    sb.className = "pill";
    if (verse.status === "fixed") {
      sb.textContent = "Fixed";
      sb.classList.add("pill-emerald");
    } else if (verse.status === "false_report") {
      sb.textContent = "False Report";
      sb.classList.add("pill-amber");
    } else {
      sb.textContent = "Remaining";
      sb.classList.add("pill-neutral");
    }

    $("verseEditor").value = verse.current_text;
    $("btnRevert").disabled = !verse.is_modified;
    $("btnFalseReport").textContent = verse.status === "false_report" ? "Clear False Report" : "Mark False Report";
    $("falseReportNote").value = verse.note || "";

    $("prevCtxLabel").textContent = verse.ayah > 1 ? `${verse.surah}:${verse.ayah - 1}` : "Start of surah";
    $("prevCtxText").textContent = verse.prev_text || "—";
    $("nextCtxLabel").textContent = verse.next_text ? `${verse.surah}:${verse.ayah + 1}` : "End of surah";
    $("nextCtxText").textContent = verse.next_text || "—";

    updateDirtyUI();
    updateQueuePosition();
  }

  // Save / Revert / False report
  async function saveCurrent(advance = false) {
    if (!state.ayahData) return;
    const text = $("verseEditor").value;
    if (/[\r\n]/.test(text)) {
      showError("Verse text must be a single line with no line breaks.");
      return;
    }
    if (!text.trim()) {
      showError("Verse text cannot be empty.");
      return;
    }
    hideError();
    const { surah, ayah } = state.ayahData.verse;
    const applyPaired = !$("pairedSyncWrap").hidden && $("chkApplyPaired").checked;
    $("btnSave").disabled = true;
    $("btnSaveNext").disabled = true;
    try {
      const nextItem = advance ? getAdjacentQueueItem(1) : null;
      const res = await apiFetch(`/api/verse/${surah}/${ayah}`, {
        method: "PUT",
        body: JSON.stringify({ text, apply_to_paired: applyPaired }),
      });
      state.marked = res.marked;
      state.ayahData.verse = res.verse;
      state.ayahData.diff_assist = res.diff_assist;
      state.savedText = res.verse.current_text;
      state.baseText = res.verse.base_text;
      if (state.modeInfo && state.modeInfo.mode === "standalone") {
        state.modeInfo.has_standalone_draft = true;
        renderModeInfo();
      }
      renderProgress();
      renderVerseHeaderAndEditor(state.ayahData);
      renderDiffAssist(res.diff_assist);
      renderSidebar();
      const updatedLabel = res.updated_ayahs.length > 1
        ? `${surah}:${res.updated_ayahs.join(", ")}`
        : `${surah}:${ayah}`;
      showToast(`Saved ${updatedLabel}`);
      if (advance && nextItem && !(nextItem.surah === surah && nextItem.ayah === ayah)) {
        await loadAyah(nextItem.surah, nextItem.ayah, { skipDirtyCheck: true });
      }
    } catch (err) {
      showError(`Save failed: ${err.message}`);
    } finally {
      $("btnSave").disabled = false;
      $("btnSaveNext").disabled = false;
    }
  }

  async function revertCurrent() {
    if (!state.ayahData) return;
    const { surah, ayah } = state.ayahData.verse;
    const applyPaired = !$("pairedSyncWrap").hidden && $("chkApplyPaired").checked;
    if (!window.confirm(`Revert ${surah}:${ayah} back to base text?`)) return;
    try {
      const res = await apiFetch(`/api/verse/${surah}/${ayah}/revert`, {
        method: "POST",
        body: JSON.stringify({ apply_to_paired: applyPaired }),
      });
      state.marked = res.marked;
      state.ayahData.verse = res.verse;
      state.savedText = res.verse.current_text;
      state.baseText = res.verse.base_text;
      renderProgress();
      renderVerseHeaderAndEditor(state.ayahData);
      renderDiffAssist(res.diff_assist);
      renderSidebar();
      showToast(`Reverted ${surah}:${ayah}`);
    } catch (err) {
      showError(`Revert failed: ${err.message}`);
    }
  }

  async function submitFalseReport(status, note = "") {
    if (!state.ayahData) return;
    const { surah, ayah } = state.ayahData.verse;
    try {
      const res = await apiFetch(`/api/review/${surah}/${ayah}`, {
        method: "POST",
        body: JSON.stringify({ status, note }),
      });
      state.marked = res.marked;
      state.ayahData.verse = res.verse;
      $("falseReportBar").hidden = true;
      renderProgress();
      renderVerseHeaderAndEditor(state.ayahData);
      renderSidebar();
      showToast(status === "false_report" ? `Marked ${surah}:${ayah} as false report` : `Cleared false report on ${surah}:${ayah}`);
    } catch (err) {
      showError(`Update failed: ${err.message}`);
    }
  }

  function handleQuickInsert(btn) {
    const editor = $("verseEditor");
    const start = editor.selectionStart;
    const end = editor.selectionEnd;
    const val = editor.value;
    if (btn.dataset.wrap === "()") {
      const selected = val.slice(start, end);
      const inserted = `(${selected})`;
      editor.value = val.slice(0, start) + inserted + val.slice(end);
      const caret = selected ? start + inserted.length : start + 1;
      editor.setSelectionRange(caret, caret);
    } else if (btn.dataset.insert !== undefined) {
      const inserted = btn.dataset.insert;
      editor.value = val.slice(0, start) + inserted + val.slice(end);
      const caret = start + inserted.length;
      editor.setSelectionRange(caret, caret);
    }
    editor.focus();
    updateDirtyUI();
  }

  function parseJumpQuery(raw) {
    const s = raw.trim();
    const m = s.match(/^(\d{1,3})\s*[:./\s-]\s*(\d{1,3})$/);
    if (m) return { surah: Number(m[1]), ayah: Number(m[2]) };
    const ms = s.match(/^s?(\d{1,3})$/i);
    if (ms) return { surah: Number(ms[1]), ayah: 1 };
    return null;
  }

  // Modals
  function renderRepoStatusBox() {
    if (!state.modeInfo) return;
    const box = $("repoStatusInfo");
    if (state.modeInfo.mode === "repo") {
      const g = state.modeInfo.git || {};
      box.textContent = `Connected repo: ${state.modeInfo.repo_path}` +
        (g.is_git ? ` · branch: ${g.branch || "?"} · merge-base: ${g.merge_base_name || "none"}` : " (not a git repository)");
    } else {
      box.textContent = `Standalone Draft mode · edits write to ${state.modeInfo.write_path}`;
    }
  }

  async function openSettingsModal() {
    $("repoPathInput").value = (state.modeInfo && state.modeInfo.repo_path) || "";
    $("cacheActionStatus").textContent = `${state.cacheStatus.cached_count}/${state.cacheStatus.total_surahs} surah PDFs cached locally.`;
    renderRepoStatusBox();
    $("settingsDialog").showModal();
  }

  async function openExportModal() {
    $("exportMarkdown").value = "Loading...";
    $("exportCommit").value = "";
    $("exportDialog").showModal();
    try {
      const res = await apiFetch("/api/export/pr-summary");
      $("exportMarkdown").value = res.markdown;
      $("exportCommit").value = res.commit_message;
    } catch (err) {
      $("exportMarkdown").value = `Error: ${err.message}`;
    }
  }

  // Wire events
  function bindEvents() {
    $("btnToggleSidebar").addEventListener("click", () => {
      const collapsed = $("workspace").classList.toggle("sidebar-collapsed");
      $("btnToggleSidebar").setAttribute("aria-expanded", collapsed ? "false" : "true");
    });

    $("jumpForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const parsed = parseJumpQuery($("jumpInput").value);
      if (!parsed) {
        showToast("Use format surah:ayah (e.g. 4:10)");
        return;
      }
      const meta = state.surahByNum[parsed.surah];
      if (!meta || parsed.ayah < 1 || parsed.ayah > meta.ayah_count) {
        showToast(`Invalid verse reference: ${parsed.surah}:${parsed.ayah}`);
        return;
      }
      $("jumpInput").blur();
      $("jumpInput").value = "";
      loadAyah(parsed.surah, parsed.ayah);
    });

    $("progressPill").addEventListener("click", openExportModal);
    $("btnExport").addEventListener("click", openExportModal);
    $("btnSettings").addEventListener("click", openSettingsModal);
    $("btnShortcuts").addEventListener("click", () => $("shortcutsDialog").showModal());
    $("btnLayoutStacked").addEventListener("click", () => applyLayout("stacked"));
    $("btnLayoutSplit").addEventListener("click", () => applyLayout("split"));
    document.querySelectorAll("[data-dv-font]").forEach((btn) => {
      btn.addEventListener("click", () => applyDvFont(btn.dataset.dvFont));
    });
    $("btnTheme").addEventListener("click", () => applyTheme(state.theme === "paper" ? "dusk" : "paper"));
    $("errorBannerClose").addEventListener("click", hideError);

    // Sidebar tabs & filters
    $("tabMarked").addEventListener("click", () => {
      state.sidebarTab = "marked";
      $("tabMarked").classList.add("active");
      $("tabAll").classList.remove("active");
      renderSidebar();
    });
    $("tabAll").addEventListener("click", () => {
      state.sidebarTab = "all";
      $("tabAll").classList.add("active");
      $("tabMarked").classList.remove("active");
      renderSidebar();
    });
    document.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.markedFilter = btn.dataset.filter;
        syncFilterPills();
        renderSidebar();
      });
    });
    $("sidebarSearch").addEventListener("input", (e) => {
      state.sidebarSearch = e.target.value;
      renderSidebar();
    });

    // PDF toolbar
    document.querySelectorAll(".pdf-toolbar [data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.pdfMode = btn.dataset.mode;
        renderPdfView();
      });
    });
    document.querySelectorAll("[data-pad]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.cropPad = btn.dataset.pad;
        renderPdfView();
      });
    });
    $("btnOverlay").addEventListener("click", () => {
      state.diffOverlay = !state.diffOverlay;
      $("btnOverlay").setAttribute("aria-pressed", state.diffOverlay ? "true" : "false");
      renderPdfView();
    });
    $("btnPrevPage").addEventListener("click", () => renderFullPage(state.currentSurah, state.fullPageNum - 1));
    $("btnNextPage").addEventListener("click", () => renderFullPage(state.currentSurah, state.fullPageNum + 1));
    $("pageJumpInput").addEventListener("change", (e) => {
      const p = Number(e.target.value);
      if (Number.isFinite(p) && p >= 1) renderFullPage(state.currentSurah, p);
    });

    $("btnZoomOut").addEventListener("click", () => {
      state.zoomMode = "pct";
      state.zoomPct = Math.max(50, state.zoomPct - 15);
      syncZoomUI();
    });
    $("btnZoomIn").addEventListener("click", () => {
      state.zoomMode = "pct";
      state.zoomPct = Math.min(240, state.zoomPct + 15);
      syncZoomUI();
    });
    $("btnZoomFit").addEventListener("click", () => {
      state.zoomMode = "fit";
      state.zoomPct = 100;
      syncZoomUI();
    });

    // Diff assist disclosure
    $("btnToggleDiffAssist").addEventListener("click", () => {
      state.diffAssistOpen = !state.diffAssistOpen;
      $("btnToggleDiffAssist").setAttribute("aria-expanded", state.diffAssistOpen ? "true" : "false");
      $("diffAssistBody").hidden = !state.diffAssistOpen;
    });

    // Editor controls
    $("verseEditor").addEventListener("input", updateDirtyUI);
    document.querySelectorAll(".insert-btn").forEach((btn) => {
      btn.addEventListener("click", () => handleQuickInsert(btn));
    });
    $("btnCopyLine").addEventListener("click", async () => {
      if (!state.ayahData) return;
      const line = `${state.ayahData.verse.surah}|${state.ayahData.verse.ayah}|${$("verseEditor").value.trim()}`;
      try {
        await navigator.clipboard.writeText(line);
        showToast("Copied full verse line");
      } catch {
        showToast("Clipboard unavailable");
      }
    });

    $("btnSave").addEventListener("click", () => saveCurrent(false));
    $("btnSaveNext").addEventListener("click", () => saveCurrent(true));
    $("btnRevert").addEventListener("click", revertCurrent);
    $("btnFalseReport").addEventListener("click", () => {
      if (!state.ayahData) return;
      if (state.ayahData.verse.status === "false_report") {
        submitFalseReport("remaining");
      } else {
        $("falseReportBar").hidden = false;
        $("falseReportNote").focus();
      }
    });
    $("btnSaveFalseReport").addEventListener("click", () => {
      submitFalseReport("false_report", $("falseReportNote").value);
    });
    $("btnCancelFalseReport").addEventListener("click", () => {
      $("falseReportBar").hidden = true;
    });
    $("btnPrevVerse").addEventListener("click", () => {
      const prev = getAdjacentQueueItem(-1);
      if (prev) loadAyah(prev.surah, prev.ayah);
    });
    $("btnNextVerse").addEventListener("click", () => {
      const next = getAdjacentQueueItem(1);
      if (next) loadAyah(next.surah, next.ayah);
    });

    // Settings actions
    $("btnSaveRepoPath").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/settings", {
          method: "POST",
          body: JSON.stringify({ repo_path: $("repoPathInput").value }),
        });
        state.modeInfo = res.mode_info;
        state.marked = res.marked;
        renderModeInfo();
        renderProgress();
        renderRepoStatusBox();
        renderSidebar();
        showToast(`Switched to ${res.mode_info.mode} mode`);
        await loadAyah(state.currentSurah, state.currentAyah, { skipDirtyCheck: true });
      } catch (err) {
        showError(`Settings error: ${err.message}`);
      }
    });

    $("btnRefreshIssues").addEventListener("click", async () => {
      $("cacheActionStatus").textContent = "Refreshing marked list from inshal.dev...";
      try {
        const res = await apiFetch("/api/issues/refresh", { method: "POST" });
        state.marked = res.marked;
        renderProgress();
        renderSidebar();
        $("cacheActionStatus").textContent = `Refreshed: ${res.marked.total} marked issues.`;
        showToast("Refreshed inshal.dev issue list");
      } catch (err) {
        $("cacheActionStatus").textContent = `Refresh failed: ${err.message}`;
      }
    });

    $("btnPrefetchCurrent").addEventListener("click", async () => {
      const s = state.currentSurah;
      $("cacheActionStatus").textContent = `Caching and indexing Surah ${s}...`;
      try {
        const res = await apiFetch(`/api/cache/prefetch/${s}`, { method: "POST" });
        state.cacheStatus = res.cache_status;
        if (state.surahByNum[s]) state.surahByNum[s].cached = true;
        renderModeInfo();
        $("cacheActionStatus").textContent = `Surah ${s} cached (${res.total_pages} pages, ${res.interpolated_count} interpolated).`;
      } catch (err) {
        $("cacheActionStatus").textContent = `Cache failed: ${err.message}`;
      }
    });

    $("btnPrefetchNext5").addEventListener("click", async () => {
      if (!state.marked) return;
      const toCache = [];
      for (const sEntry of state.marked.surahs) {
        if (sEntry.remaining > 0 && !(state.surahByNum[sEntry.surah] && state.surahByNum[sEntry.surah].cached)) {
          toCache.push(sEntry.surah);
          if (toCache.length >= 5) break;
        }
      }
      if (!toCache.length) {
        $("cacheActionStatus").textContent = "All remaining marked surahs are already cached.";
        return;
      }
      for (let i = 0; i < toCache.length; i++) {
        const s = toCache[i];
        $("cacheActionStatus").textContent = `Caching Surah ${s} (${i + 1}/${toCache.length})...`;
        try {
          const res = await apiFetch(`/api/cache/prefetch/${s}`, { method: "POST" });
          state.cacheStatus = res.cache_status;
          if (state.surahByNum[s]) state.surahByNum[s].cached = true;
          renderModeInfo();
        } catch (err) {
          $("cacheActionStatus").textContent = `Stopped at Surah ${s}: ${err.message}`;
          return;
        }
      }
      $("cacheActionStatus").textContent = `Cached surahs: ${toCache.join(", ")}.`;
    });

    // Export modal actions
    $("btnCopyMarkdown").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("exportMarkdown").value);
        showToast("Copied PR markdown");
      } catch { showToast("Clipboard unavailable"); }
    });
    $("btnCopyCommit").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("exportCommit").value);
        showToast("Copied commit message");
      } catch { showToast("Clipboard unavailable"); }
    });
    $("btnCopyPatch").addEventListener("click", async () => {
      try {
        const patch = await apiFetch("/api/export/patch");
        await navigator.clipboard.writeText(patch);
        showToast("Copied unified patch");
      } catch (err) { showToast(`Patch error: ${err.message}`); }
    });

    // Dialog close handlers
    document.querySelectorAll("dialog").forEach((dlg) => {
      dlg.querySelectorAll("[data-close-modal]").forEach((btn) => {
        btn.addEventListener("click", () => dlg.close());
      });
      dlg.addEventListener("click", (e) => {
        if (e.target === dlg) dlg.close();
      });
    });

    // Keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      const tag = (document.activeElement && document.activeElement.tagName) || "";
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrent(false);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        saveCurrent(true);
        return;
      }
      if (e.key === "Escape") {
        if (inInput) document.activeElement.blur();
        return;
      }
      if (inInput || e.ctrlKey || e.metaKey || e.altKey) return;

      if (e.key === "/" || e.key === "g") {
        e.preventDefault();
        $("jumpInput").focus();
        $("jumpInput").select();
      } else if (e.key === "j") {
        const next = getAdjacentQueueItem(1);
        if (next) loadAyah(next.surah, next.ayah);
      } else if (e.key === "k") {
        const prev = getAdjacentQueueItem(-1);
        if (prev) loadAyah(prev.surah, prev.ayah);
      } else if (e.key === "1") {
        state.pdfMode = "translation";
        renderPdfView();
      } else if (e.key === "2") {
        state.pdfMode = "both";
        renderPdfView();
      } else if (e.key === "3") {
        state.pdfMode = "full";
        renderPdfView();
      } else if (e.key === "[" && state.pdfMode === "full") {
        renderFullPage(state.currentSurah, state.fullPageNum - 1);
      } else if (e.key === "]" && state.pdfMode === "full") {
        renderFullPage(state.currentSurah, state.fullPageNum + 1);
      } else if (e.key === "f") {
        $("btnFalseReport").click();
      } else if (e.key === "?") {
        e.preventDefault();
        $("shortcutsDialog").showModal();
      }
    });
  }

  // Bootstrap
  async function init() {
    applyTheme(state.theme);
    applyLayout(state.layout);
    applyDvFont(state.dvFont);
    $("verseEditor").value = "";
    bindEvents();
    try {
      const data = await apiFetch("/api/bootstrap");
      state.modeInfo = data.mode_info;
      state.surahs = data.surahs;
      state.surahByNum = Object.fromEntries(data.surahs.map((s) => [s.number, s]));
      state.marked = data.marked;
      state.cacheStatus = data.cache_status;

      renderModeInfo();
      renderProgress();
      renderSidebar();

      let target = { surah: 4, ayah: 10 };
      if (data.last_verse && /^\d+:\d+$/.test(data.last_verse)) {
        const [s, a] = data.last_verse.split(":").map(Number);
        if (state.surahByNum[s] && a >= 1 && a <= state.surahByNum[s].ayah_count) {
          target = { surah: s, ayah: a };
        }
      }
      await loadAyah(target.surah, target.ayah, { skipDirtyCheck: true });
    } catch (err) {
      showError(`Failed to initialize workbench: ${err.message}`);
    }
  }

  init();
})();
