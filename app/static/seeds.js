const messageEl = document.querySelector('#seed-message');
async function api(url, options = {}) { const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options}); const data = await response.json().catch(() => ({})); if (!response.ok) throw new Error(data.detail || 'တောင်းဆိုမှု မအောင်မြင်ပါ။'); return data; }
function esc(value) { const node = document.createElement('div'); node.textContent = value ?? ''; return node.innerHTML; }
function render(data) {
  const selection = data.selection || {}; const counts = data.counts || {};
  document.querySelector('#seed-estimate').textContent = `ရွေးထားသည် ${selection.selected?.length || 0} ခု · ခန့်မှန်းကုန်ကျစရိတ် $${Number(selection.estimated_cost_usd || 0).toFixed(2)} (estimate)${selection.confirmed ? ' · အတည်ပြုပြီး' : ''}`;
  const progress = data.extraction_progress || {};
  document.querySelector('#seed-progress').textContent = progress.total ? `Extraction: ${progress.completed || 0} / ${progress.total} extracted${progress.failed ? ` · ${progress.failed} failed` : ''}${progress.running ? ' · running…' : ''}` : '';
  document.querySelector('#seed-counts').innerHTML = Object.entries(counts).map(([bucket, value]) => `<p><strong>Bucket ${esc(bucket)}</strong> — extracted ${value.extracted || 0} · failed ${value.failed || 0} · unused ${value.unused || 0}</p>`).join('') || '<p>မရှိသေးပါ။</p>';
  document.querySelector('#seed-selection').innerHTML = (selection.selected || []).map(video => `<article class="idea-card"><h3>${esc(video.title)}</h3><p>Bucket ${esc(video.bucket)} · ${esc(video.channel)} · ${Number(video.view_count || 0).toLocaleString()} views · ${video.duration_seconds || 0}s</p><a target="_blank" rel="noopener" href="${esc(video.url)}">YouTube ကြည့်ရန်</a></article>`).join('') || '<p>စာရင်းမရှိသေးပါ။</p>';
  document.querySelector('#seed-list').innerHTML = (data.seeds || []).map(seed => `<article class="idea-card"><h3>${esc(seed.source_title)}</h3><p><strong>မေးခွန်း:</strong> ${esc(seed.question)}</p><p><strong>Mechanism:</strong> ${esc(seed.mechanism)}</p><p><strong>Impact:</strong> ${esc(seed.impact)}</p><p><strong>Status:</strong> ${esc(seed.status)}</p><small>${esc(seed.source_channel)} · ${esc(seed.source_video_id)}</small></article>`).join('') || '<p>Seed မရှိသေးပါ။</p>';
}
async function refresh() { try { render(await api('/api/seeds')); } catch (error) { messageEl.textContent = error.message; } }
setInterval(refresh, 3000);
document.querySelector('#seed-refresh').addEventListener('click', async () => { try { render(await api('/api/seeds/refresh', {method: 'POST'})); messageEl.textContent = 'ဗီဒီယိုစာရင်း ရပါပြီ။ အရင်စစ်ဆေးပြီး အတည်ပြုပါ။'; } catch (error) { messageEl.textContent = error.message; } });
document.querySelector('#seed-confirm').addEventListener('click', async () => { try { render({...await api('/api/seeds/confirm', {method: 'POST'}), ...(await api('/api/seeds'))}); messageEl.textContent = 'ရွေးချယ်မှု အတည်ပြုပြီးပါပြီ။'; } catch (error) { messageEl.textContent = error.message; } });
document.querySelector('#seed-extract').addEventListener('click', async () => { try { await api('/api/seeds/extract', {method: 'POST', body: '{}'}); messageEl.textContent = 'Seed extraction ပြီးပါပြီ။'; await refresh(); } catch (error) { messageEl.textContent = error.message; } });
refresh();
