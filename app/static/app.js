const stages = ["voice", "image_prompts", "assemble"];
const labels = {voice: "Voice", image_prompts: "Image prompts", assemble: "Assemble"};
const jobsEl = document.querySelector("#jobs"), messageEl = document.querySelector("#form-message"), createButton = document.querySelector("#job-form button");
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
function flowPromptSignature(flow) {
  return [...flow.querySelectorAll(".flow-prompt pre")].map(prompt => prompt.textContent).join("\u0000");
}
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
function renderFlowPrompts(job) {
  if (!job.flow_prompts_ready || !job.flow_prompts) return "";
  const view = job.flow_prompts;
  const modeLabel = view.mode === "live" ? "live" : "Offline နမူနာ — Gemini အစစ် မထုတ်ရသေးပါ";
  const rows = view.entries.map(entry => `<article class="flow-prompt"><div class="flow-prompt-meta"><strong>Beat ${entry.beat}</strong><span>${Number(entry.start_seconds).toFixed(2)}–${Number(entry.end_seconds).toFixed(2)}s</span></div><p class="flow-beat-text">${esc(entry.text)}</p><pre>${esc(entry.prompt)}</pre><button class="secondary" data-copy-prompt="${encodeURIComponent(entry.prompt)}">Copy</button></article>`).join("");
  return `<details class="flow-prompts"><summary>Flow ပုံ Prompt များ (${view.total_beats} beats · ${esc(modeLabel)})</summary><p>${view.total_beats} beats · ${esc(modeLabel)} · <a class="link" href="/api/jobs/${job.id}/flow-prompts.txt">Download numbered UTF-8 prompts</a></p><div class="flow-prompt-list">${rows}</div></details>`;
}
function deletePrompt(job) {
  const created = job.created_at ? new Date(job.created_at).toLocaleString() : "unknown";
  return `<div class="delete-confirm" data-delete-confirm><p>${esc(created)} · ${esc(job.status.replaceAll("_", " "))}</p><p>ဒီ job ကို အပြီးဖျက်မလား။ ဒီကွန်ပျူတာထဲက ဒီ job ရဲ့ script၊ အသံနဲ့ prompt ဖိုင်တွေပါ ပျက်သွားမယ်။ Google Drive ထဲက ဖိုင်တွေ မပျက်ပါ။</p><div class="button-row"><button data-delete-confirm-yes>Confirm</button><button class="secondary" data-delete-confirm-no>Cancel</button></div></div>`;
}

function renderDeleteButton(job) { const active = job.status === "queued" || job.status === "running"; return `<div class="job-delete" data-delete-area><button class="secondary" data-delete>${active ? "ရပ်ပြီး ဖျက်ရန်" : "Job ဖျက်ရန်"}</button></div>`; }

function renderJob(job) {
  const progress = job.progress || {}, percent = progress.total ? Math.round((progress.current / progress.total) * 100) : (job.status === "completed" ? 100 : 0);
  const stageHtml = stages.map(stage => { const item = job.stages[stage]; const gate = job.approval?.stage === stage && !job.approval.approved; const label = stage === "voice" ? "Continue" : "Approve"; const disabled = gate && stage === "voice" && job.voice_result_ready !== true ? " disabled" : ""; const action = gate ? `<button data-approve="${stage}"${disabled}>${label}</button>` : item.status === "failed" ? `<button data-resume="${stage}" class="secondary">Resume</button>` : ""; return `<div class="stage-chip"><span>${labels[stage]}</span><strong class="${item.status}">${item.status.replaceAll("_", " ")}</strong>${action}</div>`; }).join("");
  const cancel = ["queued", "running"].includes(job.status) ? `<button data-cancel class="secondary">Cancel</button>` : "";
  const progressMessage = progress.message === "queued" && ["completed", "waiting_for_approval"].includes(job.status) ? job.status === "waiting_for_approval" ? (job.approval?.stage === "voice" ? "chunks.json ထွက်ပြီးပါပြီ။ Google Drive/Colab မှာ အသံထုတ်ပြီးမှ Continue လုပ်ပါ။" : `${labels[job.approval?.stage] || "Stage"} waiting for approval`) : "Completed" : progress.message || "";
  const downloadChunks = job.voice_chunks_exists ? `<a class="button secondary" href="/api/jobs/${job.id}/voice/chunks/download">Download chunks.json</a>` : "";
  const showUpload = job.status === "waiting_for_approval" && job.approval?.stage === "voice" && !job.approval.approved;
  const player = job.voice_result_ready ? `<audio controls preload="metadata" src="/api/jobs/${job.id}/voice/narration?v=${encodeURIComponent(job.updated_at || "")}"></audio>` : "";
  const uploadSection = showUpload ? `<section class="voice-upload"><h4>Colab အသံဖိုင် ပြန်တင်ရန်</h4><label>narration.mp3<input type="file" accept=".mp3,audio/mpeg" data-voice-audio></label><label>status.json<input type="file" accept=".json,application/json" data-voice-status></label><div class="button-row"><button data-voice-upload>Upload</button><span class="message" data-voice-message></span></div>${player}</section>` : "";
  return `<article class="job" data-job-id="${job.id}"><div class="job-body"><div class="job-top"><div><h3>${esc(job.input.topic || "Untitled story")}</h3><p>${esc(job.input.genres.join(", "))} · ${job.input.duration_minutes} min</p></div><span class="pill">${job.status.replaceAll("_", " ")}</span></div><div class="progress"><div style="width:${percent}%"></div></div><small>${esc(progressMessage)} ${progress.total ? `(${progress.current}/${progress.total})` : ""}</small><div class="stages-strip">${stageHtml}</div><div class="job-actions"><button data-open>Manage</button>${downloadChunks}${cancel}${job.error ? `<p class="error">${esc(job.error)}</p>` : ""}</div>${uploadSection}${renderFlowPrompts(job)}${job.deletion_requested ? '<div class="job-delete pending">ရပ်ပြီး ဖျက်နေသည်…</div>' : renderDeleteButton(job)}</div><div class="manager" hidden></div></article>`;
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
  return `<div class="manager-grid"><section><h4>Burmese script</h4><textarea data-script>${esc(script.text)}</textarea><button data-save-script>Save script</button><span class="message" data-save-message></span></section><section><h4>Scenes and Flow</h4><div class="button-row"><button data-plan>Plan scenes</button><button data-redo class="secondary">Redo beats</button></div><input data-beats placeholder="Beat numbers: 2,4"><div data-scenes>${sceneText}</div><label>Image folder path<input data-folder placeholder="C:/path/to/images"></label><button data-import>Import images</button><span class="message" data-media-message></span><div class="button-row"><button data-overlay>Preview overlays</button><button data-assemble>Assemble video</button></div><div data-media-links></div></section></div>`;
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
function updateJobCard(card, job) {
  const rendered = document.createElement("div");
  rendered.innerHTML = renderJob(job);
  const freshCard = rendered.firstElementChild;
  const freshBody = freshCard.querySelector(".job-body");
  const currentBody = card.querySelector(":scope > .job-body");
  if (!currentBody) return;
  const currentFlow = currentBody.querySelector(":scope > .flow-prompts");
  const freshFlow = freshBody.querySelector(":scope > .flow-prompts");
  if (currentFlow && freshFlow && flowPromptSignature(currentFlow) === flowPromptSignature(freshFlow)) {
    const currentChildren = [...currentBody.children];
    const freshChildren = [...freshBody.children];
    for (let index = 0; index < freshChildren.length; index += 1) {
      if (freshChildren[index] === freshFlow) continue;
      if (currentChildren[index]?.outerHTML !== freshChildren[index].outerHTML) {
        currentChildren[index]?.replaceWith(freshChildren[index]);
      }
    }
    while (currentBody.children.length > freshChildren.length) currentBody.lastElementChild.remove();
    if (currentFlow !== currentBody.children[freshChildren.indexOf(freshFlow)]) {
      currentBody.children[freshChildren.indexOf(freshFlow)]?.replaceWith(currentFlow);
    }
    return;
  }
  const flowWasOpen = currentFlow?.open === true;
  const flowScrollTop = currentFlow?.querySelector(".flow-prompt-list")?.scrollTop || 0;
  currentBody.replaceChildren(...freshBody.childNodes);
  if (flowWasOpen) {
    const updatedFlow = currentBody.querySelector(":scope > .flow-prompts");
    if (updatedFlow) {
      updatedFlow.open = true;
      const promptList = updatedFlow.querySelector(".flow-prompt-list");
      if (promptList) promptList.scrollTop = flowScrollTop;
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
  jobsToggle.hidden = allJobs.length <= 10;
  jobsToggle.textContent = showAllJobs ? "Show recent 10" : `Show all (${allJobs.length})`;
  syncJobs(showAllJobs ? allJobs : allJobs.slice(0, 10));
}
async function refresh() {
  if (isRefreshing) return;
  isRefreshing = true;
  try {
    allJobs = await api("/api/jobs");
    renderVisibleJobs();
  } catch (error) { console.error("Job refresh failed", error); }
  finally { isRefreshing = false; }
}
document.querySelector("#job-form").addEventListener("submit", async event => { event.preventDefault(); createButton.disabled = true; messageEl.textContent = "Queued…"; try { const genres = [...document.querySelector("#genres").selectedOptions].map(o => o.value); const script = document.querySelector("#script").value.trim(); if (!script) { messageEl.textContent = "ဇာတ်လမ်းစာသား ထည့်ပေးပါ"; return; } await api("/api/jobs", {method: "POST", body: JSON.stringify({genres, duration_minutes: Number(document.querySelector("#duration").value), topic: document.querySelector("#topic").value || null, script})}); messageEl.textContent = "Job started"; await refresh(); } catch (error) { messageEl.textContent = error.message; } finally { createButton.disabled = false; } });
document.querySelector("#refresh").addEventListener("click", refresh);
jobsToggle.addEventListener("click", () => { showAllJobs = !showAllJobs; renderVisibleJobs(); });
jobsEl.addEventListener("click", async event => { const button = event.target, card = button.closest(".job"), id = card?.dataset.jobId; if (!id) return; try { if (button.dataset.copyPrompt !== undefined) { await copyPrompt(button); return; } if (button.dataset.delete !== undefined) { const area = card.querySelector("[data-delete-area]"); area.innerHTML = deletePrompt(allJobs.find(job => job.id === id) || {created_at: "", status: "unknown"}); return; } if (button.dataset.deleteConfirmNo !== undefined) { card.querySelector("[data-delete-area]").innerHTML = '<button class="secondary" data-delete>Job ဖျက်ရန်</button>'; return; } if (button.dataset.deleteConfirmYes !== undefined) { if (button.disabled) return; button.disabled = true; try { const result = await api(`/api/jobs/${id}`, {method: "DELETE"}); if (result.pending) { card.querySelector("[data-delete-area]").innerHTML = '<div class="job-delete pending">ရပ်ပြီး ဖျက်နေသည်…</div>'; } else { allJobs = allJobs.filter(job => job.id !== id); renderVisibleJobs(); } } catch (error) { button.disabled = false; card.querySelector("[data-delete-area]").insertAdjacentHTML("beforeend", `<p class="error">${esc(error.message)}</p>`); } return; } if (button.dataset.open !== undefined) return loadManager(card); if (button.dataset.saveIdeas !== undefined) { const ideas = card.querySelector("[data-ideas]").value.split("\n").map(idea => idea.trim()).filter(Boolean); await api(`/api/jobs/${id}/ideas`, {method: "PUT", body: JSON.stringify({title: card.querySelector("[data-ideas-title]").value, ideas})}); card.querySelector("[data-ideas-message]").textContent = "Saved"; return; } if (button.dataset.saveScript !== undefined) { await api(`/api/jobs/${id}/script`, {method: "PUT", body: JSON.stringify({text: card.querySelector("[data-script]").value})}); card.querySelector("[data-save-message]").textContent = "Saved"; return; } if (button.dataset.plan !== undefined) { const result = await api(`/api/jobs/${id}/scenes/plan`, {method: "POST"}); card.querySelector("[data-scenes]").innerHTML = `${result.beats.length} beats ready. ` + artifact(id, "scenes/flow_prompts_paste.txt", "Flow paste") + " · " + artifact(id, "scenes/flow_prompts_numbered.txt", "Numbered") + " · " + artifact(id, "scenes/scenes.md", "scenes.md"); return; } if (button.dataset.redo !== undefined) { const beats = card.querySelector("[data-beats]").value.split(",").map(x => Number(x.trim())).filter(Boolean); await api(`/api/jobs/${id}/scenes/redo`, {method: "POST", body: JSON.stringify({beats})}); card.querySelector("[data-media-message]").textContent = "Redo prompts saved"; return; } if (button.dataset.import !== undefined) { const result = await api(`/api/jobs/${id}/images/import`, {method: "POST", body: JSON.stringify({folder: card.querySelector("[data-folder]").value})}); card.querySelector("[data-media-message]").textContent = `Imported ${result.imported}; missing ${result.missing}; extra ${result.extra}`; return; } if (button.dataset.overlay !== undefined) { await api(`/api/jobs/${id}/overlay/preview`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = artifact(id, "scenes/overlay_bottom_left.png", "Bottom-left overlay") + " · " + artifact(id, "scenes/overlay_center.png", "Center overlay"); return; } if (button.dataset.assemble !== undefined) { const result = await api(`/api/jobs/${id}/assemble`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = result.video_file ? artifact(id, "video.mp4", "Open video") : esc(result.status); return; } if (button.dataset.voiceUpload !== undefined) { const message = card.querySelector("[data-voice-message]"); const audioFile = card.querySelector("[data-voice-audio]").files[0]; const statusFile = card.querySelector("[data-voice-status]").files[0]; if (!audioFile || !statusFile) { message.textContent = "narration.mp3 နှင့် status.json ဖိုင် နှစ်ခုလုံး ရွေးပေးပါ။"; return; } const form = new FormData(); form.append("narration", audioFile); form.append("status", statusFile); let response; try { response = await fetch(`/api/jobs/${id}/voice/upload`, {method: "POST", body: form}); } catch (error) { message.textContent = "ဖိုင်တင်၍ မရပါ။ ထပ်စမ်းကြည့်ပါ။"; return; } const data = await response.json().catch(() => ({})); if (!response.ok) { message.textContent = data.detail || "ဖိုင်တင်၍ မရပါ။"; return; } await refresh(); const updatedCard = jobsEl.querySelector(`[data-job-id="${CSS.escape(id)}"]`); const freshMessage = updatedCard?.querySelector("[data-voice-message]"); if (freshMessage) freshMessage.textContent = "အသံဖိုင်နှင့် timing data တင်ပြီးပါပြီ။ နားထောင်ပြီး အဆင်ပြေမှ Continue နှိပ်ပါ။"; return; } const action = button.dataset.approve ? `stages/${button.dataset.approve}/approve` : button.dataset.resume ? `stages/${button.dataset.resume}/resume` : button.dataset.cancel !== undefined ? "cancel" : null; if (action) { await api(`/api/jobs/${id}/${action}`, {method: "POST"}); await refresh(); } } catch (error) { alert(error.message); } });
refresh(); setInterval(refresh, 3000);
