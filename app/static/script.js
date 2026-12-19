const championEl = document.querySelector('#script-champion');
const researchVersionEl = document.querySelector('#script-research-version');
const messageEl = document.querySelector('#script-message');
const estimateEl = document.querySelector('#script-estimate');
const progressEl = document.querySelector('#script-progress');
const outputEl = document.querySelector('#script-output');
const versionsEl = document.querySelector('#script-versions');
const versionViewEl = document.querySelector('#script-version-view');
const runButton = document.querySelector('#run-script');
const resumeButton = document.querySelector('#resume-script');
const sendButton = document.querySelector('#send-script');
let timer = null;
let selectedVersionId = null;
let lastKey = '';

async function api(url, options = {}) {
  const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'တောင်းဆိုမှု မအောင်မြင်ပါ။');
  return data;
}

function esc(value) { const node = document.createElement('div'); node.textContent = value ?? ''; return node.innerHTML; }

function formatCost(value) { return `$${Number(value || 0).toFixed(6)}`; }

function formatScore(value) {
  return value === null || value === undefined ? 'score မရသေးပါ' : `${Number(value).toFixed(1)}/10`;
}

function stepLabel(step) {
  return ({draft: 'မူကြမ်း ရေး', judge: 'Taste judge စစ်ဆေး', revision: 'ပြင်ဆင်', done: 'ပြီးပါပြီ'})[step] || step || '';
}

function renderChampion(data) {
  const chosen = data.chosen;
  if (!chosen) {
    championEl.innerHTML = `<p class="message">${esc(data.message_my || data.progress?.message_my || 'Champion မရွေးရသေးပါ။')}</p>`;
    runButton.hidden = true;
    runButton.disabled = true;
    resumeButton.hidden = true;
    sendButton.hidden = true;
    return;
  }
  championEl.innerHTML = `<article class="idea-card idea-chosen"><h3>${esc(chosen.title_my)}</h3><p><strong>Hook:</strong> ${esc(chosen.hook_my)}</p><p><strong>ပြောင်းလဲမြင်ပုံ:</strong> ${esc(chosen.changed_view)}</p><p><strong>Bucket:</strong> ${esc(chosen.bucket)}</p></article>`;
}

function renderEstimate(data) {
  const estimate = data.estimate || {};
  const labels = Object.entries(estimate.roles || {}).map(([role, model]) => `${role}: ${model}`).join(' · ');
  const worst = `အများဆုံး model ${estimate.model_calls || 6} ကြိမ် (draft 1 + judge ${estimate.max_judge_calls || 3} + revision ${estimate.max_revision_calls || 2})`;
  let text = `ခန့်မှန်း ကုန်ကျစရိတ် ${formatCost(estimate.estimated_cost_usd)} · ${worst}${labels ? ` · ${labels}` : ''}`;
  estimateEl.textContent = text;
}

function renderProgress(data) {
  const progress = data.progress || {};
  const counts = [];
  counts.push(`judge ${progress.judge_calls || 0}/${data.max_judge_calls || progress.max_judge_calls || 3}`);
  counts.push(`revision ${progress.revisions_done || 0}/${data.max_revisions || 2}`);
  if (data.best_score !== null && data.best_score !== undefined) counts.push(`အကောင်းဆုံး score ${formatScore(data.best_score)}`);
  const detail = progress.error_detail ? ` · အသေးစိတ်: ${progress.error_detail}` : '';
  const label = progress.step_label_my || stepLabel(progress.step);
  const errorText = progress.error_my ? ` · အမှား: ${progress.error_my}${progress.error_reason_my ? ` — ${progress.error_reason_my}` : ''}` : '';
  const note = data.target_note_my ? ` · ${data.target_note_my}` : '';
  progressEl.textContent = `${label} ${progress.message_my || ''} · ${counts.join(' · ')}${note}${errorText}${detail}`.trim();
  const running = !!progress.running;
  const missing = !!data.missing_research;
  runButton.hidden = missing || !data.chosen;
  runButton.disabled = running || !data.can_run;
  const canResume = !!data.can_resume && !running;
  resumeButton.hidden = !canResume;
  resumeButton.disabled = !canResume;
  if (canResume) {
    const label = stepLabel(data.resume_step);
    resumeButton.textContent = label ? `${label} ကနေ ပြန်စမယ်` : 'ပြန်စမယ်';
  }
  const canSend = !!data.can_send && !running;
  sendButton.hidden = !canSend;
  sendButton.disabled = !canSend;
  researchVersionEl.textContent = data.research_version_used
    ? `သုံးထားသော research version: ${data.research_version_used}`
    : (missing ? (data.message_my || 'Research pack မရှိသေးပါ။') : '');
}

function renderDefects(defects) {
  if (!defects || !defects.length) return '<p class="usage-counts">ပြဿနာ မတွေ့ပါ။</p>';
  return `<ul>${defects.map(defect => `<li>${defect.quote ? `<p class="usage-counts">ကိုးကား: ${esc(defect.quote)}</p>` : ''}${defect.rule ? `<p><strong>စည်းမျဉ်း:</strong> ${esc(defect.rule)}</p>` : ''}${defect.fix ? `<p><strong>ပြင်ရန်:</strong> ${esc(defect.fix)}</p>` : ''}</li>`).join('')}</ul>`;
}

function renderJudge(judgement) {
  if (!judgement) return '<p class="message">Taste judge ရလဒ် မရှိသေးပါ။</p>';
  const data = judgement.data || {};
  const parseFailed = !!judgement.parse_failed || !!data.parse_failed;
  const rawText = judgement.raw_text || data.raw_text || '';
  const rawBlock = parseFailed
    ? `<p class="message">Taste judge အဖြေကို JSON အဖြစ် ဖတ်၍မရပါ။ မူရင်းစာသားကို သိမ်းထားပြီး ပြင်ဆင်မှု ဆက်လုပ်ထားပါသည်။</p><pre style="white-space:pre-wrap;font-family:inherit">${esc(rawText)}</pre>`
    : '';
  const defects = judgement.defects || data.defects || [];
  const strengths = (judgement.strengths || data.strengths || []).map(item => `<li>${esc(item)}</li>`).join('');
  return `<div class="source-pack"><p><strong>Score:</strong> ${esc(formatScore(judgement.score))}</p><p><strong>အနှစ်ချုပ်:</strong> ${esc(judgement.summary_my || data.summary_my || '')}</p>${rawBlock}${strengths ? `<h4>ကောင်းမွန်သောအချက်</h4><ul>${strengths}</ul>` : ''}<h4>ချို့ယွင်းချက်များ</h4>${renderDefects(defects)}</div>`;
}

function renderScriptBlock(title, version) {
  if (!version) return `<div class="script-writer"><h3>${esc(title)}</h3><p class="message">မရှိသေးပါ။</p></div>`;
  const band = version.length_in_band ? 'band အတွင်း' : 'band ပြင်';
  const score = version.score !== null && version.score !== undefined ? ` · score ${formatScore(version.score)}` : '';
  const rec = version.recommended ? ' · အကြံပြု' : '';
  return `<div class="script-writer"><h3>${esc(title)}</h3><p class="usage-counts">${esc(version.label_my || version.kind || '')}${score}${rec} · စာလုံးရေ ${version.char_count || 0} · ${esc(band)}</p><pre style="white-space:pre-wrap;font-family:inherit">${esc(version.text || '')}</pre></div>`;
}

function renderRunInfo(data) {
  const run = data.current_run;
  if (!run) return '<p class="message">Script မရေးရသေးပါ။</p>';
  const failures = (run.failures || []).map(item => `<li><p>${esc(item.message_my)}${item.reason_my ? ` — ${esc(item.reason_my)}` : ''}</p>${item.detail ? `<details><summary>အသေးစိတ်</summary><pre class="usage-counts">${esc(item.detail)}</pre></details>` : ''}</li>`).join('');
  const warnings = (run.warnings || []).map(item => `<li>${esc(item)}</li>`).join('');
  const calls = (run.model_calls || []).map(call => `<li>${esc(call.role)} · ${esc(call.model)} · ${esc(call.route)} · ${esc(call.finish_reason || '')} · tokens ${call.input_tokens || 0}/${call.output_tokens || 0} · reasoning ${call.reasoning_tokens || 0} · ${formatCost(call.cost_usd)}</li>`).join('');
  const resumed = run.resumed_from ? ` · ပြန်စခဲ့သည်: ${esc(run.resumed_from)} (${esc(run.resume_from || '')})` : '';
  return `<p class="usage-counts">Run ${esc(run.id)} · ${esc(run.status)} · research ${esc(run.research_version_id || '')} · ကုန်ကျစရိတ် ${formatCost(run.actual_cost_usd)} · စုစုပေါင်း ${formatCost(data.total_cost_usd ?? run.total_cost_usd)}${run.failed_step ? ` · မအောင်မြင်သည့်အဆင့်: ${esc(stepLabel(run.failed_step))}` : ''}${resumed}</p>${warnings ? `<ul class="message">${warnings}</ul>` : ''}${failures ? `<ul class="message">${failures}</ul>` : ''}${calls ? `<details><summary>Model ခေါ်ဆိုမှု အသေးစိတ်</summary><ul class="usage-counts">${calls}</ul></details>` : ''}`;
}

function renderOutput(data) {
  const currentJudge = data.selected_judgement || data.judge;
  outputEl.innerHTML = `${renderRunInfo(data)}${renderScriptBlock('မူကြမ်း (Draft)', data.draft)}<div class="source-pack"><h3>Taste judge</h3>${renderJudge(currentJudge)}</div>${renderScriptBlock('အကြံပြုထားသော version', data.recommended_version || data.current_version)}`;
}

function renderVersions(data) {
  const versions = data.versions || [];
  if (!versions.length) {
    versionsEl.innerHTML = '<p class="usage-counts">Version မရှိသေးပါ။</p>';
  } else {
    versionsEl.innerHTML = versions.map(version => {
      const sent = data.sent_job_id && data.sent_version_id === version.id
        ? ` · Job ${esc(data.sent_job_id)} သို့ ပို့ပြီး` : '';
      const rec = version.recommended ? ' · အကြံပြု version' : '';
      const score = version.score !== null && version.score !== undefined ? ` · score ${formatScore(version.score)}` : ' · score မရသေးပါ';
      return `<article class="idea-card"><h3>${esc(version.label_my || version.kind || version.id)}${rec}</h3><p class="usage-counts">${score} · ${esc(version.created_at || '')} · စာလုံးရေ ${version.char_count || 0}${version.length_in_band ? '' : ' · band ပြင်'} · research ${esc(version.research_version_id || '')}${sent}</p><div class="button-row"><button type="button" class="secondary" data-view-version="${esc(version.id)}">ကြည့်မယ်</button><button type="button" class="secondary" data-copy-version="${esc(version.id)}">Copy</button><button type="button" class="secondary" data-send-version="${esc(version.id)}">Job သို့ ပို့မယ်</button></div></article>`;
    }).join(' ');
  }
  const selected = versions.find(item => item.id === selectedVersionId);
  if (selected) {
    const judgement = (data.judgements || []).find(item => item.target_version_id === selected.id);
    versionViewEl.innerHTML = `<div class="script-writer"><h3>${esc(selected.label_my || selected.id)} · score ${formatScore(selected.score)} · စာလုံးရေ ${selected.char_count || 0}</h3>${renderJudge(judgement)}<pre style="white-space:pre-wrap;font-family:inherit">${esc(selected.text || '')}</pre></div>`;
  } else {
    versionViewEl.innerHTML = '';
  }
}

function render(data) {
  window.__scriptData = data;
  renderChampion(data);
  renderEstimate(data);
  renderProgress(data);
  const key = `${data.current_run?.id || ''}|${data.current_run?.status || ''}|${data.current_run?.current_version_id || ''}|${data.progress?.step || ''}|${data.progress?.running}|${data.progress?.error_detail || ''}|${data.judge?.id || ''}|${data.selected_judgement?.id || ''}|${(data.versions || []).map(v => `${v.id}:${v.score}`).join(',')}|${(data.judgements || []).map(j => j.id).join(',')}|${data.can_resume}|${data.resume_step || ''}|${data.can_send}|${data.sent_job_id || ''}|${data.sent_version_id || ''}|${data.target_note_my || ''}`;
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

async function refresh(versionId = null) {
  try {
    const url = versionId ? `/api/script/versions/${encodeURIComponent(versionId)}` : '/api/script';
    const data = await api(url);
    render(data);
    if (data.progress && data.progress.running) schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
  }
}

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  document.body.appendChild(area);
  area.select();
  document.execCommand('copy');
  area.remove();
}

runButton.addEventListener('click', async () => {
  selectedVersionId = null;
  lastKey = '';
  runButton.disabled = true;
  messageEl.textContent = '';
  try {
    await api('/api/script/run', {method: 'POST'});
    messageEl.textContent = 'Script စတင်ပါပြီ။ ပြီးသည်အထိ စောင့်ပါ။';
    await refresh();
    schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
    runButton.disabled = false;
  }
});

resumeButton.addEventListener('click', async () => {
  selectedVersionId = null;
  lastKey = '';
  runButton.disabled = true;
  resumeButton.disabled = true;
  messageEl.textContent = '';
  try {
    const run = window.__scriptData?.current_run;
    const body = run?.status !== 'complete' && run?.id ? {run_id: run.id} : {};
    await api('/api/script/resume', {method: 'POST', body: JSON.stringify(body)});
    messageEl.textContent = 'မပြီးသေးတဲ့အဆင့်ကနေ ပြန်စပါပြီ။';
    await refresh();
    schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
    resumeButton.disabled = false;
  }
});

sendButton.addEventListener('click', async () => {
  sendButton.disabled = true;
  messageEl.textContent = '';
  try {
    const sent = await api('/api/script/send-to-job', {method: 'POST'});
    messageEl.textContent = `Job ဖန်တီးပြီးပါပြီ: ${sent.job_id}`;
    await refresh();
  } catch (error) {
    messageEl.textContent = error.message;
    sendButton.disabled = false;
  }
});

versionsEl.addEventListener('click', async event => {
  const viewButton = event.target.closest('[data-view-version]');
  const copyButton = event.target.closest('[data-copy-version]');
  const sendVersionButton = event.target.closest('[data-send-version]');
  if (viewButton) {
    selectedVersionId = viewButton.dataset.viewVersion;
    lastKey = '';
    await refresh();
    return;
  }
  if (copyButton) {
    const version = (window.__scriptData?.versions || []).find(item => item.id === copyButton.dataset.copyVersion);
    if (version) {
      await copyText(version.text || '');
      messageEl.textContent = `Copy လုပ်ပြီးပါပြီ (${version.char_count || 0} လုံး)။`;
    }
    return;
  }
  if (sendVersionButton) {
    sendVersionButton.disabled = true;
    messageEl.textContent = '';
    try {
      const sent = await api('/api/script/send-to-job', {
        method: 'POST', body: JSON.stringify({version_id: sendVersionButton.dataset.sendVersion}),
      });
      messageEl.textContent = `Job ဖန်တီးပြီးပါပြီ: ${sent.job_id}`;
      await refresh();
    } catch (error) {
      messageEl.textContent = error.message;
      sendVersionButton.disabled = false;
    }
  }
});

refresh();
