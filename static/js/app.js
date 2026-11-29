/* ===================================================================
   WebCraft AI — Autonomous Website Builder Agent Frontend
   =================================================================== */

'use strict';

// ── State ──────────────────────────────────────────────────────────────────
const state = {
  sessionId: null,
  busy: false,
  hasWebsite: false,
  currentHTML: '',
  currentVersion: 0,
  versions: [],
  pendingQuestions: [],
  viewport: 'desktop',
  wrapLines: false,
};

// ── DOM refs ───────────────────────────────────────────────────────────────
const $ = id => document.getElementById(id);
const chatWindow         = $('chatWindow');
const questionsPanel     = $('questionsPanel');
const questionsReason    = $('questionsReason');
const questionsList      = $('questionsList');
const questionsForm      = $('questionsForm');
const followupBar        = $('followupBar');
const promptInput        = $('promptInput');
const sendBtn            = $('sendBtn');
const previewFrame       = $('previewFrame');
const iframeWrapper      = $('iframeWrapper');
const browserUrl         = $('browserUrl');
const previewRefineInput = $('previewRefineInput');
const previewRefineBtn   = $('previewRefineBtn');
const codeWrapper        = $('codeWrapper');
const codeContent        = $('codeContent');
const codeStats          = $('codeStats');
const previewLabel       = $('previewLabel');
const versionSelect      = $('versionSelect');
const versionBadge       = $('versionBadge');
const statusDot          = $('statusDot');
const statusText         = $('statusText');
const scorePill          = $('scorePill');
const scoreValue         = $('scoreValue');
const toast              = $('toast');


// ── Sidebar toggle ─────────────────────────────────────────────────────────
$('sidebarToggle').addEventListener('click', () => {
  $('sidebar').classList.toggle('collapsed');
});


// ── Auto-resize textarea ───────────────────────────────────────────────────
promptInput.addEventListener('input', () => {
  promptInput.style.height = 'auto';
  promptInput.style.height = Math.min(promptInput.scrollHeight, 160) + 'px';
});

promptInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    handleSend();
  }
});


// ── Panel switching ────────────────────────────────────────────────────────
function showPanel(name) {
  ['chat', 'preview', 'code'].forEach(p => {
    const cap = p.charAt(0).toUpperCase() + p.slice(1);
    $('panel' + cap).classList.toggle('hidden', p !== name);
    $('btn' + cap).classList.toggle('active', p === name);
  });
}


// ── Status helper ──────────────────────────────────────────────────────────
function setAgentStatus(label, working = false) {
  statusText.textContent = label;
  statusDot.classList.toggle('working', working);
  sendBtn.disabled = working;
  promptInput.disabled = working;
  if (previewRefineBtn) previewRefineBtn.disabled = working;
  if (previewRefineInput) previewRefineInput.disabled = working;
}


// ── Fill / quick prompt ────────────────────────────────────────────────────
function fillPrompt(text) {
  promptInput.value = text;
  promptInput.focus();
  promptInput.style.height = 'auto';
  promptInput.style.height = Math.min(promptInput.scrollHeight, 160) + 'px';
}

function sendQuickPrompt(text) {
  if (state.busy) return;
  promptInput.value = text;
  handleSend();
}

function handlePreviewRefine() {
  if (state.busy) return;
  const text = (previewRefineInput.value || '').trim();
  if (!text) return;
  previewRefineInput.value = '';
  showPanel('chat');
  addUserMessage(text);
  runAgentRequest({ message: text, skip_questions: false });
}


// ── Chat UI helpers ────────────────────────────────────────────────────────
function removeWelcomeCard() {
  const wc = $('welcomeCard');
  if (wc) wc.remove();
}

function isNearBottom(el) {
  return el.scrollHeight - el.scrollTop - el.clientHeight < 140;
}

function scrollChatToBottom(force = false) {
  if (force || isNearBottom(chatWindow)) {
    chatWindow.scrollTop = chatWindow.scrollHeight;
  }
}

function addUserMessage(text) {
  removeWelcomeCard();
  const wrap = document.createElement('div');
  wrap.className = 'msg user';
  wrap.innerHTML = `
    <div class="msg-avatar">👤</div>
    <div class="msg-bubble">${escapeHTML(text).replace(/\n/g, '<br>')}</div>
  `;
  chatWindow.appendChild(wrap);
  scrollChatToBottom(true);
}

function createAgentTurnContainer() {
  removeWelcomeCard();
  const wrap = document.createElement('div');
  wrap.className = 'msg assistant agent-turn';
  wrap.innerHTML = `
    <div class="msg-avatar">🤖</div>
    <div class="agent-turn-body">
      <div class="agent-steps"></div>
      <div class="agent-status-line">
        <span class="mini-spinner"></span>
        <span class="agent-status-text">Starting agent…</span>
        <span class="step-counter" style="margin-left:auto; font-size:0.72rem; color:var(--text-muted)"></span>
      </div>
      <div class="agent-ready-slot"></div>
      <div class="agent-final-msg" style="display:none;"></div>
    </div>
  `;
  chatWindow.appendChild(wrap);
  scrollChatToBottom(true);
  return {
    wrap,
    stepsEl: wrap.querySelector('.agent-steps'),
    statusLineEl: wrap.querySelector('.agent-status-line'),
    statusTextEl: wrap.querySelector('.agent-status-text'),
    stepCounterEl: wrap.querySelector('.step-counter'),
    readySlotEl: wrap.querySelector('.agent-ready-slot'),
    finalMsgEl: wrap.querySelector('.agent-final-msg'),
  };
}

function appendToolStep(stepsEl, icon, title, detailHtml = '', badge = '') {
  const step = document.createElement('div');
  step.className = 'tool-step';
  step.innerHTML = `
    <div class="tool-step-head">
      <span class="tool-icon">${icon}</span>
      <span class="tool-title">${escapeHTML(title)}</span>
      ${badge ? `<span class="tool-badge">${escapeHTML(badge)}</span>` : ''}
    </div>
    ${detailHtml ? `<div class="tool-step-detail">${detailHtml}</div>` : ''}
  `;
  stepsEl.appendChild(step);
  scrollChatToBottom();
  return step;
}

function renderPlanCard(stepsEl, plan) {
  const paletteHtml = (plan.color_palette || [])
    .map(c => `<span class="plan-chip">${escapeHTML(c)}</span>`)
    .join('');
  const sectionsHtml = (plan.sections || [])
    .map(s => `<span class="plan-section-tag">${escapeHTML(s)}</span>`)
    .join('');

  const detail = `
    <div class="plan-card">
      <div class="plan-row"><strong>${escapeHTML(plan.site_name || 'Website')}</strong> · <span>${escapeHTML(plan.aesthetic || '')}</span></div>
      ${plan.typography ? `<div class="plan-meta">Typography: <code>${escapeHTML(plan.typography)}</code></div>` : ''}
      ${paletteHtml ? `<div class="plan-chips">${paletteHtml}</div>` : ''}
      ${sectionsHtml ? `<div class="plan-sections">${sectionsHtml}</div>` : ''}
    </div>
  `;
  appendToolStep(stepsEl, '📋', 'Created Design Plan', detail, 'plan');
}

function renderWebsiteReadyBanner(slotEl, version, label, validation) {
  const score = validation && typeof validation.score === 'number' ? validation.score : 100;
  slotEl.innerHTML = `
    <div class="website-ready-banner">
      <div class="ready-info">
        <span class="ready-icon">🌐</span>
        <div>
          <strong>Website v${version} Ready</strong>
          <p>${escapeHTML(label || 'Generated website')} · Audit ${score}/100</p>
        </div>
      </div>
      <div class="ready-actions">
        <button type="button" class="btn-ready-primary" onclick="showPanel('preview')">👁️ View Preview</button>
        <button type="button" class="btn-secondary" onclick="showPanel('code')">📄 View Code</button>
        <button type="button" class="btn-secondary" onclick="openFullscreen()">↗ New Tab</button>
      </div>
    </div>
  `;
}


// ── Send prompt & stream agent loop ────────────────────────────────────────
async function handleSend() {
  const text = promptInput.value.trim();
  if (!text || state.busy) return;

  questionsPanel.style.display = 'none';
  state.pendingQuestions = [];

  promptInput.value = '';
  promptInput.style.height = 'auto';
  addUserMessage(text);

  await runAgentRequest({ message: text, skip_questions: false });
}

function processSseChunk(chunk, ui, activeStepMap, markBuilt) {
  const dataLines = chunk
    .split('\n')
    .filter(l => l.startsWith('data: '))
    .map(l => l.slice(6));
  if (!dataLines.length) return;
  const payloadStr = dataLines.join('\n').trim();
  if (!payloadStr) return;

  try {
    const ev = JSON.parse(payloadStr);
    handleStreamEvent(ev, ui, activeStepMap, markBuilt);
  } catch (err) {
    console.warn('Failed to parse SSE event:', payloadStr, err);
  }
}

async function runAgentRequest({ message, skip_questions }) {
  state.busy = true;
  setAgentStatus('Agent working…', true);

  const ui = createAgentTurnContainer();
  const startTime = Date.now();
  const timeInterval = setInterval(() => {
    const elapsed = ((Date.now() - startTime) / 1000).toFixed(0);
    if (ui.stepCounterEl && state.busy) {
      const existing = ui.stepCounterEl.textContent;
      const stepPart = existing.includes('Step') ? existing.split('·')[0].trim() : '';
      ui.stepCounterEl.textContent = stepPart ? `${stepPart} · ${elapsed}s` : `${elapsed}s`;
    }
  }, 1000);
  const activeStepMap = {};
  let builtInThisTurn = false;
  const markBuilt = () => { builtInThisTurn = true; };

  try {
    const res = await fetch('/api/agent/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.sessionId,
        message,
        skip_questions,
      }),
    });

    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.error || `Server error (${res.status})`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, '\n');

      const chunks = buffer.split('\n\n');
      buffer = chunks.pop();

      for (const chunk of chunks) {
        processSseChunk(chunk, ui, activeStepMap, markBuilt);
      }
    }

    // Flush any remaining trailing SSE chunk after stream closes
    if (buffer && buffer.trim()) {
      for (const chunk of buffer.replace(/\r\n/g, '\n').split('\n\n')) {
        if (chunk.trim()) {
          processSseChunk(chunk, ui, activeStepMap, markBuilt);
        }
      }
    }

    ui.statusLineEl.style.display = 'none';

    if (builtInThisTurn) {
      showToast(`Website v${state.currentVersion} ready!`, 'success');
      showPanel('preview');
    }

  } catch (err) {
    ui.statusLineEl.style.display = 'none';
    ui.finalMsgEl.style.display = 'block';
    ui.finalMsgEl.innerHTML = `<span class="err-text">❌ Agent error: ${escapeHTML(err.message)}</span>`;
    showToast('Error: ' + err.message, 'error');
  } finally {
    clearInterval(timeInterval);
    state.busy = false;
    setAgentStatus(state.hasWebsite ? `Ready (v${state.currentVersion})` : 'Agent Ready', false);
    if (!$('panelChat').classList.contains('hidden')) {
      promptInput.focus();
    }
  }
}

function handleStreamEvent(ev, ui, activeStepMap, markBuilt) {
  switch (ev.type) {
    case 'session':
      state.sessionId = ev.session_id;
      browserUrl.textContent = `localhost:5000/preview/${ev.session_id}`;
      break;

    case 'status':
      ui.statusTextEl.textContent = ev.message || 'Thinking…';
      break;

    case 'thought':
      appendToolStep(ui.stepsEl, '🧠', 'Agent Reasoning', `<p class="thought-text">${escapeHTML(ev.content)}</p>`);
      break;

    case 'tool_call': {
      const labelMap = {
        ask_user: 'Clarifying Requirements',
        create_design_plan: 'Designing Architecture & Palette',
        write_website: 'Writing Website Code',
        read_website: 'Inspecting Current Website',
        patch_website: 'Patching Website Code',
        validate_website: 'Running Quality & Responsive Audit',
      };
      const title = labelMap[ev.name] || `Running ${ev.name}`;
      ui.statusTextEl.textContent = `${title}…`;
      if (ui.stepCounterEl) ui.stepCounterEl.textContent = `Step ${ev.step}/8`;
      if (ev.name === 'write_website') {
        activeStepMap[ev.step + '_' + ev.name] = appendToolStep(
          ui.stepsEl, '✍️', 'Writing self-contained HTML/CSS/JS',
          ev.args?.summary ? `<span>${escapeHTML(ev.args.summary)} (${ev.args.lines || 0} lines)</span>` : '',
          'write'
        );
      } else if (ev.name === 'patch_website') {
        activeStepMap[ev.step + '_' + ev.name] = appendToolStep(
          ui.stepsEl, '🔧', 'Patching Website',
          ev.args?.description ? `<span>${escapeHTML(ev.args.description)}</span>` : '',
          'patch'
        );
      } else if (ev.name === 'read_website') {
        appendToolStep(ui.stepsEl, '👀', `Inspecting ${ev.args?.part || 'website'}`, '', 'read');
      }
      break;
    }

    case 'tool_result':
      if (ev.name === 'validate_website' && ev.result) {
        const r = ev.result;
        const ok = r.valid;
        const errList = (r.errors || []).map(e => `<li class="audit-err">✖ ${escapeHTML(e)}</li>`).join('');
        const warnList = (r.warnings || []).map(w => `<li class="audit-warn">⚠ ${escapeHTML(w)}</li>`).join('');
        const detail = (errList || warnList) ? `<ul class="audit-list">${errList}${warnList}</ul>` : '';
        appendToolStep(
          ui.stepsEl,
          ok ? '✅' : '⚠️',
          `Validation Audit: ${r.score ?? 0}/100`,
          detail,
          ok ? 'pass' : 'fix needed'
        );
      }
      break;

    case 'plan':
      if (ev.plan) renderPlanCard(ui.stepsEl, ev.plan);
      break;

    case 'questions':
      state.pendingQuestions = ev.questions || [];
      renderQuestions(state.pendingQuestions, ev.reason);
      ui.finalMsgEl.style.display = 'block';
      ui.finalMsgEl.innerHTML = formatMarkdown(
        `${ev.reason || 'I have a few quick questions before building:'}\n\nPlease fill out the questions below (or click **Skip & Build Now**).`
      );
      break;

    case 'website_updated':
      applyWebsiteUpdate(ev.html, ev.version, ev.label, ev.validation);
      renderWebsiteReadyBanner(ui.readySlotEl, ev.version, ev.label, ev.validation);
      markBuilt();
      break;

    case 'message':
      typewriterEffect(ui.finalMsgEl, formatMarkdown(ev.content || ''));
      break;

    case 'done':
      if (ev.session) {
        syncSessionSummary(ev.session);
      }
      break;

    case 'error':
      ui.finalMsgEl.style.display = 'block';
      ui.finalMsgEl.innerHTML = `<span class="err-text">❌ ${escapeHTML(ev.error || 'Unknown error')}</span>`;
      break;
  }

  scrollChatToBottom();
}


// ── Clarifying Questions UI ────────────────────────────────────────────────
function renderQuestions(questions, reason) {
  questionsReason.textContent = reason || 'Your answers help me tailor the website, or skip to build immediately.';
  questionsList.innerHTML = '';

  questions.forEach((q, i) => {
    const item = document.createElement('div');
    item.className = 'question-item';
    item.innerHTML = `
      <label for="q${i}"><strong>Q${i + 1}.</strong> ${escapeHTML(q)}</label>
      <textarea id="q${i}" name="q${i}" rows="2" placeholder="Your answer…"></textarea>
    `;
    questionsList.appendChild(item);
  });

  questionsPanel.style.display = 'block';
  questionsPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

questionsForm.addEventListener('submit', async e => {
  e.preventDefault();
  if (state.busy) return;

  const answers = state.pendingQuestions.map((q, i) => {
    const val = (document.getElementById(`q${i}`)?.value || '').trim();
    return `Q${i + 1}: ${q}\nA: ${val || '(no preference — use your best judgment)'}`;
  }).join('\n\n');

  questionsPanel.style.display = 'none';
  state.pendingQuestions = [];
  addUserMessage(answers);

  await runAgentRequest({ message: answers, skip_questions: false });
});

async function skipClarifyingQuestions() {
  if (state.busy) return;
  questionsPanel.style.display = 'none';
  state.pendingQuestions = [];
  addUserMessage('Skip questions — build the website now using your best judgment.');
  await runAgentRequest({ message: '', skip_questions: true });
}


// ── Website Update & Preview/Code Sync ─────────────────────────────────────
function applyWebsiteUpdate(html, version, label, validation) {
  state.hasWebsite = true;
  state.currentHTML = html;
  state.currentVersion = version;

  renderPreview(html);
  renderCode(html, version);

  $('btnPreview').disabled = false;
  $('btnCode').disabled = false;
  versionBadge.style.display = 'inline-block';
  versionBadge.textContent = `v${version}`;

  if (validation && typeof validation.score === 'number') {
    scorePill.style.display = 'block';
    scoreValue.textContent = validation.score;
  }

  previewLabel.textContent = `v${version} — ${label || 'Generated website'}`;
  followupBar.style.display = 'flex';
  promptInput.placeholder = 'Ask the agent to refine, add sections, change colors, or fix anything…';
}

function syncSessionSummary(summary) {
  if (!summary || !Array.isArray(summary.versions)) return;
  state.versions = summary.versions;
  versionSelect.innerHTML = '';
  summary.versions.slice().reverse().forEach(v => {
    const opt = document.createElement('option');
    opt.value = v.version;
    opt.textContent = `v${v.version} · ${v.label.slice(0, 26)} (${v.score}/100)`;
    if (v.version === state.currentVersion) opt.selected = true;
    versionSelect.appendChild(opt);
  });
}

async function restoreSelectedVersion(versionStr) {
  const versionNum = parseInt(versionStr, 10);
  if (!state.sessionId || !versionNum) return;

  try {
    const res = await fetch(`/api/agent/session/${state.sessionId}/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: versionNum }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Restore failed');
    applyWebsiteUpdate(data.html, data.version, data.label, data.validation);
    showToast(`Restored v${data.version}`, 'success');
  } catch (err) {
    showToast('Restore failed: ' + err.message, 'error');
  }
}

function renderPreview(html) {
  previewFrame.removeAttribute('src');
  previewFrame.srcdoc = html;
}

function renderCode(html, version) {
  codeContent.textContent = html;
  const lines = html.split('\n').length;
  const kb = (new Blob([html]).size / 1024).toFixed(1);
  codeStats.textContent = `v${version} · ${lines} lines · ${kb} KB · Self-contained HTML5`;
}

function toggleCodeWrap() {
  state.wrapLines = !state.wrapLines;
  codeWrapper.classList.toggle('wrap-lines', state.wrapLines);
  const btn = $('btnWrapLines');
  if (btn) btn.classList.toggle('active-toggle', state.wrapLines);
}

function setViewport(mode, btnEl) {
  state.viewport = mode;
  document.querySelectorAll('.vp-btn').forEach(b => b.classList.remove('active'));
  if (btnEl) btnEl.classList.add('active');
  iframeWrapper.classList.remove('vp-desktop', 'vp-tablet', 'vp-mobile');
  iframeWrapper.classList.add(`vp-${mode}`);
}


// ── Export Actions ─────────────────────────────────────────────────────────
function downloadWebsite() {
  if (!state.currentHTML) { showToast('No website generated yet', 'error'); return; }
  const blob = new Blob([state.currentHTML], { type: 'text/html' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `website-v${state.currentVersion || 1}.html`;
  a.click();
  showToast('Downloaded HTML!', 'success');
}

function openFullscreen() {
  if (!state.currentHTML) return;
  if (state.sessionId) {
    window.open(`/preview/${state.sessionId}`, '_blank');
    return;
  }
  const win = window.open('', '_blank');
  win.document.write(state.currentHTML);
  win.document.close();
}

async function copyCode() {
  if (!state.currentHTML) { showToast('No code yet', 'error'); return; }
  try {
    await navigator.clipboard.writeText(state.currentHTML);
    showToast('Code copied to clipboard!', 'success');
  } catch {
    showToast('Copy failed — try manually selecting the code', 'error');
  }
}


// ── Reset Session ──────────────────────────────────────────────────────────
async function resetAll() {
  if (state.busy) return;

  try {
    const res = await fetch('/api/agent/reset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.sessionId }),
    });
    const data = await res.json();
    state.sessionId = data.session_id || null;
  } catch {
    state.sessionId = null;
  }

  state.hasWebsite = false;
  state.currentHTML = '';
  state.currentVersion = 0;
  state.versions = [];
  state.pendingQuestions = [];

  chatWindow.innerHTML = `
    <div class="welcome-card" id="welcomeCard">
      <div class="welcome-icon">🤖</div>
      <h2>What website should I build for you?</h2>
      <p>Describe your idea in plain English — the agent will design the architecture, build the full responsive website, and audit it automatically.</p>
      <div class="example-chips">
        <button class="chip" onclick="fillPrompt('Build a modern e-commerce website with featured products, category filters, and an interactive shopping cart')">E-commerce store</button>
        <button class="chip" onclick="fillPrompt('Build a dark editorial portfolio website for Maya Lin, a UI/UX & motion designer, with Hero, Selected Works gallery, Skills, and Contact form.')">Designer portfolio</button>
        <button class="chip" onclick="fillPrompt('Create a modern SaaS landing page for PulseFlow, an AI workflow automation tool, with hero, feature grid, interactive monthly/annual pricing tiers, FAQ accordion, and CTA.')">SaaS landing + pricing</button>
        <button class="chip" onclick="fillPrompt('Build a warm artisan bakery & cafe website called Hearth & Crumb with story, interactive menu category tabs, daily specials, and table reservation form.')">Artisan bakery site</button>
      </div>
    </div>`;

  questionsPanel.style.display = 'none';
  questionsList.innerHTML = '';
  followupBar.style.display = 'none';
  promptInput.value = '';
  promptInput.style.height = 'auto';
  promptInput.placeholder = 'Describe the website you want to build…';

  $('btnPreview').disabled = true;
  $('btnCode').disabled = true;
  versionBadge.style.display = 'none';
  scorePill.style.display = 'none';
  versionSelect.innerHTML = '';
  previewFrame.removeAttribute('srcdoc');
  previewFrame.src = 'about:blank';
  codeContent.textContent = '';
  setAgentStatus('Agent Ready', false);
  showPanel('chat');
}


// ── Toast & Formatting Helpers ─────────────────────────────────────────────
let toastTimer;
function showToast(message, type = '') {
  toast.textContent = message;
  toast.className = 'toast' + (type ? ' ' + type : '');
  void toast.offsetWidth;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 3200);
}

function escapeHTML(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatMarkdown(md) {
  const escaped = escapeHTML(md);
  return escaped
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br>');
}


// ── Typing Animation for Agent Messages ───────────────────────────────────
function typewriterEffect(element, html, speed = 12) {
  return new Promise(resolve => {
    element.style.display = 'block';
    element.classList.add('typing');
    element.innerHTML = '';
    const tempDiv = document.createElement('div');
    tempDiv.innerHTML = html;
    const plainText = tempDiv.textContent || tempDiv.innerText;

    let i = 0;
    const timer = setInterval(() => {
      if (i < plainText.length) {
        const chunk = Math.min(3, plainText.length - i);
        i += chunk;
        element.textContent = plainText.substring(0, i);
        scrollChatToBottom();
      } else {
        clearInterval(timer);
        element.classList.remove('typing');
        element.innerHTML = html;
        scrollChatToBottom();
        resolve();
      }
    }, speed);
  });
}
