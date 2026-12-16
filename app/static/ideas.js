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
  return `<article class="idea-card ${chosen ? 'idea-chosen' : ''}"><h3>${esc(idea.title_my)}</h3><dl><dt>အစပြုမြင်ကွင်း</dt><dd>${esc(idea.hook_my)}</dd><dt>အကြောင်းအရာ</dt><dd>${esc(idea.angle_my)}</dd><dt>စူးစမ်းချင်စရာ</dt><dd>${esc(idea.why_it_works_my)}</dd><dt>ပုံဖော်နိုင်မည့်နေရာ</dt><dd>${esc(idea.setting_my)}</dd></dl><button type="button" data-choose="${esc(idea.id)}" ${chosen ? 'disabled' : ''}>${chosen ? 'ရွေးထားပြီးပါပြီ' : 'ဒါကို ရွေးမယ်'}</button></article>`;
}
function render(data) {
  const batches = Array.isArray(data.batches) ? data.batches : [];
  if (!batches.length) { listEl.innerHTML = '<p class="empty">အကြံ batch မရှိသေးပါ။</p>'; return; }
  listEl.innerHTML = batches.map(batch => `<section class="idea-batch"><div class="batch-meta"><h3>${batch.hint ? `“${esc(batch.hint)}”` : 'အံ့ဩစရာ အကြံများ'}</h3><span>${esc(new Date(batch.created_at).toLocaleString())}</span></div><div class="idea-grid">${(batch.ideas || []).map(card).join('')}</div></section>`).join('');
}
async function refresh() { try { render(await api('/api/ideas')); } catch (error) { messageEl.textContent = error.message; } }
async function refreshUsage() {
  try {
    const data = await api('/api/usage');
    const rows = Object.entries(data.models || {}).map(([model, count]) => `${esc(model)}: ${count}`).join(' · ') || 'မရှိသေးပါ';
    usageEl.textContent = `ဒီနေ့ model ခေါ်ဆိုမှု ခန့်မှန်းစာရင်း (local estimate): ${rows}`;
  } catch (error) { usageEl.textContent = 'အသုံးပြုမှုစာရင်း မရနိုင်ပါ။'; }
}
generateButton.addEventListener('click', async () => { generateButton.disabled = true; messageEl.textContent = 'အကြံများ ထုတ်နေသည်…'; try { await api('/api/ideas', {method: 'POST', body: JSON.stringify({hint: document.querySelector('#idea-hint').value})}); messageEl.textContent = 'အကြံ batch အသစ် ရပါပြီ။'; await refresh(); await refreshUsage(); } catch (error) { messageEl.textContent = `${error.message} ထပ်ကြိုးစားပါ။`; } finally { generateButton.disabled = false; } });
document.querySelector('#ideas-refresh').addEventListener('click', refresh);
listEl.addEventListener('click', async event => { const button = event.target.closest('[data-choose]'); if (!button) return; button.disabled = true; try { await api(`/api/ideas/${encodeURIComponent(button.dataset.choose)}/choose`, {method: 'POST'}); messageEl.textContent = 'ဒီအကြံကို ရွေးထားပါပြီ။'; await refresh(); await refreshUsage(); } catch (error) { messageEl.textContent = error.message; button.disabled = false; } });
refresh();
refreshUsage();
