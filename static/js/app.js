/* ===================================================================
   WebCraft AI — Frontend v3 (Agent edition)
   ===================================================================
   Flow:
     1. User types prompt → POST /api/projects → {projectId, runId}
     2. Subscribe to GET /api/runs/{runId}/events (SSE)
     3. Each event updates Chat / Trace panels in real time
     4. On 'question' event → show questions form → POST /answer
     5. On 'done' event → unlock Preview / Code tabs, load pages
     6. Refine → POST /api/projects/{id}/refine → new run + SSE
     7. Approve → POST /approve; Deploy → POST /deploy
=================================================================== */

'use strict';

// ── State ─────────────────────────────────────────────────────────────────
const state = {
  phase:      'idle',    // idle | running | waiting | done | failed
  projectId:  null,
  runId:      null,
  pages:      [],        // [{slug, title, url}]
  currentSlug: null,
  deviceMode:  'desktop',
  approved:    false,
  evtSource:   null,     // EventSource instance
};

// ── DOM helpers ───────────────────────────────────────────────────────────
const $  = id => document.getElementById(id);
const esc = s  => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');

const els = {
  chatWindow:     $('chatWindow'),
  questionsPanel: $('questionsPanel'),
  questionsList:  $('questionsList'),
  qHeading:       $('qHeading'),
  inputArea:      $('inputArea'),
  promptInput:    $('promptInput'),
  sendBtn:        $('sendBtn'),
  charCounter:    $('charCounter'),
  traceWindow:    $('traceWindow'),
  traceSubtitle:  $('traceSubtitle'),
  pageTabs:       $('pageTabs'),
  previewFrame:   $('previewFrame'),
  iframeWrapper:  $('iframeWrapper'),
  browserUrl:     $('browserUrl'),
  versionSelect:  $('versionSelect'),
  codeContent:    $('codeContent'),
  codeStats:      $('codeStats'),
  refineInput:    $('refineInput'),
  btnApprove:     $('btnApprove'),
  toast:          $('toast'),
  stateDot:       $('stateDot'),
  stateLabel:     $('stateLabel'),
  traceBadge:     $('traceBadge'),
  previewBadge:   $('previewBadge'),
};

// ── Sidebar toggle ─────────────────────────────────────────────────────────
$('sidebarToggle').addEventListener('click', () =>
  $('sidebar').classList.toggle('collapsed'));

// ── Textarea auto-resize + counter ────────────────────────────────────────
els.promptInput.addEventListener('input', () => {
  els.promptInput.style.height = 'auto';
  els.promptInput.style.height = Math.min(els.promptInput.scrollHeight, 150) + 'px';
  const n = els.promptInput.value.length;
  els.charCounter.textContent = `${n} / 2000`;
  els.charCounter.classList.toggle('warn',  n > 1600);
  els.charCounter.classList.toggle('limit', n > 1900);
});
els.promptInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); }
});
els.refineInput.addEventListener('keydown', e => {
  if (e.key === 'Enter') submitRefinement();
});

// ── Panel switching ────────────────────────────────────────────────────────
function showPanel(name) {
  ['chat','trace','preview','code'].forEach(p => {
    const pan = $('panel' + p.charAt(0).toUpperCase() + p.slice(1));
    const btn = $('btn'   + p.charAt(0).toUpperCase() + p.slice(1));
    if (pan) pan.classList.toggle('hidden', p !== name);
    if (btn) btn.classList.toggle('active',  p === name);
  });
  if (name === 'preview') els.previewBadge.classList.add('hidden');
  if (name === 'trace')   els.traceBadge.classList.add('hidden');
}

// ── Fill prompt from chip ──────────────────────────────────────────────────
function fillPrompt(text) {
  els.promptInput.value = text;
  els.promptInput.focus();
  els.promptInput.style.height = 'auto';
  els.promptInput.style.height = Math.min(els.promptInput.scrollHeight, 150) + 'px';
  els.charCounter.textContent = `${text.length} / 2000`;
}

// ── State pill ────────────────────────────────────────────────────────────
function setAgentState(mode, label) {
  els.stateDot.className  = `state-dot ${mode}`;
  els.stateLabel.textContent = label;
}

// ── Main send ─────────────────────────────────────────────────────────────
async function handleSend() {
  const text = els.promptInput.value.trim();
  if (!text || state.phase !== 'idle') return;

  els.promptInput.value = '';
  els.promptInput.style.height = 'auto';
  els.charCounter.textContent = '0 / 2000';
  els.sendBtn.disabled = true;
  els.inputArea.style.display = 'none';

  addChatMsg('user', text);
  addChatMsg('assistant', '⚡ Starting the agent… watch the <b>Trace</b> panel for live updates.');

  state.phase = 'running';
  setAgentState('running', 'Starting…');

  try {
    const res  = await fetch('/api/projects', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ prompt: text }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Server error');

    state.projectId = data.projectId;
    state.runId     = data.runId;

    subscribeSSE(data.runId);
  } catch (err) {
    _resetToIdle();
    addChatMsg('assistant', `❌ ${esc(err.message)}`);
    showToast(err.message, 'error');
  }
}

// ── SSE subscription ──────────────────────────────────────────────────────
function subscribeSSE(runId) {
  if (state.evtSource) state.evtSource.close();

  const es = new EventSource(`/api/runs/${runId}/events`);
  state.evtSource = es;

  es.addEventListener('message', e => {
    try {
      const payload = JSON.parse(e.data);
      handleSSEEvent(payload);
    } catch (_) {}
  });

  es.addEventListener('close', () => es.close());

  es.onerror = () => {
    // SSE connection dropped after run ends — that's normal
    es.close();
  };
}

// ── SSE event dispatcher ───────────────────────────────────────────────────
function handleSSEEvent(payload) {
  const { type, data } = payload;

  // Always add to trace
  addTraceItem(type, data);
  // Flash trace badge when not on trace panel
  if (!$('btnTrace').classList.contains('active')) {
    els.traceBadge.classList.remove('hidden');
  }

  switch (type) {
    case 'thought':
      setAgentState('running', 'Thinking…');
      break;

    case 'tool_call':
      setAgentState('running', data.tool || 'Working…');
      if (data.tool === 'plan_site') {
        addChatMsg('assistant', `📋 Planning your site…`);
      } else if (data.tool === 'generate_page') {
        addChatMsg('assistant', `✍️ Writing page: <b>${esc(data.args?.slug || '')}</b>`);
      } else if (data.tool === 'validate_site') {
        addChatMsg('assistant', `🔍 Running validator…`);
      } else if (data.tool === 'edit_page') {
        addChatMsg('assistant', `✏️ Editing page: <b>${esc(data.args?.slug || '')}</b>`);
      }
      break;

    case 'question':
      setAgentState('waiting', 'Waiting for you…');
      state.phase = 'waiting';
      renderQuestions(data.questions || []);
      showPanel('chat');
      addChatMsg('assistant', `❓ I have ${data.questions?.length || 1} quick question${(data.questions?.length||1)>1?'s':''} before I start building.`);
      break;

    case 'validation': {
      const r = data.report || {};
      const passed = r.passed;
      const score  = r.score ?? 0;
      if (passed) {
        addChatMsg('assistant', `✅ Validation passed — score <b>${score}/100</b>. Saving version…`);
      } else {
        const n = (r.errors || []).length;
        addChatMsg('assistant', `⚠️ Validator found <b>${n} error${n>1?'s':''}</b> — fixing automatically…`);
      }
      break;
    }

    case 'fix':
      setAgentState('running', `Fix cycle ${data.fix_cycle}`);
      addChatMsg('assistant', `🔧 Fix cycle ${data.fix_cycle} — correcting ${(data.errors||[]).length} error(s)…`);
      break;

    case 'version':
      addChatMsg('assistant', `💾 Saved version ${data.version_num}.`);
      refreshVersions();
      break;

    case 'plan':
      addChatMsg('assistant', `📋 Site plan ready: <b>${(data.spec?.pages||[]).map(p=>p.title).join(', ')}</b>`);
      break;

    case 'state':
      setAgentState('running', data.state || 'Running…');
      break;

    case 'done':
      setAgentState('done', 'Done!');
      state.phase = 'done';
      _onDone(data);
      break;

    case 'error':
      setAgentState('failed', 'Failed');
      state.phase = 'failed';
      addChatMsg('assistant', `❌ ${esc(data.message || 'Unknown error')}`);
      _resetToIdle(false);
      showToast(data.message || 'Agent error', 'error');
      break;
  }
}

// ── Render questions form ──────────────────────────────────────────────────
function renderQuestions(questions) {
  els.questionsList.innerHTML = '';
  els.qHeading.textContent = `${questions.length} question${questions.length > 1 ? 's' : ''} from the agent`;

  questions.forEach((q, i) => {
    const div = document.createElement('div');
    div.className = 'question-item';
    div.innerHTML = `
      <label for="aq${i}"><strong>Q${i+1}.</strong> ${esc(q)}</label>
      <textarea id="aq${i}" rows="2" placeholder="Your answer…"></textarea>
    `;
    els.questionsList.appendChild(div);
  });

  els.questionsPanel.classList.remove('hidden');
  els.questionsPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ── Submit answers ─────────────────────────────────────────────────────────
async function submitAnswers() {
  const textareas = els.questionsList.querySelectorAll('textarea');
  const answers   = [...textareas].map(t => t.value.trim() || '(no answer)');

  // Show answers in chat
  const summary = answers.map((a, i) => `Q${i+1}: ${esc(a)}`).join('<br>');
  addChatMsg('user', summary);

  els.questionsPanel.classList.add('hidden');
  els.questionsList.innerHTML = '';
  state.phase = 'running';
  setAgentState('running', 'Resuming…');

  try {
    await fetch(`/api/runs/${state.runId}/answer`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ answers }),
    });
  } catch (err) {
    showToast('Failed to send answers', 'error');
  }
}

// ── Done handler ──────────────────────────────────────────────────────────
function _onDone(data) {
  const pages   = data.pages || [];
  const summary = data.summary || 'Your website is ready!';
  const isFallback = data.fallback || false;

  state.pages = pages;

  const msg = isFallback
    ? `⚡ ${esc(summary)}`
    : `🎉 ${esc(summary)} — <b>${pages.length} page${pages.length>1?'s':''}</b> built and validated.`;
  addChatMsg('assistant', msg);

  if (pages.length > 0) {
    $('btnPreview').disabled = false;
    $('btnCode').disabled    = false;
    els.previewBadge.classList.remove('hidden');

    renderPageTabs(pages);
    loadPage(pages[0]);
    refreshVersions();
    showPanel('preview');
    showToast(isFallback ? 'Fallback version shown.' : 'Site ready! 🎉', isFallback ? '' : 'success');
  }

  _resetToIdle(false);
}

// ── Page tabs ─────────────────────────────────────────────────────────────
function renderPageTabs(pages) {
  els.pageTabs.innerHTML = '';
  pages.forEach((p, i) => {
    const btn = document.createElement('button');
    btn.className = 'page-tab' + (i === 0 ? ' active' : '');
    btn.textContent = p.title || p.slug;
    btn.onclick = () => {
      document.querySelectorAll('.page-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      loadPage(p);
    };
    els.pageTabs.appendChild(btn);
  });
}

function loadPage(page) {
  state.currentSlug = page.slug;
  els.previewFrame.src = page.url;
  els.browserUrl.textContent = page.url;
  // Load code view
  fetch(page.url)
    .then(r => r.text())
    .then(html => {
      els.codeContent.textContent = html;
      const lines = html.split('\n').length;
      const kb    = (new Blob([html]).size / 1024).toFixed(1);
      els.codeStats.textContent = `${page.title} · ${lines} lines · ${kb} KB`;
    })
    .catch(() => {});
}

// ── Version dropdown ───────────────────────────────────────────────────────
async function refreshVersions() {
  if (!state.projectId) return;
  try {
    const res  = await fetch(`/api/projects/${state.projectId}/versions`);
    const list = await res.json();
    els.versionSelect.innerHTML = '<option value="">Versions</option>';
    list.forEach(v => {
      const opt = document.createElement('option');
      opt.value = v.version_num;
      const d = new Date(v.created_at * 1000);
      opt.textContent = `v${v.version_num} — ${d.toLocaleTimeString()}${v.note ? ' · ' + v.note : ''}`;
      els.versionSelect.appendChild(opt);
    });
  } catch (_) {}
}

async function restoreVersion(vNum) {
  if (!vNum || !state.projectId) return;
  try {
    const res  = await fetch(`/api/projects/${state.projectId}/versions/${vNum}/restore`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    state.pages = data.pages || state.pages;
    renderPageTabs(state.pages);
    if (state.pages.length) loadPage(state.pages[0]);
    showToast(`Restored version ${vNum}`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ── Refinement ─────────────────────────────────────────────────────────────
async function submitRefinement() {
  const instruction = els.refineInput.value.trim();
  if (!instruction || !state.projectId) return;
  if (state.phase === 'running') { showToast('Agent is still running', 'error'); return; }

  els.refineInput.value = '';
  addChatMsg('user', `Refine: ${esc(instruction)}`);
  addChatMsg('assistant', `🔄 Starting refinement…`);
  state.phase = 'running';
  setAgentState('running', 'Refining…');

  try {
    const res  = await fetch(`/api/projects/${state.projectId}/refine`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ instruction }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Server error');

    state.runId = data.runId;
    subscribeSSE(data.runId);
    showPanel('trace');
  } catch (err) {
    _resetToIdle(false);
    addChatMsg('assistant', `❌ ${esc(err.message)}`);
    showToast(err.message, 'error');
  }
}

// ── Approve & Deploy ───────────────────────────────────────────────────────
async function approveAndDeploy() {
  if (!state.projectId) return;
  if (!state.approved) {
    // First click = approve
    try {
      const r = await fetch(`/api/projects/${state.projectId}/approve`, { method: 'POST' });
      if (!r.ok) throw new Error('Approval failed');
      state.approved = true;
      els.btnApprove.classList.add('approved');
      els.btnApprove.textContent = 'Deploying…';
    } catch (err) {
      showToast(err.message, 'error'); return;
    }
  }
  // Deploy
  try {
    const r    = await fetch(`/api/projects/${state.projectId}/deploy`, { method: 'POST' });
    const data = await r.json();
    if (data.ok) {
      showToast('Deployed! ' + (data.url || ''), 'success');
      addChatMsg('assistant', `🚀 Deployed successfully!`);
    } else {
      showToast(data.message || 'Deploy not configured', '');
      addChatMsg('assistant', `ℹ️ ${esc(data.message)}`);
    }
    els.btnApprove.textContent = data.ok ? '✓ Deployed' : 'Approve & Deploy';
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ── Device toggle ──────────────────────────────────────────────────────────
function setDevice(mode) {
  state.deviceMode = mode;
  els.iframeWrapper.className = `iframe-wrapper ${mode}`;
  document.querySelectorAll('.device-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.device === mode));
}

// ── Preview helpers ────────────────────────────────────────────────────────
function reloadPreview() {
  if (els.previewFrame.src) els.previewFrame.src = els.previewFrame.src;
}

// ── Export ZIP ─────────────────────────────────────────────────────────────
function exportZip() {
  if (!state.projectId) { showToast('No project yet', 'error'); return; }
  window.location = `/api/projects/${state.projectId}/export`;
  showToast('Downloading ZIP…', 'success');
}

// ── Copy code ──────────────────────────────────────────────────────────────
async function copyCode() {
  const code = els.codeContent.textContent;
  if (!code) { showToast('No code yet', 'error'); return; }
  try {
    await navigator.clipboard.writeText(code);
    const btn = $('copyBtn');
    const orig = btn.innerHTML;
    btn.innerHTML = '✓ Copied';
    showToast('Copied!', 'success');
    setTimeout(() => { btn.innerHTML = orig; }, 2000);
  } catch {
    showToast('Copy failed', 'error');
  }
}

// ── Clear trace ────────────────────────────────────────────────────────────
function clearTrace() {
  els.traceWindow.innerHTML = '';
}

// ── Reset to idle ──────────────────────────────────────────────────────────
function _resetToIdle(clearAll = true) {
  els.sendBtn.disabled        = false;
  els.inputArea.style.display = '';
  if (clearAll) {
    state.phase     = 'idle';
    state.projectId = null;
    state.runId     = null;
    state.pages     = [];
    state.approved  = false;
  } else {
    state.phase = 'done';
  }
}

function resetAll() {
  if (state.evtSource) { state.evtSource.close(); state.evtSource = null; }
  _resetToIdle(true);
  els.chatWindow.innerHTML = buildWelcomeCard();
  clearTrace();
  els.questionsPanel.classList.add('hidden');
  els.codeContent.textContent = '';
  els.pageTabs.innerHTML = '';
  els.versionSelect.innerHTML = '<option value="">Versions</option>';
  els.previewFrame.src = '';
  $('btnPreview').disabled = true;
  $('btnCode').disabled    = true;
  els.previewBadge.classList.add('hidden');
  els.traceBadge.classList.add('hidden');
  els.btnApprove.classList.remove('approved');
  els.btnApprove.textContent = 'Approve & Deploy';
  setAgentState('idle', 'Ready');
  showPanel('chat');
}

// ── Trace rendering ────────────────────────────────────────────────────────
const TRACE_ICONS = {
  thought:    '💭', tool_call:  '🔧', observation: '👁',
  question:   '❓', validation: '✅', fix:         '🛠',
  version:    '💾', done:       '✓',  error:       '✕',
  plan:       '📋', state:      '→',
};
const TRACE_LABELS = {
  thought:    'Thought',    tool_call:   'Tool Call',  observation: 'Observation',
  question:   'Question',   validation:  'Validation', fix:         'Fix',
  version:    'Version',    done:        'Done',        error:       'Error',
  plan:       'Plan',       state:       'State',
};

function addTraceItem(type, data) {
  const div = document.createElement('div');
  div.className = `trace-item ${type}`;

  let bodyHtml = '';

  if (type === 'thought') {
    bodyHtml = `<div class="ti-type">${TRACE_LABELS[type]||type}</div>
                <div class="ti-text">${esc(data.thought||'')}</div>`;

  } else if (type === 'tool_call') {
    const args = data.args || {};
    // Summarise args — omit large HTML bodies
    const argSummary = JSON.stringify(args, (k, v) =>
      typeof v === 'string' && v.length > 100 ? '[…]' : v
    );
    bodyHtml = `<div class="ti-type">${esc(data.tool||'')}</div>
                <div class="ti-text"><span class="trace-args">${esc(argSummary)}</span></div>`;

  } else if (type === 'validation') {
    const r      = data.report || {};
    const passed = r.passed;
    const score  = r.score ?? '?';
    const cls    = passed ? '' : ' fail';
    div.className += cls;
    const badge  = `<span class="score-badge ${score>=80?'good':score>=50?'warn':'bad'}">${score}/100</span>`;
    const errHtml = !passed && (r.errors||[]).length
      ? `<ul class="trace-errors">${(r.errors||[]).slice(0,6).map(e =>
            `<li>${esc(e.page)}: ${esc(e.message)}</li>`).join('')}</ul>`
      : '';
    const warnHtml = (r.warnings||[]).length
      ? `<ul class="trace-errors trace-warnings">${(r.warnings||[]).slice(0,3).map(w =>
            `<li>${esc(w.page)}: ${esc(w.message)}</li>`).join('')}</ul>`
      : '';
    bodyHtml = `<div class="ti-type">Validation ${passed?'Passed':'Failed'}${badge}</div>
                ${errHtml}${warnHtml}`;

  } else if (type === 'question') {
    const qs = (data.questions||[]).map(q => `<li>${esc(q)}</li>`).join('');
    bodyHtml = `<div class="ti-type">${TRACE_LABELS[type]}</div>
                <ul class="trace-errors" style="color:var(--yellow)">${qs}</ul>`;

  } else if (type === 'fix') {
    bodyHtml = `<div class="ti-type">Fix Cycle ${data.fix_cycle}</div>
                <div class="ti-text">${(data.errors||[]).length} error(s) to fix</div>`;

  } else if (type === 'plan') {
    const pages = (data.spec?.pages||[]).map(p => p.slug).join(', ');
    bodyHtml = `<div class="ti-type">Plan</div>
                <div class="ti-text">Pages: ${esc(pages)}</div>`;

  } else if (type === 'done') {
    bodyHtml = `<div class="ti-type">Done</div>
                <div class="ti-text">${esc(data.summary||'Finished')}</div>`;

  } else if (type === 'error') {
    bodyHtml = `<div class="ti-type">Error</div>
                <div class="ti-text" style="color:var(--red)">${esc(data.message||'Unknown error')}</div>`;

  } else if (type === 'version') {
    bodyHtml = `<div class="ti-type">Version ${data.version_num} saved</div>
                <div class="ti-text">${esc(data.note||'')}</div>`;

  } else {
    bodyHtml = `<div class="ti-type">${esc(type)}</div>
                <div class="ti-text">${esc(JSON.stringify(data).slice(0,120))}</div>`;
  }

  const icon = TRACE_ICONS[type] || '•';
  div.innerHTML = `<span class="ti-icon">${icon}</span><div class="ti-body">${bodyHtml}</div>`;
  els.traceWindow.appendChild(div);
  els.traceWindow.scrollTop = els.traceWindow.scrollHeight;
}

// ── Chat helpers ───────────────────────────────────────────────────────────
function addChatMsg(role, html) {
  const wc = $('welcomeCard');
  if (wc) wc.remove();

  const wrap   = document.createElement('div');
  wrap.className = `msg ${role}`;

  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar';
  avatar.textContent = role === 'user' ? '👤' : '⚡';

  const bubble = document.createElement('div');
  bubble.className  = 'msg-bubble';
  // role=user: textContent (safe); role=assistant: controlled HTML (from our code only)
  if (role === 'user') {
    bubble.textContent = html;
  } else {
    bubble.innerHTML = html;
  }

  wrap.append(avatar, bubble);
  els.chatWindow.appendChild(wrap);
  els.chatWindow.scrollTop = els.chatWindow.scrollHeight;
}

// ── Toast ──────────────────────────────────────────────────────────────────
let _toastTimer;
function showToast(msg, type = '') {
  els.toast.textContent = msg;
  els.toast.className   = 'toast' + (type ? ' ' + type : '');
  void els.toast.offsetWidth;
  els.toast.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => els.toast.classList.remove('show'), 3400);
}

// ── Welcome card ───────────────────────────────────────────────────────────
function buildWelcomeCard() {
  return `<div class="welcome-card" id="welcomeCard">
    <div class="welcome-glow"></div>
    <div class="welcome-icon">
      <svg width="38" height="38" viewBox="0 0 24 24" fill="none">
        <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z" fill="url(#wlg2)"/>
        <defs><linearGradient id="wlg2" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#a78bfa"/><stop offset="100%" stop-color="#38bdf8"/>
        </linearGradient></defs>
      </svg>
    </div>
    <h2>What website do you want to build?</h2>
    <p>Describe your idea — the AI agent plans, builds, validates and fixes it automatically.</p>
    <div class="example-chips">
      <button class="chip" onclick="fillPrompt('A modern website for a real estate agency with property listings, an about page and a contact form')"><span>🏠</span> Real Estate</button>
      <button class="chip" onclick="fillPrompt('A portfolio website for a graphic designer with work showcase and contact')"><span>🎨</span> Portfolio</button>
      <button class="chip" onclick="fillPrompt('A restaurant website with menu, reservations and location')"><span>🍽️</span> Restaurant</button>
      <button class="chip" onclick="fillPrompt('A SaaS landing page for a project management tool with pricing')"><span>🚀</span> SaaS</button>
      <button class="chip" onclick="fillPrompt('An e-commerce store for handmade jewelry with product gallery')"><span>💎</span> E-commerce</button>
      <button class="chip" onclick="fillPrompt('A personal blog for a travel writer with destinations and stories')"><span>✈️</span> Travel Blog</button>
    </div>
  </div>`;
}

// ── Slugify ────────────────────────────────────────────────────────────────
function slugify(s) {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g,'').slice(0,40)||'website';
}

// ── Init ───────────────────────────────────────────────────────────────────
setDevice('desktop');
setAgentState('idle', 'Ready');
