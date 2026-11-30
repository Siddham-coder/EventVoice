(() => {
  const state = {
    events: [],
    activeEventId: null,
    activeEvent: null,
    wisprStatus: null,
    transcriptData: null,
    intelligenceData: null,
    articles: [],
    currentArticle: null,
    settings: null,
    oauthPollTimer: null,
  };

  const VIEW_TITLES = {
    dashboard: "Dashboard",
    capture: "Event Capture & Transcript Retrieval",
    wispr: "Wispr Flow MCP Connection",
    intelligence: "Event Intelligence",
    speakers: "Speaker Analysis",
    timeline: "Chronological Timeline",
    studio: "News Studio & Editorial Workspace",
    reports: "Saved Reports",
    settings: "Settings",
  };

  const STATUS_LABELS = {
    wispr_not_connected: "Wispr not connected",
    wispr_connected: "Wispr connected",
    waiting_for_recording: "Waiting for recording",
    recording_in_progress: "Recording in progress",
    recording_completed: "Recording completed",
    transcript_processing: "Transcript processing",
    transcript_ready: "Transcript ready",
    transcript_retrieval_failed: "Transcript retrieval failed",
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, kind = "info") {
    const el = $("toastBanner");
    el.textContent = msg;
    el.className = "toast" + (kind === "error" ? " toast-error" : kind === "ok" ? " toast-ok" : "");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 5500);
  }

  async function api(url, options = {}) {
    const opts = { ...options };
    if (opts.body && !(opts.body instanceof FormData)) {
      opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      opts.body = typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body);
    }
    const resp = await fetch(url, opts);
    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const detail = typeof data === "object" && data?.detail ? data.detail : String(data || resp.statusText);
      throw new Error(detail);
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function switchView(viewName) {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewName}`);
    });
    $("pageTitle").textContent = VIEW_TITLES[viewName] || "EventVoice";
  }

  async function loadAllInitial() {
    $("evDate").value = new Date().toISOString().slice(0, 10);
    await Promise.all([refreshWisprStatus(), refreshSettings(), refreshEvents()]);
    if (state.events.length > 0 && !state.activeEventId) {
      await selectEvent(state.events[0].id);
    } else {
      renderDashboard();
    }
  }

  async function refreshSettings() {
    try {
      state.settings = await api("/api/settings");
      const llmLabel = state.settings.llm_demo_mode
        ? "AI: Demo Mode (Deterministic)"
        : `AI: ${state.settings.llm_provider}`;
      $("sidebarAiLabel").textContent = llmLabel;
      renderSettings();
    } catch (e) {
      $("sidebarAiLabel").textContent = "AI: Unavailable";
    }
  }

  async function refreshWisprStatus() {
    try {
      const st = await api("/api/wispr/status");
      state.wisprStatus = st;
      renderWisprView();
      renderDashboard();
    } catch (e) {
      showToast(`Failed to check Wispr status: ${e.message}`, "error");
    }
  }

  async function refreshEvents() {
    state.events = await api("/api/events");
    const sel = $("globalEventSelect");
    if (state.events.length === 0) {
      sel.innerHTML = '<option value="">No events yet</option>';
      state.activeEventId = null;
      state.activeEvent = null;
    } else {
      sel.innerHTML = state.events
        .map((ev) => `<option value="${ev.id}">${escapeHtml(ev.title)} (${escapeHtml(ev.event_date)})</option>`)
        .join("");
      if (state.activeEventId && state.events.some((e) => e.id === state.activeEventId)) {
        sel.value = String(state.activeEventId);
      }
    }
    if (state.activeEventId) {
      state.activeEvent = state.events.find((e) => e.id === state.activeEventId) || null;
    }
    renderSidebarEvent();
  }

  async function selectEvent(eventId) {
    if (!eventId) {
      state.activeEventId = null;
      state.activeEvent = null;
      state.transcriptData = null;
      state.intelligenceData = null;
      state.articles = [];
      renderAllEventViews();
      return;
    }
    state.activeEventId = Number(eventId);
    $("globalEventSelect").value = String(state.activeEventId);
    state.activeEvent = await api(`/api/events/${state.activeEventId}`);
    renderSidebarEvent();

    const [tr, intel, arts] = await Promise.all([
      api(`/api/transcripts/event/${state.activeEventId}`),
      api(`/api/intelligence/event/${state.activeEventId}`),
      api(`/api/news/articles?event_id=${state.activeEventId}`),
    ]);
    state.transcriptData = tr;
    state.intelligenceData = intel;
    state.articles = arts;
    if (arts.length > 0 && (!state.currentArticle || state.currentArticle.event_id !== state.activeEventId)) {
      loadArticleIntoEditor(arts[0]);
    } else if (arts.length === 0) {
      clearEditor();
    }
    renderAllEventViews();
  }

  function renderSidebarEvent() {
    $("sidebarEventTitle").textContent = state.activeEvent ? state.activeEvent.title : "None selected";
  }

  function renderAllEventViews() {
    renderDashboard();
    renderCaptureView();
    renderIntelligenceView();
    renderSpeakersView();
    renderTimelineView();
    renderReportsView();
  }

  function renderDashboard() {
    const ev = state.activeEvent;
    const w = state.wisprStatus;
    const connected = Boolean(w?.connected);

    $("sidebarWisprDot").className = "dot " + (connected ? "dot-ok" : "dot-bad");
    $("sidebarWisprLabel").textContent = connected ? "Wispr: Connected" : "Wispr: Not connected";

    $("dashWisprStatus").textContent = connected ? "Wispr connected" : "Wispr not connected";
    $("dashWisprSub").textContent = connected
      ? `${w.discovered_tools_count || 0} MCP tool(s) verified`
      : (w?.last_error || "Connect via browser OAuth in Wispr Connection");

    if (!ev) {
      $("dashEventTitle").textContent = "No event selected";
      $("dashEventMeta").textContent = "Create an event in Event Capture to start";
      $("dashRecordingStatus").textContent = "Waiting for recording";
      $("dashConsentSub").textContent = "Consent not confirmed";
      $("dashTranscriptStatus").textContent = "Not retrieved";
      $("dashTranscriptSub").textContent = "0 words";
      $("dashSpeakersCount").textContent = "0";
      $("dashTimelineCount").textContent = "0";
      $("dashReportsCount").textContent = "0";
      $("dashPipeline").innerHTML = "";
      return;
    }

    $("dashEventTitle").textContent = ev.title;
    $("dashEventMeta").textContent = `${ev.institution} • ${ev.venue} • ${ev.event_date}`;
    $("dashRecordingStatus").textContent = STATUS_LABELS[ev.recording_status] || ev.recording_status;
    $("dashConsentSub").textContent = ev.consent_confirmed ? "Recording consent confirmed" : "Consent reminder pending";

    const tr = state.transcriptData?.transcript;
    $("dashTranscriptStatus").textContent = tr ? `Ready (${tr.completeness_status})` : "Not retrieved";
    $("dashTranscriptSub").textContent = tr ? `${tr.word_count} words • ${tr.source_info?.source_type || "wispr"}` : "0 words";

    const spCount = state.intelligenceData?.speakers?.length || ev.speakers_count || 0;
    const tlCount = state.intelligenceData?.timeline?.length || ev.timeline_count || 0;
    const artCount = state.articles?.length || ev.articles_count || 0;
    $("dashSpeakersCount").textContent = String(spCount);
    $("dashTimelineCount").textContent = String(tlCount);
    $("dashReportsCount").textContent = String(artCount);

    const steps = [
      { label: "1. Event Workspace", done: Boolean(ev) },
      { label: "2. Wispr MCP / Sample", done: connected || Boolean(tr) },
      { label: "3. Transcript Saved", done: Boolean(tr) },
      { label: "4. Intelligence & Timeline", done: tlCount > 0 },
      { label: "5. News Generated", done: artCount > 0 },
      { label: "6. Editorial Approved", done: (state.articles || []).some((a) => a.editorial_status === "Approved for publication") },
    ];
    $("dashPipeline").innerHTML = steps
      .map((s) => `<div class="pipe-step ${s.done ? "done" : ""}">${s.done ? "✓ " : ""}${escapeHtml(s.label)}</div>`)
      .join("");
  }

  function renderCaptureView() {
    const ev = state.activeEvent;
    const env = state.wisprStatus?.desktop_environment;
    if (env) {
      $("desktopEnvNote").textContent = env.note || "";
    }
    if (!ev) {
      $("captureStatusBadge").textContent = "No event selected";
      $("activeEventConsentToggle").checked = false;
      $("transcriptMetaBar").textContent = "Create or select an event workspace first.";
      $("transcriptViewer").textContent = "No transcript available.";
      return;
    }

    $("captureStatusBadge").textContent = STATUS_LABELS[ev.recording_status] || ev.recording_status;
    $("activeEventConsentToggle").checked = Boolean(ev.consent_confirmed);
    if (!$("wisprSearchQuery").value) {
      $("wisprSearchQuery").value = ev.title;
    }

    const tr = state.transcriptData?.transcript;
    if (!tr) {
      $("transcriptMetaBar").textContent = `Event "${ev.title}" has no transcript yet.`;
      $("transcriptViewer").textContent = "Retrieve the recording transcript from Wispr Flow MCP (or load the sample ceremony demo below).";
      return;
    }

    const srcType = tr.source_info?.source_type || "unknown";
    const srcTag = srcType === "sample_demo" ? " [SAMPLE DEMO]" : srcType === "manual_fallback" ? " [MANUAL FALLBACK]" : " [WISPR MCP]";
    $("transcriptMetaBar").textContent =
      `Source: ${srcType}${srcTag} | Words: ${tr.word_count} | Completeness: ${tr.completeness_status} | Retrieved: ${new Date(tr.retrieved_at).toLocaleString()}`;

    const segs = tr.segments || [];
    if (segs.length > 0) {
      $("transcriptViewer").innerHTML = segs
        .map(
          (s) =>
            `<div class="seg-line">${s.start_time ? `<span class="seg-ts">${escapeHtml(s.start_time)}</span>` : '<span class="seg-ts">No timestamp</span>'}<span class="seg-sp">${escapeHtml(s.speaker_label)}:</span><span>${escapeHtml(s.text)}</span></div>`
        )
        .join("");
    } else {
      $("transcriptViewer").textContent = tr.original_text;
    }
  }

  function renderWisprView() {
    const w = state.wisprStatus;
    if (!w) return;
    $("wisprServerUrl").value = w.mcp_server_url || "https://api.wisprflow.ai/connect/mcp";

    const badge = $("wisprConnBadge");
    if (w.connected) {
      badge.textContent = "Wispr connected";
      badge.className = "badge badge-ok";
    } else {
      badge.textContent = "Wispr not connected";
      badge.className = "badge badge-warn";
    }

    const pending = w.oauth_pending;
    if (pending && pending.authorization_url) {
      $("wisprAuthPromptBox").classList.remove("hidden");
      $("wisprAuthLink").href = pending.authorization_url;
    } else {
      $("wisprAuthPromptBox").classList.add("hidden");
    }

    $("wisprConnDetails").innerHTML = `
      <div class="kv-row"><span>MCP Server URL</span><strong>${escapeHtml(w.mcp_server_url)}</strong></div>
      <div class="kv-row"><span>OAuth Token Stored</span><strong>${w.has_tokens ? "Yes (encrypted server-side)" : "No"}</strong></div>
      <div class="kv-row"><span>Refresh Token Available</span><strong>${w.has_refresh_token ? "Yes" : "No"}</strong></div>
      <div class="kv-row"><span>Granted Scope</span><strong>${escapeHtml(w.token_scope || "None")}</strong></div>
      <div class="kv-row"><span>Last Verified</span><strong>${w.last_verified_at ? new Date(w.last_verified_at).toLocaleString() : "Never"}</strong></div>
      ${w.last_error ? `<div class="alert alert-warn"><strong>Last Error:</strong> ${escapeHtml(w.last_error)}</div>` : ""}
    `;

    const tools = w.discovered_tools || [];
    if (tools.length === 0) {
      $("wisprToolsList").innerHTML = '<p class="muted-note">No tools discovered yet. Connect Wispr and click Test Connection.</p>';
    } else {
      $("wisprToolsList").innerHTML = tools
        .map(
          (t) => `
          <div class="tool-card">
            <strong>${escapeHtml(t.name)}</strong>
            <p class="muted-note">${escapeHtml(t.description || "No description provided by server.")}</p>
            <details>
              <summary class="details-toggle">Inspect Input Schema</summary>
              <pre class="schema-pre">${escapeHtml(JSON.stringify(t.inputSchema || {}, null, 2))}</pre>
            </details>
          </div>`
        )
        .join("");
    }
  }

  function renderIntelligenceView() {
    const intel = state.intelligenceData?.intelligence;
    if (!intel) {
      $("intelModeNote").textContent = "Run analysis on the saved event transcript to extract structured facts.";
      $("intelVerificationFlags").innerHTML = "";
      $("intelContent").innerHTML = '<p class="muted-note">No intelligence generated for this event yet.</p>';
      return;
    }

    $("intelModeNote").textContent = `Analysis Mode: ${intel.analysis_mode} • Last analysed: ${new Date(intel.analyzed_at).toLocaleString()}`;
    const flags = intel.verification_flags || [];
    $("intelVerificationFlags").innerHTML = flags.length
      ? `<div class="alert alert-warn"><strong>Editorial Verification Notes:</strong><ul>${flags.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul></div>`
      : "";

    const ent = intel.entities || {};
    $("intelContent").innerHTML = `
      <div class="sub-card">
        <h3>Event Overview</h3>
        <p>${escapeHtml(intel.overview)}</p>
        <h3>Closing Remarks</h3>
        <p>${escapeHtml(intel.closing_remarks || "N/A")}</p>
      </div>
      <div class="sub-card">
        <h3>Main Highlights</h3>
        <ul>${(intel.highlights || []).map((h) => `<li>${escapeHtml(h)}</li>`).join("") || "<li>None</li>"}</ul>
      </div>
      <div class="sub-card">
        <h3>Important Announcements</h3>
        <ul>${(intel.announcements || []).map((a) => `<li>${escapeHtml(a.statement)} <span class="muted-note">(${escapeHtml(a.speaker)}${a.timestamp ? ", " + escapeHtml(a.timestamp) : ""})</span></li>`).join("") || "<li>None detected</li>"}</ul>
      </div>
      <div class="sub-card">
        <h3>Awards &amp; Achievements</h3>
        <ul>${[...(intel.awards || []).map((a) => a.detail), ...(intel.achievements || []).map((a) => a.statement)].map((x) => `<li>${escapeHtml(x)}</li>`).join("") || "<li>None detected</li>"}</ul>
      </div>
      <div class="sub-card">
        <h3>Verbatim Quotes</h3>
        <ul>${(intel.quotes || []).map((q) => `<li>"${escapeHtml(q.quote)}" — <strong>${escapeHtml(q.speaker)}</strong></li>`).join("") || "<li>No direct quotes extracted</li>"}</ul>
      </div>
      <div class="sub-card">
        <h3>Extracted Entities &amp; Figures</h3>
        <p><strong>People:</strong> ${escapeHtml((ent.people || []).join(", ") || "None")}</p>
        <p><strong>Institutions/Orgs:</strong> ${escapeHtml((ent.organisations || []).join(", ") || "None")}</p>
        <p><strong>Dates:</strong> ${escapeHtml((ent.dates || []).join(", ") || "None")}</p>
        <p><strong>Numbers/Stats:</strong> ${escapeHtml((ent.numbers_stats || []).join(", ") || "None")}</p>
      </div>
    `;
  }

  function renderSpeakersView() {
    const speakers = state.intelligenceData?.speakers || [];
    if (speakers.length === 0) {
      $("speakersList").innerHTML = '<p class="muted-note">Analyse an event transcript to view speaker contributions.</p>';
      return;
    }

    $("speakersList").innerHTML = speakers
      .map(
        (sp) => `
      <div class="sub-card">
        <div class="panel-header">
          <h3>${escapeHtml(sp.display_name)} ${sp.speaker_role ? `— <span class="muted-note">${escapeHtml(sp.speaker_role)}</span>` : ""}</h3>
          <span class="badge">${sp.contribution_count} contribution(s)</span>
        </div>
        <div class="muted-note">Wispr Label: <code>${escapeHtml(sp.wispr_speaker_id)}</code></div>
        <div class="inline-row mt-8">
          <input type="text" data-sp-name="${sp.id}" value="${escapeHtml(sp.display_name)}" placeholder="Speaker name" />
          <input type="text" data-sp-role="${sp.id}" value="${escapeHtml(sp.speaker_role)}" placeholder="Role (e.g. Principal)" />
          <button class="btn btn-sm btn-primary" data-save-speaker="${sp.id}">Save</button>
        </div>
        <ul class="mt-12">
          ${(sp.statements || [])
            .map(
              (st) =>
                `<li>${st.timestamp ? `<span class="seg-ts">${escapeHtml(st.timestamp)}</span>` : '<span class="seg-ts">Time unavailable</span>'}${escapeHtml(st.text)}</li>`
            )
            .join("")}
        </ul>
      </div>`
      )
      .join("");
  }

  function renderTimelineView() {
    const items = state.intelligenceData?.timeline || [];
    if (items.length === 0) {
      $("timelineContainer").innerHTML = '<p class="muted-note">Analyse an event transcript to generate the chronological timeline.</p>';
      return;
    }
    $("timelineContainer").innerHTML = `
      <table class="data-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Time</th>
            <th>Activity</th>
            <th>Speaker</th>
            <th>Description &amp; Evidence</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          ${items
            .map(
              (t) => `
            <tr>
              <td><strong>${t.sequence_number}</strong></td>
              <td>${t.start_time ? escapeHtml(t.start_time) + (t.end_time ? " - " + escapeHtml(t.end_time) : "") : '<span class="muted-note">Unavailable</span>'}</td>
              <td><strong>${escapeHtml(t.title)}</strong></td>
              <td>${escapeHtml(t.speaker_name || "Unattributed")}</td>
              <td>
                <div>${escapeHtml(t.description)}</div>
                <details class="mt-8">
                  <summary class="details-toggle">Supporting Transcript Excerpt</summary>
                  <div class="muted-note mt-8">${escapeHtml(t.transcript_evidence)}</div>
                </details>
              </td>
              <td><span class="badge ${t.confidence === "verified" ? "badge-ok" : "badge-warn"}">${escapeHtml(t.confidence)}</span></td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    `;
  }

  function loadArticleIntoEditor(art) {
    state.currentArticle = art;
    $("editHeadline").value = art.headline || "";
    $("editSubheadline").value = art.subheadline || "";
    $("editDateline").value = art.dateline || "";
    $("editContent").value = art.content || "";
    $("editStatus").value = art.editorial_status || "Draft";
    $("translateTargetLang").value = art.language || "English";
    $("editorGenMode").textContent = `${art.format} • ${art.language} • ${art.generation_mode}`;
    updateEditorWordCount();

    const evList = art.evidence_map || [];
    $("evidenceInspectorList").innerHTML = evList.length
      ? evList
          .map(
            (ev) => `
          <div class="evidence-card">
            <div><strong>${escapeHtml(ev.claim)}</strong></div>
            <div class="muted-note">Speaker: ${escapeHtml(ev.speaker)} | Time: ${escapeHtml(ev.timestamp)}</div>
            <div class="muted-note mt-8">"${escapeHtml(ev.transcript_excerpt)}"</div>
          </div>`
          )
          .join("")
      : '<p class="muted-note">No evidence links recorded for this article.</p>';
  }

  function clearEditor() {
    state.currentArticle = null;
    $("editHeadline").value = "";
    $("editSubheadline").value = "";
    $("editDateline").value = "";
    $("editContent").value = "";
    $("editStatus").value = "Draft";
    $("editorWordCount").textContent = "0 words";
    $("editorGenMode").textContent = "No article loaded";
    $("evidenceInspectorList").innerHTML = '<p class="muted-note">Generate an article in News Studio to inspect evidence.</p>';
  }

  function updateEditorWordCount() {
    const text = $("editContent").value.trim();
    const wc = text ? text.split(/\s+/).length : 0;
    $("editorWordCount").textContent = `${wc} words`;
  }

  function renderReportsView() {
    const arts = state.articles || [];
    if (arts.length === 0) {
      $("savedReportsList").innerHTML = '<p class="muted-note">No reports generated for this event yet.</p>';
      return;
    }
    $("savedReportsList").innerHTML = arts
      .map(
        (a) => `
      <div class="report-card">
        <div class="panel-header">
          <div>
            <strong>${escapeHtml(a.headline)}</strong>
            <div class="muted-note">${escapeHtml(a.format)} • ${escapeHtml(a.language)} • ${a.word_count} words • Updated ${new Date(a.updated_at).toLocaleString()}</div>
          </div>
          <span class="badge ${a.editorial_status === "Approved for publication" ? "badge-ok" : "badge-warn"}">${escapeHtml(a.editorial_status)}</span>
        </div>
        <div class="action-bar mt-12">
          <button class="btn btn-sm btn-primary" data-open-article="${a.id}">Open in Studio</button>
          <a class="btn btn-sm btn-secondary" href="/api/news/articles/${a.id}/export/txt">Download TXT</a>
          <a class="btn btn-sm btn-secondary" href="/api/news/articles/${a.id}/export/pdf">Export PDF</a>
        </div>
      </div>`
      )
      .join("");
  }

  function renderSettings() {
    const s = state.settings;
    if (!s) return;
    $("settingsSummary").innerHTML = `
      <div class="kv-row"><span>Wispr Remote MCP URL</span><strong>${escapeHtml(s.wispr_mcp_server_url)}</strong></div>
      <div class="kv-row"><span>OAuth Redirect URI</span><strong>${escapeHtml(s.wispr_oauth_redirect_uri)}</strong></div>
      <div class="kv-row"><span>Configured LLM Provider</span><strong>${s.llm_demo_mode ? "None (Deterministic Demo Mode)" : escapeHtml(s.llm_provider)}</strong></div>
      <div class="kv-row"><span>Multi-Language Translation (Hindi/Marathi)</span><strong>${s.translation_available ? "Available via LLM" : "Disabled in Demo Mode (requires LLM key)"}</strong></div>
      <div class="kv-row"><span>Database Persistence Path</span><strong>${escapeHtml(s.database_path)}</strong></div>
    `;
  }

  // Event Listeners
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  document.querySelectorAll("[data-jump]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.jump));
  });

  $("btnQuickNewEvent").addEventListener("click", () => {
    switchView("capture");
    $("evTitle").focus();
  });

  $("globalEventSelect").addEventListener("change", (e) => {
    if (e.target.value) selectEvent(Number(e.target.value));
  });

  $("createEventForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await api("/api/events", {
        method: "POST",
        body: {
          title: $("evTitle").value,
          category: $("evCategory").value,
          venue: $("evVenue").value,
          institution: $("evInstitution").value,
          event_date: $("evDate").value,
          description: $("evDescription").value,
          output_language: $("evLanguage").value,
          consent_confirmed: $("evConsent").checked,
        },
      });
      showToast(`Created workspace "${created.title}".`, "ok");
      $("createEventForm").reset();
      $("evDate").value = new Date().toISOString().slice(0, 10);
      await refreshEvents();
      await selectEvent(created.id);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnLaunchWisprDesktop").addEventListener("click", async () => {
    try {
      const res = await api("/api/wispr/desktop/launch", { method: "POST" });
      showToast(res.message, res.launched ? "ok" : "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("activeEventConsentToggle").addEventListener("change", async (e) => {
    if (!state.activeEventId) return;
    try {
      await api(`/api/events/${state.activeEventId}`, {
        method: "PATCH",
        body: { consent_confirmed: e.target.checked },
      });
      await selectEvent(state.activeEventId);
      showToast("Recording consent status updated.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnMarkWaiting").addEventListener("click", async () => {
    if (!state.activeEventId) return showToast("Select an event first.", "error");
    try {
      await api(`/api/events/${state.activeEventId}`, {
        method: "PATCH",
        body: { recording_status: "waiting_for_recording" },
      });
      await selectEvent(state.activeEventId);
      showToast("Status set to Waiting for recording.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnMarkRecCompleted").addEventListener("click", async () => {
    if (!state.activeEventId) return showToast("Select an event first.", "error");
    try {
      await api(`/api/events/${state.activeEventId}`, {
        method: "PATCH",
        body: { recording_status: "recording_completed" },
      });
      await selectEvent(state.activeEventId);
      showToast("Status set to Recording completed.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnSearchWispr").addEventListener("click", async () => {
    try {
      $("wisprSearchResults").innerHTML = '<p class="muted-note">Searching Wispr Flow Notetaker recordings...</p>';
      const res = await api("/api/wispr/recordings/search", {
        method: "POST",
        body: {
          query: $("wisprSearchQuery").value,
          recording_date: $("wisprSearchDate").value,
        },
      });
      const recs = res.recordings || [];
      if (recs.length === 0) {
        $("wisprSearchResults").innerHTML =
          `<p class="muted-note">No matching Wispr Notetaker recordings found via tool <code>${escapeHtml(res.tool_used)}</code>.</p>` +
          (res.raw_preview ? `<pre class="schema-pre">${escapeHtml(res.raw_preview)}</pre>` : "");
        return;
      }
      $("wisprSearchResults").innerHTML = recs
        .map(
          (r) => `
        <div class="recording-card">
          <div>
            <strong>${escapeHtml(r.title)}</strong>
            <div class="muted-note">ID: <code>${escapeHtml(r.wispr_recording_id)}</code> • Started: ${escapeHtml(r.started_at || "Unknown")} • Status: ${escapeHtml(r.status)}</div>
            ${r.summary ? `<div class="muted-note">${escapeHtml(r.summary)}</div>` : ""}
          </div>
          <button class="btn btn-primary btn-sm" data-fetch-rec='${escapeHtml(JSON.stringify(r))}'>Fetch Transcript from Wispr</button>
        </div>`
        )
        .join("");
    } catch (err) {
      $("wisprSearchResults").innerHTML = `<div class="alert alert-warn">${escapeHtml(err.message)}</div>`;
      showToast(err.message, "error");
    }
  });

  $("wisprSearchResults").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-fetch-rec]");
    if (!btn) return;
    if (!state.activeEventId) return showToast("Select or create an event workspace first.", "error");
    const rec = JSON.parse(btn.dataset.fetchRec);
    try {
      btn.disabled = true;
      btn.textContent = "Fetching Transcript...";
      await api("/api/transcripts/fetch-wispr", {
        method: "POST",
        body: {
          event_id: state.activeEventId,
          wispr_recording_id: rec.wispr_recording_id,
          recording_title: rec.title,
          recording_started_at: rec.started_at,
          recording_ended_at: rec.ended_at,
          metadata: rec.raw_metadata || {},
        },
      });
      await selectEvent(state.activeEventId);
      showToast("Complete transcript retrieved from Wispr Flow and saved.", "ok");
    } catch (err) {
      await selectEvent(state.activeEventId);
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Fetch Transcript from Wispr";
    }
  });

  $("btnLoadSampleTranscript").addEventListener("click", async () => {
    if (!state.activeEventId) return showToast("Create or select an event workspace first.", "error");
    try {
      await api(`/api/transcripts/load-sample/${state.activeEventId}`, { method: "POST" });
      await selectEvent(state.activeEventId);
      showToast("Sample Annual Prize Distribution Ceremony transcript loaded (Demo Mode).", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("manualImportForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeEventId) return showToast("Create or select an event workspace first.", "error");
    try {
      await api("/api/transcripts/import", {
        method: "POST",
        body: {
          event_id: state.activeEventId,
          recording_title: $("manualTitle").value,
          transcript_text: $("manualText").value,
          source_type: "manual_fallback",
        },
      });
      $("manualImportForm").reset();
      await selectEvent(state.activeEventId);
      showToast("Fallback transcript saved.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("uploadFileForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeEventId) return showToast("Create or select an event workspace first.", "error");
    const file = $("uploadFileInput").files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("event_id", String(state.activeEventId));
    fd.append("recording_title", $("uploadTitle").value || file.name);
    fd.append("file", file);
    try {
      await api("/api/transcripts/upload", { method: "POST", body: fd });
      $("uploadFileForm").reset();
      await selectEvent(state.activeEventId);
      showToast("Uploaded fallback transcript saved.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  async function runAnalysis() {
    if (!state.activeEventId) return showToast("Create or select an event first.", "error");
    try {
      showToast("Analysing event transcript...", "info");
      await api(`/api/intelligence/analyze/${state.activeEventId}`, { method: "POST" });
      await selectEvent(state.activeEventId);
      showToast("Event intelligence, speakers, and chronological timeline generated.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("btnAnalyzeFromCapture").addEventListener("click", async () => {
    await runAnalysis();
    switchView("intelligence");
  });
  $("btnRunAnalysis").addEventListener("click", runAnalysis);

  // Wispr Connection Controls
  $("wisprConfigForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/wispr/config", {
        method: "PUT",
        body: { mcp_server_url: $("wisprServerUrl").value },
      });
      await refreshWisprStatus();
      showToast("Wispr MCP server URL saved.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnConnectWispr").addEventListener("click", async () => {
    try {
      const res = await api("/api/wispr/connect", { method: "POST" });
      await refreshWisprStatus();
      if (res.connected) {
        showToast(res.message || "Connected to Wispr Flow MCP.", "ok");
      } else if (res.authorization_url) {
        window.open(res.authorization_url, "_blank", "noopener,noreferrer");
        showToast("Opened Wispr Flow OAuth in browser. Complete sign-in there.", "info");
        clearInterval(state.oauthPollTimer);
        state.oauthPollTimer = setInterval(async () => {
          await refreshWisprStatus();
          if (state.wisprStatus?.connected) {
            clearInterval(state.oauthPollTimer);
            showToast("Wispr Flow MCP connected and verified!", "ok");
          }
        }, 2500);
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  window.addEventListener("message", (event) => {
    if (event.data?.type === "wispr-oauth-done") {
      clearInterval(state.oauthPollTimer);
      refreshWisprStatus();
      showToast("Wispr Flow authorization completed!", "ok");
    }
  });

  $("btnTestWispr").addEventListener("click", async () => {
    try {
      const res = await api("/api/wispr/test", { method: "POST" });
      await refreshWisprStatus();
      showToast(`Connection verified! Discovered ${res.tools_count} MCP tool(s).`, "ok");
    } catch (err) {
      await refreshWisprStatus();
      showToast(err.message, "error");
    }
  });

  $("btnRefreshTools").addEventListener("click", async () => {
    try {
      await api("/api/wispr/tools?refresh=true");
      await refreshWisprStatus();
      showToast("MCP tool schemas refreshed.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("btnDisconnectWispr").addEventListener("click", async () => {
    try {
      await api("/api/wispr/disconnect", { method: "POST" });
      await refreshWisprStatus();
      showToast("Disconnected from Wispr Flow.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Speaker rename
  $("speakersList").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-save-speaker]");
    if (!btn) return;
    const spId = btn.dataset.saveSpeaker;
    const nameInput = document.querySelector(`[data-sp-name="${spId}"]`);
    const roleInput = document.querySelector(`[data-sp-role="${spId}"]`);
    try {
      await api(`/api/intelligence/speakers/${state.activeEventId}/${spId}`, {
        method: "PATCH",
        body: { display_name: nameInput.value, speaker_role: roleInput.value },
      });
      await selectEvent(state.activeEventId);
      showToast("Speaker details updated.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // News Studio Generation & Editorial Actions
  document.querySelectorAll("[data-gen-format]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.activeEventId) return showToast("Create or select an event first.", "error");
      try {
        btn.disabled = true;
        const art = await api("/api/news/generate", {
          method: "POST",
          body: {
            event_id: state.activeEventId,
            format: btn.dataset.genFormat,
            language: $("studioLanguage").value,
          },
        });
        await selectEvent(state.activeEventId);
        loadArticleIntoEditor(art);
        showToast(`Generated ${btn.textContent}.`, "ok");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });
  });

  $("editContent").addEventListener("input", updateEditorWordCount);

  $("btnSaveArticle").addEventListener("click", async () => {
    if (!state.currentArticle) return showToast("Generate or open an article first.", "error");
    try {
      const updated = await api(`/api/news/articles/${state.currentArticle.id}`, {
        method: "PATCH",
        body: {
          headline: $("editHeadline").value,
          subheadline: $("editSubheadline").value,
          dateline: $("editDateline").value,
          content: $("editContent").value,
          editorial_status: $("editStatus").value,
        },
      });
      await selectEvent(state.activeEventId);
      loadArticleIntoEditor(updated);
      showToast("Article saved.", "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  async function runEditorialAction(action, extra = {}) {
    if (!state.currentArticle) return showToast("Generate or open an article first.", "error");
    try {
      const updated = await api(`/api/news/articles/${state.currentArticle.id}/action`, {
        method: "POST",
        body: { action, ...extra },
      });
      await selectEvent(state.activeEventId);
      loadArticleIntoEditor(updated);
      showToast(`Completed editorial action: ${action.replace("_", " ")}.`, "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("btnRegenHeadline").addEventListener("click", () => runEditorialAction("regenerate_headline"));
  $("btnRegenArticle").addEventListener("click", () => runEditorialAction("regenerate_article"));
  $("btnShortenArticle").addEventListener("click", () => runEditorialAction("shorten"));
  $("btnExpandArticle").addEventListener("click", () => runEditorialAction("expand"));
  $("btnTranslateArticle").addEventListener("click", () =>
    runEditorialAction("translate", { target_language: $("translateTargetLang").value })
  );

  $("btnCopyArticle").addEventListener("click", async () => {
    if (!state.currentArticle) return showToast("No article loaded to copy.", "error");
    const text = `${$("editHeadline").value}\n\n${$("editContent").value}`;
    await navigator.clipboard.writeText(text);
    showToast("Copied article to clipboard.", "ok");
  });

  $("btnExportTxt").addEventListener("click", () => {
    if (!state.currentArticle) return showToast("Save or select an article first.", "error");
    window.location.href = `/api/news/articles/${state.currentArticle.id}/export/txt`;
  });

  $("btnExportPdf").addEventListener("click", () => {
    if (!state.currentArticle) return showToast("Save or select an article first.", "error");
    window.location.href = `/api/news/articles/${state.currentArticle.id}/export/pdf`;
  });

  $("btnRefreshReports").addEventListener("click", async () => {
    if (state.activeEventId) await selectEvent(state.activeEventId);
  });

  $("savedReportsList").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-open-article]");
    if (!btn) return;
    const id = Number(btn.dataset.openArticle);
    const found = (state.articles || []).find((a) => a.id === id);
    if (found) {
      loadArticleIntoEditor(found);
      switchView("studio");
    }
  });

  loadAllInitial();
})();
