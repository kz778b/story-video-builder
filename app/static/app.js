const stages = ["research", "ideas", "script", "image_prompts", "voice", "assemble"];
const labels = {research: "Research", ideas: "Ideas", script: "Script", image_prompts: "Image prompts", voice: "Voice", assemble: "Assemble"};
const jobsEl = document.querySelector("#jobs");
const messageEl = document.querySelector("#form-message");

async function api(url, options = {}) { const response = await fetch(url, {headers: {"Content-Type": "application/json"}, ...options}); const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Request failed"); return data; }
function esc(value) { const div = document.createElement("div"); div.textContent = value ?? ""; return div.innerHTML; }
function renderJob(job) {
  const stageHtml = stages.map(stage => { const item = job.stages[stage]; const action = item.status === "waiting_for_approval" || (job.approval && job.approval.stage === stage && !job.approval.approved) ? `<button data-approve="${stage}">Approve</button>` : item.status === "failed" ? `<button data-resume="${stage}" class="secondary">Resume</button>` : ""; return `<div class="stage"><span>${labels[stage]}</span><strong class="${item.status}">${item.status.replaceAll("_", " ")}</strong>${action}</div>`; }).join("");
  const researchHtml = job.research_summary ? `<div class="research"><strong>Research summary</strong><p>${esc(job.research_summary)}</p><ul>${(job.research_scouts || []).map(scout => `<li>${esc(scout.title || "No result")} <span class="tag">${esc(scout.label)}</span></li>`).join("")}</ul></div>` : "";
  return `<article class="job"><div class="job-top"><div><h3>${esc(job.input.topic || "Untitled story")}</h3><p>${esc(job.input.genres.join(", "))} · ${job.input.duration_minutes} min</p></div><span class="pill">${job.status.replaceAll("_", " ")}</span></div>${researchHtml}<div class="stages">${stageHtml}</div>${job.error ? `<p class="error">${esc(job.error)}</p>` : ""}</article>`;
}
async function refresh() { try { const jobs = await api("/api/jobs"); jobsEl.innerHTML = jobs.length ? jobs.map(renderJob).join("") : "<p class='empty'>No jobs yet.</p>"; } catch (error) { jobsEl.innerHTML = `<p class="error">${esc(error.message)}</p>`; } }
document.querySelector("#job-form").addEventListener("submit", async event => { event.preventDefault(); const genres = [...document.querySelector("#genres").selectedOptions].map(option => option.value); try { messageEl.textContent = "Creating…"; await api("/api/jobs", {method: "POST", body: JSON.stringify({genres, duration_minutes: Number(document.querySelector("#duration").value), topic: document.querySelector("#topic").value || null})}); messageEl.textContent = "Created"; await refresh(); } catch (error) { messageEl.textContent = error.message; } });
document.querySelector("#refresh").addEventListener("click", refresh);
jobsEl.addEventListener("click", async event => { const button = event.target; const action = button.dataset.approve ? "approve" : button.dataset.resume ? "resume" : null; const stage = button.dataset.approve || button.dataset.resume; if (!action) return; const job = button.closest(".job"); const id = (await api("/api/jobs")).find(item => job.querySelector("h3").textContent === (item.input.topic || "Untitled story"))?.id; if (!id) return; try { await api(`/api/jobs/${id}/stages/${stage}/${action}`, {method: "POST"}); await refresh(); } catch (error) { alert(error.message); } });
refresh();
setInterval(refresh, 5000);
