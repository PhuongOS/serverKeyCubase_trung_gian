(() => {
  "use strict";

  const state = {
    csrf: "",
    username: "",
    activeTab: "overview",
    lpsConnected: false,
    lpsAdminEmail: "",
    regFormEnabled: true,
    importFile: null,
    licQuery: "",
    licFilter: "all",
    licPage: 1,
    licTotalPages: 1,
    selectedKeys: new Set(),
    drawerKey: null,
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
      throw new Error(data.message || `Lỗi HTTP ${resp.status}`);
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

  function proBadge(item) {
    if (item.pro_status === "PERPETUAL") return `<span class="badge badge-teal">Pro vĩnh viễn</span>`;
    if (item.pro_status === "ACTIVE") {
      const cls = item.pro_days_remaining <= 7 ? "badge-danger" : item.pro_days_remaining <= 30 ? "badge-amber" : "badge-teal";
      return `<span class="badge ${cls}">Còn ${item.pro_days_remaining} ngày</span>`;
    }
    if (item.pro_status === "EXPIRED") return `<span class="badge badge-danger">Pro hết hạn</span>`;
    return `<span class="badge">Cơ bản</span>`;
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
    licenses: "Quản lý Khách hàng & Key Cubase PR",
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
    const on = pol.enabled !== false;
    state.regFormEnabled = on;
    const banner = $("lps-reg-banner");
    banner.classList.toggle("is-off", !on);
    $("banner-reg-badge").textContent = on ? "ĐANG BẬT" : "ĐANG TẮT";
    $("banner-reg-badge").className = `badge ${on ? "badge-teal" : "badge-amber"}`;
    $("banner-reg-mode").textContent = pol.prompt_mode === "optional" ? "Chế độ: Tùy chọn" : "Chế độ: Bắt buộc";
    $("banner-reg-desc").textContent = on
      ? `Hiện có ${s.will_show_lps_form ?? 0} key sẽ nhận tín hiệu mở Form (Đã có TK LPS: ${s.has_lps_account ?? 0} · Miễn riêng: ${s.exempt_registration ?? 0} · Kiểm tra LPS trực tiếp: ${s.lps_live_checker_ready ? "Sẵn sàng" : "Chỉ SQLite"}).`
      : `App LiveVocal sẽ KHÔNG hiển thị Form đăng ký tài khoản LPS cho tất cả người dùng (đã có TK LPS: ${s.has_lps_account ?? 0}).`;
    const btn = $("btn-quick-toggle-reg");
    btn.textContent = on ? "Tắt Form đăng ký LPS" : "Bật Form đăng ký LPS";
    btn.className = `btn btn-sm ${on ? "btn-secondary" : "btn-primary"}`;
  }

  $("btn-quick-toggle-reg").addEventListener("click", async () => {
    const next = !state.regFormEnabled;
    const msg = next
      ? "BẬT yêu cầu App LiveVocal hiện Form đăng ký tài khoản LPS cho các key chưa có tài khoản LPS?"
      : "TẮT yêu cầu App LiveVocal hiện Form đăng ký tài khoản LPS cho toàn bộ khách hàng?";
    if (!confirm(msg)) return;
    try {
      await api("/lps-registration/toggle", { method: "POST", body: { enabled: next } });
      toast(next ? "Đã BẬT Form đăng ký tài khoản LPS trên App" : "Đã TẮT Form đăng ký tài khoản LPS trên App");
      await loadOverview();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  async function loadOverview() {
    const s = await api("/stats");
    $("server-time-chip").textContent = `${s.server_time} UTC+7`;
    updateLpsPill(s.lps_connected, s.lps_admin_email);
    renderRegBanner(s);

    const synced = (s.sync_counts.SYNCED || 0) + (s.sync_counts.DOWNGRADED || 0);
    const ready = s.sync_counts.READY_TO_SYNC || 0;
    const errors = (s.sync_counts.ERROR || 0) + (s.sync_counts.SYNCING || 0) + (s.sync_counts.DOWNGRADING || 0);

    const kpis = [
      { label: "Tổng key Cubase PR", val: s.total_keys, sub: `Kích hoạt: ${s.activated_keys} · Chưa KH: ${s.unactivated_keys}` },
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
      const otherText = Object.entries(r.other_product_breakdown || {}).map(([k, v]) => `${k}: ${v}`).join(", ") || "Không có";
      const warnsHtml = (r.warnings_sample || []).length
        ? `<div class="mt-2"><strong>Cảnh báo dữ liệu (${r.warning_count}):</strong><ul class="small muted">${r.warnings_sample.slice(0, 10).map((w) => `<li><code>${esc(w.key)}</code> (${esc(w.customer_name)}): ${esc(w.warnings.join("; "))}</li>`).join("")}</ul></div>`
        : "";
      $("import-preview-box").innerHTML = `
        <div class="kpi-grid">
          <div class="kpi-card"><div class="kpi-label">Tổng quét</div><div class="kpi-value">${r.total_scanned}</div></div>
          <div class="kpi-card"><div class="kpi-label">Cubase PR thêm mới</div><div class="kpi-value" style="color:var(--accent)">${r.new_count}</div></div>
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
  let searchTimer = null;
  $("lic-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.licQuery = $("lic-search").value.trim();
      state.licPage = 1;
      loadLicenses();
    }, 220);
  });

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
    $("btn-sync-selected").classList.toggle("hidden", state.selectedKeys.size === 0);
  }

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

  async function loadLicenses() {
    const params = new URLSearchParams({
      q: state.licQuery,
      filter: state.licFilter,
      page: String(state.licPage),
      page_size: "50",
    });
    const r = await api(`/licenses?${params}`);
    state.licTotalPages = r.pages;
    $("lic-pagination-info").textContent = `Hiển thị ${r.items.length} / ${r.total} key · Trang ${r.page}/${r.pages}`;
    $("btn-prev-page").disabled = r.page <= 1;
    $("btn-next-page").disabled = r.page >= r.pages;
    $("lic-check-all").checked = false;

    const srcLabel = { LEGACY_IMPORT: "Import", DIRECT_REGISTER: "Đăng ký mới", ADMIN_CREATED: "Admin tạo" };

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
              : `<span class="mono small">${esc((it.expires_at || "").slice(0, 10))}</span>`;
            const checked = state.selectedKeys.has(it.license_key) ? "checked" : "";
            return `
          <tr class="clickable" data-key="${esc(it.license_key)}">
            <td onclick="event.stopPropagation()"><input type="checkbox" class="lic-row-check" value="${esc(it.license_key)}" ${checked} /></td>
            <td>
              <div class="mono"><strong>${esc(it.license_key)}</strong></div>
              <div class="small muted">${esc(srcLabel[it.source_type] || it.source_type)}${it.has_password ? " · Có MK" : ""}</div>
            </td>
            <td>
              <div>${esc(it.customer_name || "—")}</div>
              <div class="mono small ${it.email ? "" : "muted"}">${esc(it.email || "Chưa có email")}</div>
            </td>
            <td>${baseText}</td>
            <td>${proBadge(it)}</td>
            <td>${devBadge}</td>
            <td>${syncBadge(it.lps_sync_status)}</td>
            <td class="mono small muted">${esc((it.last_seen_at || it.updated_at || "").slice(0, 16))}</td>
          </tr>`;
          })
          .join("")
      : `<tr><td colspan="8" class="muted" style="text-align:center;padding:28px">Không tìm thấy bản ghi phù hợp.</td></tr>`;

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
      $("drawer-subtitle").textContent = `${it.customer_name || "Chưa có tên"} · ${it.email || "Chưa có email"}`;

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

      $("drawer-body").innerHTML = `
        <div class="detail-section">
          <div class="btn-row" style="justify-content:space-between">
            <div class="btn-row">
              ${proBadge(it)}
              ${syncBadge(it.lps_sync_status)}
              ${it.has_lps_account ? '<span class="badge badge-teal">Đã có TK LPS</span>' : '<span class="badge badge-amber">Chưa có TK LPS</span>'}
              ${it.skip_lps_registration ? '<span class="badge">Miễn Form LPS</span>' : ""}
              ${it.revoked ? '<span class="badge badge-danger">ĐÃ THU HỒI</span>' : ""}
            </div>
            <div class="btn-row">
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
          <div class="btn-row">
            <label class="checkbox-inline"><input type="checkbox" id="dr-is-pro" ${it.is_pro ? "checked" : ""} /> Bật Pro</label>
            <label class="checkbox-inline"><input type="checkbox" id="dr-pro-perp" ${it.is_pro_perpetual ? "checked" : ""} /> Pro vĩnh viễn</label>
            <label class="checkbox-inline"><input type="checkbox" id="dr-skip-reg" ${it.skip_lps_registration ? "checked" : ""} /> Miễn Form đăng ký LPS</label>
            <label class="checkbox-inline"><input type="checkbox" id="dr-revoked" ${it.revoked ? "checked" : ""} /> Thu hồi key</label>
          </div>
          <label class="field"><span>Ghi chú</span><input type="text" id="dr-notes" value="${esc(it.notes || "")}" /></label>
          <div class="btn-row">
            <button type="submit" class="btn btn-primary btn-sm">Lưu thay đổi</button>
            <button type="button" class="btn btn-danger btn-sm" id="dr-btn-reset-dev">Reset thiết bị (cho đổi máy)</button>
          </div>
        </form>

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
          skip_lps_registration: $("dr-skip-reg").checked,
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
  $("btn-open-create-key").addEventListener("click", () => $("modal-create-key").classList.remove("hidden"));
  $("btn-open-chg-pwd").addEventListener("click", () => $("modal-chg-pwd").classList.remove("hidden"));

  $("create-key-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const proDays = Number($("ck-pro-days").value || 0);
    const proPerp = $("ck-pro-perp").checked;
    try {
      const r = await api("/licenses", {
        method: "POST",
        body: {
          customer_name: $("ck-name").value.trim(),
          email: $("ck-email").value.trim(),
          password: $("ck-password").value,
          duration: $("ck-duration").value,
          is_pro: proPerp || proDays > 0,
          is_pro_perpetual: proPerp,
          pro_days: proDays,
          notes: $("ck-notes").value.trim(),
        },
      });
      $("modal-create-key").classList.add("hidden");
      $("create-key-form").reset();
      toast(`Đã tạo key ${r.item.license_key}`);
      await loadLicenses();
      openDrawer(r.item.license_key);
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
    $("set-reg-form-enabled").checked = rp.enabled !== false;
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
            enabled: $("set-reg-form-enabled").checked,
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
