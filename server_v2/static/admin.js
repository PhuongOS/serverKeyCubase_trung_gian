(() => {
  "use strict";

  const state = {
    csrf: "",
    username: "",
    activeTab: "overview",
    lpsConnected: false,
    lpsAdminEmail: "",
    regFormEnabled: true,
    regTargetScope: "ALL",
    createModalMode: "legacy_key_only",
    importFile: null,
    licQuery: "",
    licFilter: "all",
    licSoftware: "ALL",
    licPage: 1,
    licTotalPages: 1,
    selectedKeys: new Set(),
    cpPreviewKeys: new Set(),
    cpAvailable: 0,
    drawerKey: null,
    renewItem: null,
    lastLicMap: {},
  };

  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toast-root").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    const method = (opts.method || "GET").toUpperCase();
    if (method !== "GET" && state.csrf) {
      headers["X-CSRF-Token"] = state.csrf;
    }
    let body = opts.body;
    if (body && !(body instanceof FormData) && typeof body === "object") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const resp = await fetch(`/admin/api${path}`, {
      method,
      headers,
      body,
      credentials: "same-origin",
    });
    const data = await resp.json().catch(() => ({ ok: false, message: `HTTP ${resp.status}` }));
    if (resp.status === 401 && path !== "/login" && path !== "/me") {
      showLogin();
      throw new Error(data.message || "Phiên đăng nhập đã hết hạn");
    }
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.message || `Lỗi HTTP ${resp.status}`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function fmtBytes(n) {
    if (!n) return "0 B";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function syncBadge(status) {
    const map = {
      SYNCED: ["Đã đồng bộ", "badge-teal"],
      DOWNGRADED: ["Đã hạ Cơ bản", "badge-teal"],
      READY_TO_SYNC: ["Sẵn sàng đồng bộ", "badge-blue"],
      PENDING_EMAIL: ["Chờ bổ sung Email", "badge-amber"],
      SYNCING: ["Đang cấp dở", "badge-danger"],
      DOWNGRADING: ["Đang hạ cấp dở", "badge-danger"],
      EXPIRED_SKIP: ["Hết hạn (bỏ qua)", ""],
      ERROR: ["Lỗi đồng bộ", "badge-danger"],
    };
    const [label, cls] = map[status] || [status || "—", ""];
    return `<span class="badge ${cls}">${esc(label)}</span>`;
  }

  function productBadge(softwareType) {
    if (softwareType === "Studio One Pro") {
      return `<span class="badge badge-purple">Studio One Pro</span>`;
    }
    return `<span class="badge badge-blue">${esc(softwareType || "Cubase PR")}</span>`;
  }

  function proBadge(item) {
    if (item.pro_status === "PERPETUAL") return `<span class="badge badge-teal">Pro vĩnh viễn</span>`;
    if (item.pro_status === "ACTIVE") {
      const cls = item.pro_days_remaining <= 7 ? "badge-danger" : item.pro_days_remaining <= 30 ? "badge-amber" : "badge-teal";
      return `<span class="badge ${cls}">Còn ${item.pro_days_remaining} ngày</span>`;
    }
    if (item.pro_status === "EXPIRED") return `<span class="badge badge-danger">Pro hết hạn</span>`;
    return `<span class="badge">Cơ bản</span>`;
  }

  async function copyText(text, okMsg = "Đã sao chép vào clipboard") {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast(okMsg);
    }
  }

  function regRuleControl(it) {
    if (it.has_lps_account) {
      return `<span class="reg-toggle-btn is-done" title="Khách đã có tài khoản LPS">Đã có LPS</span>`;
    }
    const rule = it.lps_reg_rule || (it.skip_lps_registration ? "exempt" : it.require_lps_registration ? "require" : "default");
    if (rule === "exempt") {
      return `<button type="button" class="reg-toggle-btn is-exempt" data-reg-key="${esc(it.license_key)}" data-next-rule="default" title="Bấm để bỏ miễn trừ">Miễn trừ</button>`;
    }
    if (rule === "require") {
      const hint = it.will_show_lps_form ? "Đang chỉ định · Sẽ mở Form (Bấm để bỏ)" : "Đang chỉ định (Form đang TẮT — bấm để bỏ)";
      return `<button type="button" class="reg-toggle-btn is-require" data-reg-key="${esc(it.license_key)}" data-next-rule="default" title="${esc(hint)}">✓ Chỉ định${it.will_show_lps_form ? " · Mở Form" : ""}</button>`;
    }
    const hint = it.will_show_lps_form ? "Theo hệ thống (ALL → Sẽ mở Form). Bấm để gắn chỉ định riêng" : "Chưa chỉ định. Bấm để yêu cầu tài khoản này bổ sung Email";
    return `<button type="button" class="reg-toggle-btn" data-reg-key="${esc(it.license_key)}" data-next-rule="require" title="${esc(hint)}">${it.will_show_lps_form ? "Mặc định · Mở Form" : "+ Chỉ định"}</button>`;
  }

  function updateLpsPill(connected, email) {
    state.lpsConnected = !!connected;
    state.lpsAdminEmail = email || "";
    $("lps-dot").className = `status-dot ${connected ? "dot-green" : "dot-slate"}`;
    $("lps-pill-text").textContent = connected ? `LPS: ${email}` : "LPS: Chưa kết nối";
    $("lps-panel-badge").textContent = connected ? `Đã kết nối (${email})` : "Chưa đăng nhập";
    $("lps-panel-badge").className = `badge ${connected ? "badge-teal" : ""}`;
    $("btn-lps-logout").classList.toggle("hidden", !connected);
  }

  // ---------------- Auth ----------------
  function showLogin() {
    $("app-shell").classList.add("hidden");
    $("login-view").classList.remove("hidden");
  }
  function showApp() {
    $("login-view").classList.add("hidden");
    $("app-shell").classList.remove("hidden");
    $("admin-user-label").textContent = state.username;
  }

  async function boot() {
    try {
      const me = await fetch("/admin/api/me", { credentials: "same-origin" }).then((r) => r.json());
      if (me.authenticated) {
        state.csrf = me.csrf_token;
        state.username = me.username;
        $("server-time-chip").textContent = `${me.server_time} UTC+7`;
        updateLpsPill(me.lps_connected, me.lps_admin_email);
        showApp();
        await loadTab(state.activeTab);
        return;
      }
    } catch (_) {}
    showLogin();
  }

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("login-error").classList.add("hidden");
    try {
      const res = await api("/login", {
        method: "POST",
        body: {
          username: $("login-username").value.trim(),
          password: $("login-password").value,
        },
      });
      state.csrf = res.csrf_token;
      state.username = res.username;
      $("login-password").value = "";
      showApp();
      await loadTab("overview");
    } catch (err) {
      $("login-error").textContent = err.message;
      $("login-error").classList.remove("hidden");
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    try { await api("/logout", { method: "POST" }); } catch (_) {}
    state.csrf = "";
    updateLpsPill(false, "");
    showLogin();
  });

  // ---------------- Tabs ----------------
  const TAB_TITLES = {
    overview: "Tổng quan hệ thống",
    import: "Import Database JSON Backup",
    licenses: "Quản lý Khách hàng & Key Bản quyền",
    lps: "Đồng bộ LPS Center & Cấu hình",
    backups: "Sao lưu JSON hằng ngày & Nhật ký",
  };

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      switchTab(tab);
      $("sidebar").classList.remove("open");
    });
  });

  $("btn-toggle-sidebar").addEventListener("click", () => $("sidebar").classList.toggle("open"));
  $("btn-refresh-tab").addEventListener("click", () => loadTab(state.activeTab));

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tab}`));
    $("page-title").textContent = TAB_TITLES[tab] || tab;
    loadTab(tab);
  }

  async function loadTab(tab) {
    try {
      if (tab === "overview") await loadOverview();
      else if (tab === "import") await loadImportHistory();
      else if (tab === "licenses") await loadLicenses();
      else if (tab === "lps") await loadLpsTab();
      else if (tab === "backups") await loadBackupsAndAudit();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ---------------- TAB 1: Overview ----------------
  function renderRegBanner(s) {
    const pol = s.lps_registration_policy || {};
    const scope = pol.target_scope || (pol.enabled === false ? "OFF" : "ALL");
    const on = scope !== "OFF";
    state.regFormEnabled = on;
    state.regTargetScope = scope;

    const banner = $("lps-reg-banner");
    banner.classList.toggle("is-off", !on);

    const scopeLabel = {
      OFF: ["ĐANG TẮT TOÀN BỘ", "badge-amber"],
      SELECTED: [`CHỈ ĐỊNH TỪNG TK (${s.targeted_registration ?? 0})`, "badge-blue"],
      ALL: ["BẬT TOÀN BỘ", "badge-teal"],
    };
    const [bText, bCls] = scopeLabel[scope] || ["ĐANG BẬT", "badge-teal"];
    $("banner-reg-badge").textContent = bText;
    $("banner-reg-badge").className = `badge ${bCls}`;
    $("banner-reg-mode").textContent = pol.prompt_mode === "optional" ? "Chế độ: Tùy chọn" : "Chế độ: Bắt buộc";

    if (scope === "OFF") {
      $("banner-reg-desc").textContent = `App LiveVocal sẽ KHÔNG hiển thị Form bổ sung Email cho bất kỳ ai (Đã có TK LPS: ${s.has_lps_account ?? 0} · Đang gắn cờ sẵn: ${s.targeted_registration ?? 0}).`;
    } else if (scope === "SELECTED") {
      $("banner-reg-desc").textContent = `Chỉ ${s.will_show_lps_form ?? 0} tài khoản được chỉ định (và chưa có LPS) sẽ mở Form khi vào app. Tổng đang chỉ định: ${s.targeted_registration ?? 0} · Đã có TK LPS: ${s.has_lps_account ?? 0}.`;
    } else {
      $("banner-reg-desc").textContent = `Áp dụng cho toàn bộ ${s.will_show_lps_form ?? 0} key chưa có tài khoản LPS (Đã có TK LPS: ${s.has_lps_account ?? 0} · Miễn trừ: ${s.exempt_registration ?? 0} · Live check LPS: ${s.lps_live_checker_ready ? "Sẵn sàng" : "Chỉ SQLite"}).`;
    }

    $("scope-switcher").querySelectorAll(".seg-btn").forEach((b) => {
      const active = b.dataset.scope === scope;
      b.classList.toggle("active", active);
      b.classList.toggle("seg-off", active && scope === "OFF");
      b.classList.toggle("seg-selected", active && scope === "SELECTED");
    });
    $("btn-jump-targeted").classList.toggle("hidden", scope !== "SELECTED");
  }

  $("scope-switcher").addEventListener("click", async (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    const nextScope = btn.dataset.scope;
    if (nextScope === state.regTargetScope) return;
    const labels = {
      OFF: "TẮT Form bổ sung Email cho toàn bộ khách hàng?",
      SELECTED: "Chuyển sang chế độ CHỈ ĐỊNH TỪNG TÀI KHOẢN (chỉ các key được gắn cờ mới mở Form bổ sung Email)?",
      ALL: "BẬT Form bổ sung Email cho TOÀN BỘ khách hàng chưa có tài khoản LPS?",
    };
    if (!confirm(labels[nextScope] || "Đổi phạm vi?")) return;
    try {
      await api("/lps-registration/toggle", { method: "POST", body: { target_scope: nextScope } });
      toast(`Đã chuyển phạm vi Form LPS sang: ${nextScope}`);
      await loadOverview();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btn-jump-targeted").addEventListener("click", () => {
    state.licFilter = "targeted_reg";
    state.licPage = 1;
    $("lic-filter-bar").querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c.dataset.filter === "targeted_reg"));
    switchTab("licenses");
  });

  // ---------------- TAB: Legacy Quick Key Issue (No Email) ----------------
  const PRO_PRESET_DAYS = { "7 ngày": 7, "1 tháng": 30, "3 tháng": 90, "6 tháng": 180, "1 năm": 365 };

  function addDaysYmd(days) {
    const d = new Date();
    d.setDate(d.getDate() + Number(days || 0));
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function diffDaysFromToday(ymd) {
    if (!ymd) return 0;
    const parts = ymd.split("-").map(Number);
    if (parts.length !== 3) return 0;
    const target = new Date(parts[0], parts[1] - 1, parts[2]);
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return Math.round((target - today) / 86400000);
  }

  function bindKeyExpirySync(prefix) {
    const baseSel = $(`${prefix}-duration`);
    const baseWrap = $(`${prefix}-base-expires-wrap`);
    const baseDate = $(`${prefix}-base-expires`);
    const proSel = $(`${prefix}-pro-duration`);
    const proDaysWrap = $(`${prefix}-pro-days-wrap`);
    const proDaysInp = $(`${prefix}-pro-days`);
    const proDate = $(`${prefix}-pro-expires`);
    const proHint = $(`${prefix}-pro-expires-hint`);

    function syncBase() {
      const isCustom = baseSel.value === "Ngày cụ thể";
      baseWrap.classList.toggle("hidden", !isCustom);
      if (isCustom && !baseDate.value) baseDate.value = addDaysYmd(365);
    }

    function syncProFromSelect() {
      const val = proSel.value;
      proDaysWrap.classList.toggle("hidden", val !== "Tùy chỉnh");
      if (val === "Không có") {
        proDate.value = "";
        proDate.disabled = true;
        proHint.textContent = "Chưa bật gói Pro";
      } else if (val === "Vĩnh viễn") {
        proDate.value = "";
        proDate.disabled = true;
        proHint.textContent = "Pro vĩnh viễn (không hết hạn)";
      } else if (PRO_PRESET_DAYS[val]) {
        const d = PRO_PRESET_DAYS[val];
        proDate.disabled = false;
        proDate.value = addDaysYmd(d);
        proHint.textContent = `Hết hạn dự kiến: ${proDate.value} (${d} ngày) — có thể sửa trực tiếp`;
      } else if (val === "Tùy chỉnh") {
        const d = Math.max(1, Number(proDaysInp.value || 30));
        proDate.disabled = false;
        proDate.value = addDaysYmd(d);
        proHint.textContent = `Hết hạn dự kiến: ${proDate.value} (${d} ngày)`;
      } else if (val === "Ngày cụ thể") {
        proDate.disabled = false;
        if (!proDate.value) proDate.value = addDaysYmd(30);
        const rem = diffDaysFromToday(proDate.value);
        proHint.textContent = rem > 0 ? `Cố định đến ${proDate.value} (còn ${rem} ngày)` : "Chọn ngày ở tương lai";
      }
    }

    baseSel.addEventListener("change", syncBase);
    proSel.addEventListener("change", syncProFromSelect);
    proDaysInp.addEventListener("input", () => {
      if (proSel.value === "Tùy chỉnh") syncProFromSelect();
    });
    proDate.addEventListener("change", () => {
      if (!proDate.value) return;
      proSel.value = "Ngày cụ thể";
      proDaysWrap.classList.add("hidden");
      const rem = diffDaysFromToday(proDate.value);
      proHint.textContent = rem > 0 ? `Cố định đến ${proDate.value} (còn ${rem} ngày)` : "Ngày hết hạn phải lớn hơn hôm nay";
    });

    syncBase();
    syncProFromSelect();
    return { syncBase, syncProFromSelect };
  }

  const ckExpirySync = bindKeyExpirySync("ck");

  function buildCustomerMessage(item) {
    const sw = item.software_type || "Cubase PR";
    const appLabel = sw === "Studio One Pro" ? "Tool Studio One Pro" : "LPS LiveVocal (Cubase PR)";
    const proLine = item.is_pro
      ? `Gói Pro: ${item.pro_duration || "Có"} ${item.pro_expires_at && !item.is_pro_perpetual ? `(hạn ${item.pro_expires_at.slice(0, 10)})` : ""}`.trim()
      : `Gói: Bản nền ${sw}`;
    const lines = [
      item.customer_name ? `Xin chào ${item.customer_name},` : "Xin chào anh/chị,",
      `Gửi anh/chị mã bản quyền ${appLabel}:`,
      `Key: ${item.license_key}`,
      `Bản nền: ${item.duration || "Vĩnh viễn"} · ${proLine}`,
      "Anh/chị nhập mã này vào phần mềm để kích hoạt sử dụng nhé!",
    ];
    return lines.join("\n");
  }

  function renderCreatedKeysResult(items) {
    const box = $("ck-result-box");
    if (!items || !items.length) return;
    if (items.length === 1) {
      const it = items[0];
      const msg = buildCustomerMessage(it);
      box.innerHTML = `
        <div class="key-result-hero">
          <div class="small muted">Mã bản quyền ${esc(it.software_type || "Cubase PR")} vừa tạo (${esc(it.customer_name || "Chưa ghi tên")})</div>
          <div class="key-result-code mono mt-1">${esc(it.license_key)}</div>
          <div class="btn-row mt-2">
            ${productBadge(it.software_type)}
            <span class="badge">${esc(it.duration || "Vĩnh viễn")}</span>
            ${proBadge(it)}
            ${it.email ? `<span class="badge badge-teal">${esc(it.email)}</span>` : '<span class="badge badge-amber">Chưa Email · Chờ kích hoạt</span>'}
            ${it.require_lps_registration ? '<span class="badge badge-blue">Đã chỉ định bổ sung Email</span>' : ""}
          </div>
          <div class="btn-row mt-3">
            <button type="button" class="btn btn-primary btn-sm" id="ck-btn-copy-key">Copy Key</button>
            <button type="button" class="btn btn-secondary btn-sm" id="ck-btn-copy-msg">Copy tin nhắn gửi khách</button>
            <button type="button" class="btn btn-secondary btn-sm" id="ck-btn-open-detail">Xem chi tiết</button>
          </div>
        </div>
        <label class="field">
          <span>Mẫu tin nhắn gửi Zalo / Messenger</span>
          <textarea class="key-result-msg" id="ck-msg-text" readonly>${esc(msg)}</textarea>
        </label>
      `;
      $("ck-btn-copy-key").addEventListener("click", () => copyText(it.license_key, `Đã copy ${it.license_key}`));
      $("ck-btn-copy-msg").addEventListener("click", () => copyText($("ck-msg-text").value, "Đã copy tin nhắn gửi khách"));
      $("ck-btn-open-detail").addEventListener("click", () => {
        $("modal-create-key").classList.add("hidden");
        openDrawer(it.license_key);
      });
    } else {
      const allKeysText = items.map((x) => x.license_key).join("\n");
      const batchSw = items[0]?.software_type === "Studio One Pro" ? "sopr" : "cbpr";
      const csvRows = [
        ["license_key", "software_type", "customer_name", "duration", "pro_duration", "pro_expires_at", "require_lps_registration"].join(","),
        ...items.map((x) =>
          [x.license_key, x.software_type || "Cubase PR", x.customer_name || "", x.duration || "", x.pro_duration || "", x.pro_expires_at || "", x.require_lps_registration ? "1" : "0"]
            .map((v) => `"${String(v).replace(/"/g, '""')}"`)
            .join(",")
        ),
      ].join("\n");
      box.innerHTML = `
        <div class="btn-row mb-2" style="justify-content:space-between">
          <strong>Đã tạo thành công ${items.length} key mới (${esc(items[0]?.software_type || "Cubase PR")})</strong>
          <div class="btn-row">
            <button type="button" class="btn btn-primary btn-sm" id="ck-btn-copy-all">Copy tất cả (${items.length})</button>
            <button type="button" class="btn btn-secondary btn-sm" id="ck-btn-dl-csv">Tải CSV</button>
          </div>
        </div>
        <div class="key-batch-list mono">
          ${items.map((x, i) => `<div>${i + 1}. <strong>${esc(x.license_key)}</strong> ${x.customer_name ? `<span class="muted">(${esc(x.customer_name)})</span>` : ""}</div>`).join("")}
        </div>
      `;
      $("ck-btn-copy-all").addEventListener("click", () => copyText(allKeysText, `Đã copy ${items.length} key`));
      $("ck-btn-dl-csv").addEventListener("click", () => {
        const blob = new Blob(["\uFEFF" + csvRows], { type: "text/csv;charset=utf-8;" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${batchSw}_keys_${Date.now()}.csv`;
        a.click();
        URL.revokeObjectURL(url);
      });
    }
    $("create-key-form").classList.add("hidden");
    $("ck-result-view").classList.remove("hidden");
  }

  function showCreateKeyFormView() {
    $("ck-result-view").classList.add("hidden");
    $("create-key-form").classList.remove("hidden");
    $("create-key-form").reset();
    ckExpirySync.syncBase();
    ckExpirySync.syncProFromSelect();
  }

  function bindRegToggleButtons(containerSel, reloadFn) {
    document.querySelectorAll(`${containerSel} .reg-toggle-btn[data-reg-key]`).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.dataset.regKey;
        const nextRule = btn.dataset.nextRule;
        try {
          btn.disabled = true;
          await api(`/licenses/${encodeURIComponent(key)}`, { method: "PATCH", body: { lps_reg_rule: nextRule } });
          toast(nextRule === "require" ? `Đã chỉ định ${key} bổ sung Email` : `Đã bỏ chỉ định / đặt mặc định cho ${key}`);
          await reloadFn();
        } catch (err) {
          toast(err.message, "err");
          btn.disabled = false;
        }
      });
    });
  }

  async function loadOverview() {
    const s = await api("/stats");
    $("server-time-chip").textContent = `${s.server_time} UTC+7`;
    updateLpsPill(s.lps_connected, s.lps_admin_email);
    renderRegBanner(s);

    const synced = (s.sync_counts.SYNCED || 0) + (s.sync_counts.DOWNGRADED || 0);
    const ready = s.sync_counts.READY_TO_SYNC || 0;
    const errors = (s.sync_counts.ERROR || 0) + (s.sync_counts.SYNCING || 0) + (s.sync_counts.DOWNGRADING || 0);

    const swCounts = s.software_counts || {};
    const cbCount = swCounts["Cubase PR"] || 0;
    const s1Count = swCounts["Studio One Pro"] || 0;
    const kpis = [
      { label: "Tổng key bản quyền", val: s.total_keys, sub: `Cubase PR: ${cbCount} · Studio One: ${s1Count} · Đã KH: ${s.activated_keys}` },
      { label: "Đã có Email", val: s.has_email, sub: `Còn thiếu: ${s.missing_email} · Có MK LPS: ${s.has_password}` },
      { label: "Đã thu thập HWID LPS", val: s.has_lps_device, sub: `Đủ 8 trường hardwareInfo: ${s.has_lps_hwinfo}` },
      { label: "Sẵn sàng đồng bộ LPS", val: ready, sub: `Lỗi / kẹt cần kiểm tra: ${errors}` },
      { label: "Đã đồng bộ LPS", val: synced, sub: `Đăng ký mới trực tiếp: ${s.source_counts.DIRECT_REGISTER || 0}` },
      { label: "Gói Pro đang chạy", val: s.pro_counts.active_dated + s.pro_counts.perpetual, sub: `Vĩnh viễn: ${s.pro_counts.perpetual} · Sắp hết ≤30d: ${s.pro_counts.expiring_30d}` },
    ];
    $("overview-kpis").innerHTML = kpis
      .map((k) => `<div class="kpi-card"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value">${k.val}</div><div class="kpi-sub">${esc(k.sub)}</div></div>`)
      .join("");

    const pct = (a, b) => (b > 0 ? Math.round((a / b) * 100) : 0);
    $("overview-progress").innerHTML = [
      { label: "Tỷ lệ đã thu thập Email", n: s.has_email, d: s.total_keys, cls: "blue" },
      { label: "Tỷ lệ đã có Mã máy chuẩn LPS", n: s.has_lps_device, d: s.total_keys, cls: "amber" },
      { label: "Tỷ lệ đã đồng bộ lên LPS Center", n: synced, d: s.total_keys, cls: "" },
    ]
      .map(
        (p) => `
      <div class="prog-row">
        <div class="prog-head"><span>${esc(p.label)}</span><strong class="mono">${p.n} / ${p.d} (${pct(p.n, p.d)}%)</strong></div>
        <div class="prog-track"><div class="prog-fill ${p.cls}" style="width:${pct(p.n, p.d)}%"></div></div>
      </div>`
      )
      .join("");

    $("overview-pro-health").innerHTML = `
      <div class="kv-grid">
        <div class="kv-k">Pro còn hạn (có ngày)</div><div class="kv-v mono">${s.pro_counts.active_dated}</div>
        <div class="kv-k">Pro vĩnh viễn</div><div class="kv-v mono">${s.pro_counts.perpetual}</div>
        <div class="kv-k">Pro sắp hết ≤ 7 ngày</div><div class="kv-v mono">${s.pro_counts.expiring_7d}</div>
        <div class="kv-k">Pro đến hạn hạ Cơ bản</div><div class="kv-v mono">${s.pro_counts.due_downgrade}</div>
        <div class="kv-k">Pro đã hết hạn</div><div class="kv-v mono">${s.pro_counts.expired}</div>
        <div class="kv-k">Bản Backup gần nhất</div><div class="kv-v mono">${s.last_backup ? `${esc(s.last_backup.filename)} (${esc(s.last_backup.modified_at)})` : "Chưa có"}</div>
        <div class="kv-k">Lần Import gần nhất</div><div class="kv-v mono">${s.last_import ? `${esc(s.last_import.filename)} (+${s.last_import.inserted_count} key, ${esc(s.last_import.created_at)})` : "Chưa import"}</div>
      </div>
    `;
    const expBadge = $("exp-email-count-badge");
    if (expBadge) expBadge.textContent = `${s.has_email ?? 0} tài khoản có Email`;
    await loadMonthlyStats();
  }

  async function loadMonthlyStats() {
    const swSel = $("monthly-software-select");
    const yearSel = $("monthly-year-select");
    const srcSel = $("monthly-source-select");
    const evSel = $("monthly-event-select");
    const curSw = (swSel && swSel.value) || "ALL";
    const curYear = yearSel.value || "ALL";
    const curSrc = srcSel.value || "ALL";
    const curEv = (evSel && evSel.value) || "ALL";
    const r = await api(`/stats/monthly?year=${encodeURIComponent(curYear)}&source=${encodeURIComponent(curSrc)}&event_type=${encodeURIComponent(curEv)}&software_type=${encodeURIComponent(curSw)}`);

    // Cập nhật danh sách năm nếu thay đổi
    const years = r.available_years || [];
    const existingVals = Array.from(yearSel.options).map((o) => o.value);
    const desiredVals = ["ALL", ...years];
    if (JSON.stringify(existingVals) !== JSON.stringify(desiredVals)) {
      yearSel.innerHTML = `<option value="ALL">Tất cả các năm</option>` + years.map((y) => `<option value="${esc(y)}">Năm ${esc(y)}</option>`).join("");
      yearSel.value = desiredVals.includes(curYear) ? curYear : "ALL";
    }

    const months = r.months || [];
    const totals = r.totals || {};
    $("monthly-summary-sub").innerHTML = `Mua mới: <strong>${totals.total || 0}</strong> key · Gia hạn / Nâng cấp Pro: <strong>${totals.renew_total || 0}</strong> lượt (+${totals.renewed_days || 0} ngày) · Tổng GD: <strong>${totals.total_transactions || 0}</strong> trong <strong>${months.length}</strong> tháng · Xuất 1 file Excel 5 sheet`;

    const top12 = months.slice(0, 12);
    const maxVal = Math.max(1, ...top12.map((m) => m.total_transactions || m.total));
    $("monthly-bars").innerHTML = top12.length
      ? top12
          .map(
            (m) => {
              const barVal = m.total_transactions || m.total;
              const rn = m.renew_total || 0;
              return `
        <div class="mbar-row">
          <span class="mono"><strong>${esc(m.month)}</strong></span>
          <div class="mbar-track"><div class="mbar-fill" style="width:${Math.round((barVal / maxVal) * 100)}%"></div></div>
          <span class="mono small" style="text-align:right"><strong>${m.total}</strong> mới${rn ? ` · <strong>+${rn}</strong> gia hạn Pro` : ""}</span>
        </div>`;
            }
          )
          .join("")
      : `<div class="muted small">Chưa có dữ liệu giao dịch nào theo bộ lọc này.</div>`;

    $("monthly-table-body").innerHTML = months.length
      ? months
          .map(
            (m) => `
        <tr>
          <td class="mono"><strong>${esc(m.month)}</strong></td>
          <td class="num mono"><strong>${m.total}</strong></td>
          <td class="num mono">${m.legacy_issued}</td>
          <td class="num mono">${m.admin_created}</td>
          <td class="num mono">${m.direct_register}</td>
          <td class="num mono">${m.legacy_import}</td>
          <td class="num mono"><strong>${m.renew_total || 0}</strong></td>
          <td class="num mono">${m.total_transactions || m.total}</td>
          <td class="num mono">${m.with_pro}</td>
          <td class="num mono">${m.activated}</td>
          <td class="num mono">${m.has_email}</td>
          <td>
            <a class="btn btn-secondary btn-xs" href="/admin/api/reports/monthly-keys.xlsx?month=${encodeURIComponent(m.month)}&source=${encodeURIComponent(curSrc)}&event_type=${encodeURIComponent(curEv)}&software_type=${encodeURIComponent(curSw)}">Excel 5 sheet</a>
          </td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="12" class="muted" style="text-align:center;padding:20px">Không có dữ liệu theo bộ lọc đã chọn.</td></tr>`;
  }

  if ($("monthly-software-select")) {
    $("monthly-software-select").addEventListener("change", () => loadMonthlyStats().catch((e) => toast(e.message, "err")));
  }
  $("monthly-year-select").addEventListener("change", () => loadMonthlyStats().catch((e) => toast(e.message, "err")));
  $("monthly-source-select").addEventListener("change", () => loadMonthlyStats().catch((e) => toast(e.message, "err")));
  if ($("monthly-event-select")) {
    $("monthly-event-select").addEventListener("change", () => loadMonthlyStats().catch((e) => toast(e.message, "err")));
  }

  function triggerUnifiedExcelExport(opts = {}) {
    const sw = opts.software_type ?? ($("monthly-software-select")?.value || "ALL");
    const y = opts.year ?? ($("monthly-year-select")?.value || "ALL");
    const s = opts.source ?? ($("monthly-source-select")?.value || "ALL");
    const ev = opts.event_type ?? ($("monthly-event-select")?.value || "ALL");
    const qs = new URLSearchParams({ year: y, source: s, event_type: ev, software_type: sw });
    if (opts.month) qs.set("month", opts.month);
    window.location.href = `/admin/api/reports/monthly-keys.xlsx?${qs}`;
    toast("Đang tạo & tải file Excel tổng hợp (5 sheet)...");
  }

  $("btn-export-monthly-xlsx").addEventListener("click", () => triggerUnifiedExcelExport());
  if ($("btn-lic-export-all")) {
    $("btn-lic-export-all").addEventListener("click", () => triggerUnifiedExcelExport({ year: "ALL", source: "ALL", event_type: "ALL", software_type: state.licSoftware || "ALL" }));
  }

  // ---------------- TAB 2: Import JSON ----------------
  const dropzone = $("dropzone");
  const fileInput = $("import-file-input");

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer.files[0]) setImportFile(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files[0]) setImportFile(fileInput.files[0]);
  });

  function setImportFile(f) {
    state.importFile = f;
    $("import-file-label").textContent = `${f.name} · ${fmtBytes(f.size)}`;
    $("btn-import-preview").disabled = false;
    $("btn-import-execute").disabled = false;
    $("import-preview-box").classList.add("hidden");
  }

  function getImportMode() {
    const el = document.querySelector('input[name="import-mode"]:checked');
    return el ? el.value : "insert_only";
  }

  $("btn-import-preview").addEventListener("click", async () => {
    if (!state.importFile) return;
    const fd = new FormData();
    fd.append("file", state.importFile);
    fd.append("mode", getImportMode());
    try {
      $("btn-import-preview").disabled = true;
      const r = await api("/import/preview", { method: "POST", body: fd });
      const prodText = Object.entries(r.product_breakdown || {}).map(([k, v]) => `${k}: ${v}`).join(", ") || "Không có";
      const otherText = Object.entries(r.other_product_breakdown || {}).map(([k, v]) => `${k}: ${v}`).join(", ") || "Không có";
      const warnsHtml = (r.warnings_sample || []).length
        ? `<div class="mt-2"><strong>Cảnh báo dữ liệu (${r.warning_count}):</strong><ul class="small muted">${r.warnings_sample.slice(0, 10).map((w) => `<li><code>${esc(w.key)}</code> (${esc(w.customer_name)}): ${esc(w.warnings.join("; "))}</li>`).join("")}</ul></div>`
        : "";
      $("import-preview-box").innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card"><div class="kpi-label">Tổng quét</div><div class="kpi-value">${r.total_scanned}</div></div>
          <div class="kpi-card"><div class="kpi-label">Key hỗ trợ thêm mới</div><div class="kpi-value" style="color:var(--accent)">${r.new_count}</div><div class="kpi-sub">${esc(prodText)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Trùng (bỏ qua)</div><div class="kpi-value">${r.duplicate_in_db_count + r.duplicate_in_file_count}</div></div>
          <div class="kpi-card"><div class="kpi-label">Bỏ qua SP khác</div><div class="kpi-value">${r.other_product_skipped}</div><div class="kpi-sub">${esc(otherText)}</div></div>
        </div>
        <div class="small muted">Chế độ: <code>${esc(r.mode)}</code> · Lấp trường gốc còn thiếu: <strong>${r.backfill_count}</strong> · Pro còn hạn: <strong>${r.pro_summary.pro_active_dated || 0}</strong> · Pro vĩnh viễn: <strong>${r.pro_summary.pro_perpetual || 0}</strong></div>
        ${warnsHtml}
      `;
      $("import-preview-box").classList.remove("hidden");
      toast("Đã phân tích file JSON (chưa ghi vào DB)");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      $("btn-import-preview").disabled = false;
    }
  });

  $("btn-import-execute").addEventListener("click", async () => {
    if (!state.importFile) return;
    if (!confirm(`Xác nhận import file "${state.importFile.name}" với chế độ "${getImportMode()}"? Các bản ghi trùng sẽ không bị ghi đè dữ liệu đã có.`)) return;
    const fd = new FormData();
    fd.append("file", state.importFile);
    fd.append("mode", getImportMode());
    try {
      $("btn-import-execute").disabled = true;
      const r = await api("/import/execute", { method: "POST", body: fd });
      toast(`Import xong: thêm ${r.inserted_count} key, cập nhật thiếu ${r.updated_count}, bỏ qua trùng ${r.duplicate_skipped}`);
      await loadImportHistory();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      $("btn-import-execute").disabled = false;
    }
  });

  async function loadImportHistory() {
    const r = await api("/import/history");
    $("import-history-body").innerHTML = r.items.length
      ? r.items
          .map(
            (j) => `
        <tr>
          <td class="mono">${esc(j.created_at)}</td>
          <td class="mono">${esc(j.filename)}</td>
          <td><span class="badge">${esc(j.mode)}</span></td>
          <td class="num">${j.total_scanned}</td>
          <td class="num"><strong>${j.inserted_count}</strong></td>
          <td class="num">${j.duplicate_skipped}</td>
          <td class="num">${j.other_product_skipped}</td>
          <td class="num">${j.warning_count}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="8" class="muted" style="text-align:center;padding:24px">Chưa có lịch sử import nào.</td></tr>`;
  }

  // ---------------- TAB 3: Licenses ----------------
  function renderCpPoolStats(ps) {
    if (!ps) return;
    state.cpAvailable = ps.available_without_email ?? 0;
    const scope = ps.current_target_scope || state.regTargetScope || "ALL";
    $("cp-pool-summary").innerHTML =
      `Chưa có Email: <strong>${ps.total_without_email ?? 0}</strong> · ` +
      `Đã bật chỉ định: <strong>${ps.already_targeted_without_email ?? 0}</strong> · ` +
      `Còn lại chưa bật: <strong style="color:var(--accent)">${ps.available_without_email ?? 0}</strong> · ` +
      `Phạm vi hiện tại: <span class="badge ${scope === "SELECTED" ? "badge-blue" : scope === "ALL" ? "badge-teal" : "badge-amber"}">${esc(scope)}</span>`;
  }

  async function refreshCountPickerPool() {
    try {
      const s = await api("/stats");
      renderCpPoolStats({
        total_without_email: (s.missing_email_targeted || 0) + (s.missing_email_available || 0),
        already_targeted_without_email: s.missing_email_targeted || 0,
        available_without_email: s.missing_email_available || 0,
        current_target_scope: s.target_scope || "ALL",
      });
    } catch (err) {
      $("cp-pool-summary").textContent = err.message;
    }
  }

  function updateCpApplyBtn() {
    const n = state.cpPreviewKeys.size;
    $("cp-apply-count").textContent = String(n);
    $("btn-cp-apply").disabled = n === 0;
  }

  $("btn-toggle-count-picker").addEventListener("click", () => {
    const panel = $("count-picker-panel");
    const willOpen = panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !willOpen);
    if (willOpen) refreshCountPickerPool();
  });

  $("btn-close-count-picker").addEventListener("click", () => {
    $("count-picker-panel").classList.add("hidden");
  });

  document.querySelectorAll(".cp-preset").forEach((b) => {
    b.addEventListener("click", () => {
      $("cp-count").value = b.dataset.n;
    });
  });

  $("btn-cp-all-rem").addEventListener("click", () => {
    $("cp-count").value = String(Math.max(1, Math.min(1000, state.cpAvailable || 1)));
  });

  $("btn-cp-preview").addEventListener("click", async () => {
    const n = Math.max(1, Math.min(1000, Number($("cp-count").value || 0)));
    $("cp-count").value = String(n);
    const btn = $("btn-cp-preview");
    try {
      btn.disabled = true;
      const r = await api("/licenses/bulk-lps-registration", {
        method: "POST",
        body: {
          rule: "require",
          dry_run: true,
          filter: {
            only_without_email: true,
            only_not_targeted: $("cp-only-not-targeted").checked,
            only_activated: $("cp-only-activated").checked,
            only_pro: $("cp-only-pro").checked,
            software_type: $("cp-software")?.value || "ALL",
            source_type: $("cp-source").value,
            order_by: $("cp-order").value,
            limit: n,
          },
        },
      });
      renderCpPoolStats(r.pool_stats);
      state.cpPreviewKeys = new Set(r.keys || []);
      updateCpApplyBtn();

      const box = $("cp-preview-box");
      if (!r.matched_count) {
        box.innerHTML = `<div class="alert" style="background:var(--bg);border:1px solid var(--border)">Không còn tài khoản chưa có Email nào khớp điều kiện lọc này.</div>`;
        box.classList.remove("hidden");
        toast("Không có tài khoản nào khớp điều kiện", "err");
        return;
      }

      const rows = r.sample || [];
      const overflowNote = r.matched_count > rows.length
        ? `<div class="small muted mt-1">Đang hiển thị ${rows.length}/${r.matched_count} dòng đầu — bấm Áp dụng sẽ bật cho toàn bộ <strong>${state.cpPreviewKeys.size}</strong> tài khoản đã chọn.</div>`
        : "";

      box.innerHTML = `
        <div class="small mb-2">Tìm thấy <strong>${r.matched_count}</strong> tài khoản chưa có Email (yêu cầu N = <strong>${n}</strong>). Bạn có thể bỏ tick riêng tài khoản không muốn bật:</div>
        <div class="cp-preview-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:34px"><input type="checkbox" id="cp-check-all" checked /></th>
                <th>Key</th>
                <th>Khách hàng</th>
                <th>Gói Pro</th>
                <th>Kích hoạt</th>
                <th>Hoạt động cuối</th>
              </tr>
            </thead>
            <tbody>
              ${rows
                .map(
                  (x) => `
                <tr>
                  <td><input type="checkbox" class="cp-row-check" value="${esc(x.license_key)}" checked /></td>
                  <td class="mono small"><strong>${esc(x.license_key)}</strong></td>
                  <td class="small">${esc(x.customer_name || "—")}</td>
                  <td>${proBadge(x)}</td>
                  <td>${x.activated ? '<span class="badge badge-teal">Đã KH</span>' : '<span class="badge badge-amber">Chưa KH</span>'}</td>
                  <td class="mono small muted">${esc((x.last_seen_at || x.created_at || "—").slice(0, 16))}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
        ${overflowNote}
      `;
      box.classList.remove("hidden");

      const checkAll = $("cp-check-all");
      if (checkAll) {
        checkAll.addEventListener("change", () => {
          const on = checkAll.checked;
          if (on) state.cpPreviewKeys = new Set(r.keys || []);
          else state.cpPreviewKeys.clear();
          box.querySelectorAll(".cp-row-check").forEach((cb) => { cb.checked = on; });
          updateCpApplyBtn();
        });
      }
      box.querySelectorAll(".cp-row-check").forEach((cb) => {
        cb.addEventListener("change", () => {
          if (cb.checked) state.cpPreviewKeys.add(cb.value);
          else state.cpPreviewKeys.delete(cb.value);
          updateCpApplyBtn();
        });
      });
      toast(`Đã lọc ra ${r.matched_count} tài khoản chưa có Email`);
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-cp-apply").addEventListener("click", async () => {
    const keys = Array.from(state.cpPreviewKeys);
    if (!keys.length) return;
    const autoSel = $("cp-auto-selected").checked;
    const msg = autoSel
      ? `Bật chỉ định bổ sung Email cho ${keys.length} tài khoản đã chọn (và tự chuyển phạm vi sang SELECTED nếu cần)?`
      : `Bật chỉ định bổ sung Email cho ${keys.length} tài khoản đã chọn?`;
    if (!confirm(msg)) return;
    const btn = $("btn-cp-apply");
    try {
      btn.disabled = true;
      const r = await api("/licenses/bulk-lps-registration", {
        method: "POST",
        body: {
          keys,
          rule: "require",
          dry_run: false,
          auto_switch_to_selected: autoSel,
        },
      });
      renderCpPoolStats(r.pool_stats);
      state.cpPreviewKeys.clear();
      updateCpApplyBtn();
      $("cp-preview-box").innerHTML = `<div class="alert" style="background:#f0fdfa;border:1px solid #99f6e4;color:#0f766e">Đã bật chỉ định bổ sung Email thành công cho <strong>${r.updated_count}</strong> tài khoản${r.auto_switched_to_selected ? " · Đã tự động chuyển phạm vi sang <strong>SELECTED</strong>" : ""}. Còn lại <strong>${r.pool_stats?.available_without_email ?? 0}</strong> tài khoản chưa bật.</div>`;
      toast(`Đã bật chỉ định cho ${r.updated_count} tài khoản${r.auto_switched_to_selected ? " (Phạm vi → SELECTED)" : ""}`);
      await loadLicenses();
    } catch (err) {
      toast(err.message, "err");
      updateCpApplyBtn();
    }
  });

  let searchTimer = null;
  $("lic-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.licQuery = $("lic-search").value.trim();
      state.licPage = 1;
      loadLicenses();
    }, 220);
  });

  if ($("lic-software-filter")) {
    $("lic-software-filter").addEventListener("change", () => {
      state.licSoftware = $("lic-software-filter").value || "ALL";
      state.licPage = 1;
      loadLicenses();
    });
  }

  $("lic-filter-bar").addEventListener("click", (e) => {
    const btn = e.target.closest(".chip");
    if (!btn) return;
    state.licFilter = btn.dataset.filter;
    state.licPage = 1;
    $("lic-filter-bar").querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === btn));
    loadLicenses();
  });

  $("btn-prev-page").addEventListener("click", () => {
    if (state.licPage > 1) { state.licPage--; loadLicenses(); }
  });
  $("btn-next-page").addEventListener("click", () => {
    if (state.licPage < state.licTotalPages) { state.licPage++; loadLicenses(); }
  });

  function updateSelectedUi() {
    $("selected-count").textContent = state.selectedKeys.size;
    $("bulk-action-bar").classList.toggle("hidden", state.selectedKeys.size === 0);
  }

  async function applyBulkRuleToSelected(rule, label) {
    const keys = Array.from(state.selectedKeys);
    if (!keys.length) return;
    try {
      const r = await api("/licenses/bulk-lps-registration", {
        method: "POST",
        body: { keys, rule, dry_run: false },
      });
      toast(`Đã ${label} cho ${r.updated_count} tài khoản`);
      state.selectedKeys.clear();
      updateSelectedUi();
      await loadLicenses();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("btn-bulk-require").addEventListener("click", () => applyBulkRuleToSelected("require", "chỉ định bổ sung Email"));
  $("btn-bulk-default").addEventListener("click", () => applyBulkRuleToSelected("default", "bỏ chỉ định"));
  $("btn-bulk-exempt").addEventListener("click", () => applyBulkRuleToSelected("exempt", "miễn trừ mở Form"));

  $("lic-check-all").addEventListener("change", (e) => {
    const checked = e.target.checked;
    document.querySelectorAll(".lic-row-check").forEach((cb) => {
      cb.checked = checked;
      if (checked) state.selectedKeys.add(cb.value);
      else state.selectedKeys.delete(cb.value);
    });
    updateSelectedUi();
  });

  $("btn-sync-selected").addEventListener("click", async () => {
    const keys = Array.from(state.selectedKeys);
    if (!keys.length) return;
    switchTab("lps");
    await runLpsSync(keys, true);
  });

  async function deleteSingleKey(key, customerName = "") {
    const who = customerName ? ` (${customerName})` : "";
    if (!confirm(`Xóa vĩnh viễn key ${key}${who} khỏi hệ thống?\nLịch sử giao dịch & Audit Log vẫn được giữ để đối chiếu báo cáo.`)) return false;
    try {
      await api(`/licenses/${encodeURIComponent(key)}`, { method: "DELETE" });
      toast(`Đã xóa key ${key}`);
      state.selectedKeys.delete(key);
      updateSelectedUi();
      if (state.drawerKey === key) closeDrawer();
      if (state.activeTab === "licenses") await loadLicenses();
      if (state.activeTab === "overview") await loadOverview();
      return true;
    } catch (err) {
      if (err.status === 409 && err.data && err.data.requires_force) {
        if (!confirm(`CẢNH BÁO: ${err.message}\n\nBạn có chắc chắn muốn XÓA BẮT BUỘC key ${key} khỏi server cục bộ không?`)) {
          return false;
        }
        try {
          await api(`/licenses/${encodeURIComponent(key)}?force=1`, { method: "DELETE" });
          toast(`Đã xóa bắt buộc key ${key}`);
          state.selectedKeys.delete(key);
          updateSelectedUi();
          if (state.drawerKey === key) closeDrawer();
          if (state.activeTab === "licenses") await loadLicenses();
          if (state.activeTab === "overview") await loadOverview();
          return true;
        } catch (err2) {
          toast(err2.message, "err");
          return false;
        }
      }
      toast(err.message, "err");
      return false;
    }
  }

  if ($("btn-bulk-delete")) {
    $("btn-bulk-delete").addEventListener("click", async () => {
      const keys = Array.from(state.selectedKeys);
      if (!keys.length) return;
      if (!confirm(`Xóa ${keys.length} key đã chọn khỏi hệ thống?\n(Các key đã đồng bộ LPS sẽ được hỏi xác nhận riêng trước khi xóa.)`)) return;
      try {
        const res = await api("/licenses/bulk-delete", { method: "POST", body: { keys, force: false } });
        let totalDeleted = res.deleted_count || 0;
        if ((res.skipped_synced || []).length > 0) {
          const syncedList = res.skipped_synced;
          if (confirm(`Có ${syncedList.length} key đã đồng bộ lên LPS Center nên tạm bỏ qua (${syncedList.slice(0, 5).join(", ")}${syncedList.length > 5 ? "..." : ""}).\n\nBạn có muốn XÓA BẮT BUỘC luôn ${syncedList.length} key này khỏi server cục bộ không?`)) {
            const res2 = await api("/licenses/bulk-delete", { method: "POST", body: { keys: syncedList, force: true } });
            totalDeleted += res2.deleted_count || 0;
          }
        }
        toast(`Đã xóa ${totalDeleted} key`);
        state.selectedKeys.clear();
        updateSelectedUi();
        await loadLicenses();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  async function loadLicenses() {
    const params = new URLSearchParams({
      q: state.licQuery,
      filter: state.licFilter,
      software_type: state.licSoftware || "ALL",
      page: String(state.licPage),
      page_size: "50",
    });
    const r = await api(`/licenses?${params}`);
    state.licTotalPages = r.pages;
    $("lic-pagination-info").textContent = `Hiển thị ${r.items.length} / ${r.total} key · Trang ${r.page}/${r.pages}`;
    $("btn-prev-page").disabled = r.page <= 1;
    $("btn-next-page").disabled = r.page >= r.pages;
    $("lic-check-all").checked = false;

    const srcLabel = {
      LEGACY_IMPORT: "Import",
      LEGACY_ISSUED: "Cấp dạng cũ",
      DIRECT_REGISTER: "Đăng ký mới",
      ADMIN_CREATED: "Admin tạo",
    };

    state.lastLicMap = {};
    r.items.forEach((it) => { state.lastLicMap[it.license_key] = it; });

    $("lic-table-body").innerHTML = r.items.length
      ? r.items
          .map((it) => {
            const devBadge = it.has_lps_device
              ? `<span class="badge badge-teal">LPS HWID${it.has_lps_hwinfo ? " (8)" : ""}</span>`
              : it.has_legacy_device
              ? `<span class="badge">Mã máy cũ</span>`
              : `<span class="badge badge-amber">Chưa KH</span>`;
            const baseText = it.revoked
              ? `<span class="badge badge-danger">Đã thu hồi</span>`
              : it.is_base_perpetual
              ? `<span class="small">Vĩnh viễn</span>`
              : it.base_expired
              ? `<span class="badge badge-danger">Hết hạn</span>`
              : it.expires_at
              ? `<span class="mono small">${esc((it.expires_at || "").slice(0, 10))}</span>`
              : `<span class="small muted">${esc(it.duration || "Khi kích hoạt")}</span>`;
            const checked = state.selectedKeys.has(it.license_key) ? "checked" : "";
            return `
          <tr class="clickable" data-key="${esc(it.license_key)}">
            <td onclick="event.stopPropagation()"><input type="checkbox" class="lic-row-check" value="${esc(it.license_key)}" ${checked} /></td>
            <td>
              <div class="mono"><strong>${esc(it.license_key)}</strong></div>
              <div class="small muted mt-1">${productBadge(it.software_type)} ${esc(srcLabel[it.source_type] || it.source_type)}${it.has_password ? " · Có MK" : ""}</div>
            </td>
            <td>
              <div>${esc(it.customer_name || "—")}</div>
              <div class="mono small ${it.email ? "" : "muted"}">${esc(it.email || "Chưa có email")}</div>
            </td>
            <td>${baseText}</td>
            <td>${proBadge(it)}</td>
            <td>${devBadge}</td>
            <td onclick="event.stopPropagation()">${regRuleControl(it)}</td>
            <td>${syncBadge(it.lps_sync_status)}</td>
            <td class="mono small muted">${esc((it.last_seen_at || it.updated_at || "").slice(0, 16))}</td>
            <td onclick="event.stopPropagation()">
              <div class="btn-row" style="gap:4px;flex-wrap:nowrap">
                <button type="button" class="btn btn-secondary btn-xs btn-row-edit" data-key="${esc(it.license_key)}" title="Sửa chi tiết">Sửa</button>
                <button type="button" class="btn btn-primary btn-xs btn-row-renew" data-key="${esc(it.license_key)}" title="Gia hạn gói Pro">Gia hạn</button>
                <button type="button" class="btn btn-danger btn-xs btn-row-delete" data-key="${esc(it.license_key)}" data-name="${esc(it.customer_name || "")}" title="Xóa key">Xóa</button>
              </div>
            </td>
          </tr>`;
          })
          .join("")
      : `<tr><td colspan="10" class="muted" style="text-align:center;padding:28px">Không tìm thấy bản ghi phù hợp.</td></tr>`;

    bindRegToggleButtons("#lic-table-body", loadLicenses);

    document.querySelectorAll("#lic-table-body .btn-row-edit").forEach((b) => {
      b.addEventListener("click", () => openDrawer(b.dataset.key));
    });
    document.querySelectorAll("#lic-table-body .btn-row-renew").forEach((b) => {
      b.addEventListener("click", () => {
        const it = state.lastLicMap[b.dataset.key];
        if (it) openRenewModal(it);
      });
    });
    document.querySelectorAll("#lic-table-body .btn-row-delete").forEach((b) => {
      b.addEventListener("click", () => deleteSingleKey(b.dataset.key, b.dataset.name));
    });

    document.querySelectorAll(".lic-row-check").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) state.selectedKeys.add(cb.value);
        else state.selectedKeys.delete(cb.value);
        updateSelectedUi();
      });
    });

    document.querySelectorAll("#lic-table-body tr.clickable").forEach((tr) => {
      tr.addEventListener("click", () => openDrawer(tr.dataset.key));
    });
  }

  // ---------------- Detail Drawer ----------------
  function closeDrawer() {
    $("drawer-backdrop").classList.add("hidden");
    $("detail-drawer").classList.add("hidden");
    state.drawerKey = null;
  }
  $("btn-close-drawer").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);

  async function openDrawer(key) {
    state.drawerKey = key;
    $("drawer-key").textContent = key;
    $("drawer-subtitle").textContent = "Đang tải...";
    $("drawer-body").innerHTML = `<div class="muted">Đang tải chi tiết...</div>`;
    $("drawer-backdrop").classList.remove("hidden");
    $("detail-drawer").classList.remove("hidden");

    try {
      const r = await api(`/licenses/${encodeURIComponent(key)}`);
      const it = r.item;
      $("drawer-subtitle").textContent = `${it.software_type || "Cubase PR"} · ${it.customer_name || "Chưa có tên"} · ${it.email || "Chưa có email"}`;

      const hw8 = it.lps_hardware_info && typeof it.lps_hardware_info === "object"
        ? Object.entries(it.lps_hardware_info)
            .map(([k, v]) => `<div class="kv-k mono">${esc(k)}</div><div class="kv-v mono">${esc(v)}</div>`)
            .join("")
        : `<div class="muted small">Chưa thu thập 8 trường hardwareInfo chuẩn LPS (sẽ tự cập nhật khi khách mở app).</div>`;

      const auditsHtml = (r.audit_logs || []).length
        ? r.audit_logs
            .slice(0, 12)
            .map((a) => `<div class="small" style="padding:4px 0;border-bottom:1px solid var(--border)"><span class="mono muted">${esc(a.created_at)}</span> <strong>${esc(a.action)}</strong> (${esc(a.actor)}) <span class="mono muted">${esc(a.details ? JSON.stringify(a.details) : "")}</span></div>`)
            .join("")
        : `<div class="muted small">Chưa có nhật ký.</div>`;

      const txBadge = (ev) => {
        if (ev === "PRO_RENEWAL") return '<span class="badge badge-amber">Gia hạn Pro</span>';
        if (ev === "PRO_UPGRADE") return '<span class="badge badge-blue">Nâng cấp Pro</span>';
        return '<span class="badge badge-teal">Mua mới</span>';
      };
      const txsHtml = (r.transactions || []).length
        ? r.transactions
            .slice(0, 20)
            .map((tx) => {
              const expChange = tx.old_pro_expires_at || tx.new_pro_expires_at
                ? `<div class="mono small muted">${esc((tx.old_pro_expires_at || "—").slice(0, 10))} → ${esc((tx.new_pro_expires_at || "—").slice(0, 10))}${tx.days_added ? ` (+${tx.days_added}d)` : ""}</div>`
                : "";
              const amtTxt = tx.amount_vnd ? ` · <strong>${Number(tx.amount_vnd).toLocaleString("vi-VN")}₫</strong>` : "";
              return `<div class="small" style="padding:6px 0;border-bottom:1px solid var(--border)">
                <div><span class="mono muted">${esc(tx.created_at)}</span> ${txBadge(tx.event_type)} <strong>${esc(tx.package_label || "")}</strong>${amtTxt}</div>
                ${expChange}
                ${tx.note ? `<div class="muted small">${esc(tx.note)} (${esc(tx.actor || "admin")})</div>` : ""}
              </div>`;
            })
            .join("")
        : `<div class="muted small">Chưa có lịch sử giao dịch.</div>`;

      $("drawer-body").innerHTML = `
        <div class="detail-section">
          <div class="btn-row" style="justify-content:space-between">
            <div class="btn-row">
              ${productBadge(it.software_type)}
              ${proBadge(it)}
              ${syncBadge(it.lps_sync_status)}
              ${it.has_lps_account ? '<span class="badge badge-teal">Đã có TK LPS</span>' : '<span class="badge badge-amber">Chưa có TK LPS</span>'}
              ${it.will_show_lps_form ? '<span class="badge badge-blue">Sẽ mở Form LPS</span>' : '<span class="badge">Không mở Form</span>'}
              ${it.revoked ? '<span class="badge badge-danger">ĐÃ THU HỒI</span>' : ""}
            </div>
            <div class="btn-row">
              <button class="btn btn-primary btn-sm" id="dr-btn-renew-pro">⚡ Gia hạn Pro</button>
              ${it.email ? '<button class="btn btn-secondary btn-sm" id="dr-btn-check-lps">Kiểm tra TK LPS</button>' : ""}
              <button class="btn btn-secondary btn-sm" id="dr-btn-sync-dry">Thử đồng bộ LPS</button>
              <button class="btn btn-primary btn-sm" id="dr-btn-sync-real">Đồng bộ LPS</button>
            </div>
          </div>
          ${it.lps_sync_error ? `<div class="alert alert-danger mt-2">${esc(it.lps_sync_error)}</div>` : ""}
        </div>

        <form id="drawer-edit-form" class="detail-section form-stack">
          <h3>Thông tin khách hàng &amp; Mật khẩu chuẩn LPS</h3>
          <div class="two-col-tight">
            <label class="field"><span>Tên khách hàng</span><input type="text" id="dr-name" value="${esc(it.customer_name)}" /></label>
            <label class="field"><span>Email LPS</span><input type="email" id="dr-email" value="${esc(it.email || "")}" /></label>
          </div>
          <label class="checkbox-row"><input type="checkbox" id="dr-verified" ${it.email_verified ? "checked" : ""} /><span>Email đã xác minh OTP trên LPS</span></label>
          <div class="field">
            <span>Mật khẩu chuẩn LPS hiện tại</span>
            <div class="pwd-row">
              <input type="text" id="dr-pwd-display" class="mono" value="${it.has_password ? "••••••••••••" : "(Chưa có mật khẩu)"}" readonly />
              ${it.has_password ? `<button type="button" class="btn btn-secondary btn-sm" id="dr-btn-reveal">Hiện MK</button>` : ""}
            </div>
          </div>
          <label class="field">
            <span>Đặt / cập nhật mật khẩu chuẩn LPS mới (≥ 8 ký tự, để trống nếu giữ nguyên)</span>
            <input type="text" id="dr-new-pwd" placeholder="Tối thiểu 8 ký tự" />
          </label>
          <div class="two-col-tight">
            <label class="field"><span>Hạn bản nền (YYYY-MM-DD HH:MM:SS)</span><input type="text" id="dr-expires" class="mono" value="${esc(it.expires_at || "")}" /></label>
            <label class="field"><span>Hạn Pro (YYYY-MM-DD HH:MM:SS)</span><input type="text" id="dr-pro-expires" class="mono" value="${esc(it.pro_expires_at || "")}" /></label>
          </div>
          <div class="two-col-tight">
            <label class="field"><span>Cộng thêm ngày Pro (0 = không cộng)</span><input type="number" id="dr-pro-add" min="0" value="0" /></label>
            <label class="field">
              <span>Trạng thái đồng bộ</span>
              <select id="dr-sync-status">
                ${["PENDING_EMAIL", "READY_TO_SYNC", "SYNCED", "DOWNGRADED", "EXPIRED_SKIP", "ERROR"].map((st) => `<option value="${st}" ${it.lps_sync_status === st ? "selected" : ""}>${st}</option>`).join("")}
              </select>
            </label>
          </div>
          <label class="field">
            <span>Quy tắc yêu cầu bổ sung Email / Form LPS cho tài khoản này (Phạm vi hệ thống: <strong>${esc(it.target_scope || "ALL")}</strong>)</span>
            <select id="dr-reg-rule">
              <option value="default" ${it.lps_reg_rule === "default" ? "selected" : ""}>Mặc định (Đi theo phạm vi hệ thống)</option>
              <option value="require" ${it.lps_reg_rule === "require" ? "selected" : ""}>Chỉ định BẮT BUỘC bổ sung Email (Mở Form ở chế độ SELECTED &amp; ALL)</option>
              <option value="exempt" ${it.lps_reg_rule === "exempt" ? "selected" : ""}>Miễn trừ (Không bao giờ mở Form LPS)</option>
            </select>
          </label>
          <div class="btn-row">
            <label class="checkbox-inline"><input type="checkbox" id="dr-is-pro" ${it.is_pro ? "checked" : ""} /> Bật Pro</label>
            <label class="checkbox-inline"><input type="checkbox" id="dr-pro-perp" ${it.is_pro_perpetual ? "checked" : ""} /> Pro vĩnh viễn</label>
            <label class="checkbox-inline"><input type="checkbox" id="dr-revoked" ${it.revoked ? "checked" : ""} /> Thu hồi key</label>
          </div>
          <label class="field"><span>Ghi chú</span><input type="text" id="dr-notes" value="${esc(it.notes || "")}" /></label>
          <div class="btn-row">
            <button type="submit" class="btn btn-primary btn-sm">Lưu thay đổi</button>
            <button type="button" class="btn btn-secondary btn-sm" id="dr-btn-reset-dev">Reset thiết bị (cho đổi máy)</button>
            <button type="button" class="btn btn-danger btn-sm" id="dr-btn-delete-key">Xóa key này</button>
          </div>
        </form>

        <div class="detail-section">
          <h3>Lịch sử Mua mới &amp; Gia hạn Pro</h3>
          ${txsHtml}
        </div>

        <div class="detail-section">
          <h3>Định danh máy chuẩn LPS Center &amp; Máy cũ</h3>
          <div class="kv-grid">
            <div class="kv-k">LPS hwidHash</div><div class="kv-v mono">${esc(it.lps_hwid_hash || "—")}</div>
            <div class="kv-k">LPS fingerprint</div><div class="kv-v mono">${esc(it.lps_fingerprint || "—")}</div>
            <div class="kv-k">Thiết bị / OS</div><div class="kv-v mono">${esc([it.lps_device_name, it.lps_platform, it.lps_arch].filter(Boolean).join(" · ") || "—")}</div>
            <div class="kv-k">Motherboard UUID</div><div class="kv-v mono">${esc(it.lps_motherboard_uuid || "—")}</div>
            <div class="kv-k">Legacy machine_id</div><div class="kv-v mono">${esc(it.legacy_machine_id || "—")}</div>
            <div class="kv-k">Legacy hardware_id</div><div class="kv-v mono">${esc(it.legacy_hardware_id || "—")}</div>
            <div class="kv-k">App version / IP</div><div class="kv-v mono">${esc(it.last_app_version || "—")} · ${esc(it.last_ip || "—")}</div>
            <div class="kv-k">LPS User / License</div><div class="kv-v mono">${esc(it.lps_user_id || "—")} / ${esc(it.lps_license_id || "—")}</div>
            <div class="kv-k">Mốc hạ cấp Pro</div><div class="kv-v mono">${esc(it.pro_downgrade_at || "Không")}</div>
          </div>
          <h3 class="mt-4">8 trường hardwareInfo (Contract §XII.4)</h3>
          <div class="kv-grid">${hw8}</div>
        </div>

        <div class="detail-section">
          <h3>Nhật ký gần đây của key này</h3>
          ${auditsHtml}
        </div>
      `;

      const revealBtn = $("dr-btn-reveal");
      if (revealBtn) {
        revealBtn.addEventListener("click", async () => {
          try {
            const rv = await api(`/licenses/${encodeURIComponent(key)}/reveal-password`, { method: "POST" });
            $("dr-pwd-display").value = rv.password_plaintext || "(Trống)";
            revealBtn.disabled = true;
            toast("Đã hiện mật khẩu (đã ghi Audit Log)");
          } catch (err) {
            toast(err.message, "err");
          }
        });
      }

      const checkLpsBtn = $("dr-btn-check-lps");
      if (checkLpsBtn) {
        checkLpsBtn.addEventListener("click", async () => {
          try {
            checkLpsBtn.disabled = true;
            const res = await api(`/licenses/${encodeURIComponent(key)}/check-lps`, { method: "POST" });
            const lc = res.live_check || {};
            if (lc.found && lc.verified) toast("LPS xác nhận: ĐÃ có tài khoản & đã verify OTP");
            else if (lc.found) toast("LPS báo: Đã có tài khoản nhưng CHƯA xác minh OTP", "err");
            else toast("LPS báo: Chưa có tài khoản cho email này", "err");
            await openDrawer(key);
            if (state.activeTab === "licenses") loadLicenses();
          } catch (err) {
            toast(err.message, "err");
          } finally {
            checkLpsBtn.disabled = false;
          }
        });
      }

      $("drawer-edit-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const body = {
          customer_name: $("dr-name").value.trim(),
          email: $("dr-email").value.trim(),
          email_verified: $("dr-verified").checked,
          expires_at: $("dr-expires").value.trim(),
          pro_expires_at: $("dr-pro-expires").value.trim(),
          pro_add_days: Number($("dr-pro-add").value || 0),
          is_pro: $("dr-is-pro").checked,
          is_pro_perpetual: $("dr-pro-perp").checked,
          lps_reg_rule: $("dr-reg-rule").value,
          revoked: $("dr-revoked").checked,
          lps_sync_status: $("dr-sync-status").value,
          notes: $("dr-notes").value.trim(),
        };
        const newPwd = $("dr-new-pwd").value;
        if (newPwd) body.password = newPwd;
        try {
          await api(`/licenses/${encodeURIComponent(key)}`, { method: "PATCH", body });
          toast("Đã lưu cập nhật bản quyền");
          await openDrawer(key);
          if (state.activeTab === "licenses") loadLicenses();
        } catch (err) {
          toast(err.message, "err");
        }
      });

      $("dr-btn-reset-dev").addEventListener("click", async () => {
        if (!confirm(`Reset toàn bộ mã máy cũ & LPS HWID cho key ${key}? Khách sẽ kích hoạt lại được trên máy mới.`)) return;
        try {
          await api(`/licenses/${encodeURIComponent(key)}/reset-device`, { method: "POST" });
          toast("Đã reset thiết bị thành công");
          await openDrawer(key);
          if (state.activeTab === "licenses") loadLicenses();
        } catch (err) {
          toast(err.message, "err");
        }
      });

      $("dr-btn-renew-pro").addEventListener("click", () => openRenewModal(it));
      $("dr-btn-delete-key").addEventListener("click", () => deleteSingleKey(key, it.customer_name || ""));

      $("dr-btn-sync-dry").addEventListener("click", async () => {
        closeDrawer();
        switchTab("lps");
        await runLpsSync([key], true);
      });
      $("dr-btn-sync-real").addEventListener("click", async () => {
        if (!confirm(`Đồng bộ thật key ${key} lên LPS Center?`)) return;
        closeDrawer();
        switchTab("lps");
        await runLpsSync([key], false);
      });
    } catch (err) {
      $("drawer-body").innerHTML = `<div class="alert alert-danger">${esc(err.message)}</div>`;
    }
  }

  // ---------------- Create Key Modal ----------------
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.closeModal).classList.add("hidden"));
  });
  $("btn-open-create-key").addEventListener("click", () => {
    showCreateKeyFormView();
    $("modal-create-key").classList.remove("hidden");
  });
  $("btn-ck-create-another").addEventListener("click", () => showCreateKeyFormView());
  $("btn-open-chg-pwd").addEventListener("click", () => $("modal-chg-pwd").classList.remove("hidden"));

  // ---------------- Renew Pro Modal ----------------
  const RP_PRESET_DAYS = {
    "7 ngày": 7,
    "1 tháng": 30,
    "3 tháng": 90,
    "6 tháng": 180,
    "1 năm": 365,
  };

  function fmtDateYmd(d) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function updateRenewModalUi() {
    const mode = $("rp-mode").value;
    $("rp-preset-wrap").classList.toggle("hidden", mode !== "preset");
    $("rp-days-wrap").classList.toggle("hidden", mode !== "add_days");
    $("rp-date-wrap").classList.toggle("hidden", mode !== "exact_date");

    const curPreset = $("rp-preset").value;
    document.querySelectorAll("#rp-preset-btns .rp-preset-btn").forEach((b) => {
      const active = mode === "preset" && b.dataset.preset === curPreset;
      b.classList.toggle("btn-primary", active);
      b.classList.toggle("btn-secondary", !active);
    });

    const it = state.renewItem;
    if (!it) return;
    const now = new Date();
    const calcFrom = $("rp-calc-from").value;
    let baseDt = new Date(now.getTime());
    let baseNote = "tính từ hôm nay";
    if (calcFrom === "auto" && it.is_pro_active && !it.is_pro_perpetual && it.pro_expires_at) {
      const parsed = new Date(String(it.pro_expires_at).replace(" ", "T"));
      if (!isNaN(parsed.getTime()) && parsed > now) {
        baseDt = parsed;
        baseNote = `cộng dồn từ hạn cũ ${String(it.pro_expires_at).slice(0, 10)}`;
      }
    }

    let previewHtml = "";
    if (mode === "preset") {
      if (curPreset === "Vĩnh viễn") {
        previewHtml = `Dự kiến sau gia hạn: <strong>Pro Vĩnh viễn</strong> (không hết hạn).`;
      } else {
        const dAdd = RP_PRESET_DAYS[curPreset] || 30;
        const target = new Date(baseDt.getTime() + dAdd * 86400000);
        const remDays = Math.max(1, Math.round((target.getTime() - now.getTime()) / 86400000));
        previewHtml = `Dự kiến hạn Pro mới: <strong class="mono">${fmtDateYmd(target)}</strong> (cộng <strong>+${dAdd} ngày</strong>, ${baseNote} · tổng còn khoảng <strong>${remDays} ngày</strong>).`;
      }
    } else if (mode === "add_days") {
      const dAdd = Math.max(1, Number($("rp-days").value || 0));
      const target = new Date(baseDt.getTime() + dAdd * 86400000);
      const remDays = Math.max(1, Math.round((target.getTime() - now.getTime()) / 86400000));
      previewHtml = `Dự kiến hạn Pro mới: <strong class="mono">${fmtDateYmd(target)}</strong> (cộng <strong>+${dAdd} ngày</strong>, ${baseNote} · tổng còn khoảng <strong>${remDays} ngày</strong>).`;
    } else if (mode === "exact_date") {
      const raw = $("rp-exact-date").value;
      if (!raw) {
        previewHtml = `Vui lòng chọn ngày hết hạn Pro mới.`;
      } else {
        const target = new Date(`${raw}T23:59:59`);
        const remDays = Math.round((target.getTime() - now.getTime()) / 86400000);
        previewHtml = remDays > 0
          ? `Dự kiến hạn Pro mới: <strong class="mono">${raw} 23:59:59</strong> (tổng còn khoảng <strong>${remDays} ngày</strong>).`
          : `<span style="color:#b91c1c">Ngày chọn phải lớn hơn hôm nay!</span>`;
      }
    }
    $("rp-preview").innerHTML = previewHtml;
  }

  function openRenewModal(it) {
    state.renewItem = it;
    const curExp = it.is_pro_perpetual
      ? "Pro Vĩnh viễn"
      : it.pro_expires_at
      ? `${it.pro_expires_at} (${it.is_pro_active ? `còn ${it.pro_days_remaining} ngày` : "đã hết hạn"})`
      : "Chưa có gói Pro";
    $("rp-current-info").innerHTML = `
      <div><strong>${esc(it.license_key)}</strong> · ${esc(it.customer_name || "Chưa có tên")} ${it.email ? `(${esc(it.email)})` : ""}</div>
      <div class="small mt-1">Trạng thái Pro hiện tại: <strong>${esc(curExp)}</strong></div>
    `;
    $("rp-mode").value = "preset";
    $("rp-preset").value = "1 năm";
    $("rp-calc-from").value = "auto";
    $("rp-days").value = "30";
    $("rp-amount").value = "0";
    $("rp-note").value = "";
    const defDate = new Date(Date.now() + 365 * 86400000);
    $("rp-exact-date").value = fmtDateYmd(defDate);
    updateRenewModalUi();
    $("modal-renew-pro").classList.remove("hidden");
  }

  document.querySelectorAll("#rp-preset-btns .rp-preset-btn").forEach((b) => {
    b.addEventListener("click", () => {
      $("rp-mode").value = "preset";
      $("rp-preset").value = b.dataset.preset;
      updateRenewModalUi();
    });
  });
  ["rp-mode", "rp-preset", "rp-calc-from", "rp-days", "rp-exact-date"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("change", updateRenewModalUi);
    if (el && (id === "rp-days" || id === "rp-exact-date")) el.addEventListener("input", updateRenewModalUi);
  });

  $("renew-pro-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const it = state.renewItem;
    if (!it) return;
    const mode = $("rp-mode").value;
    const body = {
      mode,
      calc_from: $("rp-calc-from").value,
      amount_vnd: Number($("rp-amount").value || 0),
      note: $("rp-note").value.trim(),
    };
    if (mode === "preset") body.preset = $("rp-preset").value;
    else if (mode === "add_days") body.days = Number($("rp-days").value || 0);
    else if (mode === "exact_date") body.exact_date = $("rp-exact-date").value;

    const btn = $("btn-rp-submit");
    try {
      btn.disabled = true;
      const res = await api(`/licenses/${encodeURIComponent(it.license_key)}/renew-pro`, { method: "POST", body });
      $("modal-renew-pro").classList.add("hidden");
      const newExp = res.item?.is_pro_perpetual ? "Vĩnh viễn" : (res.item?.pro_expires_at || "");
      toast(`Đã gia hạn Pro cho ${it.license_key} → ${newExp}`);
      if (state.drawerKey === it.license_key) await openDrawer(it.license_key);
      if (state.activeTab === "licenses") await loadLicenses();
      if (state.activeTab === "overview") await loadOverview();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("ck-mode-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.createModalMode = btn.dataset.mode;
    $("ck-mode-tabs").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    $("ck-email-fields").classList.toggle("hidden", state.createModalMode === "legacy_key_only");
  });

  $("create-key-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const baseDur = $("ck-duration").value;
    const proDur = $("ck-pro-duration").value;
    const proDays = proDur === "Tùy chỉnh" ? Number($("ck-pro-days").value || 0) : 0;
    const qty = Number($("ck-quantity").value || 1);
    const isLegacy = state.createModalMode === "legacy_key_only";
    const payload = {
      mode: isLegacy ? "legacy_key_only" : "standard",
      software_type: $("ck-software")?.value || "Cubase PR",
      customer_name: $("ck-name").value.trim(),
      email: isLegacy ? "" : $("ck-email").value.trim(),
      password: isLegacy ? "" : $("ck-password").value,
      duration: baseDur,
      pro_duration: proDur,
      pro_days: proDays,
      quantity: qty,
      require_lps_registration: $("ck-require-reg").checked,
      notes: $("ck-notes").value.trim(),
    };
    if (baseDur === "Ngày cụ thể") payload.expires_at = $("ck-base-expires").value.trim();
    if (proDur === "Ngày cụ thể") payload.pro_expires_at = $("ck-pro-expires").value.trim();
    try {
      const r = await api("/licenses", { method: "POST", body: payload });
      const items = r.items || [r.item];
      toast(items.length === 1 ? `Đã tạo key ${items[0].license_key}` : `Đã tạo ${items.length} key mới`);
      renderCreatedKeysResult(items);
      if (state.activeTab === "licenses") loadLicenses();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("chg-pwd-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/change-password", {
        method: "POST",
        body: { current_password: $("cp-current").value, new_password: $("cp-new").value },
      });
      $("modal-chg-pwd").classList.add("hidden");
      $("chg-pwd-form").reset();
      toast("Đã đổi mật khẩu quản trị");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ---------------- TAB 4: LPS Sync & Settings ----------------
  async function loadLpsTab() {
    const [st, cfg] = await Promise.all([api("/lps/status"), api("/settings")]);
    updateLpsPill(st.connected, st.admin_email);

    const rp = cfg.lps_registration_policy || {};
    const scope = rp.target_scope || (rp.enabled === false ? "OFF" : "ALL");
    $("set-reg-target-scope").value = scope;
    $("set-reg-prompt-mode").value = rp.prompt_mode || "mandatory";
    $("set-reg-cache-min").value = rp.lps_check_cache_minutes ?? 10;
    $("set-reg-require-lps-verified").checked = rp.require_verified_on_lps !== false;
    $("set-reg-check-live").checked = rp.check_lps_live_on_verify !== false;
    $("set-reg-custom-msg").value = rp.custom_message || "";

    const m = cfg.lps_mapping || {};
    $("set-listing-id").value = m.listing_id || "";
    $("set-child-id").value = m.software_child_id || "";
    $("set-basic-tier").value = m.basic_tier_id || "";
    $("set-pro-tier").value = m.pro_tier_id || "";

    const ms1 = cfg.lps_mapping_s1 || {};
    if ($("set-s1-listing-id")) $("set-s1-listing-id").value = ms1.listing_id || "";
    if ($("set-s1-child-id")) $("set-s1-child-id").value = ms1.software_child_id || "";
    if ($("set-s1-basic-tier")) $("set-s1-basic-tier").value = ms1.basic_tier_id || "";
    if ($("set-s1-pro-tier")) $("set-s1-pro-tier").value = ms1.pro_tier_id || "";

    const reg = cfg.direct_register_policy || {};
    $("set-reg-duration").value = reg.default_base_duration || "Vĩnh viễn";
    $("set-reg-pro-days").value = reg.default_pro_trial_days ?? 0;
    $("set-reg-require-verified").checked = !!reg.require_lps_verified;

    const bkp = cfg.backup_policy || {};
    $("set-bkp-enabled").checked = bkp.daily_enabled !== false;
    $("set-bkp-hour").value = bkp.hour_vn ?? 3;
    $("set-bkp-retention").value = bkp.retention_days ?? 30;
    $("set-bkp-include-pwd").checked = !!bkp.include_passwords_in_daily;
  }

  $("lps-login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await api("/lps/login", {
        method: "POST",
        body: { email: $("lps-email").value.trim(), password: $("lps-password").value },
      });
      $("lps-password").value = "";
      updateLpsPill(r.connected, r.admin_email);
      toast(`Đã kết nối LPS Center (${r.admin_email})`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btn-lps-logout").addEventListener("click", async () => {
    await api("/lps/logout", { method: "POST" });
    updateLpsPill(false, "");
    toast("Đã ngắt phiên LPS Center");
  });

  async function runLpsSync(keys, dryRun) {
    try {
      const r = await api("/lps/sync", { method: "POST", body: { keys, dry_run: dryRun } });
      renderLpsResults(dryRun ? "Xem trước Đồng bộ LPS (Dry-Run)" : "Kết quả Đồng bộ thật lên LPS", r.counts, r.results);
      toast(dryRun ? `Dry-Run xong (${r.counts.will_sync} key sẽ cấp)` : `Đồng bộ xong: ${r.counts.synced} thành công, ${r.counts.errors} lỗi`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function runLpsDowngrade(dryRun) {
    try {
      const r = await api("/lps/downgrade", { method: "POST", body: { dry_run: dryRun } });
      renderLpsResults(
        dryRun ? "Xem trước Hạ cấp Pro hết hạn (Dry-Run)" : "Kết quả Hạ cấp Pro thật",
        r.counts,
        r.results.map((x) => ({
          key: x.key,
          email: x.email,
          tier: "PRO→BASIC",
          result: x.result,
          lps_license_id: x.new_license_id || x.old_license_id,
          message: x.message,
        }))
      );
      toast(dryRun ? `Có ${r.counts.due} key đến hạn hạ cấp` : `Đã hạ cấp ${r.counts.downgraded} key`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderLpsResults(title, counts, rows) {
    $("lps-result-panel").classList.remove("hidden");
    $("lps-result-title").textContent = title;
    $("lps-result-counts").textContent = Object.entries(counts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ");
    $("lps-result-body").innerHTML = rows.length
      ? rows
          .map(
            (x) => `
        <tr>
          <td class="mono">${esc(x.key)}</td>
          <td class="mono">${esc(x.email || "—")}</td>
          <td><span class="badge">${esc(x.tier || "—")}</span></td>
          <td><span class="badge ${x.result === "ERROR" ? "badge-danger" : x.result === "SYNCED" || x.result === "DOWNGRADED" ? "badge-teal" : "badge-blue"}">${esc(x.result)}</span></td>
          <td class="mono small">${esc(x.lps_license_id || "—")}</td>
          <td class="small">${esc(x.message)}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center;padding:20px">Không có key nào trong danh sách xử lý.</td></tr>`;
  }

  $("btn-lps-sync-dry").addEventListener("click", () => runLpsSync(null, true));
  $("btn-lps-sync-real").addEventListener("click", () => {
    if (confirm("Thực thi đồng bộ THẬT các key READY_TO_SYNC lên LPS Center?")) runLpsSync(null, false);
  });
  $("btn-lps-down-dry").addEventListener("click", () => runLpsDowngrade(true));
  $("btn-lps-down-real").addEventListener("click", () => {
    if (confirm("Thực thi hạ cấp THẬT các key Pro đã quá hạn về Gói Cơ bản trên LPS?")) runLpsDowngrade(false);
  });

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/settings", {
        method: "PUT",
        body: {
          lps_registration_policy: {
            target_scope: $("set-reg-target-scope").value,
            enabled: $("set-reg-target-scope").value !== "OFF",
            prompt_mode: $("set-reg-prompt-mode").value,
            lps_check_cache_minutes: Number($("set-reg-cache-min").value || 0),
            require_verified_on_lps: $("set-reg-require-lps-verified").checked,
            check_lps_live_on_verify: $("set-reg-check-live").checked,
            custom_message: $("set-reg-custom-msg").value.trim(),
          },
          lps_mapping: {
            listing_id: $("set-listing-id").value.trim(),
            software_child_id: $("set-child-id").value.trim(),
            basic_tier_id: $("set-basic-tier").value.trim(),
            pro_tier_id: $("set-pro-tier").value.trim(),
          },
          lps_mapping_s1: {
            listing_id: ($("set-s1-listing-id")?.value || "").trim(),
            software_child_id: ($("set-s1-child-id")?.value || "").trim(),
            basic_tier_id: ($("set-s1-basic-tier")?.value || "").trim(),
            pro_tier_id: ($("set-s1-pro-tier")?.value || "").trim(),
          },
          direct_register_policy: {
            default_base_duration: $("set-reg-duration").value,
            default_pro_trial_days: Number($("set-reg-pro-days").value || 0),
            require_lps_verified: $("set-reg-require-verified").checked,
          },
          backup_policy: {
            daily_enabled: $("set-bkp-enabled").checked,
            hour_vn: Number($("set-bkp-hour").value || 3),
            retention_days: Number($("set-bkp-retention").value || 30),
            include_passwords_in_daily: $("set-bkp-include-pwd").checked,
          },
        },
      });
      toast("Đã lưu cấu hình hệ thống");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  async function runBulkFilterRollout(dryRun) {
    const flt = {
      created_from: $("bulk-created-from").value.trim(),
      created_to: $("bulk-created-to").value.trim(),
      software_type: $("bulk-software")?.value || "ALL",
      source_type: $("bulk-source").value,
      order_by: $("bulk-order-by").value,
      limit: Number($("bulk-limit").value || 0),
      only_without_email: $("bulk-only-no-email").checked,
      only_not_targeted: $("bulk-only-not-targeted").checked,
      only_activated: $("bulk-only-activated").checked,
    };
    const rule = $("bulk-rule").value;
    const autoSel = $("bulk-auto-selected").checked;
    if (!dryRun && !confirm(`Áp dụng quy tắc "${rule}" cho nhóm tài khoản khớp điều kiện lọc này?`)) return;
    try {
      const r = await api("/licenses/bulk-lps-registration", {
        method: "POST",
        body: { filter: flt, rule, dry_run: dryRun, auto_switch_to_selected: autoSel },
      });
      const box = $("bulk-filter-result");
      const ps = r.pool_stats || {};
      const poolLine = `<div class="small muted mt-1">Nhóm chưa có Email: Tổng <strong>${ps.total_without_email ?? 0}</strong> · Đã bật: <strong>${ps.already_targeted_without_email ?? 0}</strong> · Còn lại chưa bật: <strong>${ps.available_without_email ?? 0}</strong> · Phạm vi: <code>${esc(ps.current_target_scope || "ALL")}</code></div>`;
      const sampleHtml = (r.sample || []).length
        ? `<div class="key-batch-list mono mt-2">${r.sample.map((x) => `<div><strong>${esc(x.license_key)}</strong> · ${esc(x.customer_name || "—")} · <span class="muted">${esc((x.last_seen_at || x.created_at || "").slice(0, 16))} (${esc(x.source_type)})</span></div>`).join("")}${r.matched_count > r.sample.length ? `<div class="muted">... và còn ${r.matched_count - r.sample.length} tài khoản nữa</div>` : ""}</div>`
        : `<div class="small muted mt-2">Không có tài khoản nào khớp bộ lọc.</div>`;
      box.innerHTML = `
        <div><strong>${dryRun ? "Xem trước (Dry-Run)" : "Đã áp dụng thành công"}:</strong> Khớp <strong>${r.matched_count}</strong> tài khoản${dryRun ? "" : ` · Đã cập nhật <strong>${r.updated_count}</strong>`}${r.auto_switched_to_selected ? " · Đã tự chuyển phạm vi sang <code>SELECTED</code>" : ""} (Quy tắc: <code>${esc(r.rule)}</code>).</div>
        ${poolLine}
        ${sampleHtml}
      `;
      box.classList.remove("hidden");
      toast(dryRun ? `Tìm thấy ${r.matched_count} tài khoản khớp điều kiện` : `Đã áp dụng "${rule}" cho ${r.updated_count} tài khoản`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("btn-bulk-filter-dry").addEventListener("click", () => runBulkFilterRollout(true));
  $("btn-bulk-filter-apply").addEventListener("click", () => runBulkFilterRollout(false));

  // ---------------- TAB 5: Backups & Audit ----------------
  async function loadBackupsAndAudit() {
    const [bkp, aud] = await Promise.all([
      api("/backups"),
      api(`/audit?action=${encodeURIComponent($("audit-action-filter").value)}&q=${encodeURIComponent($("audit-search").value.trim())}`),
    ]);
    $("backups-body").innerHTML = bkp.items.length
      ? bkp.items
          .map(
            (b) => `
        <tr>
          <td class="mono">${esc(b.filename)}</td>
          <td><span class="badge ${b.kind === "daily" ? "badge-teal" : "badge-blue"}">${b.kind === "daily" ? "Hằng ngày" : "Thủ công"}</span></td>
          <td class="num mono">${fmtBytes(b.size_bytes)}</td>
          <td class="mono">${esc(b.modified_at)}</td>
          <td><a class="btn btn-secondary btn-sm" href="/admin/api/backups/${encodeURIComponent(b.filename)}/download">Tải JSON</a></td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted" style="text-align:center;padding:20px">Chưa có bản sao lưu nào.</td></tr>`;

    $("audit-body").innerHTML = aud.items.length
      ? aud.items
          .map(
            (a) => `
        <tr>
          <td class="mono small">${esc(a.created_at)}</td>
          <td class="mono small">${esc(a.actor)}</td>
          <td><span class="badge">${esc(a.action)}</span></td>
          <td class="mono small">${esc(a.target_key || "—")}</td>
          <td class="mono small muted">${esc(a.ip_address || "—")}</td>
          <td class="mono small muted">${esc(a.details ? JSON.stringify(a.details) : "")}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted" style="text-align:center;padding:20px">Chưa có nhật ký.</td></tr>`;
  }

  $("btn-create-backup").addEventListener("click", async () => {
    const inc = $("bkp-manual-include-pwd").checked;
    if (inc && !confirm("Cảnh báo: File backup JSON sẽ chứa mật khẩu plaintext. Tiếp tục?")) return;
    try {
      const r = await api("/backups/create", { method: "POST", body: { include_passwords: inc } });
      toast(`Đã tạo backup ${r.backup.filename} (${r.backup.total_licenses} key)`);
      await loadBackupsAndAudit();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("audit-action-filter").addEventListener("change", () => loadBackupsAndAudit());
  let auditTimer = null;
  $("audit-search").addEventListener("input", () => {
    clearTimeout(auditTimer);
    auditTimer = setTimeout(() => loadBackupsAndAudit(), 250);
  });

  boot();
})();
