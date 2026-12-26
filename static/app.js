/* Quran Fix Workbench — Full Browser, Queue Presets, Split-PR Commits & PR Review Workspace */
(() => {
  "use strict";

  const state = {
    workspaceMode: localStorage.getItem("qfw_workspace_mode") || "browse", // "browse" | "review"
    preset: localStorage.getItem("qfw_preset") || "inshal",                 // "all" | "inshal" | "custom"

    modeInfo: null,
    surahs: [],
    surahByNum: {},
    marked: null,
    branchChangedSet: new Set(),
    uncommittedSet: new Set(),
    cacheStatus: { cached_count: 0, total_surahs: 114 },

    markedFilter: "remaining", // "remaining" | "fixed" | "merged" | "false_report" | "all"
    sidebarSearch: "",
    searchResults: null,       // null or array from /api/search
    expandedSurahs: new Set(),
    customQueue: [],           // [{surah, ayah}]

    currentSurah: 4,
    currentAyah: 10,
    ayahData: null,
    savedText: "",
    baseText: "",

    // PR Review state
    prData: null,
    prReviewFilter: "pending", // "pending" | "changes_requested" | "flagged" | "approved" | "all"
    prCurrentItem: null,
    prExportScope: "branch",   // "branch" | "campaign"

    // Shared PDF viewer state
    pdfMode: "translation",    // "translation" | "both" | "full"
    cropPad: "normal",
    diffOverlay: false,
    zoomMode: "fit",
    zoomPct: 100,
    fullPageNum: 1,
    fullPageLayout: null,

    theme: localStorage.getItem("qfw_theme") || "paper",
    layout: localStorage.getItem("qfw_layout") || "stacked",
    dvFont: localStorage.getItem("qfw_dv_font") || "tharujamaanu",
    diffAssistOpen: true,
    loadToken: 0,
  };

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
  function showToast(msg, duration = 2600) {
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

  // Theme, layout, font, workspace mode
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

  function setWorkspaceMode(mode) {
    state.workspaceMode = mode === "review" ? "review" : "browse";
    localStorage.setItem("qfw_workspace_mode", state.workspaceMode);
    const isReview = state.workspaceMode === "review";

    $("btnWorkspaceBrowse").classList.toggle("active", !isReview);
    $("btnWorkspaceBrowse").setAttribute("aria-selected", !isReview ? "true" : "false");
    $("btnWorkspaceReview").classList.toggle("active", isReview);
    $("btnWorkspaceReview").setAttribute("aria-selected", isReview ? "true" : "false");

    $("browseSidebarHead").hidden = isReview;
    $("reviewSidebarHead").hidden = !isReview;
    $("editorPane").hidden = isReview;
    $("prReviewPane").hidden = !isReview;

    $("progressPill").hidden = isReview;
    $("reviewProgressPill").hidden = !isReview;

    renderSidebar();
    if (isReview) {
      renderPrReviewProgress();
      if (state.prCurrentItem) {
        selectPrReviewItem(state.prCurrentItem);
      }
    } else if (state.ayahData) {
      renderVerseHeaderAndEditor(state.ayahData);
      renderPdfView();
    }
  }

  function setPreset(preset) {
    state.preset = ["all", "inshal", "custom"].includes(preset) ? preset : "all";
    localStorage.setItem("qfw_preset", state.preset);
    $("presetSelect").value = state.preset;
    $("filterRow").hidden = state.preset !== "inshal";
    $("customPresetBar").hidden = state.preset !== "custom";
    renderProgress();
    renderSidebar();
  }

  // Custom verse list parser (supports "4:10, 4:17, 5:4-6" or JSON [{surah, ayahs}])
  function parseCustomVerseList(raw) {
    const text = (raw || "").trim();
    if (!text) return [];
    const seen = new Set();
    const out = [];
    const add = (s, a) => {
      const meta = state.surahByNum[s];
      if (!meta || a < 1 || a > meta.ayah_count) return;
      const key = `${s}:${a}`;
      if (!seen.has(key)) {
        seen.add(key);
        out.push({ surah: s, ayah: a });
      }
    };
    if (text.startsWith("[") || text.startsWith("{")) {
      try {
        const parsed = JSON.parse(text);
        const arr = Array.isArray(parsed) ? parsed : (parsed.surahs || []);
        for (const entry of arr) {
          if (entry && entry.surah && Array.isArray(entry.ayahs)) {
            for (const a of entry.ayahs) add(Number(entry.surah), Number(a));
          } else if (entry && entry.surah && entry.ayah) {
            add(Number(entry.surah), Number(entry.ayah));
          }
        }
        return out;
      } catch {
        // fall through to regex parsing
      }
    }
    const re = /(\d{1,3})\s*[:./-]\s*(\d{1,3})(?:\s*[-–—]\s*(\d{1,3}))?/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      const s = Number(m[1]);
      const a1 = Number(m[2]);
      const a2 = m[3] ? Number(m[3]) : a1;
      const lo = Math.min(a1, a2);
      const hi = Math.max(a1, a2);
      for (let a = lo; a <= hi; a++) add(s, a);
    }
    return out;
  }

  // Queue helpers (Browse & Edit)
  function getActiveQueue() {
    if (state.preset === "inshal" && state.marked) {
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
    if (state.preset === "custom") {
      return state.customQueue;
    }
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
      return target >= 0 && target < queue.length ? queue[target] : null;
    }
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
    if (state.preset === "inshal") {
      const { fixed, total, percent } = state.marked;
      $("progressBarFill").style.width = `${Math.min(100, Math.max(0, percent))}%`;
      $("progressText").textContent = `${fixed}/${total} · ${percent.toFixed(1)}%`;
    } else {
      const uncom = state.uncommittedSet.size;
      const br = state.branchChangedSet.size;
      $("progressBarFill").style.width = br ? "100%" : "0%";
      $("progressText").textContent = uncom
        ? `${uncom} uncommitted · Commit`
        : br
          ? `${br} edited in branch`
          : "Commit / PR";
    }
  }

  function renderPrReviewProgress() {
    if (!state.prData) {
      $("reviewBarFill").style.width = "0%";
      $("reviewProgressText").textContent = "No PR loaded";
      return;
    }
    const c = state.prData.counts;
    const done = c.total - c.pending;
    const pct = c.total ? (done / c.total) * 100 : 0;
    $("reviewBarFill").style.width = `${pct}%`;
    $("reviewProgressText").textContent = `${done}/${c.total} reviewed (${c.approved} ok)`;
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
    if (state.workspaceMode === "review") {
      renderReviewSidebar();
      return;
    }
    const container = $("sidebarList");
    container.textContent = "";
    const q = state.sidebarSearch.trim().toLowerCase();

    // If user typed full-text search results in Full Browser mode
    if (state.preset === "all" && state.searchResults !== null) {
      if (!state.searchResults.length) {
        container.append(el("div", { class: "sidebar-empty", text: `No verses found for "${state.sidebarSearch}".` }));
        return;
      }
      container.append(
        el("div", {
          class: "sidebar-empty",
          text: `${state.searchResults.length} verse match(es)`,
          style: "padding:6px 8px;text-align:left;",
        })
      );
      for (const hit of state.searchResults) {
        const meta = state.surahByNum[hit.surah];
        container.append(
          el(
            "button",
            {
              type: "button",
              class: "search-result-btn",
              onclick: () => loadAyah(hit.surah, hit.ayah),
            },
            [
              el("strong", {
                class: "tabular",
                text: `${hit.surah}:${hit.ayah} · ${meta ? meta.english_name : ""}`,
                style: "font-size:0.76rem;",
              }),
              el("span", { class: "search-result-text rtl-thaana", dir: "rtl", lang: "dv", text: hit.text }),
            ]
          )
        );
      }
      return;
    }

    if (state.preset === "inshal") {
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
            el("span", { class: "surah-count tabular", text: `${sEntry.fixed}/${sEntry.total}` }),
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
    } else if (state.preset === "custom") {
      if (!state.customQueue.length) {
        container.append(
          el("div", {
            class: "sidebar-empty",
            text: "Paste a list of verses above (e.g. 4:10, 4:17, 5:4-6) and click Load List.",
          })
        );
      } else {
        const grouped = new Map();
        for (const it of state.customQueue) {
          if (!grouped.has(it.surah)) grouped.set(it.surah, []);
          grouped.get(it.surah).push(it.ayah);
        }
        for (const [sNum, ayahs] of grouped.entries()) {
          const meta = state.surahByNum[sNum];
          const grid = el(
            "div",
            { class: "ayah-chip-grid" },
            ayahs.map((a) => {
              const vid = `${sNum}:${a}`;
              const isCurrent = sNum === state.currentSurah && a === state.currentAyah;
              const isMod = state.branchChangedSet.has(vid);
              return el("button", {
                type: "button",
                class: `ayah-chip${isMod ? " status-fixed" : ""}${isCurrent ? " current" : ""}`,
                text: String(a),
                onclick: () => loadAyah(sNum, a),
              });
            })
          );
          container.append(
            el("div", { class: "surah-group" }, [
              el("div", { class: "surah-group-header active-surah" }, [
                el("span", { class: "surah-group-title" }, [
                  el("span", { class: "surah-num tabular", text: String(sNum) }),
                  el("span", { text: meta ? meta.english_name : `Surah ${sNum}` }),
                ]),
                el("span", { class: "surah-count tabular", text: `${ayahs.length}` }),
              ]),
              grid,
            ])
          );
        }
      }
    } else {
      // Full 114-surah browser with expandable ayah grids
      for (const meta of state.surahs) {
        if (q) {
          const hay = `${meta.number} ${meta.english_name} ${meta.arabic_name}`.toLowerCase();
          if (!hay.includes(q)) continue;
        }
        const isExpanded = state.expandedSurahs.has(meta.number) || meta.number === state.currentSurah;
        const header = el(
          "button",
          {
            type: "button",
            class: `surah-group-header${meta.number === state.currentSurah ? " active-surah" : ""}`,
            "aria-expanded": isExpanded ? "true" : "false",
            onclick: () => {
              if (state.expandedSurahs.has(meta.number)) state.expandedSurahs.delete(meta.number);
              else state.expandedSurahs.add(meta.number);
              renderSidebar();
            },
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
        );
        const children = [header];
        if (isExpanded) {
          const chips = [];
          for (let a = 1; a <= meta.ayah_count; a++) {
            const vid = `${meta.number}:${a}`;
            const isCurrent = meta.number === state.currentSurah && a === state.currentAyah;
            const isMod = state.branchChangedSet.has(vid);
            chips.push(
              el("button", {
                type: "button",
                class: `ayah-chip${isMod ? " status-fixed" : ""}${isCurrent ? " current" : ""}`,
                text: String(a),
                onclick: () => loadAyah(meta.number, a),
              })
            );
          }
          children.push(el("div", { class: "ayah-chip-grid" }, chips));
        }
        container.append(el("div", { class: "surah-group" }, children));
      }
    }
    updateQueuePosition();
  }

  // PR Review Sidebar & Flow
  function getFilteredPrItems() {
    if (!state.prData) return [];
    return state.prData.items.filter(
      (it) => state.prReviewFilter === "all" || it.verdict === state.prReviewFilter
    );
  }

  function renderReviewSidebar() {
    const container = $("sidebarList");
    container.textContent = "";
    if (!state.prData) {
      container.append(
        el("div", {
          class: "sidebar-empty",
          text: "Enter a PR number (e.g. #61), click Open PRs, or review your Local Branch Diff.",
        })
      );
      return;
    }
    const items = getFilteredPrItems();
    if (!items.length) {
      container.append(
        el("div", { class: "sidebar-empty" }, [
          el("p", { text: "No changed verses match this review filter." }),
          el("button", {
            type: "button",
            class: "mini-btn",
            text: "Show all changed verses",
            onclick: () => {
              state.prReviewFilter = "all";
              syncReviewFilterPills();
              renderReviewSidebar();
            },
          }),
        ])
      );
      return;
    }

    const bySurah = new Map();
    for (const it of items) {
      if (!bySurah.has(it.surah)) bySurah.set(it.surah, []);
      bySurah.get(it.surah).push(it);
    }

    for (const [sNum, sItems] of bySurah.entries()) {
      const meta = state.surahByNum[sNum];
      const grid = el(
        "div",
        { class: "ayah-chip-grid" },
        sItems.map((it) => {
          const isCur = state.prCurrentItem && state.prCurrentItem.surah === it.surah && state.prCurrentItem.ayah === it.ayah;
          return el("button", {
            type: "button",
            class: `ayah-chip status-${it.verdict}${isCur ? " current" : ""}`,
            text: String(it.ayah),
            title: `${it.surah}:${it.ayah} (${it.verdict})`,
            onclick: () => selectPrReviewItem(it),
          });
        })
      );
      container.append(
        el("div", { class: "surah-group" }, [
          el("div", { class: "surah-group-header active-surah" }, [
            el("span", { class: "surah-group-title" }, [
              el("span", { class: "surah-num tabular", text: String(sNum) }),
              el("span", { text: meta ? meta.english_name : `Surah ${sNum}` }),
            ]),
            el("span", { class: "surah-count tabular", text: `${sItems.length}` }),
          ]),
          grid,
        ])
      );
    }
    updatePrReviewPosition();
  }

  function updatePrReviewPosition() {
    const list = getFilteredPrItems();
    const cur = state.prCurrentItem;
    const idx = cur ? list.findIndex((it) => it.surah === cur.surah && it.ayah === cur.ayah) : -1;
    $("reviewPosLabel").textContent = idx >= 0 ? `${idx + 1} of ${list.length}` : `${list.length} shown`;
    $("btnReviewPrev").disabled = idx <= 0 && !(idx < 0 && list.length);
    $("btnReviewNext").disabled = (idx >= 0 && idx >= list.length - 1) || !list.length;
  }

  function stepPrReview(delta) {
    const list = getFilteredPrItems();
    if (!list.length) return;
    const cur = state.prCurrentItem;
    const idx = cur ? list.findIndex((it) => it.surah === cur.surah && it.ayah === cur.ayah) : -1;
    if (idx < 0) {
      selectPrReviewItem(delta > 0 ? list[0] : list[list.length - 1]);
      return;
    }
    const nextIdx = idx + delta;
    if (nextIdx >= 0 && nextIdx < list.length) {
      selectPrReviewItem(list[nextIdx]);
    }
  }

  async function loadPrForReview(payload) {
    hideError();
    $("prEmptyState").hidden = false;
    $("prReviewContent").hidden = true;
    $("prEmptyState").textContent = "Loading PR diff from master_dv.divehi.txt...";
    try {
      const res = await apiFetch("/api/pr-review/load", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.prData = res.pr;
      state.prCurrentItem = null;
      $("openPrList").hidden = true;
      renderPrReviewProgress();
      if (!state.prData.items.length) {
        $("prEmptyState").textContent = "No changes to master_dv.divehi.txt found in this PR / branch.";
        renderReviewSidebar();
        return;
      }
      const list = getFilteredPrItems();
      const first = list[0] || state.prData.items[0];
      if (!list.length) {
        state.prReviewFilter = "all";
        syncReviewFilterPills();
      }
      renderReviewSidebar();
      await selectPrReviewItem(first);
      showToast(`Loaded ${state.prData.counts.total} changed verse(s)`);
    } catch (err) {
      $("prEmptyState").textContent = `Could not load PR: ${err.message}`;
      showError(err.message);
    }
  }

  async function selectPrReviewItem(item) {
    if (!item || !state.prData) return;
    state.prCurrentItem = item;
    $("prEmptyState").hidden = true;
    $("prReviewContent").hidden = false;

    $("prMetaTitle").textContent = state.prData.pr_number
      ? `PR #${state.prData.pr_number} · ${state.prData.title}`
      : state.prData.title;
    $("prMetaBranches").textContent = `${state.prData.base_ref} ← ${state.prData.head_ref}`;
    if (state.prData.html_url) {
      $("prGithubLink").href = state.prData.html_url;
      $("prGithubLink").hidden = false;
    } else {
      $("prGithubLink").hidden = true;
    }
    $("prPresetBadge").hidden = false;
    $("prPresetBadge").textContent = item.in_inshal_preset ? "inshal.dev issue" : "Unreported fix";
    $("prPresetBadge").className = `pill ${item.in_inshal_preset ? "pill-emerald" : "pill-neutral"}`;

    // Render word diff
    const wdBox = $("prWordDiffTokens");
    wdBox.textContent = "";
    item.word_diff.forEach((op, idx) => {
      if (idx > 0) wdBox.append(document.createTextNode(" "));
      if (op.op === "delete") wdBox.append(el("span", { class: "tok-del", text: op.text }));
      else if (op.op === "insert") wdBox.append(el("span", { class: "tok-ins", text: op.text }));
      else wdBox.append(document.createTextNode(op.text));
    });

    // Verdict UI
    syncVerdictButtons(item.verdict);
    $("prCommentInput").value = item.comment || "";
    $("prSuggestionInput").value = item.suggestion || "";
    $("prSuggestionDetails").open = Boolean(item.suggestion);

    renderReviewSidebar();

    // Load PDF crop + run Proposed-vs-PDF Thaana check
    await loadAyah(item.surah, item.ayah, { skipDirtyCheck: true, forReview: true });
    $("prPdfCheckSummary").textContent = "Checking proposed text against PDF...";
    $("prPdfCheckTokens").textContent = "";
    try {
      const chk = await apiFetch(`/api/diff-check/${item.surah}/${item.ayah}`, {
        method: "POST",
        body: JSON.stringify({ text: item.head_text }),
      });
      renderTokensInto($("prPdfCheckTokens"), chk.diff_assist.master_tokens);
      $("prPdfCheckSummary").textContent = chk.diff_assist.summary;
    } catch (err) {
      $("prPdfCheckSummary").textContent = `Check unavailable: ${err.message}`;
    }
  }

  function syncVerdictButtons(verdict) {
    $("btnVerdictApprove").className = `btn btn-primary-outline${verdict === "approved" ? " verdict-active-approved" : ""}`;
    $("btnVerdictChanges").className = `btn btn-ghost${verdict === "changes_requested" ? " verdict-active-changes_requested" : ""}`;
    $("btnVerdictFlag").className = `btn btn-ghost${verdict === "flagged" ? " verdict-active-flagged" : ""}`;
  }

  async function savePrVerdict(verdict, advance = false) {
    if (!state.prData || !state.prCurrentItem) return;
    const item = state.prCurrentItem;
    const comment = $("prCommentInput").value;
    const suggestion = $("prSuggestionInput").value;
    if (/[\r\n]/.test(suggestion)) {
      showError("Suggested replacement must be a single line.");
      return;
    }
    try {
      await apiFetch("/api/pr-review/verdict", {
        method: "POST",
        body: JSON.stringify({
          review_key: state.prData.review_key,
          surah: item.surah,
          ayah: item.ayah,
          verdict,
          comment,
          suggestion,
        }),
      });
      const oldVerdict = item.verdict;
      item.verdict = verdict;
      item.comment = comment.trim();
      item.suggestion = suggestion.trim();
      if (oldVerdict !== verdict) {
        if (state.prData.counts[oldVerdict] !== undefined) state.prData.counts[oldVerdict]--;
        if (state.prData.counts[verdict] !== undefined) state.prData.counts[verdict]++;
      }
      syncVerdictButtons(verdict);
      renderPrReviewProgress();
      showToast(`${item.surah}:${item.ayah} → ${verdict.replace("_", " ")}`);
      if (advance) {
        const list = getFilteredPrItems();
        const next = list.find((x) => !(x.surah === item.surah && x.ayah === item.ayah));
        renderReviewSidebar();
        if (next) await selectPrReviewItem(next);
      } else {
        renderReviewSidebar();
      }
    } catch (err) {
      showError(`Could not save verdict: ${err.message}`);
    }
  }

  // Filter / mode UI sync
  function syncFilterPills() {
    document.querySelectorAll("#filterRow .filter-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.filter === state.markedFilter);
    });
  }

  function syncReviewFilterPills() {
    document.querySelectorAll("#reviewFilterRow .filter-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.reviewFilter === state.prReviewFilter);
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
    if (state.workspaceMode !== "browse" || !state.ayahData) return false;
    return $("verseEditor").value.trim() !== state.savedText.trim();
  }

  function updateDirtyUI() {
    const dirty = isEditorDirty();
    $("dirtyBadge").hidden = !dirty;
    renderLiveEditDiff();
  }

  function renderTokensInto(target, tokens) {
    target.textContent = "";
    for (const tok of tokens || []) {
      if (tok.kind === "diff") {
        target.append(el("span", { class: "tok-diff", text: tok.text }));
      } else if (tok.kind === "arabic") {
        target.append(el("span", { class: "tok-arabic", lang: "ar", dir: "rtl", text: tok.text }));
      } else {
        target.append(document.createTextNode(tok.text));
      }
    }
  }

  function renderDiffAssist(diffInfo) {
    const summaryEl = $("diffSummary");
    const tokensEl = $("diffTokens");
    tokensEl.textContent = "";
    if (!diffInfo) {
      summaryEl.textContent = "";
      return;
    }
    summaryEl.textContent = diffInfo.summary || "";
    renderTokensInto(tokensEl, diffInfo.master_tokens);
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

  function prefetchNext() {
    if (state.workspaceMode !== "browse") return;
    const next = getAdjacentQueueItem(1);
    if (!next) return;
    fetch(`/api/ayah/${next.surah}/${next.ayah}?pad=${state.cropPad}&dpi=220`).catch(() => {});
    const preImg = new Image();
    preImg.src = `/api/crop/${next.surah}/${next.ayah}/0?mode=${state.pdfMode === "both" ? "both" : "translation"}&pad=${state.cropPad}&dpi=220`;
  }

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

      if (state.surahByNum[surah] && !state.surahByNum[surah].cached) {
        state.surahByNum[surah].cached = true;
        state.cacheStatus.cached_count = state.surahs.filter((s) => s.cached).length;
        renderModeInfo();
      }

      renderVerseHeaderAndEditor(data);
      renderDiffAssist(data.diff_assist);
      renderPdfView();
      if (!opts.forReview) {
        renderSidebar();
        prefetchNext();
      }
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
    if (state.workspaceMode === "review" && state.prCurrentItem) {
      const v = state.prCurrentItem.verdict;
      if (v === "approved") { sb.textContent = "Approved"; sb.classList.add("pill-emerald"); }
      else if (v === "changes_requested") { sb.textContent = "Changes Requested"; sb.classList.add("pill-warn"); }
      else if (v === "flagged") { sb.textContent = "Flagged"; sb.classList.add("pill-amber"); }
      else { sb.textContent = "Pending Review"; sb.classList.add("pill-neutral"); }
    } else if (verse.status === "fixed") {
      sb.textContent = "Fixed (This PR)";
      sb.classList.add("pill-emerald");
    } else if (verse.status === "merged") {
      sb.textContent = "Fixed (Merged)";
      sb.classList.add("pill-neutral");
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
    if (!state.ayahData || state.workspaceMode !== "browse") return;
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
      state.branchChangedSet = new Set(res.branch_changed_verses || []);
      state.uncommittedSet = new Set(res.uncommitted_verses || []);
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
      state.branchChangedSet = new Set(res.branch_changed_verses || []);
      state.uncommittedSet = new Set(res.uncommitted_verses || []);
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

  // Modals: Settings, Commit & Split-PR, PR Review Export/Submit
  function renderRepoStatusBox() {
    if (!state.modeInfo) return;
    const box = $("repoStatusInfo");
    if (state.modeInfo.mode === "repo") {
      const g = state.modeInfo.git || {};
      const baseNote = g.baseline_available
        ? ` · baseline ${(g.baseline_sha || "").slice(0, 8)} OK`
        : " · baseline SHA not in history (shallow clone?)";
      box.textContent = `Connected repo: ${state.modeInfo.repo_path}` +
        (g.is_git ? ` · branch: ${g.branch || "?"} · merge-base: ${g.merge_base_name || "none"}${baseNote}` : " (not a git repo)");
    } else {
      box.textContent = `Standalone Draft mode · edits write to ${state.modeInfo.write_path}`;
    }
  }

  async function openSettingsModal() {
    $("repoPathInput").value = (state.modeInfo && state.modeInfo.repo_path) || "";
    $("baselineShaInput").value = (state.modeInfo && state.modeInfo.baseline_sha) || "";
    $("cacheActionStatus").textContent = `${state.cacheStatus.cached_count}/${state.cacheStatus.total_surahs} surah PDFs cached locally.`;
    renderRepoStatusBox();
    $("settingsDialog").showModal();
  }

  async function loadCommitPreview(surahVal = "") {
    const presetParam = state.preset === "inshal" ? "inshal" : "general";
    const qs = new URLSearchParams({ preset: presetParam });
    if (surahVal) qs.set("surah", surahVal);
    try {
      const res = await apiFetch(`/api/git/commit-preview?${qs.toString()}`);
      const sel = $("commitSurahSelect");
      const prevSelected = surahVal;
      sel.textContent = "";
      sel.append(el("option", { value: "", text: `All modified surahs (${res.surahs.length})` }));
      for (const s of res.surahs) {
        sel.append(
          el("option", {
            value: String(s.surah),
            text: `Surah ${s.surah} · ${s.english_name} (${s.edited_ayahs.length} edited${s.false_reports.length ? `, ${s.false_reports.length} false` : ""})`,
          })
        );
      }
      sel.value = prevSelected;
      $("commitSourceLabel").textContent = res.source_kind === "working_tree"
        ? "Based on uncommitted changes"
        : "Working tree clean (showing branch commits)";
      $("exportCommit").value = res.commit_message;
      $("btnGitCommitDirect").disabled = !res.can_commit_directly;
      if (res.warning) {
        $("commitWarningBox").textContent = res.warning;
        $("commitWarningBox").hidden = false;
      } else {
        $("commitWarningBox").hidden = true;
      }
    } catch (err) {
      $("exportCommit").value = `Error: ${err.message}`;
    }
  }

  async function loadPrMarkdownExport(scope = state.prExportScope) {
    state.prExportScope = scope;
    $("btnScopeBranch").classList.toggle("active", scope === "branch");
    $("btnScopeCampaign").classList.toggle("active", scope === "campaign");
    $("exportMarkdown").value = "Loading...";
    try {
      const res = await apiFetch(`/api/export/pr-summary?scope=${scope}`);
      $("exportPrTitle").value = res.pr_title;
      $("exportMarkdown").value = res.markdown;
    } catch (err) {
      $("exportMarkdown").value = `Error: ${err.message}`;
    }
  }

  async function openExportModal() {
    if (state.workspaceMode === "review") {
      await openReviewExportModal();
      return;
    }
    $("exportDialog").showModal();
    await Promise.all([loadCommitPreview(""), loadPrMarkdownExport(state.prExportScope)]);
  }

  async function openReviewExportModal() {
    if (!state.prData) {
      showToast("Load a PR first to export a review");
      return;
    }
    $("reviewExportDialog").showModal();
    $("ghSubmitStatus").textContent = "";
    await refreshReviewExportPreview();
  }

  async function refreshReviewExportPreview() {
    if (!state.prData) return;
    $("reviewExportMarkdown").value = "Building review summary...";
    try {
      const payload = {
        source: state.prData.source,
        summary_note: $("reviewSummaryNoteInput").value,
      };
      if (state.prData.source === "github") {
        payload.pr_ref = `#${state.prData.pr_number}`;
        payload.repo = state.prData.repo;
      }
      const res = await apiFetch("/api/pr-review/export", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      $("reviewExportMarkdown").value = res.markdown;
      const canGh = state.prData.source === "github" && state.prData.can_submit_gh;
      $("ghSubmitBox").hidden = !canGh;
      $("inlineCommentsLabel").textContent = `Post ${res.inline_comments_count} inline comment(s) / suggestion(s) on master_dv.divehi.txt`;
    } catch (err) {
      $("reviewExportMarkdown").value = `Error: ${err.message}`;
    }
  }

  // Debounced full-text verse search
  let searchTimer = null;
  function handleSidebarSearchInput(rawVal) {
    state.sidebarSearch = rawVal;
    const q = rawVal.trim();
    clearTimeout(searchTimer);

    if (state.preset !== "all" || !q) {
      state.searchResults = null;
      renderSidebar();
      return;
    }
    // Check if query matches any surah number/name locally; if it contains non-ASCII (Dhivehi/Arabic) or >= 3 chars, also run full-text verse search
    const hasNonAscii = /[^\x00-\x7F]/.test(q);
    const matchesSurah = state.surahs.some((s) =>
      `${s.number} ${s.english_name} ${s.arabic_name}`.toLowerCase().includes(q.toLowerCase())
    );
    if (!hasNonAscii && matchesSurah && q.length < 4) {
      state.searchResults = null;
      renderSidebar();
      return;
    }
    searchTimer = setTimeout(async () => {
      try {
        const res = await apiFetch(`/api/search?q=${encodeURIComponent(q)}&limit=60`);
        if (state.sidebarSearch.trim() !== q) return;
        state.searchResults = res.results;
        renderSidebar();
      } catch {
        state.searchResults = null;
        renderSidebar();
      }
    }, 220);
  }

  // Events
  function bindEvents() {
    $("btnToggleSidebar").addEventListener("click", () => {
      const collapsed = $("workspace").classList.toggle("sidebar-collapsed");
      $("btnToggleSidebar").setAttribute("aria-expanded", collapsed ? "false" : "true");
    });

    $("btnWorkspaceBrowse").addEventListener("click", () => setWorkspaceMode("browse"));
    $("btnWorkspaceReview").addEventListener("click", () => setWorkspaceMode("review"));

    $("presetSelect").addEventListener("change", (e) => {
      state.searchResults = null;
      setPreset(e.target.value);
    });

    $("btnApplyCustomList").addEventListener("click", () => {
      const raw = $("customListInput").value;
      localStorage.setItem("qfw_custom_list", raw);
      state.customQueue = parseCustomVerseList(raw);
      renderSidebar();
      if (state.customQueue.length) {
        loadAyah(state.customQueue[0].surah, state.customQueue[0].ayah);
        showToast(`Loaded ${state.customQueue.length} verse(s)`);
      } else {
        showToast("No valid verse references found");
      }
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
      if (state.workspaceMode === "review") setWorkspaceMode("browse");
      loadAyah(parsed.surah, parsed.ayah);
    });

    $("progressPill").addEventListener("click", openExportModal);
    $("reviewProgressPill").addEventListener("click", openReviewExportModal);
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

    document.querySelectorAll("#filterRow .filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.markedFilter = btn.dataset.filter;
        syncFilterPills();
        renderSidebar();
      });
    });

    document.querySelectorAll("#reviewFilterRow .filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.prReviewFilter = btn.dataset.reviewFilter;
        syncReviewFilterPills();
        renderReviewSidebar();
      });
    });

    $("sidebarSearch").addEventListener("input", (e) => handleSidebarSearchInput(e.target.value));

    // PR Review loader events
    $("prLoadForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const ref = $("prRefInput").value.trim();
      if (!ref) return;
      loadPrForReview({ source: "github", pr_ref: ref });
    });

    $("btnLoadLocalPr").addEventListener("click", () => {
      loadPrForReview({ source: "local" });
    });

    $("btnFetchOpenPrs").addEventListener("click", async () => {
      const box = $("openPrList");
      if (!box.hidden) { box.hidden = true; return; }
      box.hidden = false;
      box.textContent = "Loading open PRs...";
      try {
        const res = await apiFetch("/api/pr-review/open");
        box.textContent = "";
        if (!res.prs.length) {
          box.textContent = "No open PRs found.";
          return;
        }
        for (const pr of res.prs) {
          box.append(
            el(
              "button",
              {
                type: "button",
                class: "open-pr-item",
                onclick: () => {
                  $("prRefInput").value = `#${pr.number}`;
                  loadPrForReview({ source: "github", pr_ref: `#${pr.number}`, repo: pr.repo });
                },
              },
              [
                el("strong", { text: `#${pr.number} ${pr.title}` }),
                el("span", { class: "muted", text: `${pr.author} · ${pr.base_ref} ← ${pr.head_ref}` }),
              ]
            )
          );
        }
      } catch (err) {
        box.textContent = `Error: ${err.message}`;
      }
    });

    // PR Verdict buttons
    $("btnVerdictApprove").addEventListener("click", () => savePrVerdict("approved", true));
    $("btnVerdictChanges").addEventListener("click", () => {
      syncVerdictButtons("changes_requested");
      if (state.prCurrentItem) state.prCurrentItem.verdict = "changes_requested";
      $("prSuggestionDetails").open = true;
      $("prCommentInput").focus();
    });
    $("btnVerdictFlag").addEventListener("click", () => savePrVerdict("flagged", false));
    $("btnVerdictReset").addEventListener("click", () => {
      $("prCommentInput").value = "";
      $("prSuggestionInput").value = "";
      savePrVerdict("pending", false);
    });
    $("btnFillSuggestion").addEventListener("click", () => {
      if (state.prCurrentItem) {
        $("prSuggestionInput").value = state.prCurrentItem.head_text;
        $("prSuggestionInput").focus();
      }
    });
    $("btnSaveVerdictNext").addEventListener("click", () => {
      if (!state.prCurrentItem) return;
      const v = state.prCurrentItem.verdict === "pending" ? "approved" : state.prCurrentItem.verdict;
      savePrVerdict(v, true);
    });
    $("btnOpenReviewSubmit").addEventListener("click", openReviewExportModal);
    $("btnReviewPrev").addEventListener("click", () => stepPrReview(-1));
    $("btnReviewNext").addEventListener("click", () => stepPrReview(1));

    // Review export & gh submit modal
    $("reviewSummaryNoteInput").addEventListener("change", refreshReviewExportPreview);
    $("btnCopyReviewMd").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("reviewExportMarkdown").value);
        showToast("Copied review markdown");
      } catch { showToast("Clipboard unavailable"); }
    });
    $("btnSubmitGhReview").addEventListener("click", async () => {
      if (!state.prData || state.prData.source !== "github") return;
      const event = $("ghReviewEvent").value;
      if (!window.confirm(`Post ${event} review to ${state.prData.repo} PR #${state.prData.pr_number}?`)) return;
      $("btnSubmitGhReview").disabled = true;
      $("ghSubmitStatus").textContent = "Submitting review via gh CLI...";
      try {
        const res = await apiFetch("/api/pr-review/submit", {
          method: "POST",
          body: JSON.stringify({
            pr_ref: `${state.prData.repo}#${state.prData.pr_number}`,
            event,
            summary_note: $("reviewSummaryNoteInput").value,
            include_inline: $("chkIncludeInline").checked,
          }),
        });
        $("ghSubmitStatus").textContent = `Submitted (${res.state}, ${res.inline_comments} inline comment(s)) — ${res.html_url}`;
        showToast("PR review submitted to GitHub");
      } catch (err) {
        $("ghSubmitStatus").textContent = `Error: ${err.message}`;
      } finally {
        $("btnSubmitGhReview").disabled = false;
      }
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
      } catch { showToast("Clipboard unavailable"); }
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

    $("btnSaveBaselineSha").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/settings", {
          method: "POST",
          body: JSON.stringify({ baseline_sha: $("baselineShaInput").value }),
        });
        state.modeInfo = res.mode_info;
        state.marked = res.marked;
        renderRepoStatusBox();
        renderProgress();
        renderSidebar();
        showToast("Updated campaign baseline SHA");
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

    // Export modal tabs & actions
    $("tabExportCommit").addEventListener("click", () => {
      $("tabExportCommit").classList.add("active");
      $("tabExportPr").classList.remove("active");
      $("exportCommitSection").hidden = false;
      $("exportPrSection").hidden = true;
    });
    $("tabExportPr").addEventListener("click", () => {
      $("tabExportPr").classList.add("active");
      $("tabExportCommit").classList.remove("active");
      $("exportPrSection").hidden = false;
      $("exportCommitSection").hidden = true;
    });
    $("commitSurahSelect").addEventListener("change", (e) => loadCommitPreview(e.target.value));
    $("btnScopeBranch").addEventListener("click", () => loadPrMarkdownExport("branch"));
    $("btnScopeCampaign").addEventListener("click", () => loadPrMarkdownExport("campaign"));

    $("btnGitCommitDirect").addEventListener("click", async () => {
      const msg = $("exportCommit").value.trim();
      if (!msg) return;
      if (!window.confirm("Stage and commit master_dv.divehi.txt with this message?")) return;
      $("btnGitCommitDirect").disabled = true;
      try {
        const res = await apiFetch("/api/git/commit", {
          method: "POST",
          body: JSON.stringify({ message: msg }),
        });
        state.marked = res.marked;
        state.modeInfo = res.mode_info;
        state.uncommittedSet.clear();
        renderProgress();
        renderModeInfo();
        renderSidebar();
        showToast(`Committed ${res.sha}`);
        await loadCommitPreview("");
      } catch (err) {
        showError(`Commit failed: ${err.message}`);
      }
    });

    $("btnCopyMarkdown").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("exportMarkdown").value);
        showToast("Copied PR markdown");
      } catch { showToast("Clipboard unavailable"); }
    });
    $("btnCopyPrTitle").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("exportPrTitle").value);
        showToast("Copied PR title");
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
        if (state.workspaceMode === "browse") saveCurrent(false);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        if (state.workspaceMode === "browse") saveCurrent(true);
        else $("btnSaveVerdictNext").click();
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
        if (state.workspaceMode === "review") stepPrReview(1);
        else {
          const next = getAdjacentQueueItem(1);
          if (next) loadAyah(next.surah, next.ayah);
        }
      } else if (e.key === "k") {
        if (state.workspaceMode === "review") stepPrReview(-1);
        else {
          const prev = getAdjacentQueueItem(-1);
          if (prev) loadAyah(prev.surah, prev.ayah);
        }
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
      } else if (e.key === "f" && state.workspaceMode === "browse") {
        $("btnFalseReport").click();
      } else if (e.key === "a" && state.workspaceMode === "review") {
        $("btnVerdictApprove").click();
      } else if (e.key === "c" && state.workspaceMode === "review") {
        $("btnVerdictChanges").click();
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

    const savedCustom = localStorage.getItem("qfw_custom_list") || "";
    $("customListInput").value = savedCustom;

    try {
      const data = await apiFetch("/api/bootstrap");
      state.modeInfo = data.mode_info;
      state.surahs = data.surahs;
      state.surahByNum = Object.fromEntries(data.surahs.map((s) => [s.number, s]));
      state.marked = data.marked;
      state.branchChangedSet = new Set(data.branch_changed_verses || []);
      state.uncommittedSet = new Set(data.uncommitted_verses || []);
      state.cacheStatus = data.cache_status;
      if (savedCustom) state.customQueue = parseCustomVerseList(savedCustom);

      renderModeInfo();
      setPreset(state.preset);
      setWorkspaceMode(state.workspaceMode);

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
