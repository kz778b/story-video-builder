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
const nextRoundButton = document.querySelector('#next-round');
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

function stepLabel(step) {
  return ({draft: 'မူကြမ်း ရေး', critique: 'စစ်ဆေး', revision: 'ပြင်ဆင်', done: 'ပြီးပါပြီ'})[step] || step || '';
}

function renderChampion(data) {
  const chosen = data.chosen;
  if (!chosen) {
    championEl.innerHTML = `<p class="message">${esc(data.message_my || data.progress?.message_my || 'Champion မရွေးရသေးပါ။')}</p>`;
    runButton.hidden = true;
    runButton.disabled = true;
    resumeButton.hidden = true;
    nextRoundButton.hidden = true;
    sendButton.hidden = true;
    return;
  }
  championEl.innerHTML = `<article class="idea-card idea-chosen"><h3>${esc(chosen.title_my)}</h3><p><strong>Hook:</strong> ${esc(chosen.hook_my)}</p><p><strong>ပြောင်းလဲမြင်ပုံ:</strong> ${esc(chosen.changed_view)}</p><p><strong>Bucket:</strong> ${esc(chosen.bucket)}</p></article>`;
}

function renderEstimate(data) {
  const estimate = data.estimate || {};
  const next = data.next_round_estimate || {};
  const labels = Object.entries(estimate.roles || {}).map(([role, model]) => `${role}: ${model}`).join(' · ');
  const nextLabels = Object.entries(next.roles || {}).map(([role, model]) => `${role}: ${model}`).join(' · ');
  let text = `ခန့်မှန်း ကုန်ကျစရိတ် ${formatCost(estimate.estimated_cost_usd)} · model ${estimate.model_calls || 3} ကြိမ်${labels ? ` · ${labels}` : ''}`;
  if (data.can_next_round) {
    text += ` · နောက်တစ်ကြိမ် စစ်ဆေးပြင်ဆင်မှု ခန့်မှန်း ${formatCost(next.estimated_cost_usd)} · model ${next.model_calls || 2} ကြိမ်${nextLabels ? ` · ${nextLabels}` : ''}`;
  }
  estimateEl.textContent = text;
}

function renderProgress(data) {
  const progress = data.progress || {};
  const counts = [];
  if (data.rounds_completed) counts.push(`round ${data.rounds_completed}/${data.max_rounds || 2}`);
  const detail = progress.error_detail ? ` · အသေးစိတ်: ${progress.error_detail}` : '';
  const label = progress.step_label_my || stepLabel(progress.step);
  progressEl.textContent = `${label} ${progress.message_my || ''}${counts.length ? ` · ${counts.join(' · ')}` : ''}${detail}`.trim();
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
  const canNext = !!data.can_next_round && !running;
  nextRoundButton.hidden = !canNext;
  nextRoundButton.disabled = !canNext;
  const canSend = !!data.can_send && !running;
  sendButton.hidden = !canSend;
  sendButton.disabled = !canSend;
  researchVersionEl.textContent = data.research_version_used
    ? `သုံးထားသော research version: ${data.research_version_used}`
    : (missing ? (data.message_my || 'Research pack မရှိသေးပါ။') : '');
}

function renderIssues(issues) {
  if (!issues || !issues.length) return '';
  return `<ul>${issues.map(issue => `<li><p>${esc(issue.problem)}</p>${issue.evidence ? `<p class="usage-counts">သက်သေ: ${esc(issue.evidence)}</p>` : ''}${issue.fix ? `<p><strong>ပြင်ရန်:</strong> ${esc(issue.fix)}</p>` : ''}</li>`).join('')}</ul>`;
}

function renderCritique(critique) {
  if (!critique) return '<p class="message">Critique မရှိသေးပါ။</p>';
  const data = critique.data || {};
  const parseFailed = !!data.parse_failed || !!critique.parse_failed;
  const rawText = critique.raw_text || data.raw_text || '';
  const rawBlock = parseFailed
    ? `<p class="message">Critique ကို JSON အဖြစ် ဖတ်၍မရပါ။ မူရင်း critique စာသားကို သိမ်းထားပြီး ပြင်ဆင်မှု ဆက်လုပ်ထားပါသည်။</p><pre style="white-space:pre-wrap;font-family:inherit">${esc(rawText)}</pre>`
    : '';
  const categories = [
    ['weak_hook', 'အားနည်း hook / နှေးသော အစ'],
    ['repetition_drag', 'ထပ်ခါတလဲလဲ / ဆွဲငင်နေမှု / မတက်လှမ်းမှု'],
    ['unsupported_facts', 'pack ထောက်အထားမရှိသော အချက်'],
    ['uncertainty_as_fact', 'မသေချာမှုကို အမှန်အဖြစ်ပြောမှု'],
    ['forbidden_copied', 'မကူးယူရမည့် ပုံစံ/ရှုထောင့် ကူးယူမှု'],
    ['length_problems', 'အပိုင်းအလိုက် အရှည်ပြဿနာ'],
    ['bookish_phrasing', 'စာအုပ်ဆန်သော / တရားဝင်ဆန်သော အသုံးအနှုန်း'],
    ['unexplained_terms', 'ရှင်းမပြသော နည်းပညာဝေါဟာရ'],
    ['lack_of_lightness', 'ပေါ့ပါးမှု / ဟာသ လျော့နည်းခြင်း'],
    ['missing_named_reference', 'pack ပေးထားသော အမည်ရည်ညွှန်း ချန်ထားမှု'],
  ];
  const sections = categories.map(([field, label]) => {
    const issues = data[field] || [];
    return `<div><h4>${esc(label)}</h4>${issues.length ? renderIssues(issues) : '<p class="usage-counts">ကောင်းမွန်ပါသည်။</p>'}</div>`;
  }).join('');
  const strengths = (data.strengths || []).map(item => `<li>${esc(item)}</li>`).join('');
  const fixes = (data.fixes || []).map(item => `<li>${esc(item)}</li>`).join('');
  return `<div class="source-pack"><p><strong>အနှစ်ချုပ်:</strong> ${esc(critique.summary_my || data.summary_my || '')}</p>${rawBlock}${strengths ? `<h4>ကောင်းမွန်သောအချက်</h4><ul>${strengths}</ul>` : ''}${sections}${fixes ? `<details><summary>ပြင်ရန် ညွှန်ကြားချက်များ</summary><ol>${fixes}</ol></details>` : ''}</div>`;
}

function renderScriptBlock(title, version) {
  if (!version) return `<div class="script-writer"><h3>${esc(title)}</h3><p class="message">မရှိသေးပါ။</p></div>`;
  const band = version.length_in_band ? 'band အတွင်း' : 'band ပြင်';
  return `<div class="script-writer"><h3>${esc(title)}</h3><p class="usage-counts">${esc(version.label_my || version.kind || '')} · စာလုံးရေ ${version.char_count || 0} · ${esc(band)}</p><pre style="white-space:pre-wrap;font-family:inherit">${esc(version.text || '')}</pre></div>`;
}

function renderRunInfo(data) {
  const run = data.current_run;
  if (!run) return '<p class="message">Script မရေးရသေးပါ။</p>';
  const failures = (run.failures || []).map(item => `<li><p>${esc(item.message_my)}${item.reason_my ? ` — ${esc(item.reason_my)}` : ''}</p>${item.detail ? `<details><summary>အသေးစိတ်</summary><pre class="usage-counts">${esc(item.detail)}</pre></details>` : ''}</li>`).join('');
  const warnings = (run.warnings || []).map(item => `<li>${esc(item)}</li>`).join('');
  const calls = (run.model_calls || []).map(call => `<li>${esc(call.role)} · ${esc(call.model)} · ${esc(call.route)} · ${esc(call.finish_reason || '')} · tokens ${call.input_tokens || 0}/${call.output_tokens || 0} · reasoning ${call.reasoning_tokens || 0} · ${formatCost(call.cost_usd)}</li>`).join('');
  const resumed = run.resumed_from ? ` · ပြန်စခဲ့သည်: ${esc(run.resumed_from)} (${esc(run.resume_from || '')})` : '';
  return `<p class="usage-counts">Run ${esc(run.id)} · round ${esc(run.round)} · ${esc(run.status)} · research ${esc(run.research_version_id || '')} · ကုန်ကျစရိတ် ${formatCost(run.actual_cost_usd)} · စုစုပေါင်း ${formatCost(data.total_cost_usd ?? run.total_cost_usd)}${run.failed_step ? ` · မအောင်မြင်သည့်အဆင့်: ${esc(stepLabel(run.failed_step))}` : ''}${resumed}</p>${warnings ? `<ul class="message">${warnings}</ul>` : ''}${failures ? `<ul class="message">${failures}</ul>` : ''}${calls ? `<details><summary>Model ခေါ်ဆိုမှု အသေးစိတ်</summary><ul class="usage-counts">${calls}</ul></details>` : ''}`;
}

function renderOutput(data) {
  outputEl.innerHTML = `${renderRunInfo(data)}${renderScriptBlock('မူကြမ်း (Draft)', data.draft)}<div class="source-pack"><h3>စစ်ဆေးချက် (Critique)</h3>${renderCritique(data.critique)}</div>${renderScriptBlock('ပြင်ဆင်ပြီး (Revised)', data.revision)}`;
}

function renderVersions(data) {
  const versions = data.versions || [];
  if (!versions.length) {
    versionsEl.innerHTML = '<p class="usage-counts">Version မရှိသေးပါ။</p>';
  } else {
    versionsEl.innerHTML = versions.map(version => {
      const sent = data.sent_job_id && data.sent_version_id === version.id
        ? ` · Job ${esc(data.sent_job_id)} သို့ ပို့ပြီး` : '';
      return `<article class="idea-card"><h3>${esc(version.label_my || version.kind || version.id)}</h3><p class="usage-counts">${esc(version.created_at || '')} · စာလုံးရေ ${version.char_count || 0}${version.length_in_band ? '' : ' · band ပြင်'} · research ${esc(version.research_version_id || '')}${sent}</p><div class="button-row"><button type="button" class="secondary" data-view-version="${esc(version.id)}">ကြည့်မယ်</button><button type="button" class="secondary" data-copy-version="${esc(version.id)}">Copy</button><button type="button" class="secondary" data-send-version="${esc(version.id)}">Job သို့ ပို့မယ်</button></div></article>`;
    }).join(' ');
  }
  const selected = versions.find(item => item.id === selectedVersionId);
  versionViewEl.innerHTML = selected
    ? `<div class="script-writer"><h3>${esc(selected.label_my || selected.id)} · စာလုံးရေ ${selected.char_count || 0}</h3><pre style="white-space:pre-wrap;font-family:inherit">${esc(selected.text || '')}</pre></div>`
    : '';
}

function render(data) {
  renderChampion(data);
  renderEstimate(data);
  renderProgress(data);
  const key = `${data.current_run?.id || ''}|${data.current_run?.status || ''}|${data.current_run?.revision_version_id || ''}|${data.current_run?.critique_id || ''}|${data.progress?.step || ''}|${data.progress?.running}|${data.progress?.error_detail || ''}|${data.critique?.id || ''}|${(data.versions || []).map(v => v.id).join(',')}|${data.can_resume}|${data.resume_step || ''}|${data.can_next_round}|${data.can_send}|${data.sent_job_id || ''}|${data.sent_version_id || ''}`;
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

nextRoundButton.addEventListener('click', async () => {
  selectedVersionId = null;
  lastKey = '';
  nextRoundButton.disabled = true;
  messageEl.textContent = '';
  try {
    await api('/api/script/next-round', {method: 'POST'});
    messageEl.textContent = 'နောက်တစ်ကြိမ် စစ်ဆေးပြင်ဆင်မှု စတင်ပါပြီ။';
    await refresh();
    schedulePoll();
  } catch (error) {
    messageEl.textContent = error.message;
    nextRoundButton.disabled = false;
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

const originalRender = render;
render = function (data) {
  window.__scriptData = data;
  originalRender(data);
};

refresh();
