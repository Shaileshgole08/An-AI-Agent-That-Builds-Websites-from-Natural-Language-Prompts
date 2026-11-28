/* ===================================================================
   WebCraft AI — Frontend v2
   =================================================================== */

'use strict';

// ── State ─────────────────────────────────────────────────────────────────
const state = {
  phase: 'idle',       // idle | clarifying | generating | done
  originalPrompt: '',
  questions: [],
  generatedHTML: '',
  deviceMode: 'desktop',
};

// ── DOM helpers ───────────────────────────────────────────────────────────
const $ = id => document.getElementById(id);

const els = {
  chatWindow:     $('chatWindow'),
  questionsPanel: $('questionsPanel'),
  questionsList:  $('questionsList'),
  questionsForm:  $('questionsForm'),
  inputArea:      $('inputArea'),
  promptInput:    $('promptInput'),
  sendBtn:        $('sendBtn'),
  loadingOverlay: $('loadingOverlay'),
  loadingText:    $('loadingText'),
  loadingSub:     $('loadingSub'),
  loadingBar:     $('loadingBar'),
  previewFrame:   $('previewFrame'),
  iframeWrapper:  $('iframeWrapper'),
  codeContent:    $('codeContent'),
  codeStats:      $('codeStats'),
  previewLabel:   $('previewLabel'),
  toast:          $('toast'),
  charCounter:    $('charCounter'),
  qCounter:       $('qCounter'),
  statusPill:     $('statusPill'),
  statusDot:      $('statusPill').querySelector('.status-dot'),
  statusText:     $('statusText'),
  previewBadge:   $('previewBadge'),
  step1:          $('step1'),
  step2:          $('step2'),
  step3:          $('step3'),
};


// ── Sidebar toggle ────────────────────────────────────────────────────────
$('sidebarToggle').addEventListener('click', () => {
  $('sidebar').classList.toggle('collapsed');
});


// ── Textarea auto-resize + char counter ───────────────────────────────────
els.promptInput.addEventListener('input', () => {
  els.promptInput.style.height = 'auto';
  els.promptInput.style.height = Math.min(els.promptInput.scrollHeight, 150) + 'px';

  const len = els.promptInput.value.length;
  els.charCounter.textContent = `${len} / 2000`;
  els.charCounter.classList.toggle('warn',  len > 1600);
  els.charCounter.classList.toggle('limit', len > 1900);
});

els.promptInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    handleSend();
  }
});


// ── Panel switching ───────────────────────────────────────────────────────
function showPanel(name) {
  ['chat', 'preview', 'code'].forEach(p => {
    const panelId = 'panel' + p.charAt(0).toUpperCase() + p.slice(1);
    const btnId   = 'btn'   + p.charAt(0).toUpperCase() + p.slice(1);
    $(panelId).classList.toggle('hidden', p !== name);
    $(btnId).classList.toggle('active',  p === name);
  });

  // Hide the "New" badge when switching to preview
  if (name === 'preview') {
    els.previewBadge.classList.add('hidden');
  }
}


// ── Device toggle ─────────────────────────────────────────────────────────
function setDevice(mode) {
  state.deviceMode = mode;
  els.iframeWrapper.className = 'iframe-wrapper ' + mode;

  document.querySelectorAll('.device-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.device === mode);
  });

  // Resize iframe in desktop mode
  if (mode === 'desktop') {
    els.previewFrame.style.width  = '100%';
    els.previewFrame.style.height = '100%';
  }
}


// ── Fill prompt from chip ─────────────────────────────────────────────────
function fillPrompt(text) {
  els.promptInput.value = text;
  els.promptInput.focus();
  els.promptInput.style.height = 'auto';
  els.promptInput.style.height = Math.min(els.promptInput.scrollHeight, 150) + 'px';
  const len = text.length;
  els.charCounter.textContent = `${len} / 2000`;
}


// ── Status pill ───────────────────────────────────────────────────────────
function setStatus(mode, text) {
  els.statusDot.className = `status-dot ${mode}`;
  els.statusText.textContent = text;
}


// ── Step tracker ──────────────────────────────────────────────────────────
function setStep(n) {
  [els.step1, els.step2, els.step3].forEach((el, i) => {
    el.classList.remove('active', 'done');
    if (i + 1 < n)  el.classList.add('done');
    if (i + 1 === n) el.classList.add('active');
  });
}


// ── Add chat message ──────────────────────────────────────────────────────
function addMessage(role, content) {
  const wc = document.getElementById('welcomeCard');
  if (wc) wc.remove();

  const wrap   = document.createElement('div');
  wrap.className = `msg ${role}`;

  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar';
  avatar.textContent = role === 'user' ? '👤' : '⚡';

  const bubble = document.createElement('div');
  bubble.className = 'msg-bubble';
  bubble.innerHTML  = content.replace(/\n/g, '<br>');

  wrap.append(avatar, bubble);
  els.chatWindow.appendChild(wrap);
  els.chatWindow.scrollTop = els.chatWindow.scrollHeight;
}


// ── Main send handler ─────────────────────────────────────────────────────
async function handleSend() {
  const text = els.promptInput.value.trim();
  if (!text || state.phase !== 'idle') return;

  state.originalPrompt = text;
  els.promptInput.value = '';
  els.promptInput.style.height = 'auto';
  els.charCounter.textContent = '0 / 2000';
  els.sendBtn.disabled = true;

  addMessage('user', text);
  els.inputArea.style.display = 'none';

  setStep(2);
  await fetchClarifyingQuestions(text);
}


// ── Step 1: Fetch clarifying questions ────────────────────────────────────
async function fetchClarifyingQuestions(prompt) {
  state.phase = 'clarifying';
  setStatus('thinking', 'Thinking…');
  showLoading('Analyzing your idea…', 'Generating smart questions');

  try {
    const res  = await fetch('/api/clarify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Server error');

    hideLoading();
    setStatus('idle', 'Questions ready');
    state.questions = data.questions;
    renderQuestions(data.questions);

    addMessage('assistant',
      '✨ Great idea! I have a few quick questions to make sure I build exactly what you need. '
      + 'Fill out the form below — the more detail you give, the better your website will be!');

  } catch (err) {
    hideLoading();
    state.phase = 'idle';
    setStatus('idle', 'Ready');
    setStep(1);
    els.inputArea.style.display = '';
    els.sendBtn.disabled = false;
    addMessage('assistant', `❌ Something went wrong: ${err.message}`);
    showToast(err.message, 'error');
  }
}


// ── Render questions form ─────────────────────────────────────────────────
function renderQuestions(questions) {
  els.questionsList.innerHTML = '';

  questions.forEach((q, i) => {
    const item = document.createElement('div');
    item.className = 'question-item';
    item.innerHTML = `
      <label for="q${i}">
        <strong>Q${i + 1}.</strong>${escapeHTML(q)}
      </label>
      <textarea id="q${i}" name="q${i}" rows="2" placeholder="Your answer…"></textarea>
    `;
    els.questionsList.appendChild(item);
  });

  // Live counter
  els.questionsList.querySelectorAll('textarea').forEach(ta => {
    ta.addEventListener('input', updateQCounter);
  });

  updateQCounter();
  els.questionsPanel.style.display = 'block';
  els.questionsPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function updateQCounter() {
  let answered = 0;
  els.questionsList.querySelectorAll('textarea').forEach(ta => {
    if (ta.value.trim()) answered++;
  });
  const total = state.questions.length;
  els.qCounter.textContent = `${answered} / ${total} answered`;
}


// ── Questions submit → Step 2: Generate ───────────────────────────────────
els.questionsForm.addEventListener('submit', async e => {
  e.preventDefault();

  const answers = state.questions.map((q, i) => {
    const val = (document.getElementById(`q${i}`)?.value || '').trim();
    return `Q${i + 1}: ${q}\nA: ${val || '(no answer)'}`;
  }).join('\n\n');

  els.questionsPanel.style.display = 'none';

  const summary = state.questions.map((q, i) => {
    const val = (document.getElementById(`q${i}`)?.value || '').trim();
    return `<b>${escapeHTML(q)}</b>\n→ ${escapeHTML(val || '(skipped)')}`;
  }).join('\n\n');

  addMessage('user', summary);
  setStep(3);
  await generateWebsite(answers);
});


// ── Step 2: Generate website ──────────────────────────────────────────────
async function generateWebsite(answers) {
  state.phase = 'generating';
  setStatus('generating', 'Building…');

  const messages = [
    'Crafting your website…',
    'Designing the layout…',
    'Writing semantic HTML…',
    'Styling with CSS…',
    'Adding JavaScript…',
    'Polishing the design…',
    'Almost there…',
  ];
  let msgIdx = 0;
  showLoading(messages[0], 'This usually takes 20–40 seconds');

  const ticker = setInterval(() => {
    msgIdx = (msgIdx + 1) % messages.length;
    els.loadingText.textContent = messages[msgIdx];
  }, 4000);

  try {
    const res  = await fetch('/api/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: state.originalPrompt, answers }),
    });

    clearInterval(ticker);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Server error');

    // Complete the progress bar
    els.loadingBar.style.animation = 'none';
    els.loadingBar.style.width = '100%';

    setTimeout(() => {
      hideLoading();
      state.generatedHTML = data.html;
      state.phase = 'done';

      setStatus('done', 'Done!');

      addMessage('assistant',
        '🎉 Your website is ready! Switch to the <strong>Preview</strong> tab to see it live, '
        + 'or check the <strong>Code</strong> tab to view the HTML. You can download it anytime.');

      renderPreview(data.html);
      renderCode(data.html);

      $('btnPreview').disabled = false;
      $('btnCode').disabled    = false;
      els.previewBadge.classList.remove('hidden');

      previewLabel.textContent = state.originalPrompt.slice(0, 56)
        + (state.originalPrompt.length > 56 ? '…' : '');

      const lines = data.html.split('\n').length;
      const kb    = (new Blob([data.html]).size / 1024).toFixed(1);
      els.codeStats.textContent = `${lines.toLocaleString()} lines · ${kb} KB`;

      showPanel('preview');
      showToast('Website generated! 🎉', 'success');
    }, 400);

  } catch (err) {
    clearInterval(ticker);
    hideLoading();
    state.phase = 'idle';
    setStatus('idle', 'Ready');
    setStep(1);
    els.inputArea.style.display = '';
    els.sendBtn.disabled = false;
    addMessage('assistant', `❌ Generation failed: ${err.message}`);
    showToast(err.message, 'error');
  }
}


// ── Render preview ────────────────────────────────────────────────────────
function renderPreview(html) {
  const blob = new Blob([html], { type: 'text/html' });
  els.previewFrame.src = URL.createObjectURL(blob);
  // Apply current device mode
  els.iframeWrapper.className = 'iframe-wrapper ' + state.deviceMode;
  if (state.deviceMode === 'desktop') {
    els.previewFrame.style.width  = '100%';
    els.previewFrame.style.height = '100%';
  }
}

function reloadPreview() {
  if (!state.generatedHTML) return;
  renderPreview(state.generatedHTML);
}


// ── Render code view ──────────────────────────────────────────────────────
function renderCode(html) {
  els.codeContent.textContent = html;
}


// ── Download ──────────────────────────────────────────────────────────────
function downloadWebsite() {
  if (!state.generatedHTML) { showToast('No website generated yet', 'error'); return; }
  const blob = new Blob([state.generatedHTML], { type: 'text/html' });
  const a = Object.assign(document.createElement('a'), {
    href: URL.createObjectURL(blob),
    download: slugify(state.originalPrompt || 'website') + '.html',
  });
  a.click();
  showToast('Downloaded!', 'success');
}


// ── Fullscreen ────────────────────────────────────────────────────────────
function openFullscreen() {
  if (!state.generatedHTML) return;
  const win = window.open('', '_blank');
  win.document.write(state.generatedHTML);
  win.document.close();
}


// ── Copy code ─────────────────────────────────────────────────────────────
async function copyCode() {
  if (!state.generatedHTML) { showToast('No code yet', 'error'); return; }
  try {
    await navigator.clipboard.writeText(state.generatedHTML);
    const btn = $('copyBtn');
    const original = btn.innerHTML;
    btn.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Copied!`;
    showToast('Copied to clipboard!', 'success');
    setTimeout(() => { btn.innerHTML = original; }, 2000);
  } catch {
    showToast('Copy failed — select the code manually', 'error');
  }
}


// ── Reset ─────────────────────────────────────────────────────────────────
function resetAll() {
  state.phase         = 'idle';
  state.originalPrompt = '';
  state.questions     = [];
  state.generatedHTML = '';

  els.chatWindow.innerHTML = buildWelcomeCard();

  els.questionsPanel.style.display = 'none';
  els.questionsList.innerHTML      = '';
  els.inputArea.style.display      = '';
  els.promptInput.value            = '';
  els.promptInput.style.height     = 'auto';
  els.charCounter.textContent      = '0 / 2000';
  els.sendBtn.disabled             = false;
  els.qCounter.textContent         = '0 / 6 answered';

  $('btnPreview').disabled = true;
  $('btnCode').disabled    = true;
  els.previewBadge.classList.add('hidden');
  els.previewFrame.src     = '';
  els.codeContent.textContent = '';

  setStatus('idle', 'Ready');
  setStep(1);
  showPanel('chat');
}

function buildWelcomeCard() {
  return `
  <div class="welcome-card" id="welcomeCard">
    <div class="welcome-glow"></div>
    <div class="welcome-icon">
      <svg width="40" height="40" viewBox="0 0 24 24" fill="none">
        <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z" fill="url(#wlg2)"/>
        <defs>
          <linearGradient id="wlg2" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#a78bfa"/>
            <stop offset="100%" stop-color="#38bdf8"/>
          </linearGradient>
        </defs>
      </svg>
    </div>
    <h2>What website do you want to build?</h2>
    <p>Describe your idea and AI will handle the rest — from layout to code.</p>
    <div class="example-chips">
      <button class="chip" onclick="fillPrompt('A portfolio website for a graphic designer')"><span class="chip-icon">🎨</span> Portfolio</button>
      <button class="chip" onclick="fillPrompt('A landing page for a fitness app')"><span class="chip-icon">💪</span> Fitness app</button>
      <button class="chip" onclick="fillPrompt('A restaurant website with menu and reservations')"><span class="chip-icon">🍽️</span> Restaurant</button>
      <button class="chip" onclick="fillPrompt('A SaaS product homepage for a project management tool')"><span class="chip-icon">🚀</span> SaaS homepage</button>
      <button class="chip" onclick="fillPrompt('An e-commerce store for handmade jewelry')"><span class="chip-icon">💎</span> E-commerce</button>
      <button class="chip" onclick="fillPrompt('A personal blog for a travel writer')"><span class="chip-icon">✈️</span> Travel blog</button>
    </div>
  </div>`;
}


// ── Loading helpers ───────────────────────────────────────────────────────
function showLoading(text, sub = '') {
  els.loadingText.textContent = text;
  els.loadingSub.textContent  = sub;
  // Reset and restart progress bar
  els.loadingBar.style.animation = 'none';
  els.loadingBar.style.width = '0%';
  void els.loadingBar.offsetWidth; // reflow
  els.loadingBar.style.animation = '';
  els.loadingOverlay.style.display = 'flex';
}
function hideLoading() {
  els.loadingOverlay.style.display = 'none';
}


// ── Toast ─────────────────────────────────────────────────────────────────
let toastTimer;
function showToast(message, type = '') {
  els.toast.textContent = message;
  els.toast.className   = 'toast' + (type ? ' ' + type : '');
  void els.toast.offsetWidth;
  els.toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.remove('show'), 3400);
}


// ── Utilities ─────────────────────────────────────────────────────────────
function escapeHTML(str) {
  return String(str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function slugify(str) {
  return str.toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 40) || 'website';
}

// ── Init ──────────────────────────────────────────────────────────────────
setDevice('desktop');
setStep(1);
