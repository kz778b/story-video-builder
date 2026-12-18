const listEl = document.querySelector('#ideas-list');
const messageEl = document.querySelector('#ideas-message');
const generateButton = document.querySelector('#generate-ideas');
const usageEl = document.querySelector('#usage-counts');
async function api(url, options = {}) {
  const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'တောင်းဆိုမှု မအောင်မြင်ပါ။');
  return data;
}
function esc(value) { const node = document.createElement('div'); node.textContent = value ?? ''; return node.innerHTML; }
function card(idea) {
  const chosen = idea.chosen === true;
  return `<article class="idea-card ${chosen ? 'idea-chosen' : ''}"><h3>${esc(idea.title_my)}</h3><dl><dt>အစပြုမြင်ကွင်း</dt><dd>${esc(idea.hook_my)}</dd><dt>အကြောင်းအရာ</dt><dd>${esc(idea.angle_my)}</dd><dt>စူးစမ်းချင်စရာ</dt><dd>${esc(idea.why_it_works_my)}</dd><dt>ပုံဖော်နိုင်မည့်နေရာ</dt><dd>${esc(idea.setting_my)}</dd></dl><button type="button" data-choose="${esc(idea.id)}" ${chosen ? 'disabled' : ''}>${chosen ? 'ရွေးထားပြီးပါပြီ' : 'ဒါကို ရွေးမယ်'}</button>${chosen ? `<button type="button" class="secondary" data-script="${esc(idea.id)}">Script ရေးပေး</button><button type="button" class="secondary" data-pack="${esc(idea.id)}">Source pack ထုတ်ပေး</button>` : ''}<div data-script-area></div><div data-pack-area></div></article>`;
}
function renderPack(area, pack) {
  const ingredients = Array.isArray(pack.ingredients) ? pack.ingredients : [];
  area.innerHTML = `<div class="source-pack"><p><strong>ရွေးထားသည်: <span data-selected-count>${ingredients.filter(item => item.selected).length}</span> / ${ingredients.length}</strong></p><p class="message">${pack.metadata?.model_only ? 'ရင်းမြစ်များ မရသဖြင့် idea ကိုအခြေခံပြီး model-only ထုတ်ထားသည်။' : `ပါဝင်လာသောရင်းမြစ်: ${esc((pack.metadata?.sources_contributed || []).join(', ') || 'မရှိပါ')}`}</p><details><summary>ရှာဖွေခဲ့သော မေးခွန်းများ</summary><p>${(pack.queries || []).map(esc).join('<br>')}</p></details>${ingredients.map((item, index) => `<label class="ingredient"><input type="checkbox" data-ingredient="${index}" ${item.selected ? 'checked' : ''}><span><strong>${esc(item.kind)}</strong> — ${esc(item.text_my)}<small><a target="_blank" rel="noopener" href="${esc(item.source_url)}">${esc(item.source_title)}</a></small></span></label>`).join('')}<button type="button" class="secondary" data-save-pack>ရွေးချယ်မှု သိမ်းမယ်</button><span class="message" data-pack-message></span></div>`;
}
function renderScript(area, data, ideaId) {
  const current = data.current || {};
  area.innerHTML = `<div class="script-writer"><label>အရှည်ရွေးပါ<select data-script-length><option value="short">တို — ၆,၀၀၀ လုံးခန့်</option><option value="normal" selected>ပုံမှန် — ၁၁,၀၀၀ လုံးခန့်</option><option value="long">ရှည် — ၁၄,၀၀၀ လုံးခန့်</option></select></label><textarea data-script-text>${esc(current.text || '')}</textarea><p class="message">စာလုံးရေ: ${current.char_count || 0} · ဝါကျရေ: ${current.sentence_count || 0} · တစ်ဝါကျ ပျမ်းမျှ စာလုံး: ${current.average_words_per_sentence || 0}</p><div class="button-row"><button type="button" data-save-script>သိမ်းမယ်</button><button type="button" class="secondary" data-regenerate-script>ပြန်ရေးပေး</button><button type="button" class="secondary" data-send-script>Job အသစ်အဖြစ် ပို့မယ်</button><a class="link" href="/api/ideas/${encodeURIComponent(ideaId)}/script.txt">Download .txt</a></div><p data-script-message class="message"></p><details><summary>အရင် version များ</summary>${(data.versions || []).map(version => `<button type="button" class="secondary" data-restore-version="${esc(version.id)}">${esc(version.created_at)} · ${version.char_count} လုံး</button>`).join(' ')}</details></div>`;
}
function render(data) {
  const batches = Array.isArray(data.batches) ? data.batches : [];
  if (!batches.length) { listEl.innerHTML = '<p class="empty">အကြံ batch မရှိသေးပါ။</p>'; return; }
  listEl.innerHTML = batches.map(batch => `<section class="idea-batch"><div class="batch-meta"><h3>${batch.hint ? `“${esc(batch.hint)}”` : 'အံ့ဩစရာ အကြံများ'}</h3><span>${esc(new Date(batch.created_at).toLocaleString())}</span></div><div class="idea-grid">${(batch.ideas || []).map(card).join('')}</div></section>`).join('');
}
async function hydrateSavedScripts() {
  const buttons = [...listEl.querySelectorAll('[data-script]')];
  await Promise.all(buttons.map(async button => {
    const card = button.closest('.idea-card');
    const area = card?.querySelector('[data-script-area]');
    if (!area || area.dataset.loaded === 'true') return;
    try {
      const data = await api(`/api/ideas/${encodeURIComponent(button.dataset.script)}/script`);
      renderScript(area, data, button.dataset.script);
      area.dataset.loaded = 'true';
    } catch (error) {
      if (error?.message && !error.message.includes('Script မရှိသေးပါ')) messageEl.textContent = error.message;
    }
  }));
}
async function refresh() { try { render(await api('/api/ideas')); await hydrateSavedScripts(); } catch (error) { messageEl.textContent = error.message; } }
async function refreshUsage() {
  try {
    const data = await api('/api/usage');
    const rows = Object.entries(data.models || {}).map(([model, count]) => `${esc(model)}: ${count}`).join(' · ') || 'မရှိသေးပါ';
    const cost = data.cost || {};
    const roleRows = Object.entries(cost.by_role_usd || {}).map(([role, amount]) => `${esc(role)}: $${Number(amount).toFixed(6)}`).join(' · ') || 'မရှိသေးပါ';
    usageEl.textContent = `ဒီနေ့ model ခေါ်ဆိုမှု ခန့်မှန်းစာရင်း: ${rows} | ဒီနေ့ကုန်ကျစရိတ် $${Number(cost.today_usd || 0).toFixed(6)} | ဒီလ $${Number(cost.month_usd || 0).toFixed(6)} | Role: ${roleRows}`;
  } catch (error) { usageEl.textContent = 'အသုံးပြုမှုစာရင်း မရနိုင်ပါ။'; }
}
generateButton.addEventListener('click', async () => { generateButton.disabled = true; messageEl.textContent = 'အကြံများ ထုတ်နေသည်…'; try { await api('/api/ideas', {method: 'POST', body: JSON.stringify({hint: document.querySelector('#idea-hint').value})}); messageEl.textContent = 'အကြံ batch အသစ် ရပါပြီ။'; await refresh(); await refreshUsage(); } catch (error) { messageEl.textContent = `${error.message} ထပ်ကြိုးစားပါ။`; } finally { generateButton.disabled = false; } });
document.querySelector('#ideas-refresh').addEventListener('click', refresh);
listEl.addEventListener('click', async event => {
  const choose = event.target.closest('[data-choose]');
  const packButton = event.target.closest('[data-pack]');
  const saveButton = event.target.closest('[data-save-pack]');
  const scriptButton = event.target.closest('[data-script]');
  const restoreButton = event.target.closest('[data-restore-version]');
  const saveScript = event.target.closest('[data-save-script]');
  const regenerateScript = event.target.closest('[data-regenerate-script]');
  const sendScript = event.target.closest('[data-send-script]');
  let activePackButton = null;
  let activeScriptButton = null;
  try {
    if (choose) { choose.disabled = true; await api(`/api/ideas/${encodeURIComponent(choose.dataset.choose)}/choose`, {method: 'POST'}); messageEl.textContent = 'ဒီအကြံကို ရွေးထားပါပြီ။'; await refresh(); await refreshUsage(); return; }
    if (scriptButton) {
      activeScriptButton = scriptButton;
      const area = scriptButton.closest('.idea-card').querySelector('[data-script-area]');
      scriptButton.disabled = true; scriptButton.textContent = 'ရေးနေသည်… ခဏစောင့်ပါ';
      renderScript(area, await api(`/api/ideas/${encodeURIComponent(scriptButton.dataset.script)}/script`, {method: 'POST', body: JSON.stringify({length: 'normal'})}), scriptButton.dataset.script);
      scriptButton.textContent = 'Script ပြန်ရေးပေး'; scriptButton.disabled = false; return;
    }
    if (restoreButton) {
      const card = restoreButton.closest('.idea-card');
      const ideaId = card.querySelector('[data-script]').dataset.script;
      renderScript(card.querySelector('[data-script-area]'), await api(`/api/ideas/${encodeURIComponent(ideaId)}/script/restore`, {method: 'POST', body: JSON.stringify({version_id: restoreButton.dataset.restoreVersion})}), ideaId); return;
    }
    if (saveScript) {
      const card = saveScript.closest('.idea-card'); const ideaId = card.querySelector('[data-script]').dataset.script;
      renderScript(card.querySelector('[data-script-area]'), await api(`/api/ideas/${encodeURIComponent(ideaId)}/script`, {method: 'PUT', body: JSON.stringify({text: card.querySelector('[data-script-text]').value})}), ideaId); return;
    }
    if (regenerateScript) {
      if (!confirm('Quality model quota သုံးပြီး Script ပြန်ရေးမလား?')) return;
      const card = regenerateScript.closest('.idea-card'); const ideaId = card.querySelector('[data-script]').dataset.script;
      renderScript(card.querySelector('[data-script-area]'), await api(`/api/ideas/${encodeURIComponent(ideaId)}/script`, {method: 'POST', body: JSON.stringify({length: card.querySelector('[data-script-length]').value})}), ideaId); return;
    }
    if (sendScript) {
      const card = sendScript.closest('.idea-card'); const ideaId = card.querySelector('[data-script]').dataset.script;
      const sent = await api(`/api/ideas/${encodeURIComponent(ideaId)}/script/send-to-job`, {method: 'POST'}); messageEl.textContent = `Job အသစ် ဖန်တီးပြီးပါပြီ: ${sent.job_id}`; return;
    }
    if (packButton) {
      activePackButton = packButton;
      packButton.disabled = true; packButton.textContent = 'ထုတ်နေသည်…';
      const area = packButton.closest('.idea-card').querySelector('[data-pack-area]');
      renderPack(area, await api(`/api/ideas/${encodeURIComponent(packButton.dataset.pack)}/source-pack`, {method: 'POST'}));
      packButton.textContent = 'Source pack ပြန်ထုတ်';
      packButton.disabled = false;
      return;
    }
    if (saveButton) {
      const area = saveButton.closest('.source-pack');
      const card = saveButton.closest('.idea-card');
      const ideaId = card.querySelector('[data-pack]').dataset.pack;
      const selected_ids = [...area.querySelectorAll('[data-ingredient]:checked')].map(input => Number(input.dataset.ingredient));
      await api(`/api/ideas/${encodeURIComponent(ideaId)}/source-pack/selection`, {method: 'POST', body: JSON.stringify({selected_ids})});
      area.querySelector('[data-pack-message]').textContent = 'ရွေးချယ်မှု သိမ်းပြီးပါပြီ။';
    }
  } catch (error) { messageEl.textContent = `${error.message || 'လုပ်ဆောင်၍ မရပါ။'} ထပ်ကြိုးစားပါ။`; if (activePackButton) { activePackButton.disabled = false; activePackButton.textContent = 'Source pack ထပ်ထုတ်'; } if (activeScriptButton) { activeScriptButton.disabled = false; activeScriptButton.textContent = 'Script ထပ်ရေးပေး'; } }
});
refresh();
refreshUsage();
