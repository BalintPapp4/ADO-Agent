(() => {
  const activeModule = document.body?.dataset?.module || "ado";
  const isAdminUser = document.body?.dataset?.admin === "1";

  const state = {
    module: activeModule,
    category: "",
    jurisdiction: "",
    source_id: "",
    days: "",
    search: "",
    only_new: false,
    only_unread: false,
    only_read: false,
    only_bills: false,
    only_bookmarked: false,
    only_effective_changes: false,
    sort_by: "relevance",
    data: null,
    pollTimer: null,
    draftKeywords: [],
    lastAlertUnreadCount: null,
    focusItemKey: "",
    commentAlerts: { unread_count: 0, comments: [] },
  };

  const els = {
    btnScan: document.getElementById("btn-scan"),
    btnExportToggle: document.getElementById("btn-export-toggle"),
    exportMenu: document.getElementById("export-menu"),
    btnSources: document.getElementById("btn-sources"),
    btnCommentsAlert: document.getElementById("btn-comments-alert"),
    commentsAlertBadge: document.getElementById("comments-alert-badge"),
    btnSettings: document.getElementById("btn-settings"),
    btnShutdown: document.getElementById("btn-shutdown"),
    btnLogout: document.getElementById("btn-logout"),
    btnUsers: document.getElementById("btn-users"),
    btnChangePassword: document.getElementById("btn-change-password"),
    progressBanner: document.getElementById("progress-banner"),
    progressText: document.getElementById("progress-text"),
    progressBar: document.getElementById("progress-bar"),
    kpiTotal: document.getElementById("kpi-total"),
    kpiJurisdiction: document.getElementById("kpi-jurisdiction"),
    kpiNew: document.getElementById("kpi-new"),
    kpiUnread: document.getElementById("kpi-unread"),
    kpiBills: document.getElementById("kpi-bills"),
    kpiEffectiveSub: document.getElementById("kpi-effective-sub"),
    kpiBookmarked: document.getElementById("kpi-bookmarked"),
    kpiLastRun: document.getElementById("kpi-lastrun"),
    sourcePills: document.getElementById("source-status-pills"),
    filterSearch: document.getElementById("filter-search"),
    filterJurisdiction: document.getElementById("filter-jurisdiction"),
    filterSource: document.getElementById("filter-source"),
    filterDays: document.getElementById("filter-days"),
    filterSort: document.getElementById("filter-sort"),
    categoryChips: document.getElementById("category-chips"),
    filterOnlyNew: document.getElementById("filter-only-new"),
    filterOnlyEffective: document.getElementById("filter-only-effective"),
    effCountBadge: document.getElementById("eff-count-badge"),
    filterOnlyUnread: document.getElementById("filter-only-unread"),
    filterOnlyRead: document.getElementById("filter-only-read"),
    filterOnlyBills: document.getElementById("filter-only-bills"),
    filterOnlyBookmarked: document.getElementById("filter-only-bookmarked"),
    btnMarkAllRead: document.getElementById("btn-mark-all-read"),
    resultsCount: document.getElementById("results-count"),
    itemsList: document.getElementById("items-list"),
    modalSources: document.getElementById("modal-sources"),
    sourcesManagerList: document.getElementById("sources-manager-list"),
    formAddSource: document.getElementById("form-add-source"),
    modalComments: document.getElementById("modal-comments"),
    commentsAlertsList: document.getElementById("comments-alerts-list"),
    btnMarkCommentsRead: document.getElementById("btn-mark-comments-read"),
    chkUnreadCommentsOnly: document.getElementById("chk-unread-comments-only"),
    modalSettings: document.getElementById("modal-settings"),
    builtinCatsList: document.getElementById("builtin-categories-list"),
    newKwInput: document.getElementById("new-kw-input"),
    btnAddKw: document.getElementById("btn-add-kw"),
    customKwTags: document.getElementById("custom-kw-tags"),
    chkRescanAfterKw: document.getElementById("chk-rescan-after-kw"),
    autoScanSelect: document.getElementById("auto-scan-select"),
    retentionSelect: document.getElementById("retention-select"),
    btnCompactItems: document.getElementById("btn-compact-items"),
    settingsNotificationsSection: document.getElementById("settings-notifications-section"),
    chkNotifyEnabled: document.getElementById("chk-notify-enabled"),
    chkNotifyOnScan: document.getElementById("chk-notify-on-scan"),
    chkNotifyOnComments: document.getElementById("chk-notify-on-comments"),
    inpNotifyWebhook: document.getElementById("inp-notify-webhook"),
    inpNotifyMinRel: document.getElementById("inp-notify-min-rel"),
    inpNotifyMaxPerDay: document.getElementById("inp-notify-max-per-day"),
    chkNotifyEuEnabled: document.getElementById("chk-notify-eu-enabled"),
    selNotifyEuMode: document.getElementById("sel-notify-eu-mode"),
    inpNotifyEuMinRel: document.getElementById("inp-notify-eu-min-rel"),
    inpNotifyEuMax: document.getElementById("inp-notify-eu-max"),
    inpSmtpHost: document.getElementById("inp-smtp-host"),
    inpSmtpPort: document.getElementById("inp-smtp-port"),
    inpSmtpUser: document.getElementById("inp-smtp-user"),
    inpSmtpPass: document.getElementById("inp-smtp-pass"),
    inpSmtpFrom: document.getElementById("inp-smtp-from"),
    inpNotifyEmails: document.getElementById("inp-notify-emails"),
    btnTestNotification: document.getElementById("btn-test-notification"),
    btnDigestNow: document.getElementById("btn-digest-now"),
    btnSaveSettings: document.getElementById("btn-save-settings"),
    modalUsers: document.getElementById("modal-users"),
    usersManagerList: document.getElementById("users-manager-list"),
    formAddUser: document.getElementById("form-add-user"),
    modalChangePassword: document.getElementById("modal-change-password"),
    formChangePassword: document.getElementById("form-change-password"),
    toast: document.getElementById("toast"),
  };

  function escapeHtml(str) {
    return String(str || "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  const ABBR_HIGHLIGHT_MAP = {
    art: ["2017. évi CL.", "adózás rendjéről"],
    gjt: ["1991. évi LXXXII.", "gépjárműadó", "cégautóadó"],
    htv: ["1990. évi C.", "helyi adó", "iparűzési adó", "HIPA"],
    vht: ["1994. évi LIII.", "bírósági végrehajtás"],
    air: ["2017. évi CLI.", "adóigazgatási rendtartás"],
    avt: ["2017. évi CLIII.", "adóhatóság által foganatosítandó"],
    afa: ["2007. évi CXXVII.", "általános forgalmi adó"],
    szja: ["1995. évi CXVII.", "személyi jövedelemadó"],
    tao: ["1996. évi LXXXI.", "társasági adó"],
    itv: ["1990. évi XCIII.", "illetékekről"],
    tbj: ["2019. évi CXXII.", "társadalombiztosítás"],
    szocho: ["2018. évi LII.", "szociális hozzájárulási adó"],
    kiva: ["2012. évi CXLVII.", "kisvállalati adó"],
    kata: ["2022. évi XIII.", "kisadózó"],
    jot: ["2016. évi LXVIII.", "jövedéki adó"],
    szt: ["2000. évi C.", "számvitelről"],
    mt: ["2012. évi I.", "munka törvénykönyv"],
    esg: ["2023. évi CVIII.", "fenntarthatósági", "ESG"],
    ifrs: ["IFRS", "nemzetközi pénzügyi beszámolási", "IAS"],
    csrd: ["CSRD", "fenntarthatósági jelentéstétel", "ESRS"],
    mnb: ["MNB", "Magyar Nemzeti Bank", "alapkamat"],
    ksh: ["KSH", "Központi Statisztikai Hivatal"],
    hpt: ["2013. évi CCXXXVII.", "hitelintézetekről"],
    hipa: ["helyi iparűzési adó", "1990. évi C."],
    "t/": ["T/", "törvényjavaslat", "módosító"],
    "t-s": ["T/", "törvényjavaslat", "módosító"],
    "t-modosito": ["T/", "törvényjavaslat", "módosító"],
    "t-modositok": ["T/", "törvényjavaslat", "módosító"],
    "t-javaslat": ["T/", "törvényjavaslat", "módosító"],
  };

  function foldHuBase(str) {
    return String(str || "")
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/^[.,;:!?()[\]{}]+|[.,;:!?()[\]{}]+$/g, "");
  }

  function buildAccentTolerantPattern(kw, allowSeparators = false) {
    const map = {
      a: "[aá]",
      á: "[aá]",
      e: "[eé]",
      é: "[eé]",
      i: "[ií]",
      í: "[ií]",
      o: "[oóöő]",
      ó: "[oóöő]",
      ö: "[oóöő]",
      ő: "[oóöő]",
      u: "[uúüű]",
      ú: "[uúüű]",
      ü: "[uúüű]",
      ű: "[uúüű]",
    };
    const chars = [...kw].map((ch) => {
      const low = ch.toLowerCase();
      if (kw.length >= 2 && map[low]) return map[low];
      if (allowSeparators && ch === ".") return "\\.?";
      return ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    });
    const inner =
      allowSeparators && chars.length >= 5 && chars.length <= 28
        ? chars.join("[-.\\s]?")
        : chars.join("");
    if (/^[a-záéíóöőúüű]{2,4}$/i.test(kw)) {
      return `(?<![a-z0-9áéíóöőúüű])${inner}(?![a-z0-9áéíóöőúüű])`;
    }
    return inner;
  }

  function highlightText(rawText, keywords) {
    const text = String(rawText || "");
    const searchTokens = state.search
      ? state.search
          .split(/\s+/)
          .map((t) => t.trim())
          .filter((t) => t.length >= 2)
      : [];
    const expandedTokens = [];
    for (const tok of searchTokens) {
      expandedTokens.push(tok);
      const base = foldHuBase(tok);
      if (ABBR_HIGHLIGHT_MAP[base]) {
        for (const exp of ABBR_HIGHLIGHT_MAP[base]) {
          expandedTokens.push(exp);
        }
      }
    }
    const allTerms = [...(keywords || []), ...expandedTokens];
    if (!text || !allTerms.length) return escapeHtml(text);
    const seen = new Set();
    const sorted = [];
    for (const k of allTerms) {
      if (!k || k.length < 2) continue;
      const low = k.toLowerCase();
      if (seen.has(low)) continue;
      seen.add(low);
      sorted.push(k);
    }
    sorted.sort((a, b) => b.length - a.length);
    const limited = sorted.slice(0, 16);
    if (!limited.length) return escapeHtml(text);
    try {
      const searchSet = new Set(expandedTokens.map((t) => t.toLowerCase()));
      const patterns = limited.map((k) =>
        buildAccentTolerantPattern(k, searchSet.has(k.toLowerCase()))
      );
      const combined = new RegExp(`(${patterns.join("|")})`, "giu");
      let out = "";
      let lastIdx = 0;
      for (const m of text.matchAll(combined)) {
        const idx = m.index ?? 0;
        if (idx > lastIdx) out += escapeHtml(text.slice(lastIdx, idx));
        out += `<mark>${escapeHtml(m[0])}</mark>`;
        lastIdx = idx + m[0].length;
      }
      if (lastIdx < text.length) out += escapeHtml(text.slice(lastIdx));
      return out || escapeHtml(text);
    } catch (_) {
      return escapeHtml(text);
    }
  }

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.remove("hidden");
    setTimeout(() => els.toast.classList.add("hidden"), 3400);
  }

  function buildFilterQuery() {
    const params = new URLSearchParams();
    params.set("module", state.module);
    if (state.jurisdiction) params.set("jurisdiction", state.jurisdiction);
    if (state.category) params.set("category", state.category);
    if (state.source_id) params.set("source_id", state.source_id);
    if (state.days) params.set("days", state.days);
    if (state.search) params.set("search", state.search);
    if (state.only_new) params.set("only_new", "1");
    if (state.only_unread) params.set("only_unread", "1");
    if (state.only_read) params.set("only_read", "1");
    if (state.only_bills) params.set("only_bills", "1");
    if (state.only_bookmarked) params.set("only_bookmarked", "1");
    if (state.only_effective_changes) params.set("only_effective_changes", "1");
    if (state.sort_by) params.set("sort_by", state.sort_by);
    return params.toString();
  }

  async function fetchState() {
    const qs = buildFilterQuery();
    try {
      const res = await fetch(`/api/state?${qs}`);
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      if (!res.ok) {
        let errText = `HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          if (errJson && errJson.error) errText = errJson.error;
        } catch (_) {}
        throw new Error(errText);
      }
      const data = await res.json();
      state.data = data;
      renderAll(data);
      if (data.scan_status && data.scan_status.running) {
        startScanPolling();
      }
    } catch (err) {
      els.itemsList.innerHTML = `
        <div class="empty-state">
          <h3>Hiba történt az adatok lekérésekor</h3>
          <p>${escapeHtml(err && err.message ? err.message : "Ismeretlen hiba a szerverrel való kommunikáció során.")}</p>
        </div>
      `;
    }
  }

  function renderAll(data) {
    renderKpis(data);
    renderCommentsAlert(data.comment_alerts);
    renderSourcePills(data);
    renderSourceFilter(data);
    renderCategoryChips(data);
    renderItems(data);
    renderScanBanner(data.scan_status);
  }

  function renderCommentsAlert(alertsData, announceNew = false) {
    if (!alertsData) return;
    state.commentAlerts = alertsData;
    const unread = Number(alertsData.unread_count || 0);
    if (
      announceNew &&
      state.lastAlertUnreadCount !== null &&
      unread > state.lastAlertUnreadCount &&
      Array.isArray(alertsData.comments) &&
      alertsData.comments.length
    ) {
      const newest = alertsData.comments.find((c) => c.is_unread) || alertsData.comments[0];
      if (newest) {
        showToast(`💬 Új megjegyzés (${newest.author_name}): ${newest.body.slice(0, 60)}`);
      }
    }
    state.lastAlertUnreadCount = unread;

    if (els.btnCommentsAlert && els.commentsAlertBadge) {
      if (unread > 0) {
        els.btnCommentsAlert.classList.add("has-alerts");
        els.commentsAlertBadge.textContent = String(unread);
        els.commentsAlertBadge.classList.remove("hidden");
      } else {
        els.btnCommentsAlert.classList.remove("has-alerts");
        els.commentsAlertBadge.textContent = "0";
        els.commentsAlertBadge.classList.add("hidden");
      }
    }
  }

  function renderKpis(data) {
    const st = data.stats || {};
    els.kpiTotal.textContent = st.total ?? 0;
    const byJ = st.by_jurisdiction || {};
    els.kpiJurisdiction.textContent = `HU: ${byJ.HU || 0} • EU: ${byJ.EU || 0}`;
    els.kpiNew.textContent = (st.new_count || 0) + (st.updated_count || 0);
    els.kpiUnread.textContent = `Olvasatlan összesen: ${st.unread_count || 0}`;
    els.kpiBills.textContent = st.bills_count || 0;
    const effTotal = st.effective_changes_count || 0;
    const upCnt = st.upcoming_changes_count || 0;
    const infCnt = st.in_force_changes_count || 0;
    if (els.kpiEffectiveSub) {
      els.kpiEffectiveSub.textContent = `Jövőbeli változás: ${upCnt} • Hatályba lépett: ${infCnt}`;
    }
    if (els.effCountBadge) {
      els.effCountBadge.textContent = effTotal;
    }
    els.kpiBookmarked.textContent = st.bookmarked_count || 0;
    if (data.latest_run) {
      els.kpiLastRun.textContent = `Utolsó futás: ${data.latest_run.finished_at}`;
    } else {
      els.kpiLastRun.textContent = "Még nem futott ellenőrzés — kattints az Ellenőrzés most gombra!";
    }
  }

  function renderSourcePills(data) {
    const runMap = {};
    if (data.latest_run && Array.isArray(data.latest_run.source_results)) {
      for (const sr of data.latest_run.source_results) {
        runMap[sr.source_id] = sr;
      }
    }
    const counts = (data.stats && data.stats.by_source) || {};
    els.sourcePills.innerHTML = "";
    for (const src of data.sources || []) {
      const sr = runMap[src.id];
      const dotClass = !src.enabled ? "disabled" : sr ? sr.status : "";
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "source-pill";
      pill.title = sr ? sr.message : src.description || src.url;
      const countText = counts[src.id] ? ` (${counts[src.id]})` : "";
      pill.innerHTML = `<span class="dot ${dotClass}"></span><span>${escapeHtml(src.name)}${countText}</span>`;
      pill.addEventListener("click", () => {
        state.source_id = state.source_id === src.id ? "" : src.id;
        els.filterSource.value = state.source_id;
        fetchState();
      });
      els.sourcePills.appendChild(pill);
    }
  }

  function renderSourceFilter(data) {
    const current = state.source_id;
    els.filterSource.innerHTML = `<option value="">Forrás: Összes</option>`;
    for (const src of data.sources || []) {
      const opt = document.createElement("option");
      opt.value = src.id;
      opt.textContent = src.name;
      els.filterSource.appendChild(opt);
    }
    els.filterSource.value = current;
  }

  function renderCategoryChips(data) {
    const byCat = (data.stats && data.stats.by_category) || {};
    const total = (data.stats && data.stats.total) || 0;
    const cats = [{ id: "", name: "Mind", count: total }].concat(
      (data.categories || []).map((c) => ({
        id: c.id,
        name: c.name,
        count: byCat[c.id] || 0,
      }))
    );

    els.categoryChips.innerHTML = "";
    for (const c of cats) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `cat-chip ${state.category === c.id ? "active" : ""}`;
      btn.innerHTML = `<span>${escapeHtml(c.name)}</span><span class="cat-count">${c.count}</span>`;
      btn.addEventListener("click", () => {
        state.category = c.id;
        fetchState();
      });
      els.categoryChips.appendChild(btn);
    }
  }

  function renderItems(data) {
    const items = data.items || [];
    els.resultsCount.textContent = `Találatok (${items.length})`;
    if (!items.length) {
      let emptyDetail =
        "Kattints a fenti <strong>„Ellenőrzés most”</strong> gombra a magyar és EU-s oldalak lekérdezéséhez, vagy lazíts a szűrőkön.";
      if (state.category === "egyeni" || state.category === "egyeni_ctrl") {
        const kws = data.custom_keywords || [];
        if (!kws.length) {
          emptyDetail =
            "Még nincs megadva egyéni kulcsszó. Nyisd meg felül a <strong>„⚙ Kulcsszavak &amp; Beállítások”</strong> ablakot a saját kulcsszavaid felvételéhez.";
        } else {
          emptyDetail = `Aktív egyéni kulcsszavak: <strong>${escapeHtml(kws.join(", "))}</strong>. A jelenlegi szűrők mellett még nincs egyező cikk — kattints az <strong>„Ellenőrzés most”</strong> gombra vagy lazíts a szűrőkön.`;
        }
      }
      const modNoun = state.module === "kontrolling" ? "kontrolling találat" : "adózási találat";
      els.itemsList.innerHTML = `
        <div class="empty-state">
          <h3>Nincs megjeleníthető ${modNoun}</h3>
          <p>${emptyDetail}</p>
        </div>
      `;
      return;
    }

    const allowedCatNames = new Set((data.categories || []).map((c) => c.name));
    els.itemsList.innerHTML = "";
    for (const it of items) {
      const card = document.createElement("article");
      card.className = "item-card";
      card.dataset.itemKey = it.item_key;
      if (it.is_new) card.classList.add("is-new");
      else if (it.is_updated) card.classList.add("is-updated");
      if (it.is_read) card.classList.add("is-read");

      const badges = [];
      if (it.is_new) badges.push(`<span class="badge badge-new">ÚJ</span>`);
      else if (it.is_updated) badges.push(`<span class="badge badge-upd">FRISSÜLT</span>`);
      if (it.effective_status === "upcoming") {
        badges.push(
          `<span class="badge badge-eff-upcoming">⚠ Változás: ${escapeHtml(it.effective_date || "közelgő")}</span>`
        );
      } else if (it.effective_status === "in_force") {
        badges.push(
          `<span class="badge badge-eff-inforce">⚡ Hatályba lépett: ${escapeHtml(it.effective_date || "friss")}</span>`
        );
      } else if (it.effective_date) {
        badges.push(`<span class="badge badge-ref">Hatályos: ${escapeHtml(it.effective_date)}</span>`);
      }
      if (it.is_bill) {
        const isTM =
          (it.document_ref && /^T\/\d+/i.test(it.document_ref)) ||
          /t-m[oó]dos[ií]t/i.test(`${it.title || ""} ${it.summary || ""}`);
        badges.push(
          `<span class="badge badge-bill">${isTM ? "T-módosító / Törvényjavaslat" : "Törvényjavaslat / Tervezet"}</span>`
        );
      }
      badges.push(
        `<span class="badge ${it.jurisdiction === "EU" ? "badge-eu" : "badge-hu"}">${escapeHtml(it.jurisdiction)}</span>`
      );
      if (it.document_ref) badges.push(`<span class="badge badge-ref">${escapeHtml(it.document_ref)}</span>`);
      badges.push(`<span class="badge badge-score">Relevancia: ${it.relevance_score}/100</span>`);

      const visibleCats = (it.category_names || []).filter((c) => !allowedCatNames.size || allowedCatNames.has(c));
      const catTags = (visibleCats.length ? visibleCats : it.category_names || [])
        .map((c) => `<span class="item-cat-tag">${escapeHtml(c)}</span>`)
        .join("");

      const highlightedSummary = highlightText(it.summary || "", it.matched_keywords || []);
      const highlightedTitle = highlightText(it.title, it.matched_keywords || []);

      let effBannerHtml = "";
      if (it.effective_status === "upcoming") {
        effBannerHtml = `
          <div class="eff-banner eff-upcoming">
            <strong>⚠ Figyelmeztetés — közelgő hatálybalépés (${escapeHtml(it.effective_date)}):</strong>
            <span>Ez a jogszabály vagy módosítás a jelzett napon lép hatályba.</span>
          </div>
        `;
      } else if (it.effective_status === "in_force") {
        effBannerHtml = `
          <div class="eff-banner eff-inforce">
            <strong>⚡ Frissült — hatályba lépett (${escapeHtml(it.effective_date)}):</strong>
            <span>A módosított szabályozás hatályba lépett.</span>
          </div>
        `;
      }

      const changes = Array.isArray(it.change_summary) ? it.change_summary : [];
      const changesHtml = changes.length
        ? `
          <div class="change-details">
            <strong>Érintett változások / rendelkezések:</strong>
            <ul>${changes.map((c) => `<li>${highlightText(c, it.matched_keywords || [])}</li>`).join("")}</ul>
          </div>
        `
        : "";

      const comments = it.comments || [];
      const commentsHtml = comments
        .map(
          (c) => `
          <div class="comment-item">
            <div class="comment-header">
              <strong>${escapeHtml(c.author_name)}</strong>
              <span class="muted small">${escapeHtml(c.created_at)}</span>
              ${
                c.can_delete
                  ? `<button type="button" class="comment-del-btn" data-cid="${c.id}" title="Törlés">✕</button>`
                  : ""
              }
            </div>
            <div class="comment-body">${escapeHtml(c.body)}</div>
          </div>
        `
        )
        .join("");

      const timeline = (it.raw_metadata && it.raw_metadata.timeline) || {};
      const pastDates = Array.isArray(timeline.past) ? timeline.past : [];
      const futureDates = Array.isArray(timeline.future) ? timeline.future : [];
      const timelineHtml =
        pastDates.length || futureDates.length
          ? `<div class="timeline-pills">${pastDates
              .map((d) => `<span class="badge badge-past" title="Korábbi / történeti hatályállapot">⏪ Korábbi: ${escapeHtml(d)}</span>`)
              .join("")}${futureDates
              .map((d) => `<span class="badge badge-future" title="Jövőbeli hatályállapot">⏩ Jövőbeli: ${escapeHtml(d)}</span>`)
              .join("")}</div>`
          : "";

      const ujJogtarActionHtml =
        it.jurisdiction === "HU"
          ? `<a href="https://uj.jogtar.hu/" target="_blank" rel="noopener noreferrer" class="btn btn-ghost btn-sm" title="Megnyitás az Új Jogtárban (könnyű keresés, jövőbeli és korábbi időállapotok)">🕒 Új Jogtár</a>`
          : "";

      const legacyNoteHtml = it.notes
        ? `<div class="comment-item"><div class="comment-header"><strong>Korábbi jegyzet</strong></div><div class="comment-body">${escapeHtml(it.notes)}</div></div>`
        : "";

      card.innerHTML = `
        <div class="item-meta">
          ${badges.join("")}
          <span class="muted">${escapeHtml(it.source_name)}</span>
          ${it.published_at ? `<span class="muted">• ${escapeHtml(it.published_at)}</span>` : ""}
        </div>
        <h3 class="item-title">
          <a href="${escapeHtml(it.url)}" target="_blank" rel="noopener noreferrer">${highlightedTitle}</a>
        </h3>
        <div class="item-cats">${catTags}</div>
        ${timelineHtml}
        ${effBannerHtml}
        ${changesHtml}
        ${it.summary ? `<p class="item-summary">${highlightedSummary}</p>` : ""}
        <div class="item-footer">
          <div>
            <strong>Kulcsszavak:</strong> ${escapeHtml((it.matched_keywords || []).join(", "))}
          </div>
          <div class="item-actions">
            ${ujJogtarActionHtml}
            <button type="button" class="btn btn-ghost btn-sm btn-bookmark">${it.is_bookmarked ? "★ Kiemelt" : "☆ Kiemelés"}</button>
            <button type="button" class="btn btn-ghost btn-sm btn-read">${it.is_read ? "↩ Olvasatlanná" : "✓ Olvasott"}</button>
            <button type="button" class="btn btn-ghost btn-sm btn-comments-toggle">💬 Megjegyzések (${comments.length})</button>
          </div>
        </div>
        <div class="comments-section ${comments.length || it.notes ? "" : "hidden"}">
          <div class="comments-list">${legacyNoteHtml}${commentsHtml}</div>
          <form class="comment-form">
            <input type="text" class="comment-input" placeholder="Megjegyzés hozzáadása a csoporthoz..." required>
            <button type="submit" class="btn btn-secondary btn-sm">Küldés</button>
          </form>
        </div>
      `;

      card.querySelector(".btn-bookmark").addEventListener("click", async () => {
        await updateFlags(it.item_key, { is_bookmarked: !it.is_bookmarked });
      });
      card.querySelector(".btn-read").addEventListener("click", async () => {
        await updateFlags(it.item_key, { is_read: !it.is_read });
      });
      const commentsSection = card.querySelector(".comments-section");
      card.querySelector(".btn-comments-toggle").addEventListener("click", () => {
        commentsSection.classList.toggle("hidden");
      });
      card.querySelector(".comment-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = card.querySelector(".comment-input");
        const bodyText = input.value.trim();
        if (!bodyText) return;
        const res = await fetch(`/api/items/${encodeURIComponent(it.item_key)}/comments`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ body: bodyText }),
        });
        if (res.status === 401) {
          window.location.href = "/login";
          return;
        }
        if (res.ok) {
          input.value = "";
          showToast("Megjegyzés hozzáadva.");
          await fetchState();
        } else {
          const err = await res.json();
          showToast(err.error || "Hiba a mentésnél.");
        }
      });
      card.querySelectorAll(".comment-del-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const cid = btn.getAttribute("data-cid");
          const res = await fetch(`/api/comments/${cid}`, { method: "DELETE" });
          if (res.ok) {
            showToast("Megjegyzés törölve.");
            await fetchState();
          } else {
            const err = await res.json();
            showToast(err.error || "Nem sikerült törölni.");
          }
        });
      });

      els.itemsList.appendChild(card);
    }

    if (state.focusItemKey) {
      const targetKey = state.focusItemKey;
      state.focusItemKey = "";
      const targetCard = Array.from(els.itemsList.children).find(
        (el) => el.dataset && el.dataset.itemKey === targetKey
      );
      if (targetCard) {
        const cSec = targetCard.querySelector(".comments-section");
        if (cSec) cSec.classList.remove("hidden");
        targetCard.scrollIntoView({ behavior: "smooth", block: "center" });
        targetCard.classList.add("flash-focus");
        setTimeout(() => targetCard.classList.remove("flash-focus"), 2500);
      }
    }
  }

  async function updateFlags(itemKey, payload) {
    const res = await fetch(`/api/items/${encodeURIComponent(itemKey)}/flags`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    await fetchState();
  }

  function renderScanBanner(scanStatus) {
    if (!scanStatus) return;
    if (scanStatus.running) {
      els.btnScan.disabled = true;
      els.progressBanner.classList.remove("hidden");
      els.progressText.textContent = scanStatus.progress_message || "Ellenőrzés folyamatban...";
      const pct =
        scanStatus.progress_total > 0
          ? Math.max(8, Math.round((scanStatus.progress_done / scanStatus.progress_total) * 100))
          : 15;
      els.progressBar.style.width = `${pct}%`;
    } else {
      els.btnScan.disabled = false;
      els.progressBanner.classList.add("hidden");
    }
  }

  function startScanPolling() {
    if (state.pollTimer) return;
    state.pollTimer = setInterval(async () => {
      const res = await fetch("/api/scan/status");
      if (res.status === 401) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        window.location.href = "/login";
        return;
      }
      const data = await res.json();
      renderScanBanner(data.scan_status);
      if (!data.scan_status.running) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        showToast(data.scan_status.progress_message || "Ellenőrzés kész.");
        await fetchState();
      }
    }, 900);
  }

  // Események
  els.btnScan.addEventListener("click", async () => {
    const res = await fetch("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (res.ok) {
      const data = await res.json();
      renderScanBanner(data.scan_status);
      startScanPolling();
    } else {
      const err = await res.json();
      showToast(err.message || "Már fut egy ellenőrzés.");
    }
  });

  els.btnExportToggle.addEventListener("click", (e) => {
    e.stopPropagation();
    els.exportMenu.classList.toggle("hidden");
  });
  document.addEventListener("click", () => els.exportMenu.classList.add("hidden"));
  els.exportMenu.querySelectorAll("a[data-fmt]").forEach((a) => {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      const fmt = a.getAttribute("data-fmt");
      const qs = buildFilterQuery();
      window.location.href = `/api/export/${fmt}?${qs}`;
      els.exportMenu.classList.add("hidden");
    });
  });

  // Szűrők
  let searchTimer = null;
  els.filterSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = els.filterSearch.value.trim();
      fetchState();
    }, 240);
  });
  els.filterJurisdiction.addEventListener("change", () => {
    state.jurisdiction = els.filterJurisdiction.value;
    fetchState();
  });
  els.filterSource.addEventListener("change", () => {
    state.source_id = els.filterSource.value;
    fetchState();
  });
  if (els.filterDays) {
    els.filterDays.addEventListener("change", () => {
      state.days = els.filterDays.value;
      fetchState();
    });
  }
  els.filterSort.addEventListener("change", () => {
    state.sort_by = els.filterSort.value;
    fetchState();
  });
  els.filterOnlyNew.addEventListener("change", () => {
    state.only_new = els.filterOnlyNew.checked;
    fetchState();
  });
  if (els.filterOnlyEffective) {
    els.filterOnlyEffective.addEventListener("change", () => {
      state.only_effective_changes = els.filterOnlyEffective.checked;
      fetchState();
    });
  }
  if (els.filterOnlyUnread) {
    els.filterOnlyUnread.addEventListener("change", () => {
      state.only_unread = els.filterOnlyUnread.checked;
      if (state.only_unread && els.filterOnlyRead) {
        els.filterOnlyRead.checked = false;
        state.only_read = false;
      }
      fetchState();
    });
  }
  if (els.filterOnlyRead) {
    els.filterOnlyRead.addEventListener("change", () => {
      state.only_read = els.filterOnlyRead.checked;
      if (state.only_read && els.filterOnlyUnread) {
        els.filterOnlyUnread.checked = false;
        state.only_unread = false;
      }
      fetchState();
    });
  }
  els.filterOnlyBills.addEventListener("change", () => {
    state.only_bills = els.filterOnlyBills.checked;
    fetchState();
  });
  els.filterOnlyBookmarked.addEventListener("change", () => {
    state.only_bookmarked = els.filterOnlyBookmarked.checked;
    fetchState();
  });
  els.btnMarkAllRead.addEventListener("click", async () => {
    const res = await fetch("/api/items/mark-all-read", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ module: state.module }),
    });
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    showToast("Minden találat olvasottként jelölve.");
    await fetchState();
  });

  // Modálok
  document.querySelectorAll(".modal-close").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.getAttribute("data-close")).classList.add("hidden");
    });
  });

  els.btnSources.addEventListener("click", () => {
    renderSourcesModal();
    els.modalSources.classList.remove("hidden");
  });

  function renderSourcesModal() {
    const sources = (state.data && (state.data.all_sources || state.data.sources)) || [];
    els.sourcesManagerList.innerHTML = "";
    for (const src of sources) {
      const mods = Array.isArray(src.modules) && src.modules.length ? src.modules : ["ado"];
      const modBadges = mods
        .map((m) =>
          m === "kontrolling"
            ? `<span class="badge badge-ctrl">Kontrolling</span>`
            : `<span class="badge badge-new">Adó</span>`
        )
        .join("");
      const row = document.createElement("div");
      row.className = "src-mgr-row";
      row.innerHTML = `
        <div>
          <strong>${escapeHtml(src.name)}</strong>
          <span class="badge ${src.jurisdiction === "EU" ? "badge-eu" : "badge-hu"}">${escapeHtml(src.jurisdiction)}</span>
          ${modBadges}
          <div class="small muted">${escapeHtml(src.url)}</div>
          ${src.description ? `<div class="small muted">${escapeHtml(src.description)}</div>` : ""}
        </div>
        <div class="item-actions">
          <label class="toggle-chip">
            <input type="checkbox" ${src.enabled ? "checked" : ""}> Aktív
          </label>
          ${!src.is_builtin ? `<button type="button" class="btn btn-ghost btn-sm btn-del-src">Törlés</button>` : ""}
        </div>
      `;
      row.querySelector("input[type=checkbox]").addEventListener("change", async (e) => {
        await fetch(`/api/sources/${encodeURIComponent(src.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: e.target.checked }),
        });
        await fetchState();
        renderSourcesModal();
      });
      const delBtn = row.querySelector(".btn-del-src");
      if (delBtn) {
        delBtn.addEventListener("click", async () => {
          await fetch(`/api/sources/${encodeURIComponent(src.id)}`, { method: "DELETE" });
          await fetchState();
          renderSourcesModal();
          showToast("Forrás törölve.");
        });
      }
      els.sourcesManagerList.appendChild(row);
    }
  }

  els.formAddSource.addEventListener("submit", async (e) => {
    e.preventDefault();
    const modChoice = document.getElementById("new-src-module")?.value || "current";
    let modules = [state.module];
    if (modChoice === "both") modules = ["ado", "kontrolling"];
    else if (modChoice === "ado" || modChoice === "kontrolling") modules = [modChoice];

    const payload = {
      name: document.getElementById("new-src-name").value.trim(),
      url: document.getElementById("new-src-url").value.trim(),
      jurisdiction: document.getElementById("new-src-jur").value,
      adapter: document.getElementById("new-src-adapter").value,
      modules,
    };
    const res = await fetch("/api/sources", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      els.formAddSource.reset();
      await fetchState();
      renderSourcesModal();
      showToast("Új forrás hozzáadva.");
    } else {
      const err = await res.json();
      showToast(err.error || "Hiba történt.");
    }
  });

  // Kulcsszavak, Ütemezés & Értesítések modal
  els.btnSettings.addEventListener("click", () => {
    const data = state.data || {};
    state.draftKeywords = [...(data.custom_keywords || [])];
    els.autoScanSelect.value = String(data.auto_scan_interval_minutes || 0);
    if (els.retentionSelect) els.retentionSelect.value = String(data.retention_days || 0);
    renderBuiltinCats(data.categories || []);
    renderDraftKeywords();
    populateNotificationFields(data.notifications);
    els.modalSettings.classList.remove("hidden");
  });

  function populateNotificationFields(notif) {
    if (!els.settingsNotificationsSection || !isAdminUser || !notif) return;
    els.chkNotifyEnabled.checked = Boolean(notif.notify_enabled);
    els.chkNotifyOnScan.checked = notif.notify_on_scan !== false;
    els.chkNotifyOnComments.checked = Boolean(notif.notify_on_comments);
    els.inpNotifyMinRel.value = String(notif.notify_min_relevance || 12);
    if (els.inpNotifyMaxPerDay) els.inpNotifyMaxPerDay.value = String(notif.notify_max_emails_per_day || 0);
    if (els.chkNotifyEuEnabled) els.chkNotifyEuEnabled.checked = notif.notify_eu_enabled !== false;
    if (els.selNotifyEuMode) els.selNotifyEuMode.value = notif.notify_eu_mode || "summary";
    if (els.inpNotifyEuMinRel) els.inpNotifyEuMinRel.value = String(notif.notify_eu_min_relevance || 20);
    if (els.inpNotifyEuMax) els.inpNotifyEuMax.value = String(notif.notify_eu_max_per_mail ?? 3);
    els.inpNotifyWebhook.value = "";
    els.inpNotifyWebhook.placeholder = notif.has_webhook
      ? `Mentve (${notif.webhook_preview || "***"}) — írj be újat a cseréhez`
      : "https://... (MS Teams / Slack / Webhook URL)";
    els.inpSmtpHost.value = notif.smtp_host || "";
    els.inpSmtpPort.value = String(notif.smtp_port || 587);
    els.inpSmtpUser.value = notif.smtp_user || "";
    els.inpSmtpPass.value = "";
    els.inpSmtpPass.placeholder = notif.has_smtp_pass
      ? "Jelszó mentve — hagyd üresen, ha változatlan"
      : "SMTP jelszó / alkalmazásjelszó";
    els.inpSmtpFrom.value = notif.smtp_from || "";
    els.inpNotifyEmails.value = Array.isArray(notif.notify_emails) ? notif.notify_emails.join(", ") : "";
  }

  function renderBuiltinCats(cats) {
    els.builtinCatsList.innerHTML = cats
      .filter((c) => c.id !== "egyeni" && c.id !== "egyeni_ctrl")
      .map(
        (c) => `
        <div class="builtin-cat-box">
          <strong>${escapeHtml(c.name)}</strong>
          <div class="muted">${escapeHtml(c.description)}</div>
        </div>
      `
      )
      .join("");
  }

  function renderDraftKeywords() {
    if (!state.draftKeywords.length) {
      els.customKwTags.innerHTML = `<span class="small muted">Nincs megadva egyéni kulcsszó.</span>`;
      return;
    }
    els.customKwTags.innerHTML = "";
    state.draftKeywords.forEach((kw, idx) => {
      const tag = document.createElement("span");
      tag.className = "kw-tag";
      tag.innerHTML = `<span>${escapeHtml(kw)}</span><button type="button" title="Eltávolítás">✕</button>`;
      tag.querySelector("button").addEventListener("click", () => {
        state.draftKeywords.splice(idx, 1);
        renderDraftKeywords();
      });
      els.customKwTags.appendChild(tag);
    });
  }

  function commitPendingKeywordInput() {
    const raw = (els.newKwInput.value || "").trim();
    if (!raw) return false;
    let added = false;
    for (const part of raw.split(/[,;]+/)) {
      const kw = part.trim().replace(/\s+/g, " ");
      if (!kw) continue;
      if (!state.draftKeywords.some((k) => k.toLowerCase() === kw.toLowerCase())) {
        state.draftKeywords.push(kw);
        added = true;
      }
    }
    els.newKwInput.value = "";
    if (added) renderDraftKeywords();
    return added;
  }

  els.btnAddKw.addEventListener("click", () => {
    commitPendingKeywordInput();
    els.newKwInput.focus();
  });

  els.newKwInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commitPendingKeywordInput();
    }
  });

  function collectSettingsPayload(shouldRescan) {
    const payload = {
      module: state.module,
      custom_keywords: state.draftKeywords,
      auto_scan_interval_minutes: Number(els.autoScanSelect.value || 0),
      ...(els.retentionSelect ? { retention_days: Number(els.retentionSelect.value || 0) } : {}),
      rescan: shouldRescan,
    };
    if (isAdminUser && els.chkNotifyEnabled) {
      payload.notifications = {
        notify_enabled: Boolean(els.chkNotifyEnabled.checked),
        notify_on_scan: Boolean(els.chkNotifyOnScan.checked),
        notify_on_comments: Boolean(els.chkNotifyOnComments.checked),
        notify_min_relevance: Number(els.inpNotifyMinRel.value || 12),
        notify_max_emails_per_day: Number(els.inpNotifyMaxPerDay ? els.inpNotifyMaxPerDay.value || 0 : 0),
        notify_eu_enabled: els.chkNotifyEuEnabled ? Boolean(els.chkNotifyEuEnabled.checked) : true,
        notify_eu_mode: els.selNotifyEuMode ? els.selNotifyEuMode.value : "summary",
        notify_eu_min_relevance: Number(els.inpNotifyEuMinRel ? els.inpNotifyEuMinRel.value || 20 : 20),
        notify_eu_max_per_mail: Number(els.inpNotifyEuMax ? els.inpNotifyEuMax.value || 0 : 3),
        smtp_host: els.inpSmtpHost.value.trim(),
        smtp_port: Number(els.inpSmtpPort.value || 587),
        smtp_user: els.inpSmtpUser.value.trim(),
        smtp_from: els.inpSmtpFrom.value.trim(),
        notify_emails: els.inpNotifyEmails.value.trim(),
      };
      const wh = els.inpNotifyWebhook.value.trim();
      if (wh) payload.notifications.notify_webhook_url = wh;
      const sp = els.inpSmtpPass.value;
      if (sp) payload.notifications.smtp_pass = sp;
    }
    return payload;
  }

  if (els.btnCompactItems) {
    els.btnCompactItems.addEventListener("click", async () => {
      els.btnCompactItems.disabled = true;
      try {
        const res = await fetch("/api/maintenance/compact", { method: "POST" });
        if (res.status === 401) {
          window.location.href = "/login";
          return;
        }
        const data = await res.json();
        showToast(data.message || data.error || "Kész.");
        await fetchState();
      } finally {
        els.btnCompactItems.disabled = false;
      }
    });
  }

  els.btnSaveSettings.addEventListener("click", async () => {
    commitPendingKeywordInput();
    const prevKeywords = ((state.data && state.data.custom_keywords) || [])
      .map((k) => k.toLowerCase())
      .join("\u0001");
    const nextKeywords = state.draftKeywords.map((k) => k.toLowerCase()).join("\u0001");
    const keywordsChanged = prevKeywords !== nextKeywords;
    const shouldRescan = Boolean(
      keywordsChanged && els.chkRescanAfterKw && els.chkRescanAfterKw.checked
    );

    const res = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectSettingsPayload(shouldRescan)),
    });
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (res.ok) {
      const resData = await res.json();
      els.modalSettings.classList.add("hidden");
      await fetchState();
      if (resData.scan_started) {
        startScanPolling();
      }
      const reclass = resData.reclassified || {};
      if (state.draftKeywords.length) {
        const matched = reclass.custom_matched || 0;
        const suffix = resData.scan_started ? " Friss ellenőrzés is elindult a háttérben." : "";
        showToast(`Beállítások mentve — ${matched} tárolt találat egyezik.${suffix}`);
      } else {
        showToast("Beállítások mentve.");
      }
    } else {
      const err = await res.json();
      showToast(err.error || "Hiba a mentéskor.");
    }
  });

  if (els.btnTestNotification) {
    els.btnTestNotification.addEventListener("click", async () => {
      commitPendingKeywordInput();
      await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectSettingsPayload(false)),
      });
      const res = await fetch("/api/notifications/test", { method: "POST" });
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await res.json();
      showToast(data.message || data.error || "Teszt értesítés elküldve.");
      await fetchState();
    });
  }

  if (els.btnDigestNow) {
    els.btnDigestNow.addEventListener("click", async () => {
      commitPendingKeywordInput();
      await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectSettingsPayload(false)),
      });
      const res = await fetch("/api/notifications/digest-now", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 90 }),
      });
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await res.json();
      showToast(data.message || data.error || "Összefoglaló elküldve.");
      await fetchState();
    });
  }

  // Kijelentkezés, Jelszócsere & Csoportkezelés
  if (els.btnLogout) {
    els.btnLogout.addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST" });
      window.location.href = "/login";
    });
  }

  if (els.btnChangePassword && els.modalChangePassword) {
    els.btnChangePassword.addEventListener("click", () => {
      els.formChangePassword?.reset();
      els.modalChangePassword.classList.remove("hidden");
    });
  }

  if (els.formChangePassword) {
    els.formChangePassword.addEventListener("submit", async (e) => {
      e.preventDefault();
      const currentPassword = document.getElementById("cp-current").value;
      const newPassword = document.getElementById("cp-new").value;
      const confirmPassword = document.getElementById("cp-confirm").value;
      if (newPassword !== confirmPassword) {
        showToast("Az új jelszavak nem egyeznek.");
        return;
      }
      const res = await fetch("/api/auth/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await res.json();
      if (res.ok) {
        els.formChangePassword.reset();
        els.modalChangePassword.classList.add("hidden");
        showToast(data.message || "Jelszó sikeresen módosítva.");
      } else {
        showToast(data.error || "Nem sikerült módosítani a jelszót.");
      }
    });
  }

  async function renderUsersModal() {
    const res = await fetch("/api/users");
    if (!res.ok) return;
    const data = await res.json();
    els.usersManagerList.innerHTML = "";
    for (const u of data.users || []) {
      const mods = new Set(Array.isArray(u.allowed_modules) && u.allowed_modules.length ? u.allowed_modules : ["ado"]);
      const row = document.createElement("div");
      row.className = "src-mgr-row";
      row.innerHTML = `
        <div class="user-row-main">
          <div>
            <strong>${escapeHtml(u.display_name)}</strong>
            <span class="muted small">(@${escapeHtml(u.username)})</span>
            ${u.is_admin ? `<span class="badge badge-eu">Admin</span>` : ""}
            ${u.email ? `<span class="badge badge-mail" title="Értesítési e-mail">✉ ${escapeHtml(u.email)}</span>` : ""}
          </div>
          <div class="user-mail-edit">
            <input type="email" class="user-email-inp" placeholder="E-mail cím az értesítésekhez" value="${escapeHtml(u.email || "")}">
          </div>
        </div>
        <div class="item-actions">
          <label class="toggle-chip">
            <input type="checkbox" class="user-mod-cb" data-mod="ado" ${mods.has("ado") ? "checked" : ""}> Adó
          </label>
          <label class="toggle-chip">
            <input type="checkbox" class="user-mod-cb" data-mod="kontrolling" ${mods.has("kontrolling") ? "checked" : ""}> Kontrolling
          </label>
          <button type="button" class="btn btn-ghost btn-sm btn-save-email">Mentés</button>
          <button type="button" class="btn btn-ghost btn-sm btn-del-user">Törlés</button>
        </div>
      `;

      row.querySelector(".btn-save-email").addEventListener("click", async () => {
        const emailVal = row.querySelector(".user-email-inp").value.trim();
        const patchRes = await fetch(`/api/users/${u.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: emailVal }),
        });
        if (patchRes.ok) {
          showToast(emailVal ? `E-mail mentve (@${u.username}): ${emailVal}` : `E-mail törölve (@${u.username}).`);
          renderUsersModal();
        } else {
          const err = await patchRes.json();
          showToast(err.error || "Érvénytelen e-mail cím.");
        }
      });
      row.querySelectorAll(".user-mod-cb").forEach((cb) => {
        cb.addEventListener("change", async () => {
          const selected = Array.from(row.querySelectorAll(".user-mod-cb"))
            .filter((el) => el.checked)
            .map((el) => el.getAttribute("data-mod"));
          if (!selected.length) {
            cb.checked = true;
            showToast("Legalább egy modult engedélyezni kell.");
            return;
          }
          const patchRes = await fetch(`/api/users/${u.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ allowed_modules: selected }),
          });
          if (patchRes.ok) {
            showToast(`Jogosultság frissítve (@${u.username}).`);
            renderUsersModal();
          } else {
            const err = await patchRes.json();
            showToast(err.error || "Nem sikerült módosítani.");
            renderUsersModal();
          }
        });
      });
      row.querySelector(".btn-del-user").addEventListener("click", async () => {
        const delRes = await fetch(`/api/users/${u.id}`, { method: "DELETE" });
        if (delRes.ok) {
          showToast("Felhasználó törölve.");
          renderUsersModal();
        } else {
          const err = await delRes.json();
          showToast(err.error || "Nem törölhető.");
        }
      });
      els.usersManagerList.appendChild(row);
    }
  }

  if (els.btnUsers) {
    els.btnUsers.addEventListener("click", () => {
      renderUsersModal();
      els.modalUsers.classList.remove("hidden");
    });
  }

  if (els.formAddUser) {
    els.formAddUser.addEventListener("submit", async (e) => {
      e.preventDefault();
      const mods = [];
      if (document.getElementById("new-user-mod-ado")?.checked) mods.push("ado");
      if (document.getElementById("new-user-mod-kontrolling")?.checked) mods.push("kontrolling");
      if (!mods.length) {
        showToast("Legalább egy modult válassz ki az új felhasználónak.");
        return;
      }
      const payload = {
        username: document.getElementById("new-user-username").value.trim(),
        display_name: document.getElementById("new-user-display").value.trim(),
        password: document.getElementById("new-user-password").value,
        email: (document.getElementById("new-user-email")?.value || "").trim(),
        is_admin: document.getElementById("new-user-admin").checked,
        allowed_modules: mods,
      };
      const res = await fetch("/api/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        els.formAddUser.reset();
        const cbAdo = document.getElementById("new-user-mod-ado");
        if (cbAdo) cbAdo.checked = true;
        showToast("Csoporttag létrehozva.");
        renderUsersModal();
      } else {
        const err = await res.json();
        showToast(err.error || "Hiba történt.");
      }
    });
  }

  // Megjegyzések & Értesítések modal
  async function loadAndRenderCommentsModal() {
    const res = await fetch(`/api/comments/alerts?module=${encodeURIComponent(state.module)}`);
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (!res.ok) return;
    const alertsData = await res.json();
    renderCommentsAlert(alertsData, false);
    renderCommentsAlertsList(alertsData);
  }

  function renderCommentsAlertsList(alertsData) {
    if (!els.commentsAlertsList) return;
    const onlyUnread = Boolean(els.chkUnreadCommentsOnly && els.chkUnreadCommentsOnly.checked);
    const list = (alertsData && alertsData.comments ? alertsData.comments : []).filter(
      (c) => !onlyUnread || c.is_unread
    );
    if (!list.length) {
      els.commentsAlertsList.innerHTML = `<p class="muted small">${
        onlyUnread ? "Nincs olvasatlan megjegyzés." : "Még nem érkezett megjegyzés egyetlen találathoz sem."
      }</p>`;
      return;
    }
    els.commentsAlertsList.innerHTML = "";
    for (const c of list) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `comment-alert-row${c.is_unread ? " is-unread" : ""}`;
      btn.innerHTML = `
        <div class="comment-alert-meta">
          ${c.is_unread ? `<span class="badge badge-new">ÚJ</span>` : `<span class="badge badge-ref">Olvasott</span>`}
          <strong>${escapeHtml(c.author_name)}</strong>
          <span class="muted">${escapeHtml(c.created_at)}</span>
        </div>
        <div class="comment-alert-body">${escapeHtml(c.body)}</div>
        <div class="comment-alert-item">📄 ${escapeHtml(c.item_title)} ${c.source_name ? `(${escapeHtml(c.source_name)})` : ""}</div>
      `;
      btn.addEventListener("click", async () => {
        if (c.is_unread) {
          await fetch("/api/comments/alerts/read", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ comment_id: c.id, module: state.module }),
          });
        }
        els.modalComments.classList.add("hidden");
        state.focusItemKey = c.item_key;
        const alreadyVisible = Array.from(els.itemsList.children).some(
          (el) => el.dataset && el.dataset.itemKey === c.item_key
        );
        if (!alreadyVisible) {
          state.category = "";
          state.jurisdiction = "";
          state.source_id = "";
          state.days = "";
          state.search = "";
          state.only_new = false;
          state.only_unread = false;
          state.only_read = false;
          state.only_bills = false;
          state.only_bookmarked = false;
          state.only_effective_changes = false;
          if (els.filterSearch) els.filterSearch.value = "";
          if (els.filterJurisdiction) els.filterJurisdiction.value = "";
          if (els.filterSource) els.filterSource.value = "";
          if (els.filterDays) els.filterDays.value = "";
          if (els.filterOnlyNew) els.filterOnlyNew.checked = false;
          if (els.filterOnlyEffective) els.filterOnlyEffective.checked = false;
          if (els.filterOnlyUnread) els.filterOnlyUnread.checked = false;
          if (els.filterOnlyRead) els.filterOnlyRead.checked = false;
          if (els.filterOnlyBills) els.filterOnlyBills.checked = false;
          if (els.filterOnlyBookmarked) els.filterOnlyBookmarked.checked = false;
        }
        await fetchState();
      });
      els.commentsAlertsList.appendChild(btn);
    }
  }

  if (els.btnCommentsAlert) {
    els.btnCommentsAlert.addEventListener("click", async () => {
      if (state.commentAlerts && els.commentsAlertsList) {
        renderCommentsAlertsList(state.commentAlerts);
      }
      els.modalComments.classList.remove("hidden");
      await loadAndRenderCommentsModal();
    });
  }

  if (els.chkUnreadCommentsOnly) {
    els.chkUnreadCommentsOnly.addEventListener("change", () => {
      renderCommentsAlertsList(state.commentAlerts);
    });
  }

  if (els.btnMarkCommentsRead) {
    els.btnMarkCommentsRead.addEventListener("click", async () => {
      const res = await fetch("/api/comments/alerts/read", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ module: state.module }),
      });
      if (res.ok) {
        const data = await res.json();
        renderCommentsAlert(data, false);
        renderCommentsAlertsList(data);
        showToast("Minden megjegyzés olvasottnak jelölve.");
      }
    });
  }

  setInterval(async () => {
    try {
      const res = await fetch(`/api/comments/alerts?module=${encodeURIComponent(state.module)}`);
      if (!res.ok) return;
      const alertsData = await res.json();
      renderCommentsAlert(alertsData, true);
      if (els.modalComments && !els.modalComments.classList.contains("hidden")) {
        renderCommentsAlertsList(alertsData);
      }
    } catch (_) {}
  }, 25000);

  // Kilépés (csak lokális asztali módban)
  if (els.btnShutdown) {
    els.btnShutdown.addEventListener("click", async () => {
      if (!confirm("Biztosan leállítod az alkalmazást?")) return;
      try {
        await fetch("/api/shutdown", { method: "POST" });
      } catch (_) {}
      document.body.innerHTML = `
        <div style="max-width:560px;margin:80px auto;background:#fff;padding:30px;border-radius:14px;text-align:center;font-family:system-ui,sans-serif;border:1px solid #e2e8f0;">
          <h2>Alkalmazás leállítva</h2>
          <p style="color:#475569;">Ez a böngészőfül most bezárható.</p>
        </div>
      `;
    });
  }

  // Indulás
  fetchState();
})();
