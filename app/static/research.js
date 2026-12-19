const championEl = document.querySelector('#research-champion');
const messageEl = document.querySelector('#research-message');
const estimateEl = document.querySelector('#research-estimate');
const progressEl = document.querySelector('#research-progress');
const outputEl = document.querySelector('#research-output');
const versionsEl = document.querySelector('#research-versions');
const runButton = document.querySelector('#run-research');
const resumeButton = document.querySelector('#resume-research');
let timer = null;
let pinnedVersion = null;
let lastKey = '';

async function api(url, options = {}) {
  const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'တောင်းဆိုမှု မအောင်မြင်ပါ။');
  return data;
}

function esc(value) { const node = document.createElement('div'); node.textContent = value ?? ''; return node.innerHTML; }

function sourceLink(source) {
  const text = source || 'မဖော်ပြထားပါ';
  return /^https?:\/\//i.test(text)
    ? `<a target="_blank" rel="noopener" href="${esc(text)}">${esc(text)}</a>`
    : esc(text);
}

function renderChampion(data) {
  const chosen = data.chosen;
  if (!chosen) {
    championEl.innerHTML = `<p class="message">${esc(data.progress?.message_my || 'Champion မရွေးရသေးပါ။')}</p>`;
    runButton.hidden = true;
    runButton.disabled = true;
    resumeButton.hidden = true;
    resumeButton.disabled = true;
    return;
  }
  runButton.hidden = false;
  championEl.innerHTML = `<article class="idea-card idea-chosen"><h3>${esc(chosen.title_my)}</h3><p><strong>Hook:</strong> ${esc(chosen.hook_my)}</p><p><strong>Mechanism:</strong> ${esc(chosen.mechanism)}</p><p class="usage-counts">Seed ids: ${esc((chosen.source_seed_ids || []).join(', ') || 'မရှိပါ')}</p></article>`;
}

function renderEstimate(data) {
  const estimate = data.estimate || {};
  estimateEl.textContent = `ခန့်မှန်း ကုန်ကျစရိတ် $${Number(estimate.estimated_cost_usd || 0).toFixed(4)} (အများဆုံး $${Number(estimate.ceiling_usd || 0.05).toFixed(2)}) · model ${estimate.model_calls || 3} ကြိမ် · Exa ${estimate.exa_searches_min || 3}–${estimate.exa_searches_max || 5} ကြိမ်`;
}

function renderProgress(data) {
  const progress = data.progress || {};
  const counts = [];
  if (progress.questions_count) counts.push(`မေးခွန်း ${progress.questions_count}`);
  if (progress.search_total) counts.push(`web ${progress.search_index || 0}/${progress.search_total}`);
  counts.push(`page ${progress.pages_kept || 0}`);
  const detail = progress.error_detail ? ` · အသေးစိတ်: ${progress.error_detail}` : '';
  progressEl.textContent = `${progress.step_label_my || (progress.running ? progress.step : '')} ${progress.message_my || ''} · ${counts.join(' · ')}${detail}`.trim();
  runButton.disabled = !!progress.running || !data.can_run;
  const canResume = !!data.can_resume && !progress.running;
  resumeButton.hidden = !canResume;
  resumeButton.disabled = !canResume;
  if (canResume) {
    const labels = {pack: 'Research pack', outline: 'Outline', search: 'Web ရှာဖွေမှု'};
    const label = labels[data.resume_step] || data.resume_step || '';
    resumeButton.textContent = label ? `${label} ကနေ ပြန်စမယ်` : 'ပြန်စမယ်';
  }
  if (progress.error_my) {
    const reason = progress.error_reason_my ? ` — ${progress.error_reason_my}` : '';
    messageEl.textContent = `${progress.error_my}${reason}`;
  }
}

function renderPack(version) {
  const pack = version.pack;
  if (!pack) return '<p class="message">Research pack မရှိသေးပါ။</p>';
  const evidence = (pack.evidence || []).map(item => `<li><p>${esc(item.fact)}</p><p class="usage-counts">ဘာကြောင့်အရေးကြီးလဲ: ${esc(item.why_it_matters)} · ရင်းမြစ်: ${sourceLink(item.source)}</p></li>`).join('');
  const layers = (pack.layers || []).map(layer => `<li><strong>${esc(layer.question)}</strong><p class="usage-counts">${(layer.evidence || []).map(esc).join(' · ')}</p></li>`).join('');
  const uncertainties = (pack.uncertainties || []).map(item => `<li>${esc(item)}</li>`).join('');
  const forbidden = (pack.forbidden || []).map(item => `<li>${esc(item)}</li>`).join('');
  return `<div class="source-pack"><h3>Research pack</h3><p><strong>မေးခွန်း:</strong> ${esc(pack.main_question)}</p><p><strong>ပရိသတ် ထင်ထားတာ:</strong> ${esc(pack.assumed_answer)}</p><p><strong>တကယ့် mechanism:</strong> ${esc(pack.mechanism)}</p><h4>အထောက်အထား</h4><ol>${evidence}</ol><h4>အလွှာများ</h4><ol>${layers}</ol><p><strong>မြန်မာနိုင်ငံ ချိတ်ဆက်မှု:</strong> ${esc(pack.myanmar_connection)}</p>${uncertainties ? `<div class="delete-confirm"><h4>မသေချာသေးတာများ</h4><ul>${uncertainties}</ul></div>` : ''}${forbidden ? `<details><summary>မကူးယူရမည့် ရင်းမြစ်ပုံစံ</summary><ul>${forbidden}</ul></details>` : ''}</div>`;
}

function renderOutline(version) {
  const outline = version.outline;
  if (!outline) return '<p class="message">Outline မရှိသေးပါ။</p>';
  const sections = (outline.sections || []).map(section => `<li><strong>${esc(section.question)}</strong><p>${esc(section.evidence)}</p><p class="usage-counts">Turn: ${esc(section.turn)} · ခန့်မှန်း ${section.target_chars} လုံး</p></li>`).join('');
  return `<div class="script-writer"><h3>Outline</h3><p><strong>Hook (၃၀ စက္ကန့်):</strong> ${esc(outline.hook_scene)}</p><p><strong>မေးခွန်းကြီး:</strong> ${esc(outline.big_question)}</p><ol>${sections}</ol><p><strong>အလယ် turn:</strong> ${esc(outline.mid_turn)}</p><p><strong>အဆုံးသတ်:</strong> ${esc(outline.ending_takeaway)}</p></div>`;
}

function renderSources(version) {
  const pages = version.pages || [];
  if (!pages.length) return '<p class="message">ရင်းမြစ် page မရှိပါ။</p>';
  return `<details><summary>ရင်းမြစ် URL ${pages.length} ခု</summary><ul>${pages.map(page => `<li>${sourceLink(page.url)} — ${esc(page.title)} <span class="usage-counts">(${esc(page.question || '')})</span></li>`).join('')}</ul></details>`;
}

function renderOutput(data) {
  const version = data.current_version;
  if (!version) { outputEl.innerHTML = '<p class="message">Research မလုပ်ရသေးပါ။</p>'; return; }
  const banner = version.seed_only ? '<p class="delete-confirm"><strong>Web ရှာဖွေမှု မအောင်မြင်ပါ — seed အချက်အလက်များသာ သုံးထားသည်။</strong></p>' : '';
  const failuresRaw = version.failures || [];
  const lastFailure = failuresRaw.slice(-1)[0] || {};
  const errorMain = version.error_my || lastFailure.message_my || '';
  const errorReason = version.error_reason_my || lastFailure.reason_my || '';
  const errorDetail = version.error_detail || lastFailure.detail || '';
  const failedCall = lastFailure.call || (version.failed_calls || []).slice(-1)[0] || {};
  const callText = failedCall.finish_reason || failedCall.reasoning_tokens || failedCall.output_tokens
    ? `finish_reason: ${failedCall.finish_reason || '—'} · tokens: ${failedCall.input_tokens || 0}/${failedCall.output_tokens || 0} · reasoning: ${failedCall.reasoning_tokens || 0}`
    : '';
  const errorBox = errorMain || errorReason || errorDetail
    ? `<div class="delete-confirm"><p><strong>${esc(errorMain || 'အမှား')}</strong>${errorReason ? ` — ${esc(errorReason)}` : ''}</p>${callText ? `<p class="usage-counts">${esc(callText)}</p>` : ''}${errorDetail ? `<details><summary>အသေးစိတ် အမှား</summary><pre class="usage-counts">${esc(errorDetail)}</pre></details>` : ''}</div>`
    : '';
  const failures = failuresRaw.map(item => `<li><p>${esc(item.message_my)}${item.reason_my ? ` — ${esc(item.reason_my)}` : ''}</p>${item.detail ? `<details><summary>အသေးစိတ်</summary><pre class="usage-counts">${esc(item.detail)}</pre></details>` : ''}</li>`).join('');
  const outlineWarnings = (version.outline_warnings || []).map(item => `<li>${esc(item)}</li>`).join('');
  const resumed = version.resumed_from ? ` · ပြန်စခဲ့သည်: ${esc(version.resumed_from)} (${esc(version.resume_from || '')})` : '';
  outputEl.innerHTML = `${banner}<p class="usage-counts">Version ${esc(version.id)} · ${esc(version.status)} · ကုန်ကျစရိတ် $${Number(version.actual_cost_usd || 0).toFixed(6)}${version.failed_step ? ` · မအောင်မြင်သည့်အဆင့်: ${esc(version.failed_step)}` : ''}${resumed}</p>${errorBox}${failures ? `<ul class="message">${failures}</ul>` : ''}${renderPack(version)}${renderOutline(version)}${outlineWarnings ? `<details><summary>Outline သတိပေးချက်</summary><ul>${outlineWarnings}</ul></details>` : ''}${renderSources(version)}`;
}

function renderVersions(data) {
  const versions = data.versions || [];
  versionsEl.innerHTML = versions.length
    ? versions.map(version => `<button type="button" class="secondary" data-version="${esc(version.id)}" ${data.current_version && version.id === data.current_version.id ? 'disabled' : ''}>${esc(version.created_at || '')} · ${esc(version.status)} · $${Number(version.actual_cost_usd || 0).toFixed(6)}${version.seed_only ? ' · seed-only' : ''}</button>`).join(' ')
    : '<p class="usage-counts">Version မရှိသေးပါ။</p>';
}

function render(data) {
  renderChampion(data);
  renderEstimate(data);
  renderProgress(data);
  const key = `${data.current_version?.id || ''}|${data.current_version?.status || ''}|${data.progress?.step || ''}|${data.progress?.running}|${data.progress?.questions_count || 0}|${data.progress?.search_index || 0}|${data.progress?.pages_kept || 0}|${data.progress?.error_detail || ''}|${data.can_resume}|${data.resume_step || ''}`;
  if (key !== lastKey) {
    lastKey = key;
    renderOutput(data);
    renderVersions(data);
  }
}

function schedulePoll() {
  if (timer) return;
  timer = setTimeout(async () => {
    timer = null;
    await refresh();
  }, 1500);
}

async function refresh(versionId = pinnedVersion) {
  try {
    const data = await api(versionId ? `/api/research/versions/${encodeURIComponent(versionId)}` : '/api/research');
    render(data);
    if (data.progress && data.progress.running) schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
  }
}

runButton.addEventListener('click', async () => {
  pinnedVersion = null;
  lastKey = '';
  runButton.disabled = true;
  messageEl.textContent = 'Research စတင်နေသည်…';
  try {
    await api('/api/research/run', {method: 'POST'});
    messageEl.textContent = 'Research စတင်ပါပြီ။ ပြီးသည်အထိ စောင့်ပါ။';
    await refresh();
    schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
    runButton.disabled = false;
  }
});

resumeButton.addEventListener('click', async () => {
  const body = pinnedVersion ? {version_id: pinnedVersion} : {};
  pinnedVersion = null;
  lastKey = '';
  runButton.disabled = true;
  resumeButton.disabled = true;
  messageEl.textContent = 'မပြီးသေးတဲ့အဆင့်ကနေ ပြန်စနေသည်…';
  try {
    await api('/api/research/resume', {method: 'POST', body: JSON.stringify(body)});
    messageEl.textContent = 'ပြန်စပါပြီ။ ပြီးသည်အထိ စောင့်ပါ။';
    await refresh();
    schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
    resumeButton.disabled = false;
  }
});

versionsEl.addEventListener('click', async event => {
  const button = event.target.closest('[data-version]');
  if (!button) return;
  pinnedVersion = button.dataset.version;
  lastKey = '';
  await refresh(pinnedVersion);
});

refresh();
