const stages = ["research", "ideas", "script", "image_prompts", "voice", "assemble"];
const labels = {research: "Research", ideas: "Ideas", script: "Script", image_prompts: "Image prompts", voice: "Voice", assemble: "Assemble"};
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
function renderJob(job) {
  const progress = job.progress || {}, percent = progress.total ? Math.round((progress.current / progress.total) * 100) : (job.status === "completed" ? 100 : 0);
  const stageHtml = stages.map(stage => { const item = job.stages[stage]; const action = job.approval?.stage === stage && !job.approval.approved ? `<button data-approve="${stage}">Approve</button>` : item.status === "failed" ? `<button data-resume="${stage}" class="secondary">Resume</button>` : ""; return `<div class="stage-chip"><span>${labels[stage]}</span><strong class="${item.status}">${item.status.replaceAll("_", " ")}</strong>${action}</div>`; }).join("");
  const cancel = ["queued", "running"].includes(job.status) ? `<button data-cancel class="secondary">Cancel</button>` : "";
  const progressMessage = progress.message === "queued" && ["completed", "waiting_for_approval"].includes(job.status) ? job.status === "waiting_for_approval" ? `${labels[job.approval?.stage] || "Stage"} waiting for approval` : "Completed" : progress.message || "";
  const research = job.research_summary ? `<div class="research"><strong>Research summary</strong><p>${esc(job.research_summary)}</p></div>` : "";
  return `<article class="job" data-job-id="${job.id}"><div class="job-body"><div class="job-top"><div><h3>${esc(job.input.topic || "Untitled story")}</h3><p>${esc(job.input.genres.join(", "))} · ${job.input.duration_minutes} min</p></div><span class="pill">${job.status.replaceAll("_", " ")}</span></div><div class="progress"><div style="width:${percent}%"></div></div><small>${esc(progressMessage)} ${progress.total ? `(${progress.current}/${progress.total})` : ""}</small>${research}<div class="stages-strip">${stageHtml}</div><div class="job-actions"><button data-open>Manage</button>${cancel}${job.error ? `<p class="error">${esc(job.error)}</p>` : ""}</div></div><div class="manager" hidden></div></article>`;
}
function snapshotManager(manager) {
  return {html: manager.innerHTML, fields: [...manager.querySelectorAll("input, textarea, select")].map(input => ({value: input.value, checked: input.checked}))};
}
function restoreManager(manager, snapshot) {
  manager.innerHTML = snapshot.html;
  [...manager.querySelectorAll("input, textarea, select")].forEach((input, index) => { const saved = snapshot.fields[index]; if (!saved) return; input.value = saved.value; if ("checked" in input) input.checked = saved.checked; });
  manager.hidden = false;
}
function managerHtml(id, script, ideas, scenes) {
  const sceneText = scenes.exists ? `${scenes.beats.length} beats ready. ` + artifact(id, "scenes/flow_prompts_paste.txt", "Flow paste") + " · " + artifact(id, "scenes/flow_prompts_numbered.txt", "Numbered") + " · " + artifact(id, "scenes/scenes.md", "scenes.md") : "No scene plan yet.";
  const ideaText = (ideas.ideas || []).map(idea => typeof idea === "string" ? idea : JSON.stringify(idea, null, 2)).join("\n");
  return `<div class="manager-grid"><section><h4>Ideas</h4><label>Title<input data-ideas-title value="${esc(ideas.title)}"></label><label>Story ideas<textarea data-ideas placeholder="One idea per line">${esc(ideaText)}</textarea></label><button data-save-ideas>Save ideas</button><span class="message" data-ideas-message></span></section><section><h4>Burmese script</h4><textarea data-script>${esc(script.text)}</textarea><button data-save-script>Save script</button><span class="message" data-save-message></span></section><section><h4>Scenes and Flow</h4><div class="button-row"><button data-plan>Plan scenes</button><button data-redo class="secondary">Redo beats</button></div><input data-beats placeholder="Beat numbers: 2,4"><div data-scenes>${sceneText}</div><label>Image folder path<input data-folder placeholder="C:/path/to/images"></label><button data-import>Import images</button><span class="message" data-media-message></span><div class="button-row"><button data-overlay>Preview overlays</button><button data-assemble>Assemble video</button></div><div data-media-links></div></section></div>`;
}
async function loadManager(card) {
  const id = card.dataset.jobId, manager = card.querySelector(".manager");
  if (manager.dataset.loading === "true") return;
  manager.hidden = false;
  manager.dataset.loading = "true";
  try {
    const results = await Promise.allSettled([api(`/api/jobs/${id}/script`), api(`/api/jobs/${id}/ideas`), api(`/api/jobs/${id}/scenes`)]);
    const [scriptResult, ideasResult, scenesResult] = results;
    const script = scriptResult.status === "fulfilled" ? scriptResult.value : {text: ""};
    const ideas = ideasResult.status === "fulfilled" ? ideasResult.value : {title: "", ideas: []};
    const scenes = scenesResult.status === "fulfilled" ? scenesResult.value : {exists: false, beats: []};
    const snapshot = managerStates.get(id);
    manager.innerHTML = managerHtml(id, script, ideas, scenes);
    if (snapshot) restoreManager(manager, {...snapshot, html: manager.innerHTML});
    managerStates.set(id, snapshotManager(manager));
  } finally {
    manager.dataset.loading = "false";
  }
}
function updateJobCard(card, job) {
  const rendered = document.createElement("div");
  rendered.innerHTML = renderJob(job);
  const freshBody = rendered.firstElementChild.querySelector(".job-body");
  const currentBody = card.querySelector(":scope > .job-body");
  if (currentBody && currentBody.innerHTML === freshBody.innerHTML) return;
  if (currentBody) currentBody.innerHTML = freshBody.innerHTML;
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
jobsEl.addEventListener("click", async event => { const button = event.target, card = button.closest(".job"), id = card?.dataset.jobId; if (!id) return; try { if (button.dataset.open !== undefined) return loadManager(card); if (button.dataset.saveIdeas !== undefined) { const ideas = card.querySelector("[data-ideas]").value.split("\n").map(idea => idea.trim()).filter(Boolean); await api(`/api/jobs/${id}/ideas`, {method: "PUT", body: JSON.stringify({title: card.querySelector("[data-ideas-title]").value, ideas})}); card.querySelector("[data-ideas-message]").textContent = "Saved"; return; } if (button.dataset.saveScript !== undefined) { await api(`/api/jobs/${id}/script`, {method: "PUT", body: JSON.stringify({text: card.querySelector("[data-script]").value})}); card.querySelector("[data-save-message]").textContent = "Saved"; return; } if (button.dataset.plan !== undefined) { const result = await api(`/api/jobs/${id}/scenes/plan`, {method: "POST"}); card.querySelector("[data-scenes]").innerHTML = `${result.beats.length} beats ready. ` + artifact(id, "scenes/flow_prompts_paste.txt", "Flow paste") + " · " + artifact(id, "scenes/flow_prompts_numbered.txt", "Numbered") + " · " + artifact(id, "scenes/scenes.md", "scenes.md"); return; } if (button.dataset.redo !== undefined) { const beats = card.querySelector("[data-beats]").value.split(",").map(x => Number(x.trim())).filter(Boolean); await api(`/api/jobs/${id}/scenes/redo`, {method: "POST", body: JSON.stringify({beats})}); card.querySelector("[data-media-message]").textContent = "Redo prompts saved"; return; } if (button.dataset.import !== undefined) { const result = await api(`/api/jobs/${id}/images/import`, {method: "POST", body: JSON.stringify({folder: card.querySelector("[data-folder]").value})}); card.querySelector("[data-media-message]").textContent = `Imported ${result.imported}; missing ${result.missing}; extra ${result.extra}`; return; } if (button.dataset.overlay !== undefined) { await api(`/api/jobs/${id}/overlay/preview`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = artifact(id, "scenes/overlay_bottom_left.png", "Bottom-left overlay") + " · " + artifact(id, "scenes/overlay_center.png", "Center overlay"); return; } if (button.dataset.assemble !== undefined) { const result = await api(`/api/jobs/${id}/assemble`, {method: "POST"}); card.querySelector("[data-media-links]").innerHTML = result.video_file ? artifact(id, "video.mp4", "Open video") : esc(result.status); return; } const action = button.dataset.approve ? `stages/${button.dataset.approve}/approve` : button.dataset.resume ? `stages/${button.dataset.resume}/resume` : button.dataset.cancel !== undefined ? "cancel" : null; if (action) { await api(`/api/jobs/${id}/${action}`, {method: "POST"}); await refresh(); } } catch (error) { alert(error.message); } });
refresh(); setInterval(refresh, 3000);
