const messageEl = document.querySelector('#champion-message');
const listEl = document.querySelector('#champion-list');
let startingRound = false;
function esc(value) { const node = document.createElement('div'); node.textContent = value ?? ''; return node.innerHTML; }
async function api(url, options = {}) { const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options}); const data = await response.json().catch(() => ({})); if (!response.ok) throw new Error(data.detail || 'တောင်းဆိုမှု မအောင်မြင်ပါ။'); return data; }
function render(data) {
  const estimate = data.estimate || {};
  document.querySelector('#champion-estimate').textContent = `ခန့်မှန်းကုန်ကျစရိတ် $${Number(estimate.estimated_cost_usd || 0).toFixed(2)} · generation ${estimate.generation_calls || 0} + judges ${estimate.judge_calls || 0}`;
  const progress = data.progress || {};
  document.querySelector('#champion-progress').textContent = progress.message_my || (progress.running ? progress.state : 'အဆင်သင့်');
  document.querySelector('#reserve-count').textContent = `Reserve bank: ${data.reserve_count || 0}`;
  const cards = data.champions || [];
  const round = data.round || {};
  const failures = [...(round.generation_failures || []), ...(round.judge_failures || [])];
  if (startingRound || progress.running) messageEl.textContent = '';
  else if (failures.length) messageEl.textContent = failures.map(item => `${esc(item.bucket || item.role)} — ${esc(item.error)}`).join(' · ');
  listEl.innerHTML = cards.length ? cards.map(card => `<article class="idea-card"><h3>${esc(card.title_my)}</h3><p><strong>Hook:</strong> ${esc(card.hook_my)}</p><p><strong>Mechanism:</strong> ${esc(card.mechanism)}</p><ol>${(card.layers || []).map(layer => `<li>${esc(layer)}</li>`).join('')}</ol><p><strong>Example:</strong> ${esc(card.concrete_example)}</p><p><strong>ပြောင်းလဲမြင်ပုံ:</strong> ${esc(card.changed_view)}</p><p><strong>Judge votes:</strong> ${card.passes || 0}/3</p>${(card.dissent || []).length ? `<p class="message">Dissent: ${esc(card.dissent.join(' · '))}</p>` : ''}<button type="button" data-choose="${esc(card.candidate_id)}">ဒါကို ရွေးမယ်</button></article>`).join('') : '<p>အောင်မြင်သော champion မရှိသေးပါ။</p>';
}
async function refresh() { try { render(await api('/api/champions')); } catch (error) { messageEl.textContent = error.message; } finally { startingRound = false; } }
document.querySelector('#generate-champions').addEventListener('click', async event => { const button = event.currentTarget; button.disabled = true; startingRound = true; messageEl.textContent = ''; try { await api('/api/champions', {method: 'POST'}); messageEl.textContent = 'Round စတင်ပါပြီ။'; } catch (error) { messageEl.textContent = error.message; } finally { button.disabled = false; await refresh(); } });
listEl.addEventListener('click', async event => { const button = event.target.closest('[data-choose]'); if (!button) return; button.disabled = true; try { await api(`/api/champions/${encodeURIComponent(button.dataset.choose)}/choose`, {method: 'POST'}); messageEl.textContent = 'Champion ကို ရွေးပြီးပါပြီ။'; await refresh(); } catch (error) { messageEl.textContent = error.message; button.disabled = false; } });
refresh(); setInterval(refresh, 3000);
