(() => {
  const PREFIX = "/antrarr";
  let activeTab = "discover";
  let activeFeed = "createdfor";
  let me = null;
  let selectedLib = "";

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const authHeaders = () => {
    const token = localStorage.getItem("token") || "";
    const userId = localStorage.getItem("userId") || "";
    const h = { "Content-Type": "application/json" };
    if (token) h["X-ND-Authorization"] = `Bearer ${token}`;
    if (userId) h["X-ND-User-Id"] = userId;
    return h;
  };

  async function api(path, opts = {}) {
    const res = await fetch(`${PREFIX}${path}`, {
      ...opts,
      headers: { ...authHeaders(), ...(opts.headers || {}) },
    });
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  const fmtBytes = (b) => {
    const n = Number(b || 0);
    if (Math.abs(n) >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
    if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
    return `${Math.round(n / 1024)} KB`;
  };

  function libPicker() {
    const libs = (me && me.user && me.user.libraries) || [];
    if (!libs.length) return "";
    if (!selectedLib) selectedLib = String(libs[0].id);
    if (libs.length === 1) return `<span class="badge">Library: ${esc(libs[0].name)}</span>`;
    return `<select id="lib-sel">${libs
      .map((l) => `<option value="${esc(l.id)}" ${String(l.id) === selectedLib ? "selected" : ""}>${esc(l.name)}</option>`)
      .join("")}</select>`;
  }

  const isHandled = (t) => t.in_library || (t.job_status && !["failed", "partial"].includes(t.job_status));
  const queueSummary = (res) => {
    const skipped = res.skipped || [];
    const dupes = skipped.filter((s) => s.reason === "already_queued").length;
    const noLink = skipped.length - dupes;
    return [`Queued ${(res.queued || []).length}`, dupes ? `${dupes} already queued` : "", noLink ? `${noLink} without a link` : ""].filter(Boolean).join(" · ");
  };

  async function renderDiscover(el) {
    el.innerHTML = `
      <div class="row">
        <input id="lb-user" placeholder="ListenBrainz username" value="${esc(me.listenbrainz_username || "")}" style="min-width:200px" />
        <input id="lb-token" type="password" placeholder="Optional LB token" style="min-width:170px" />
        <button class="btn" id="lb-save">Save LB Profile</button>
        ${libPicker()}
        <input id="folder-in" list="folder-list" placeholder="Save to folder (blank = default)" value="${esc(localStorage.getItem("antrarr-folder") || "")}" style="min-width:230px" />
        <datalist id="folder-list"></datalist>
      </div>
      <div class="row">
        ${[
          ["createdfor", "Weekly / Daily Jams"],
          ["recommendations", "CF Recommendations"],
          ["fresh", "Fresh Releases"],
          ["trending", "Trending Now"],
        ].map(([k, l]) => `<button class="btn ${activeFeed === k ? "primary" : ""}" data-feed="${k}">${l}</button>`).join("")}
      </div>
      <div id="disc-body"><div class="empty">Loading ListenBrainz…</div></div>
    `;
    const libSel = el.querySelector("#lib-sel");
    if (libSel) libSel.addEventListener("change", () => { selectedLib = libSel.value; renderDiscover(el); });
    const folderIn = el.querySelector("#folder-in");
    folderIn.addEventListener("input", () => localStorage.setItem("antrarr-folder", folderIn.value));
    api(`/api/folders?library_id=${encodeURIComponent(selectedLib)}`)
      .then((d) => { el.querySelector("#folder-list").innerHTML = (d.folders || []).map((f) => `<option value="${esc(f)}"></option>`).join(""); })
      .catch(() => {}); // suggestions only; typing still works
    el.querySelector("#lb-save").addEventListener("click", async () => {
      try {
        const res = await api("/api/me/listenbrainz", {
          method: "POST",
          body: JSON.stringify({
            username: el.querySelector("#lb-user").value.trim(),
            token: el.querySelector("#lb-token").value.trim(),
          }),
        });
        me.listenbrainz_username = res.listenbrainz_username;
        renderDiscover(el);
      } catch (e) {
        el.querySelector("#disc-body").innerHTML = `<div class="msg err">${esc(e.message)}</div>`;
      }
    });
    el.querySelectorAll("[data-feed]").forEach((b) =>
      b.addEventListener("click", () => { activeFeed = b.dataset.feed; renderDiscover(el); })
    );
    const body = el.querySelector("#disc-body");
    try {
      const q = new URLSearchParams({ feed: activeFeed });
      if (selectedLib) q.set("library_id", selectedLib);
      const data = await api(`/api/discover?${q.toString()}`);
      if (data.needs_listenbrainz_username) {
        body.innerHTML = `<div class="msg">Enter your ListenBrainz username (or token) above, or click <b>Trending Now</b>!</div>`;
        return;
      }
      const store = {};
      const rowHtml = (t, i, scope) => `
        <div class="track">
          ${t.cover_url ? `<img class="cover" src="${esc(t.cover_url)}" loading="lazy" alt="" />` : `<div class="cover"></div>`}
          <div style="min-width:0">
            <div class="title">${esc(t.title)}</div>
            <div class="sub">${esc(t.artist)}${t.album ? ` · ${esc(t.album)}` : ""}${t.spotify_url ? " · Spotify ✓" : ""}</div>
          </div>
          <div>${t.in_library ? `<span class="badge ok">In Library ✓</span>` : isHandled(t) ? `<span class="badge warn">${esc(t.job_stage || t.job_status)}</span>` : `<button class="btn primary" data-dl="${scope}:${i}">${t.spotify_url ? "Download FLAC-8" : "Resolve & DL"}</button>`}</div>
        </div>`;
      if ((data.playlists || []).length) {
        body.innerHTML = data.playlists
          .map((pl, pi) => {
            const sc = `p${pi}`;
            store[sc] = pl.tracks || [];
            const miss = store[sc].filter((t) => !isHandled(t)).length;
            return `<div class="card"><div class="row" style="justify-content:space-between"><div><div class="title">${esc(pl.title)}</div><div class="sub">${pl.track_count} tracks · ${miss} missing</div></div>${miss ? `<button class="btn primary" data-all="${sc}" data-pt="${esc(pl.title)}">Download Missing (${miss})</button>` : ""}</div>${store[sc].map((t, i) => rowHtml(t, i, sc)).join("")}</div>`;
          })
          .join("");
      } else if ((data.tracks || []).length) {
        store.m = data.tracks;
        body.innerHTML = `<div class="card">${data.tracks.map((t, i) => rowHtml(t, i, "m")).join("")}</div>`;
      } else {
        body.innerHTML = `<div class="empty">No items found for this feed.</div>`;
      }
      body.querySelectorAll("[data-dl]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const [sc, idx] = btn.dataset.dl.split(":");
          const tr = (store[sc] || [])[Number(idx)];
          btn.disabled = true; btn.textContent = "Queueing…";
          try {
            await api("/api/discover/download", {
              method: "POST",
              body: JSON.stringify({ ...tr, library_id: selectedLib || undefined, folder: folderIn.value.trim() || "Discover", playlist_name: "ListenBrainz Discover" }),
            });
            btn.outerHTML = `<span class="badge warn">queued</span>`;
          } catch (e) {
            btn.disabled = false; btn.textContent = "Retry"; alert(e.message);
          }
        })
      );
      body.querySelectorAll("[data-all]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const tracks = (store[btn.dataset.all] || []).filter((t) => !isHandled(t));
          btn.disabled = true; btn.textContent = `Queueing ${tracks.length}…`;
          try {
            const res = await api("/api/discover/download", {
              method: "POST",
              body: JSON.stringify({ tracks, library_id: selectedLib || undefined, folder: folderIn.value.trim() || btn.dataset.pt.slice(0, 60), playlist_name: btn.dataset.pt.slice(0, 60) }),
            });
            btn.textContent = queueSummary(res);
          } catch (e) {
            btn.disabled = false; alert(e.message);
          }
        })
      );
    } catch (e) {
      body.innerHTML = `<div class="msg err">${esc(e.message)}</div>`;
    }
  }

  async function renderQueue(el) {
    el.innerHTML = `
      <div class="row">
        <input id="q-url" placeholder="Spotify or Apple Music URL" style="flex:1;min-width:240px" />
        <input id="q-folder" value="Antra" style="width:140px" />
        ${libPicker()}
        <button class="btn primary" id="q-add">Queue FLAC-8</button>
      </div>
      <div id="q-body"><div class="empty">Loading queue…</div></div>
    `;
    const libSel = el.querySelector("#lib-sel");
    if (libSel) libSel.addEventListener("change", () => (selectedLib = libSel.value));
    el.querySelector("#q-add").addEventListener("click", async () => {
      const url = el.querySelector("#q-url").value.trim();
      const folder = el.querySelector("#q-folder").value.trim() || "Antra";
      if (!url) return;
      await api("/api/queue/add", { method: "POST", body: JSON.stringify({ url, folder, library_id: selectedLib || undefined, playlist_name: folder }) });
      renderQueue(el);
    });
    const data = await api("/api/jobs");
    const jobs = data.jobs || [];
    el.querySelector("#q-body").innerHTML = jobs.length
      ? jobs
          .map((j) => {
            const cls = j.status === "completed" ? "ok" : j.status === "failed" ? "err" : "warn";
            return `<div class="card"><div class="row" style="justify-content:space-between;margin:0"><div><div class="title">${esc(j.name)}</div><div class="sub">${esc(j.artist || "")} · stage: ${esc(j.stage || j.status)} ${j.error ? `· ${esc(j.error)}` : ""}</div></div><div style="display:flex;gap:6px"><span class="badge ${cls}">${esc(j.status)}</span><button class="btn danger" data-del="${esc(j.id)}">✕</button></div></div></div>`;
          })
          .join("")
      : `<div class="empty">Queue is empty.</div>`;
    el.querySelectorAll("[data-del]").forEach((b) =>
      b.addEventListener("click", async () => { await api(`/api/jobs/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" }); renderQueue(el); })
    );
  }

  async function renderFlac(el) {
    const st = await api("/api/flac/status");
    const s = st.summary || {};
    el.innerHTML = `
      <div class="stats">
        <div class="stat"><div class="stat-k">Tracked FLAC-8</div><div class="stat-v">${esc(s.tracked_files || 0)}</div></div>
        <div class="stat"><div class="stat-k">Converted Non-FLAC</div><div class="stat-v">${esc(s.converted_from_non_flac || 0)}</div></div>
        <div class="stat"><div class="stat-k">Recompressed FLAC</div><div class="stat-v">${esc(s.recompressed_flac || 0)}</div></div>
        <div class="stat"><div class="stat-k">Net Space Delta</div><div class="stat-v">${esc(fmtBytes(s.net_delta_bytes || 0))}</div></div>
      </div>
      <div class="card"><div class="title">Watched Roots</div><div class="sub">${esc((st.roots || []).join(", "))}</div></div>
    `;
  }

  async function renderPlaylists(el) {
    const data = await api("/api/playlists");
    const pls = data.playlists || [];
    el.innerHTML = pls.length
      ? pls
          .map(
            (p) => `<div class="card"><div class="row" style="justify-content:space-between;margin:0"><div><div class="title">${esc(p.name)}.${esc(p.format)}</div><div class="sub">${esc(p.library_name)} · XSPF: ${p.has_xspf ? "✓" : "—"} · M3U8: ${p.has_m3u8 ? "✓" : "—"}</div></div><div style="display:flex;gap:6px"><button class="btn" data-std="${esc(p.path)}">Sync</button><a class="btn" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=xspf">XSPF</a><a class="btn" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=jspf">JSPF</a><a class="btn" href="${PREFIX}/api/playlists/export?path=${encodeURIComponent(p.path)}&format=m3u8">M3U8</a></div></div></div>`
          )
          .join("")
      : `<div class="empty">No playlists found yet.</div>`;
    el.querySelectorAll("[data-std]").forEach((b) =>
      b.addEventListener("click", async () => { await api("/api/playlists/standardize", { method: "POST", body: JSON.stringify({ path: b.dataset.std }) }); renderPlaylists(el); })
    );
  }

  async function render() {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === activeTab));
    const el = document.getElementById("content");
    if (activeTab === "discover") return renderDiscover(el);
    if (activeTab === "queue") return renderQueue(el);
    if (activeTab === "flac") return renderFlac(el);
    return renderPlaylists(el);
  }

  async function boot() {
    const loginView = document.getElementById("login-view");
    const appView = document.getElementById("app-view");
    const userArea = document.getElementById("user-area");

    if (localStorage.getItem("token") && localStorage.getItem("userId")) {
      try {
        me = await api("/api/me");
        loginView.classList.add("hidden");
        appView.classList.remove("hidden");
        userArea.innerHTML = `<span class="badge ok">${esc(me.user.user_name)}</span><a class="btn" href="/">Open Navidrome</a><button class="btn" id="logout-btn">Sign Out</button>`;
        userArea.querySelector("#logout-btn").addEventListener("click", () => {
          localStorage.removeItem("token");
          localStorage.removeItem("userId");
          location.reload();
        });
        document.querySelectorAll(".tab").forEach((t) =>
          t.addEventListener("click", () => { activeTab = t.dataset.tab; render(); })
        );
        render();
        return;
      } catch {
        localStorage.removeItem("token");
        localStorage.removeItem("userId");
      }
    }

    loginView.classList.remove("hidden");
    appView.classList.add("hidden");
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("login-err");
      errEl.classList.add("hidden");
      try {
        const res = await fetch(`${PREFIX}/api/auth/login`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: document.getElementById("login-user").value.trim(),
            password: document.getElementById("login-pass").value,
          }),
        });
        const data = await res.json();
        if (!res.ok || !data.token) throw new Error(data.error || "Invalid credentials");
        localStorage.setItem("token", data.token);
        localStorage.setItem("userId", data.id);
        location.reload();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });
  }

  boot();
})();
