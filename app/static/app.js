const stages = ["voice", "image_prompts", "assemble"];
const labels = {voice: "Voice", image_prompts: "Image prompts", assemble: "Assemble"};
const jobsEl = document.querySelector("#jobs"), messageEl = document.querySelector("#form-message"), createButton = document.querySelector('#job-form button[type="submit"]');
const deleteAllButton = document.querySelector("#delete-all-jobs"), deleteAllArea = document.querySelector("#delete-all-area"), jobsCountEl = document.querySelector("#jobs-count");
const jobsToggle = document.createElement("button");
jobsToggle.type = "button";
jobsToggle.className = "secondary jobs-toggle";
jobsToggle.hidden = true;
jobsEl.parentElement.insertBefore(jobsToggle, jobsEl);
const managerStates = new Map();
let isRefreshing = false;
let allJobs = [];
let showAllJobs = false;
async function api(url, options = {}) { const response = await fetch(url, {headers: {"Content-Type": "application/json"}, ...options}); const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Request failed"); return data; }
function esc(value) { const div = document.createElement("div"); div.textContent = value ?? ""; return div.innerHTML; }
function artifact(id, name, label) { return `<a class="link" target="_blank" href="/api/jobs/${id}/artifact/${name}">${label}</a>`; }
function copyFallback(article, prompt) {
  const existing = article.querySelector("[data-copy-fallback]");
  if (existing) return;
  const fallback = document.createElement("div");
  fallback.dataset.copyFallback = "";
  fallback.innerHTML = `<p class="message">အလိုအလျောက် Copy မအောင်မြင်ပါ။ အောက်က English prompt ကို ကိုယ်တိုင်ရွေးပြီး Copy လုပ်ပါ။</p><textarea readonly data-copy-fallback-text></textarea>`;
  fallback.querySelector("textarea").value = prompt;
  article.appendChild(fallback);
}
async function copyPrompt(button) {
  const prompt = decodeURIComponent(button.dataset.copyPrompt || "");
  const article = button.closest(".flow-prompt");
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard API unavailable");
    await navigator.clipboard.writeText(prompt);
    button.textContent = "Copied";
    article?.querySelector("[data-copy-message]")?.remove();
  } catch (error) {
    const area = document.createElement("textarea");
    area.value = prompt;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch (fallbackError) { copied = false; }
    area.remove();
    if (copied) {
      button.textContent = "Copied";
      return;
    }
    copyFallback(article, prompt);
  }
}
function closeLiveFlowModal() { document.querySelector("#live-flow-modal")?.remove(); }
async function confirmLiveFlow(id) {
  closeLiveFlowModal();
  const modal = document.createElement("div");
  modal.id = "live-flow-modal";
  modal.className = "live-flow-modal";
  modal.innerHTML = `<div class="live-flow-dialog" role="dialog" aria-modal="true" aria-label="Gemini live prompt အတည်ပြုချက်"><h3>Gemini နဲ့ Prompt အစစ် ထုတ်ရန်</h3><p data-live-preflight>အချက်အလက် ဖတ်နေသည်…</p><p>ဤ job ရဲ့ ဇာတ်လမ်းစာသား (script) အားလုံးကို Gemini သို့ ပို့မည် ဖြစ်သည်။ Usage အပေါ် မူတည်၍ ကုန်ကျစရိတ် ရှိနိုင်ပါသည်။ Flow ပုံများကို ထုတ်လုပ်မည် မဟုတ်ပါ — English prompt များသာ ထုတ်မည် ဖြစ်သည်။</p><p class="message">ရပြီးသား draft batches များကို ပြန်ထုတ်မည် မဟုတ်ပါ။</p><div class="button-row"><button type="button" data-live-confirm disabled>ဟုတ်ကဲ့၊ ထုတ်ရန်</button><button type="button" class="secondary" data-live-cancel>Cancel</button></div><p class="error" data-live-error></p></div>`;
  document.body.appendChild(modal);
  modal.querySelector("[data-live-cancel]").addEventListener("click", closeLiveFlowModal);
  modal.addEventListener("click", event => { if (event.target === modal) closeLiveFlowModal(); });
  const confirmButton = modal.querySelector("[data-live-confirm]"), errorEl = modal.querySelector("[data-live-error]"), preflightEl = modal.querySelector("[data-live-preflight]");
  try {
    const pre = await api(`/api/jobs/${id}/flow-prompts/live-preflight`);
    preflightEl.innerHTML = `Model: <strong>${esc(pre.model || "")}</strong><br>ကျန်ရှိ batch အရေအတွက်: <strong>${pre.remaining_batches} / ${pre.total_batches}</strong> (beat ${pre.available_beats || 0} / ${pre.total_beats})<br>H2 story bible: ${pre.h2_needed ? "live ဖြင့် အသစ်ထုတ်ရန် လိုအပ်သည် (ဤ run တွင် H2 Gemini call ပါဝင်မည်)" : "တရားဝင် live H2 bible ရှိနှင့်ပြီးဖြစ်သည် (H2 call မလိုပါ)"}<br>Visual Bible: ${pre.visual_bible_approved ? "Approve ပြီးဖြစ်သည်" : "<strong>Approve မလုပ်ရသေးပါ — အရင် Propose → ကြည့်/ပြင် → Approve လုပ်ပါ</strong>"}`;
    if (pre.running) { errorEl.textContent = "ထုတ်လုပ်နေပြီးဖြစ်သည်။ ပြီးသည်အထိ ခဏစောင့်ပါ။"; }
    else if (!pre.visual_bible_approved) { errorEl.textContent = "Visual Bible ကို အရင် Propose → ကြည့်/ပြင် → Approve လုပ်ပါ။ Approve မလုပ်သေးလျှင် Prompt ထုတ်မရပါ။"; }
    else if (!pre.can_start) { errorEl.textContent = pre.error || "စတင်၍ မရသေးပါ။"; }
    else confirmButton.disabled = false;
    confirmButton.addEventListener("click", async () => {
      confirmButton.disabled = true;
      try { await api(`/api/jobs/${id}/flow-prompts/generate-live`, {method: "POST", body: JSON.stringify({confirm: true})}); closeLiveFlowModal(); await refresh(); }
      catch (error) { errorEl.textContent = error.message; confirmButton.disabled = false; await refresh(); }
    });
  } catch (error) { preflightEl.textContent = ""; errorEl.textContent = error.message; }
}
function renderVisualBible(job) {
  const vb = job.flow_visual_bible || {};
  const status = vb.status || "none";
  const approved = status === "approved";
  const statusLabel = approved ? "Approved ✓ — Prompt ထုတ်နိုင်ပြီ" : status === "pending" ? "Pending — ကြည့်/ပြင် ပြီးမှ Approve လုပ်ပါ" : "မရှိသေးပါ — Propose လုပ်ပါ";
  const editor = vb.ready && vb.bible ? `<label>Visual Bible (JSON) — ပြင်ဆင်ပြီး Save လုပ်ပါ<textarea rows="14" data-visual-bible-json spellcheck="false">${esc(JSON.stringify(vb.bible, null, 2))}</textarea></label>` : "";
  const section = `<details class="visual-bible"><summary>Visual Bible — ${esc(statusLabel)}</summary><p>ဤ episode ရဲ့ Visual Bible (ဇာတ်ကောင် costume၊ setting layout၊ locked style) ကို အရင် Propose → ကြည့်/ပြင် → Approve လုပ်ပါ။ Approve မလုပ်သေးလျှင် Flow Prompt ထုတ်မရပါ။ ${vb.error ? `<span class="error">${esc(vb.error)}</span>` : ""}</p><div class="button-row"><button type="button" data-visual-bible-propose>${vb.ready ? "Visual Bible အသစ် ပြန်ထုတ်ရန်" : "Visual Bible Propose လုပ်ရန်"}</button>${vb.ready ? `<button type="button" class="secondary" data-visual-bible-save>ပြင်ဆင်ချက် သိမ်းရန်</button><button type="button" data-visual-bible-approve${approved ? " disabled" : ""}>Approve</button>` : ""}</div>${editor}<p class="message" data-visual-bible-message></p></details>`;
  return section;
}
function renderFlowPrompts(job) {
  const view = job.flow_prompts || {};
  const action = job.flow_live_action || {visible: false};
  const entries = Array.isArray(view.entries) ? view.entries : [];
  if (!job.flow_prompts_ready && !view.draft_ready && !action.visible) return "";
  const isDraft = !!view.draft_ready;
  let modeLabel;
  if (isDraft) modeLabel = view.draft_complete ? "Live draft — အားလုံးရ (official မဟုတ်)" : "Live draft — တစိတ်တပိုင်း (official မဟုတ်)";
  else if (view.mode === "live") modeLabel = "live";
  else modeLabel = "Offline နမူနာ — Gemini အစစ် မထုတ်ရသေးပါ";
  const total = view.total_beats || action.total_beats || 0;
  const rows = entries.map(entry => {
    const needsReview = entry.status === "needs_review";
    const entryLabel = isDraft ? (needsReview ? `<span class="flow-status warn">ပြန်စစ်ရန်</span>` : `<span class="flow-status">Copy ရနိုင်သော composed prompt</span>`) : "";
    const reason = needsReview && entry.reason ? `<p class="flow-review-reason">ပြန်စစ်ရန်: ${esc(entry.reason)}</p>` : "";
    return `<article class="flow-prompt"><div class="flow-prompt-meta"><strong>Beat ${entry.beat}</strong>${entryLabel}<span>${Number(entry.start_seconds).toFixed(2)}–${Number(entry.end_seconds).toFixed(2)}s</span></div><p class="flow-beat-text">${esc(entry.text)}</p><pre>${esc(entry.prompt)}</pre>${reason}<button type="button" class="secondary" data-copy-prompt="${encodeURIComponent(entry.prompt)}">Copy</button></article>`;
  }).join("");
  const download = job.flow_prompts_ready ? `<a class="link" href="/api/jobs/${job.id}/flow-prompts.txt">Download numbered UTF-8 prompts</a>` : isDraft ? `<a class="link" href="/api/jobs/${job.id}/flow-prompts-review-draft.txt">Download live review draft (UTF-8)</a>` : "";
  const actionButton = action.visible ? `<button type="button" data-live-flow${action.running ? " disabled" : ""}>${esc(action.label_my)}</button>` : "";
  const liveMessage = job.flow_live_status?.message_my ? `<p class="message">${esc(job.flow_live_status.message_my)}</p>` : "";
  const progressLine = isDraft ? `${entries.length} / ${total} ရရှိပြီး · ` : "";
  return `<details class="flow-prompts"><summary>Flow ပုံ Prompt များ (${progressLine}${total} beats · ${esc(modeLabel)})</summary><p>${progressLine}${total} beats · ${esc(modeLabel)} · ${download}</p>${actionButton}${liveMessage}<div class="flow-prompt-list">${rows}</div></details>`;
}
function deletePrompt(job) {
  const created = job.created_at ? new Date(job.created_at).toLocaleString() : "unknown";
  return `<div class="delete-confirm" data-delete-confirm><p>${esc(created)} · ${esc(job.status.replaceAll("_", " "))}</p><p>ဒီ job ကို အပြီးဖျက်မလား။ ဒီကွန်ပျူတာထဲက ဒီ job ရဲ့ script၊ အသံနဲ့ prompt ဖိုင်တွေပါ ပျက်သွားမယ်။ Google Drive ထဲက ဖိုင်တွေ မပျက်ပါ။</p><div class="button-row"><button type="button" data-delete-confirm-yes>Confirm</button><button type="button" class="secondary" data-delete-confirm-no>Cancel</button></div></div>`;
}

function renderDeleteButton(job) { const active = job.status === "queued" || job.status === "running"; return `<div class="job-delete" data-delete-area><button type="button" class="secondary" data-delete>${active ? "ရပ်ပြီး ဖျက်ရန်" : "Job ဖျက်ရန်"}</button></div>`; }

function renderJob(job) {
  const progress = job.progress || {}, percent = progress.total ? Math.round((progress.current / progress.total) * 100) : (job.status === "completed" ? 100 : 0);
  const stageHtml = stages.map(stage => { const item = job.stages[stage]; const gate = job.approval?.stage === stage && !job.approval.approved; const label = stage === "voice" ? "Continue" : "Approve"; const disabled = gate && stage === "voice" && job.voice_result_ready !== true ? " disabled" : ""; const action = gate ? `<button type="button" data-approve="${stage}"${disabled}>${label}</button>` : item.status === "failed" ? `<button type="button" data-resume="${stage}" class="secondary">Resume</button>` : ""; return `<div class="stage-chip"><span>${labels[stage]}</span><strong class="${item.status}">${item.status.replaceAll("_", " ")}</strong>${action}</div>`; }).join("");
  const cancel = ["queued", "running"].includes(job.status) ? `<button type="button" data-cancel class="secondary">Cancel</button>` : "";
  const progressMessage = progress.message === "queued" && ["completed", "waiting_for_approval"].includes(job.status) ? job.status === "waiting_for_approval" ? (job.approval?.stage === "voice" ? "chunks.json ထွက်ပြီးပါပြီ။ Google Drive/Colab မှာ အသံထုတ်ပြီးမှ Continue လုပ်ပါ။" : `${labels[job.approval?.stage] || "Stage"} waiting for approval`) : "Completed" : progress.message || "";
  const downloadChunks = job.voice_chunks_exists ? `<a class="button secondary" href="/api/jobs/${job.id}/voice/chunks/download">Download chunks.json</a>` : "";
  const showUpload = job.status === "waiting_for_approval" && job.approval?.stage === "voice" && !job.approval.approved;
  const player = job.voice_result_ready ? `<audio controls preload="metadata" src="/api/jobs/${job.id}/voice/narration?v=${encodeURIComponent(job.updated_at || "")}"></audio>` : "";
  const input = job.input || {};
  const scriptTitle = String(input.script || "").split("\n").map(line => line.trim()).find(Boolean) || "";
  const cardTitle = input.topic || (scriptTitle ? scriptTitle.slice(0, 60) : "Untitled story");
  const suppliedGenres = Array.isArray(input.genres) ? input.genres.filter(Boolean) : [];
  const inferredGenres = Array.isArray(job.inferred_genres) ? job.inferred_genres.filter(Boolean) : [];
  const genreText = suppliedGenres.length ? suppliedGenres.join(", ") : inferredGenres.length ? `Auto genre (H2): ${inferredGenres.join(", ")}` : "Auto genre (H2)";
  const durationText = job.duration_label_my || "Duration မသိရသေးပါ";
  const uploadSection = showUpload ? `<section class="voice-upload"><h4>Colab အသံဖိုင် ပြန်တင်ရန်</h4><label>narration.mp3<input type="file" accept=".mp3,audio/mpeg" data-voice-audio></label><label>status.json<input type="file" accept=".json,application/json" data-voice-status></label><div class="button-row"><button type="button" data-voice-upload>Upload</button><span class="message" data-voice-message></span></div>${player}</section>` : "";
  return `<article class="job" data-job-id="${job.id}"><div class="job-body"><div class="job-top"><div><h3>${esc(cardTitle)}</h3><p>${esc(genreText)} · ${esc(durationText)}</p></div><span class="pill">${job.status.replaceAll("_", " ")}</span></div><div class="progress"><div style="width:${percent}%"></div></div><small>${esc(progressMessage)} ${progress.total ? `(${progress.current}/${progress.total})` : ""}</small><div class="stages-strip">${stageHtml}</div><div class="job-actions"><button type="button" data-open>Manage</button>${downloadChunks}${cancel}${job.error ? `<p class="error">${esc(job.error)}</p>` : ""}</div>${uploadSection}${renderVisualBible(job)}${renderFlowPrompts(job)}${job.deletion_requested ? '<div class="job-delete pending">ရပ်ပြီး ဖျက်နေသည်…</div>' : renderDeleteButton(job)}</div><div class="manager" hidden></div></article>`;
}
function snapshotManager(manager) {
  return {html: manager.innerHTML, fields: [...manager.querySelectorAll("input, textarea, select")].map(input => ({value: input.value, checked: input.checked}))};
}
function restoreManager(manager, snapshot) {
  manager.innerHTML = snapshot.html;
  [...manager.querySelectorAll("input, textarea, select")].forEach((input, index) => { const saved = snapshot.fields[index]; if (!saved) return; input.value = saved.value; if ("checked" in input) input.checked = saved.checked; });
  manager.hidden = false;
}
function managerHtml(id, script, scenes) {
  const sceneText = scenes.exists ? `${scenes.beats.length} beats ready. ` + artifact(id, "scenes/flow_prompts_paste.txt", "Flow paste") + " · " + artifact(id, "scenes/flow_prompts_numbered.txt", "Numbered") + " · " + artifact(id, "scenes/scenes.md", "scenes.md") : "No scene plan yet.";
  return `<div class="manager-grid"><section><h4>Burmese script</h4><textarea data-script>${esc(script.text)}</textarea><button type="button" data-save-script>Save script</button><span class="message" data-save-message></span></section><section><h4>Scenes and Flow</h4><div class="button-row"><button type="button" data-plan>Plan scenes</button><button type="button" data-redo class="secondary">Redo beats</button></div><input data-beats placeholder="Beat numbers: 2,4"><div data-scenes>${sceneText}</div><label>Image folder path<input data-folder placeholder="C:/path/to/images"></label><button type="button" data-import>Import images</button><span class="message" data-media-message></span><div class="button-row"><button type="button" data-overlay>Preview overlays</button><button type="button" data-assemble>Assemble video</button></div><div data-media-links></div></section></div>`;
}
async function loadManager(card) {
  const id = card.dataset.jobId, manager = card.querySelector(".manager");
  if (manager.dataset.loading === "true") return;
  manager.hidden = false;
  manager.dataset.loading = "true";
  try {
    const results = await Promise.allSettled([api(`/api/jobs/${id}/script`), api(`/api/jobs/${id}/scenes`)]);
    const [scriptResult, scenesResult] = results;
    const script = scriptResult.status === "fulfilled" ? scriptResult.value : {text: ""};
    const scenes = scenesResult.status === "fulfilled" ? scenesResult.value : {exists: false, beats: []};
    const snapshot = managerStates.get(id);
    manager.innerHTML = managerHtml(id, script, scenes);
    if (snapshot) restoreManager(manager, {...snapshot, html: manager.innerHTML});
    managerStates.set(id, snapshotManager(manager));
  } finally {
    manager.dataset.loading = "false";
  }
}
function nodePath(root, target) {
  const path = [];
  let node = target;
  while (node && node !== root) {
    if (!node.parentNode) return null;
    path.unshift([...node.parentNode.childNodes].indexOf(node));
    node = node.parentNode;
  }
  return node === root ? path : null;
}
function nodeAtPath(root, path) {
  let node = root;
  for (const index of path) { node = node?.childNodes?.[index]; if (!node) return null; }
  return node;
}
function reconcileNode(current, fresh) {
  if (!current || current.nodeType !== fresh.nodeType || current.tagName !== fresh.tagName) return fresh;
  if (current.nodeType === Node.TEXT_NODE) {
    const active = document.activeElement;
    const focusedButton = active && active.tagName === "BUTTON" && active.contains(current);
    if (!focusedButton && current.data !== fresh.data) current.data = fresh.data;
    return current;
  }
  const isFormControl = ["INPUT", "TEXTAREA", "SELECT"].includes(current.tagName);
  for (const attr of [...fresh.attributes]) {
    if (isFormControl && ["value", "checked", "selected"].includes(attr.name)) continue;
    if (current.getAttribute(attr.name) !== attr.value) current.setAttribute(attr.name, attr.value);
  }
  if (!isFormControl) {
    for (const attr of [...current.attributes]) {
      if (fresh.hasAttribute(attr.name)) continue;
      if (current.tagName === "DETAILS" && attr.name === "open") continue;  // keep user's open panel
      current.removeAttribute(attr.name);
    }
  }
  const currentChildren = [...current.childNodes], freshChildren = [...fresh.childNodes];
  const aligned = currentChildren.length === freshChildren.length && currentChildren.every((child, index) => child.nodeType === freshChildren[index].nodeType && child.tagName === freshChildren[index].tagName);
  if (aligned) currentChildren.forEach((child, index) => reconcileNode(child, freshChildren[index]));
  else current.replaceChildren(...freshChildren);
  return current;
}
function updateJobCard(card, job) {
  // In-place reconciliation: unchanged subtrees keep their exact DOM nodes,
  // so focus, selection, open panels and scroll survive polling. The old
  // code replaced the whole card body on every poll for cards without a
  // flow section, detaching the focused button every 3 seconds.
  const rendered = document.createElement("div");
  rendered.innerHTML = renderJob(job);
  const freshBody = rendered.firstElementChild?.querySelector(".job-body");
  const currentBody = card.querySelector(":scope > .job-body");
  if (!currentBody || !freshBody) return;
  const active = document.activeElement;
  const focusedInside = !!(active && card.contains(active));
  const path = focusedInside ? nodePath(card, active) : null;
  const selection = active && ["INPUT", "TEXTAREA"].includes(active.tagName) ? [active.selectionStart, active.selectionEnd] : null;
  const flowList = currentBody.querySelector(":scope > .flow-prompts .flow-prompt-list");
  const flowScrollTop = flowList?.scrollTop || 0;
  reconcileNode(currentBody, freshBody);
  const updatedFlowList = currentBody.querySelector(":scope > .flow-prompts .flow-prompt-list");
  if (updatedFlowList && updatedFlowList !== flowList) updatedFlowList.scrollTop = flowScrollTop;
  if (focusedInside && path && !card.contains(active)) {
    const replacement = nodeAtPath(card, path);
    if (replacement?.focus) {
      replacement.focus({preventScroll: true});
      if (selection && replacement.setSelectionRange) { try { replacement.setSelectionRange(selection[0], selection[1]); } catch (error) { /* type does not support selection */ } }
    }
  }
}
function syncJobs(jobs) {
  const wanted = new Set(jobs.map(job => job.id));
  [...jobsEl.querySelectorAll(":scope > .job")].forEach(card => {
    if (!wanted.has(card.dataset.jobId)) card.remove();
  });
  const empty = jobsEl.querySelector(":scope > .empty");
  if (jobs.length && empty) empty.remove();
  if (!jobs.length && !jobsEl.querySelector(":scope > .empty")) jobsEl.innerHTML = "<p class='empty'>No jobs yet.</p>";
  for (const job of jobs) {
    const card = jobsEl.querySelector(`[data-job-id="${CSS.escape(job.id)}"]`);
    if (card) updateJobCard(card, job);
    else jobsEl.insertAdjacentHTML("beforeend", renderJob(job));
  }
}
function renderVisibleJobs() {
  if (jobsCountEl) jobsCountEl.textContent = `(${allJobs.length})`;
  if (deleteAllButton) deleteAllButton.disabled = allJobs.length === 0;
  jobsToggle.hidden = allJobs.length <= 10;
  jobsToggle.textContent = showAllJobs ? "Show recent 10" : `Show all (${allJobs.length})`;
  syncJobs(showAllJobs ? allJobs : allJobs.slice(0, 10));
}
async function refresh() {
  if (isRefreshing) return;
  isRefreshing = true;
  try {
    allJobs = await api("/api/jobs");
    // Never overwrite the Visual Bible editor while the owner is editing it.
    const editingVisualBible = document.activeElement?.matches?.("[data-visual-bible-json]");
    if (!editingVisualBible) renderVisibleJobs();
  } catch (error) { console.error("Job refresh failed", error); }
  finally { isRefreshing = false; }
}
document.querySelector("#job-form").addEventListener("submit", async event => { event.preventDefault(); createButton.disabled = true; messageEl.textContent = "Queued…"; try { const script = document.querySelector("#script").value.trim(); if (!script) { messageEl.textContent = "ဇာတ်လမ်းစာသား ထည့်ပေးပါ"; return; } await api("/api/jobs", {method: "POST", body: JSON.stringify({script})}); messageEl.textContent = "Job started"; await refresh(); } catch (error) { messageEl.textContent = error.message; } finally { createButton.disabled = false; } });
document.querySelector("#refresh").addEventListener("click", refresh);
jobsToggle.addEventListener("click", () => { showAllJobs = !showAllJobs; renderVisibleJobs(); });
let deleteAllRetryIds = [];
async function runDeleteAll(ids, area) {
  const result = await api("/api/jobs/delete-all", {method: "POST", body: JSON.stringify({job_ids: ids, confirm: true})});
  deleteAllRetryIds = (result.results || []).filter(item => item.status !== "deleted").map(item => item.id);
  const retry = deleteAllRetryIds.length ? `<div class="button-row"><button type="button" class="secondary" data-delete-all-retry>မအောင်မြင်သေးသည်များကို ထပ်ဖျက်ရန် (${deleteAllRetryIds.length})</button></div>` : "";
  area.innerHTML = `<p class="message">ဖျက်ပြီးပါပြီ: ${result.deleted} · စောင့်နေသည် (လုပ်ဆောင်နေဆဲ): ${result.pending} · မအောင်မြင်ပါ: ${result.failed} (စုစုပေါင်း ${result.requested})</p>${retry}`;
  const retryButton = area.querySelector("[data-delete-all-retry]");
  if (retryButton) retryButton.addEventListener("click", async () => { retryButton.disabled = true; try { await runDeleteAll([...deleteAllRetryIds], area); } catch (error) { area.insertAdjacentHTML("beforeend", `<p class="error">${esc(error.message)}</p>`); retryButton.disabled = false; } await refresh(); });
  await refresh();
  return result;
}
function closeDeleteAllDialog() { document.querySelector("#delete-all-dialog")?.remove(); }
deleteAllButton?.addEventListener("click", async () => {
  deleteAllArea.innerHTML = "";
  let snapshot;
  try { snapshot = await api("/api/jobs/delete-all/preflight"); }
  catch (error) { deleteAllArea.innerHTML = `<p class="error">${esc(error.message)}</p>`; return; }
  if (!snapshot.count) { deleteAllArea.innerHTML = `<p class="message">ဖျက်ရန် job မရှိပါ။</p>`; return; }
  // The snapshot is fixed at dialog-open time; polling may discover new
  // jobs afterwards, but they are never added to this confirmation.
  const snapshotIds = [...snapshot.ids];
  const dialog = document.createElement("div");
  dialog.id = "delete-all-dialog";
  dialog.className = "confirm-modal";
  dialog.innerHTML = `<div class="confirm-dialog" role="alertdialog" aria-modal="true" aria-labelledby="delete-all-title"><p id="delete-all-title"><strong>Job ${snapshot.count} ခုလုံးကို အပြီးဖျက်မလား?</strong></p><p>ဒီကွန်ပျူတာထဲက job ဖိုင်တွေ ပျက်သွားမယ်။ Google Drive ဖိုင်တွေ မပျက်ပါ။</p><div class="button-row dialog-actions"><button type="button" class="secondary" data-delete-all-cancel>Cancel</button><button type="button" class="danger" data-delete-all-ok>OK</button></div></div>`;
  document.body.appendChild(dialog);
  const cancelButton = dialog.querySelector("[data-delete-all-cancel]"), okButton = dialog.querySelector("[data-delete-all-ok]");
  let sending = false;
  const onKeydown = event => { if (event.key === "Escape" && !sending) closeDeleteAllDialog(); };
  document.addEventListener("keydown", onKeydown, true);
  const observer = new MutationObserver(() => { if (!document.body.contains(dialog)) document.removeEventListener("keydown", onKeydown, true); });
  observer.observe(document.body, {childList: true});
  cancelButton.addEventListener("click", () => { if (!sending) closeDeleteAllDialog(); });
  okButton.addEventListener("click", async () => {
    if (sending) return;  // exactly one deletion request per confirmation
    sending = true;
    okButton.disabled = true;
    cancelButton.disabled = true;
    closeDeleteAllDialog();
    try { await runDeleteAll(snapshotIds, deleteAllArea); }
    catch (error) { deleteAllArea.innerHTML = `<p class="error">${esc(error.message)}</p>`; await refresh(); }
  });
  cancelButton.focus();  // safe default: Enter/Space must not delete
});
jobsEl.addEventListener("click", async event => { const button = event.target, card = button.closest(".job"), id = card?.dataset.jobId; if (!id) return; try { if (button.dataset.liveFlow !== undefined) { await confirmLiveFlow(id); return; } if (button.dataset.visualBiblePropose !== undefined) { const message = card.querySelector("[data-visual-bible-message]"); if (!window.confirm("Visual Bible ကို Gemini ဖြင့် ထုတ်မည် ဖြစ်သည် (live mode ဆိုလျှင် ကုန်ကျစရိတ် ရှိနိုင်ပါသည်)။ ထုတ်မလား?")) return; button.disabled = true; try { await api(`/api/jobs/${id}/visual-bible/propose`, {method: "POST", body: JSON.stringify({confirm: true, force: true})}); await refresh(); const fresh = jobsEl.querySelector(`[data-job-id="${CSS.escape(id)}"] [data-visual-bible-message]`); if (fresh) fresh.textContent = "Visual Bible ရပါပြီ။ ကြည့်/ပြင်ပြီး Approve လုပ်ပါ။"; } catch (error) { button.disabled = false; if (message) message.textContent = error.message; } return; } if (button.dataset.visualBibleSave !== undefined) { const message = card.querySelector("[data-visual-bible-message]"); let bible; try { bible = JSON.parse(card.querySelector("[data-visual-bible-json]").value); } catch (parseError) { if (message) message.textContent = "JSON မမှန်ကန်ပါ: " + parseError.message; return; } button.disabled = true; try { await api(`/api/jobs/${id}/visual-bible`, {method: "PUT", body: JSON.stringify({bible})}); await refresh(); const fresh = jobsEl.querySelector(`[data-job-id="${CSS.escape(id)}"] [data-visual-bible-message]`); if (fresh) fresh.textContent = "သိမ်းပြီးပါပြီ။ Approve ပြန်လုပ်ရန် လိုအပ်သည်။"; } catch (error) { button.disabled = false; if (message) message.textContent = error.message; } return; } if (button.dataset.visualBibleApprove !== undefined) { const message = card.querySelector("[data-visual-bible-message]"); button.disabled = true; try { await api(`/api/jobs/${id}/visual-bible/approve`, {method: "POST", body: JSON.stringify({confirm: true})}); await refresh(); const fresh = jobsEl.querySelector(`[data-job-id="${CSS.escape(id)}"] [data-visual-bible-message]`); if (fresh) fresh.textContent = "Approve ပြီးပါပြီ။ Flow Prompt ထုတ်နိုင်ပါပြီ။"; } catch (error) { button.disabled = false; if (message) message.textContent = error.message; } return; } if (button.dataset.copyPrompt !== undefined) { await copyPrompt(button); return; } if (button.dataset.delete !== undefined) { const area = card.querySelector("[data-delete-area]"); area.innerHTML = deletePrompt(allJobs.find(job => job.id === id) || {created_at: "", status: "unknown"}); return; } if (button.dataset.deleteConfirmNo !== undefined) { card.querySelector("[data-delete-area]").innerHTML = '<button type="button" class="secondary" data-delete>Job ဖျက်ရန်</button>'; return; } if (button.dataset.deleteConfirmYes !== undefined) { if (button.disabled) return; button.disabled = true; try { const result = await api(`/api/jobs/${id}`, {method: "DELETE"}); if (result.pending) { card.querySelector("[data-delete-area]").innerHTML = '<div class="job-delete pending">ရပ်ပြီး ဖျက်နေသည်…</div>'; } else { allJobs = allJobs.filter(job => job.id !== id); renderVisibleJobs(); } } catch (error) { button.disabled = false; card.querySelector("[data-delete-area]").insertAdjacentHTML("beforeend", `<p class="error">${esc(error.message)}</p>`); } return; } if (button.dataset.open !== undefined) return loadManager(card); if (button.dataset.saveIdeas !== undefined) { const ideas = card.querySelector("[data-ideas]").value.split("\n").map(idea => idea.trim()).filter(Boolean); await api(`/api/jobs/${id}/ideas`, {method: "PUT", body: JSON.stringify({title: card.querySelector("[data-ideas-title]").value, ideas})}); card.querySelector("[data-ideas-message]").textContent = "Saved"; return; } if (button.dataset.saveScript !== undefined) { await api(`/api/jobs/${id}/script`, {method: "PUT", body: JSON.stringify({text: card.querySelector("[data-script]").value})}); card.querySelector("[data-save-message]").textContent = "Saved"; return; } if (button.dataset.plan !== undefined) { const result = await api(`/api/jobs/${id}/scenes/plan`, {method: "POST"}); card.querySelector("[data-scenes]").innerHTML = `${result.beats.length} beats ready. ` + artifact(id, "scenes/flow_prompts_paste.txt", "Flow paste") + " · " + artifact(id, "scenes/flow_prompts_numbered.txt", "Numbered") + " · " + artifact(id, "scenes/scenes.md", "scenes.md"); return; } if (button.dataset.redo !== undefined) { const beats = card.querySelector("[data-beats]").value.split(",").map(x => Number(x.trim())).filter(Boolean); await api(`/api/jobs/${id}/scenes/redo`, {method: "POST", body: JSON.stringify({beats})}); card.querySelector("[data-media-message]").textContent = "Redo prompts saved"; return; } if (button.dataset.import !== undefined) { const result = await api(`/api/jobs/${id}/images/import`, {method: "POST", body: JSON.stringify({folder: card.querySelector("[data-folder]").value})}); card.querySelector("[data-media-message]").textContent = `Imported ${result.imported}; missing ${result.missing}; extra ${result.extra}`; return; } if (button.dataset.overlay !== undefined) { await api(`/api/jobs/${id}/overlay/preview`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = artifact(id, "scenes/overlay_bottom_left.png", "Bottom-left overlay") + " · " + artifact(id, "scenes/overlay_center.png", "Center overlay"); return; } if (button.dataset.assemble !== undefined) { const result = await api(`/api/jobs/${id}/assemble`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = result.video_file ? artifact(id, "video.mp4", "Open video") : esc(result.status); return; } if (button.dataset.voiceUpload !== undefined) { const message = card.querySelector("[data-voice-message]"); const audioFile = card.querySelector("[data-voice-audio]").files[0]; const statusFile = card.querySelector("[data-voice-status]").files[0]; if (!audioFile || !statusFile) { message.textContent = "narration.mp3 နှင့် status.json ဖိုင် နှစ်ခုလုံး ရွေးပေးပါ။"; return; } const form = new FormData(); form.append("narration", audioFile); form.append("status", statusFile); let response; try { response = await fetch(`/api/jobs/${id}/voice/upload`, {method: "POST", body: form}); } catch (error) { message.textContent = "ဖိုင်တင်၍ မရပါ။ ထပ်စမ်းကြည့်ပါ။"; return; } const data = await response.json().catch(() => ({})); if (!response.ok) { message.textContent = data.detail || "ဖိုင်တင်၍ မရပါ။"; return; } await refresh(); const updatedCard = jobsEl.querySelector(`[data-job-id="${CSS.escape(id)}"]`); const freshMessage = updatedCard?.querySelector("[data-voice-message]"); if (freshMessage) freshMessage.textContent = "အသံဖိုင်နှင့် timing data တင်ပြီးပါပြီ။ နားထောင်ပြီး အဆင်ပြေမှ Continue နှိပ်ပါ။"; return; } const action = button.dataset.approve ? `stages/${button.dataset.approve}/approve` : button.dataset.resume ? `stages/${button.dataset.resume}/resume` : button.dataset.cancel !== undefined ? "cancel" : null; if (action) { await api(`/api/jobs/${id}/${action}`, {method: "POST"}); await refresh(); } } catch (error) { alert(error.message); } });
refresh(); setInterval(refresh, 3000);
