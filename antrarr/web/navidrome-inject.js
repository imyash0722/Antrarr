/* Antrarr — Self-contained Navidrome WebUI Injector (ListenBrainz Discover + Antra + FLAC-8 + XSPF) */
(() => {
  if (window.__ANTRARR_LOADED__) return;
  window.__ANTRARR_LOADED__ = true;

  const PREFIX = "/antrarr";
  let overlay = null;
  let activeTab = "discover";
  let activeFeed = "createdfor";
  let meData = null;
  let selectedLibraryId = "";
  let pollTimer = null;
  let lastJobs = [];

  function esc(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function authHeaders() {
    const token = localStorage.getItem("token") || "";
    const userId = localStorage.getItem("userId") || "";
    const h = { "Content-Type": "application/json" };
    if (token) h["X-ND-Authorization"] = `Bearer ${token}`;
    if (userId) h["X-ND-User-Id"] = userId;
    return h;
  }

  function isLoggedIn() {
    return Boolean(localStorage.getItem("token") && localStorage.getItem("userId"));
  }

  async function api(path, opts = {}) {
    const res = await fetch(`${PREFIX}${path}`, {
      ...opts,
      headers: { ...authHeaders(), ...(opts.headers || {}) },
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { raw: text };
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function injectStyles() {
    if (document.getElementById("antrarr-style")) return;
    const style = document.createElement("style");
    style.id = "antrarr-style";
    style.textContent = `
      .ar-fab{position:fixed;right:20px;bottom:92px;z-index:1300;background:#6c63ff;color:#fff;border:none;border-radius:999px;padding:10px 16px;font:600 13px/1 system-ui,-apple-system,sans-serif;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.35);display:flex;align-items:center;gap:8px}
      .ar-fab:hover{background:#5b52f5}
      .ar-nav-btn{display:flex;align-items:center;gap:14px;width:100%;padding:10px 16px;background:transparent;border:none;color:inherit;font:500 14px/1.4 system-ui,-apple-system,sans-serif;cursor:pointer;text-align:left;opacity:.88;transition:background .15s,opacity .15s}
      .ar-nav-btn:hover{background:rgba(128,128,128,.16);opacity:1}
      .ar-nav-dot{width:20px;height:20px;border-radius:6px;background:linear-gradient(135deg,#6c63ff,#00c2a8);display:inline-flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#fff;flex-shrink:0}
      .ar-backdrop{position:fixed;inset:0;z-index:1500;background:rgba(9,11,16,.72);backdrop-filter:blur(4px);display:flex;justify-content:flex-end}
      .ar-panel{width:min(920px,96vw);height:100%;background:#141720;color:#e8ecf4;display:flex;flex-direction:column;border-left:1px solid #282e40;font:14px/1.45 system-ui,-apple-system,sans-serif;box-shadow:-12px 0 40px rgba(0,0,0,.5)}
      .ar-head{padding:14px 18px;border-bottom:1px solid #282e40;display:flex;align-items:center;justify-content:space-between;gap:12px}
      .ar-brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:16px}
      .ar-badge{font-size:11px;padding:2px 8px;border-radius:999px;background:#23293a;color:#9fb0cf;border:1px solid #323b52}
      .ar-badge.ok{background:rgba(0,194,168,.15);color:#4be3cc;border-color:rgba(0,194,168,.35)}
      .ar-badge.warn{background:rgba(255,180,67,.14);color:#ffc466;border-color:rgba(255,180,67,.35)}
      .ar-badge.err{background:rgba(244,91,105,.15);color:#ff8691;border-color:rgba(244,91,105,.35)}
      .ar-tabs{display:flex;gap:4px;padding:8px 14px;border-bottom:1px solid #282e40;overflow-x:auto;background:#10131b}
      .ar-tab{background:transparent;color:#9ba7be;border:1px solid transparent;border-radius:8px;padding:7px 12px;cursor:pointer;font-weight:600;font-size:13px;white-space:nowrap}
      .ar-tab.active{background:#212738;color:#fff;border-color:#353f59}
      .ar-body{flex:1;overflow:auto;padding:16px 18px}
      .ar-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
      .ar-input,.ar-select{background:#0d1017;color:#e8ecf4;border:1px solid #313a52;border-radius:8px;padding:8px 10px;font:inherit;outline:none}
      .ar-input:focus,.ar-select:focus{border-color:#6c63ff}
      .ar-btn{background:#6c63ff;color:#fff;border:none;border-radius:8px;padding:7px 12px;cursor:pointer;font:600 12px/1.2 system-ui,-apple-system,sans-serif;white-space:nowrap}
      .ar-btn:hover{background:#5b52f5}
      .ar-btn.sec{background:#23293a;color:#dce4f5;border:1px solid #353f59}
      .ar-btn.sec:hover{background:#2c3347}
      .ar-btn.ok{background:#128c7e}
      .ar-btn.danger{background:#a63240}
      .ar-btn:disabled{opacity:.55;cursor:not-allowed}
      .ar-card{background:#1a1e2b;border:1px solid #282e40;border-radius:12px;padding:12px 14px;margin-bottom:12px}
      .ar-track{display:grid;grid-template-columns:44px 1fr auto;gap:12px;align-items:center;padding:8px 0;border-bottom:1px solid #232838}
      .ar-track:last-child{border-bottom:none}
      .ar-cover{width:44px;height:44px;border-radius:6px;object-fit:cover;background:#23293a}
      .ar-title{font-weight:600;color:#f1f5fc;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .ar-sub{font-size:12px;color:#93a1bc;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .ar-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-bottom:14px}
      .ar-stat{background:#1a1e2b;border:1px solid #282e40;border-radius:10px;padding:12px}
      .ar-stat-k{font-size:11px;color:#93a1bc;text-transform:uppercase;letter-spacing:.04em}
      .ar-stat-v{font-size:20px;font-weight:700;margin-top:4px}
      .ar-empty{padding:28px;text-align:center;color:#93a1bc}
      .ar-msg{padding:10px 12px;border-radius:8px;background:#23293a;margin-bottom:12px;font-size:13px}
      .ar-msg.err{background:rgba(244,91,105,.15);color:#ff9ba4;border:1px solid rgba(244,91,105,.35)}
    `;
    document.head.appendChild(style);
  }

  function formatBytes(b) {
    const n = Number(b || 0);
    const abs = Math.abs(n);
    if (abs >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
    if (abs >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
    return `${Math.round(n / 1024)} KB`;
  }

  function formatDur(ms) {
    if (!ms) return "";
    const s = Math.round(ms / 1000);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  function librarySelectHtml() {
    const libs = (meData && meData.user && meData.user.libraries) || [];
    if (!libs.length) return "";
    if (!selectedLibraryId) selectedLibraryId = String(libs[0].id);
    if (libs.length === 1) {
      return `<span class="ar-badge">Library: ${esc(libs[0].name)}</span>`;
    }
    return `<select class="ar-select" id="ar-lib-select">${libs
      .map(
        (l) =>
          `<option value="${esc(l.id)}" ${String(l.id) === String(selectedLibraryId) ? "selected" : ""}>${esc(l.name)}</option>`
      )
      .join("")}</select>`;
  }

  function renderTrackAction(t, idx, scope) {
    if (t.in_library) {
      return `<button class="ar-btn ok" data-play-id="${esc(t.media_file_id || "")}">In Library ✓</button>`;
    }
    if (t.job_status && !["completed", "failed", "partial"].includes(t.job_status)) {
      return `<span class="ar-badge warn">${esc(t.job_stage || t.job_status)}</span>`;
    }
    if (t.job_status === "completed") {
      return `<span class="ar-badge ok">Downloaded</span>`;
    }
    const label = t.spotify_url ? "Download FLAC-8" : "Resolve & DL";
    return `<button class="ar-btn" data-dl-scope="${esc(scope)}" data-dl-idx="${idx}">${esc(label)}</button>`;
  }

  const isHandled = (t) => t.in_library || (t.job_status && !["failed", "partial"].includes(t.job_status));
  const queueSummary = (res) => {
    const skipped = res.skipped || [];
    const dupes = skipped.filter((s) => s.reason === "already_queued").length;
    const noLink = skipped.length - dupes;
    return [`Queued ${(res.queued || []).length}`, dupes ? `${dupes} already queued` : "", noLink ? `${noLink} without a link` : ""].filter(Boolean).join(" · ");
  };

  async function renderDiscover(bodyEl) {
    const lbUser = (meData && meData.listenbrainz_username) || "";
    bodyEl.innerHTML = `
      <div class="ar-row">
        <input class="ar-input" id="ar-lb-user" placeholder="ListenBrainz username" value="${esc(lbUser)}" style="min-width:190px">
        <input class="ar-input" id="ar-lb-token" type="password" placeholder="Optional LB token" style="min-width:160px">
        <button class="ar-btn sec" id="ar-lb-save">Save LB Profile</button>
        ${librarySelectHtml()}
        <input class="ar-input" id="ar-folder-in" list="ar-folder-list" placeholder="Save to folder (blank = default)" value="${esc(localStorage.getItem("antrarr-folder") || "")}" style="min-width:230px" />
        <datalist id="ar-folder-list"></datalist>
      </div>
      <div class="ar-row">
        ${[
          ["createdfor", "Weekly / Daily Jams"],
          ["recommendations", "CF Recommendations"],
          ["fresh", "Fresh Releases"],
          ["trending", "Trending Now"],
        ]
          .map(
            ([k, lbl]) =>
              `<button class="ar-btn ${activeFeed === k ? "" : "sec"}" data-feed="${k}">${lbl}</button>`
          )
          .join("")}
      </div>
      <div id="ar-disc-content"><div class="ar-empty">Loading ListenBrainz feed…</div></div>
    `;

    const libSel = bodyEl.querySelector("#ar-lib-select");
    if (libSel) {
      libSel.addEventListener("change", () => {
        selectedLibraryId = libSel.value;
        renderDiscover(bodyEl);
      });
    }

    const folderIn = bodyEl.querySelector("#ar-folder-in");
    folderIn.addEventListener("input", () => localStorage.setItem("antrarr-folder", folderIn.value));
    api(`/api/folders?library_id=${encodeURIComponent(selectedLibraryId)}`)
      .then((d) => { bodyEl.querySelector("#ar-folder-list").innerHTML = (d.folders || []).map((f) => `<option value="${esc(f)}"></option>`).join(""); })
      .catch(() => {}); // suggestions only; typing still works
    bodyEl.querySelector("#ar-lb-save").addEventListener("click", async () => {
      const username = bodyEl.querySelector("#ar-lb-user").value.trim();
      const token = bodyEl.querySelector("#ar-lb-token").value.trim();
      try {
        const res = await api("/api/me/listenbrainz", {
          method: "POST",
          body: JSON.stringify({ username, token }),
        });
        meData.listenbrainz_username = res.listenbrainz_username;
        renderDiscover(bodyEl);
      } catch (e) {
        bodyEl.querySelector("#ar-disc-content").innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
      }
    });

    bodyEl.querySelectorAll("[data-feed]").forEach((btn) =>
      btn.addEventListener("click", () => {
        activeFeed = btn.dataset.feed;
        renderDiscover(bodyEl);
      })
    );

    const content = bodyEl.querySelector("#ar-disc-content");
    try {
      const q = new URLSearchParams({ feed: activeFeed });
      if (selectedLibraryId) q.set("library_id", selectedLibraryId);
      const data = await api(`/api/discover?${q.toString()}`);

      if (data.needs_listenbrainz_username) {
        content.innerHTML = `<div class="ar-msg">Enter your ListenBrainz username (or token) above and click <b>Save LB Profile</b> — or browse <b>Trending Now</b> immediately!</div>`;
        return;
      }

      const trackStore = {};
      if (data.playlists && data.playlists.length) {
        content.innerHTML = data.playlists
          .map((pl, pIdx) => {
            const scope = `pl_${pIdx}`;
            trackStore[scope] = pl.tracks || [];
            const missingCount = (pl.tracks || []).filter((t) => !isHandled(t)).length;
            return `
              <div class="ar-card">
                <div class="ar-row" style="justify-content:space-between;margin-bottom:8px">
                  <div>
                    <div class="ar-title">${esc(pl.title)}</div>
                    <div class="ar-sub">${esc(pl.track_count)} tracks · ${esc(missingCount)} to download</div>
                  </div>
                  ${missingCount > 0 ? `<button class="ar-btn" data-dl-all="${scope}" data-pl-title="${esc(pl.title)}">Download All Missing (${missingCount})</button>` : `<span class="ar-badge ok">Nothing left to download</span>`}
                </div>
                ${(pl.tracks || [])
                  .map(
                    (t, idx) => `
                    <div class="ar-track">
                      ${t.cover_url ? `<img class="ar-cover" src="${esc(t.cover_url)}" loading="lazy" alt="">` : `<div class="ar-cover"></div>`}
                      <div style="min-width:0">
                        <div class="ar-title">${esc(t.title)}</div>
                        <div class="ar-sub">${esc(t.artist)}${t.album ? ` · ${esc(t.album)}` : ""}${t.duration_ms ? ` · ${formatDur(t.duration_ms)}` : ""}${t.spotify_url ? " · Spotify ✓" : ""}</div>
                      </div>
                      <div>${renderTrackAction(t, idx, scope)}</div>
                    </div>`
                  )
                  .join("")}
              </div>`;
          })
          .join("");
      } else if (data.tracks && data.tracks.length) {
        trackStore.main = data.tracks;
        content.innerHTML = `<div class="ar-card">${data.tracks
          .map(
            (t, idx) => `
              <div class="ar-track">
                ${t.cover_url ? `<img class="ar-cover" src="${esc(t.cover_url)}" loading="lazy" alt="">` : `<div class="ar-cover"></div>`}
                <div style="min-width:0">
                  <div class="ar-title">${esc(t.title)}</div>
                  <div class="ar-sub">${esc(t.artist)}${t.album ? ` · ${esc(t.album)}` : ""}${t.release_date ? ` · ${esc(t.release_date)}` : ""}${t.spotify_url ? " · Spotify ✓" : ""}</div>
                </div>
                <div>${renderTrackAction(t, idx, "main")}</div>
              </div>`
          )
          .join("")}</div>`;
      } else {
        content.innerHTML = `<div class="ar-empty">No suggestions returned for this feed yet.</div>`;
      }

      content.querySelectorAll("[data-dl-idx]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const scope = btn.dataset.dlScope;
          const idx = Number(btn.dataset.dlIdx);
          const tr = (trackStore[scope] || [])[idx];
          if (!tr) return;
          btn.disabled = true;
          btn.textContent = "Queueing…";
          try {
            await api("/api/discover/download", {
              method: "POST",
              body: JSON.stringify({
                ...tr,
                library_id: selectedLibraryId || undefined,
                folder: folderIn.value.trim() || "Discover",
                playlist_name: "ListenBrainz Discover",
              }),
            });
            btn.outerHTML = `<span class="ar-badge warn">queued</span>`;
            ensurePolling();
          } catch (e) {
            btn.disabled = false;
            btn.textContent = "Retry DL";
            alert(`Antrarr: ${e.message}`);
          }
        })
      );

      content.querySelectorAll("[data-dl-all]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const scope = btn.dataset.dlAll;
          const plTitle = btn.dataset.plTitle || "ListenBrainz Discover";
          const tracks = (trackStore[scope] || []).filter((t) => !isHandled(t));
          if (!tracks.length) return;
          btn.disabled = true;
          btn.textContent = `Queueing ${tracks.length}…`;
          try {
            const res = await api("/api/discover/download", {
              method: "POST",
              body: JSON.stringify({
                tracks,
                library_id: selectedLibraryId || undefined,
                folder: folderIn.value.trim() || plTitle.slice(0, 60),
                playlist_name: plTitle.slice(0, 60),
              }),
            });
            btn.textContent = queueSummary(res);
            ensurePolling();
          } catch (e) {
            btn.disabled = false;
            btn.textContent = "Download All Missing";
            alert(`Antrarr: ${e.message}`);
          }
        })
      );

      content.querySelectorAll("[data-play-id]").forEach((btn) =>
        btn.addEventListener("click", () => {
          window.location.hash = "#/song";
          closePanel();
        })
      );
    } catch (e) {
      content.innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
    }
  }

  async function renderQueue(bodyEl) {
    const quota = (meData && meData.antra_quota) || {};
    bodyEl.innerHTML = `
      <div class="ar-row">
        <input class="ar-input" id="ar-q-url" placeholder="Paste Spotify or Apple Music track / album / playlist URL" style="flex:1;min-width:240px">
        <input class="ar-input" id="ar-q-folder" placeholder="Folder (e.g. Discover)" value="Antra" style="width:140px">
        ${librarySelectHtml()}
        <button class="ar-btn" id="ar-q-add">Queue FLAC-8</button>
      </div>
      ${quota.tracks_limit ? `<div class="ar-row"><span class="ar-badge ok">Antra Quota: ${esc(quota.tracks_left)}/${esc(quota.tracks_limit)} tracks · Albums today: ${esc(quota.albums_today)}/${esc(quota.albums_limit)}</span></div>` : ""}
      <div id="ar-q-list"><div class="ar-empty">Loading queue…</div></div>
    `;
    const libSel = bodyEl.querySelector("#ar-lib-select");
    if (libSel) libSel.addEventListener("change", () => (selectedLibraryId = libSel.value));

    bodyEl.querySelector("#ar-q-add").addEventListener("click", async () => {
      const url = bodyEl.querySelector("#ar-q-url").value.trim();
      const folder = bodyEl.querySelector("#ar-q-folder").value.trim() || "Antra";
      if (!url) return;
      try {
        await api("/api/queue/add", {
          method: "POST",
          body: JSON.stringify({ url, folder, library_id: selectedLibraryId || undefined, playlist_name: folder }),
        });
        bodyEl.querySelector("#ar-q-url").value = "";
        ensurePolling();
        renderQueue(bodyEl);
      } catch (e) {
        alert(`Antrarr: ${e.message}`);
      }
    });

    try {
      const data = await api("/api/jobs");
      lastJobs = data.jobs || [];
      const listEl = bodyEl.querySelector("#ar-q-list");
      if (!lastJobs.length) {
        listEl.innerHTML = `<div class="ar-empty">Queue is empty.</div>`;
        return;
      }
      listEl.innerHTML = lastJobs
        .map((j) => {
          const badgeCls = j.status === "completed" ? "ok" : j.status === "failed" ? "err" : "warn";
          const bDone = (j.batches || []).reduce((a, b) => a + (b.done || 0), 0);
          const bTot = (j.batches || []).reduce((a, b) => a + (b.total || 0), 0) || j.total_tracks || 1;
          return `
            <div class="ar-card">
              <div class="ar-row" style="justify-content:space-between;margin-bottom:4px">
                <div style="min-width:0;flex:1">
                  <div class="ar-title">${esc(j.name || j.title)}</div>
                  <div class="ar-sub">${esc(j.artist || "")} · ${bDone}/${bTot} tracks · stage: ${esc(j.stage || j.status)}${j.current_track ? ` · ${esc(j.current_track)}` : ""}</div>
                  ${j.error ? `<div class="ar-sub" style="color:#ff8691">${esc(j.error)}</div>` : ""}
                </div>
                <div style="display:flex;gap:6px;align-items:center">
                  <span class="ar-badge ${badgeCls}">${esc(j.status)}</span>
                  ${j.status === "failed" || j.status === "partial" ? `<button class="ar-btn sec" data-retry="${esc(j.id)}">Retry</button>` : ""}
                  <button class="ar-btn danger" data-del="${esc(j.id)}">✕</button>
                </div>
              </div>
            </div>`;
        })
        .join("");

      listEl.querySelectorAll("[data-retry]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api(`/api/jobs/${encodeURIComponent(b.dataset.retry)}/retry`, { method: "POST" });
          ensurePolling();
          renderQueue(bodyEl);
        })
      );
      listEl.querySelectorAll("[data-del]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api(`/api/jobs/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" });
          renderQueue(bodyEl);
        })
      );
    } catch (e) {
      bodyEl.querySelector("#ar-q-list").innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
    }
  }

  async function renderFlac(bodyEl) {
    bodyEl.innerHTML = `<div class="ar-empty">Loading FLAC-8 Engine stats…</div>`;
    try {
      const st = await api("/api/flac/status");
      const s = st.summary || {};
      const isAdmin = Boolean(meData && meData.user && meData.user.is_admin);
      bodyEl.innerHTML = `
        <div class="ar-grid">
          <div class="ar-stat"><div class="ar-stat-k">Tracked FLAC-8 Files</div><div class="ar-stat-v">${esc(s.tracked_files || 0)}</div></div>
          <div class="ar-stat"><div class="ar-stat-k">Converted Non-FLAC</div><div class="ar-stat-v">${esc(s.converted_from_non_flac || 0)}</div></div>
          <div class="ar-stat"><div class="ar-stat-k">Recompressed FLAC</div><div class="ar-stat-v">${esc(s.recompressed_flac || 0)}</div></div>
          <div class="ar-stat"><div class="ar-stat-k">Net Space Delta</div><div class="ar-stat-v">${esc(formatBytes(s.net_delta_bytes || 0))}</div></div>
        </div>
        <div class="ar-card">
          <div class="ar-row" style="justify-content:space-between">
            <div>
              <div class="ar-title">Stage 3 Auto-Standardization</div>
              <div class="ar-sub">Roots: ${esc((st.roots || []).join(", "))}</div>
              <div class="ar-sub">Pending DB migrations: ${esc(st.pending_db_migrations || 0)} · Paused for Minecraft: ${st.paused_for_minecraft ? "Yes" : "No"}</div>
            </div>
            ${isAdmin ? `<button class="ar-btn" id="ar-flac-scan">Run Scan Now</button>` : ""}
          </div>
        </div>
      `;
      const scanBtn = bodyEl.querySelector("#ar-flac-scan");
      if (scanBtn) {
        scanBtn.addEventListener("click", async () => {
          scanBtn.disabled = true;
          scanBtn.textContent = "Scanning…";
          await api("/api/flac/scan", { method: "POST" });
          renderFlac(bodyEl);
        });
      }
    } catch (e) {
      bodyEl.innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
    }
  }

  async function renderPlaylists(bodyEl) {
    bodyEl.innerHTML = `<div class="ar-empty">Loading canonical XSPF 1.0 playlists…</div>`;
    try {
      const data = await api("/api/playlists");
      const pls = data.playlists || [];
      if (!pls.length) {
        bodyEl.innerHTML = `<div class="ar-empty">No playlists found yet in your libraries.</div>`;
        return;
      }
      bodyEl.innerHTML = pls
        .map(
          (p) => `
          <div class="ar-card">
            <div class="ar-row" style="justify-content:space-between;margin-bottom:0">
              <div style="min-width:0;flex:1">
                <div class="ar-title">${esc(p.name)}.${esc(p.format)}</div>
                <div class="ar-sub">${esc(p.library_name)} · XSPF: ${p.has_xspf ? "✓" : "—"} · M3U8: ${p.has_m3u8 ? "✓" : "—"}</div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button class="ar-btn sec" data-std="${esc(p.path)}">Sync XSPF+M3U8</button>
                <a class="ar-btn sec" style="text-decoration:none" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=xspf" target="_blank">XSPF</a>
                <a class="ar-btn sec" style="text-decoration:none" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=jspf" target="_blank">JSPF</a>
                <a class="ar-btn sec" style="text-decoration:none" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=m3u8" target="_blank">M3U8</a>
              </div>
            </div>
          </div>`
        )
        .join("");

      bodyEl.querySelectorAll("[data-std]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          btn.textContent = "Syncing…";
          await api("/api/playlists/standardize", {
            method: "POST",
            body: JSON.stringify({ path: btn.dataset.std }),
          });
          renderPlaylists(bodyEl);
        })
      );
    } catch (e) {
      bodyEl.innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
    }
  }

  function ensurePolling() {
    if (pollTimer) return;
    pollTimer = setInterval(async () => {
      if (!overlay) {
        clearInterval(pollTimer);
        pollTimer = null;
        return;
      }
      try {
        const data = await api("/api/jobs");
        lastJobs = data.jobs || [];
        const active = lastJobs.some((j) => !["completed", "failed", "partial"].includes(j.status));
        if (activeTab === "queue" && overlay) {
          const b = overlay.querySelector("#ar-body");
          if (b) renderQueue(b);
        }
        if (!active) {
          clearInterval(pollTimer);
          pollTimer = null;
        }
      } catch {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }, 2500);
  }

  async function renderActiveTab() {
    if (!overlay) return;
    overlay.querySelectorAll(".ar-tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === activeTab));
    const bodyEl = overlay.querySelector("#ar-body");
    if (!isLoggedIn()) {
      bodyEl.innerHTML = `<div class="ar-msg">Sign in to Navidrome first, then click <b>Discover (LB)</b>.</div>`;
      return;
    }
    if (!meData) {
      try {
        meData = await api("/api/me");
      } catch (e) {
        bodyEl.innerHTML = `<div class="ar-msg err">${esc(e.message)}</div>`;
        return;
      }
    }
    if (activeTab === "discover") return renderDiscover(bodyEl);
    if (activeTab === "queue") return renderQueue(bodyEl);
    if (activeTab === "flac") return renderFlac(bodyEl);
    return renderPlaylists(bodyEl);
  }

  function closePanel() {
    if (overlay) {
      overlay.remove();
      overlay = null;
    }
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function openPanel(tab = "discover") {
    injectStyles();
    activeTab = tab;
    if (overlay) {
      renderActiveTab();
      return;
    }
    overlay = document.createElement("div");
    overlay.className = "ar-backdrop";
    overlay.innerHTML = `
      <div class="ar-panel" role="dialog" aria-label="Antrarr Music Pipeline">
        <div class="ar-head">
          <div class="ar-brand">
            <span class="ar-nav-dot">A</span>
            <span>Antrarr</span>
            <span class="ar-badge ok">FLAC-8 · XSPF 1.0</span>
          </div>
          <div style="display:flex;gap:8px;align-items:center">
            <a class="ar-btn sec" style="text-decoration:none" href="${PREFIX}/" target="_blank">Standalone UI</a>
            <button class="ar-btn sec" id="ar-close">Close</button>
          </div>
        </div>
        <div class="ar-tabs">
          <button class="ar-tab" data-tab="discover">Discover (ListenBrainz)</button>
          <button class="ar-tab" data-tab="queue">Queue &amp; URLs</button>
          <button class="ar-tab" data-tab="flac">FLAC-8 Engine</button>
          <button class="ar-tab" data-tab="playlists">Playlists (XSPF)</button>
        </div>
        <div class="ar-body" id="ar-body"></div>
      </div>
    `;
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) closePanel();
    });
    overlay.querySelector("#ar-close").addEventListener("click", closePanel);
    overlay.querySelectorAll(".ar-tab").forEach((t) =>
      t.addEventListener("click", () => {
        activeTab = t.dataset.tab;
        renderActiveTab();
      })
    );
    document.body.appendChild(overlay);
    renderActiveTab();
    ensurePolling();
  }

  function mountNavEntry() {
    injectStyles();
    if (!isLoggedIn()) {
      document.getElementById("antrarr-fab")?.remove();
      document.getElementById("antrarr-sidebar-item")?.remove();
      return;
    }
    const sidebarList = document.querySelector('[class*="RaSidebar"] ul, .MuiDrawer-paper ul');
    if (sidebarList) {
      document.getElementById("antrarr-fab")?.remove();
      if (!document.getElementById("antrarr-sidebar-item")) {
        const li = document.createElement("li");
        li.id = "antrarr-sidebar-item";
        li.style.listStyle = "none";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ar-nav-btn";
        btn.innerHTML = `<span class="ar-nav-dot">A</span><span>Discover (LB)</span>`;
        btn.addEventListener("click", () => openPanel("discover"));
        li.appendChild(btn);
        sidebarList.appendChild(li);
      }
      return;
    }
    if (!document.getElementById("antrarr-fab")) {
      const fab = document.createElement("button");
      fab.id = "antrarr-fab";
      fab.type = "button";
      fab.className = "ar-fab";
      fab.innerHTML = `<span class="ar-nav-dot">A</span><span>Discover (LB)</span>`;
      fab.addEventListener("click", () => openPanel("discover"));
      document.body.appendChild(fab);
    }
  }

  window.Antrarr = { open: openPanel, close: closePanel };

  const obs = new MutationObserver(() => mountNavEntry());
  if (document.body) {
    mountNavEntry();
    obs.observe(document.body, { childList: true, subtree: true });
  } else {
    document.addEventListener("DOMContentLoaded", () => {
      mountNavEntry();
      obs.observe(document.body, { childList: true, subtree: true });
    });
  }
})();
