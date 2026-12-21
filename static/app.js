(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const PREF_KEY = 'commentscope.chat.prefs.v2';
  const CHAT_KEY = 'commentscope.chat.sessions.v1';
  const MAX_SESSIONS = 40;

  const PROVIDERS = {
    nvidia_nim: {
      name: 'NVIDIA NIM',
      base: 'https://integrate.api.nvidia.com/v1',
      models: [
        'nvidia/nemotron-3.5-bolt-e4b',
        'nvidia/nemotron-3.5-lightning-30b-a3b',
        'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning',
        'nvidia/nemotron-3.5-super-vl-120b-a12b',
        'nvidia/nemotron-3-super-120b-a12b',
        'nvidia/nemotron-3-ultra-550b-a55b'
      ],
      listing: true
    },
    openai: {
      name: 'OpenAI',
      base: 'https://api.openai.com/v1',
      models: ['gpt-5.6', 'gpt-5-mini', 'gpt-6'],
      listing: true
    },
    anthropic: {
      name: 'Anthropic Claude',
      base: '',
      models: ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-4-5'],
      listing: false
    },
    google_genai: {
      name: 'Google Gemini / Gemma',
      base: '',
      models: ['gemini-3.8-flash', 'gemini-3.7-flash', 'gemini-4-hydrogen', 'gemma-4-26b-a4b-it', 'gemma-3-27b-it'],
      listing: false
    },
    alibaba_qwen: {
      name: 'Alibaba Qwen',
      base: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
      models: ['qwen3.8-max', 'qwen3.8-flash', 'qwen3.7-plus'],
      listing: true
    },
    custom_openai: {
      name: 'Custom OpenAI-compatible',
      base: 'http://localhost:11434/v1',
      models: [],
      listing: true
    }
  };

  const QWEN_REGIONS = [
    ['https://dashscope-intl.aliyuncs.com/compatible-mode/v1', 'Singapore / International'],
    ['https://dashscope-us.aliyuncs.com/compatible-mode/v1', 'US / Virginia'],
    ['https://dashscope.aliyuncs.com/compatible-mode/v1', 'China / Beijing']
  ];

  const LENSES = [
    { label: 'Боли и критика', preset: 'critique' },
    { label: 'Вопросы зрителей', preset: 'questions' },
    { label: 'Общий срез', preset: 'general' },
    { label: 'Идеи и запросы', preset: 'ideas' }
  ];

  const LIMITS = [['200', '200'], ['500', '500'], ['1000', '1,000'], ['2500', '2,500'], ['all', 'All']];
  const LANGUAGES = [['auto', 'Auto'], ['ru', 'RU'], ['en', 'EN']];

  const state = {
    prefs: null,
    sessions: [],
    activeSessionId: '',
    serverHistory: [],
    config: { providers_with_server_keys: [] },
    expandedProfile: null,
    profileResults: {},
    modelsCache: {},
    abort: null,
    busy: false,
    forceRefresh: false
  };

  // ------------------------------------------------------------------ utils
  const uid = () => (window.crypto && crypto.randomUUID
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`);

  function el(tag, className = '', text = '') {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== '' && text != null) node.textContent = String(text);
    return node;
  }

  function button(label, className = '', onClick = null) {
    const node = el('button', className, label);
    node.type = 'button';
    if (onClick) node.onclick = onClick;
    return node;
  }

  function readJSON(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch { return fallback; }
  }

  function writeJSON(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* quota */ }
  }

  function formatNumber(value) {
    const number = Number(value) || 0;
    return number.toLocaleString();
  }

  function shortDate(value) {
    const stamp = parseStamp(value);
    try { return new Date(stamp).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }); }
    catch { return ''; }
  }

  function parseStamp(value) {
    if (!value) return Date.now();
    if (typeof value === 'number') return value;
    const raw = String(value);
    const parsed = new Date(raw.includes('T') ? raw : `${raw.replace(' ', 'T')}Z`);
    return Number.isNaN(parsed.getTime()) ? Date.now() : parsed.getTime();
  }

  function clock(ms) {
    const total = Math.max(0, Math.floor(ms / 1000));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
  }

  function truncate(text, limit) {
    const value = String(text || '');
    return value.length > limit ? `${value.slice(0, limit - 1)}…` : value;
  }

  function errorText(data, status) {
    if (typeof data === 'string' && data.trim()) return data;
    if (Array.isArray(data?.detail)) return data.detail.map(item => item.msg || JSON.stringify(item)).join('; ');
    if (typeof data?.detail === 'string') return data.detail;
    if (typeof data?.message === 'string') return data.message;
    return `Request failed (${status})`;
  }

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const type = response.headers.get('content-type') || '';
    const data = type.includes('application/json') ? await response.json() : await response.text();
    if (!response.ok) throw new Error(errorText(data, response.status));
    return data;
  }

  function jsonOptions(body, extra = {}) {
    return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), ...extra };
  }

  // ------------------------------------------------------------------- prefs
  function defaultPrefs() {
    return { profiles: [], activeId: '', mapId: '', split: false, youtubeKey: '', youtubeProxy: '', youtubeCookies: '', theme: 'dark', language: 'auto', limit: '2500' };
  }

  function normalizeProfile(profile) {
    const item = profile && typeof profile === 'object' ? profile : {};
    if (!PROVIDERS[item.provider]) item.provider = 'nvidia_nim';
    const def = PROVIDERS[item.provider];
    item.id = item.id || uid();
    item.name = String(item.name || def.name);
    item.api_key = String(item.api_key || '');
    item.base_url = String(item.base_url ?? def.base ?? '');
    item.model = String(item.model || def.models[0] || '');
    item.enable_thinking = !!item.enable_thinking;
    return item;
  }

  function loadPrefs() {
    const saved = readJSON(PREF_KEY, null);
    state.prefs = { ...defaultPrefs(), ...(saved && typeof saved === 'object' ? saved : {}) };
    state.prefs.profiles = Array.isArray(state.prefs.profiles)
      ? state.prefs.profiles.filter(item => item && typeof item === 'object').map(normalizeProfile)
      : [];
    if (!state.prefs.profiles.some(item => item.id === state.prefs.activeId)) {
      state.prefs.activeId = state.prefs.profiles[0]?.id || '';
    }
    if (!state.prefs.profiles.some(item => item.id === state.prefs.mapId)) {
      state.prefs.mapId = state.prefs.profiles.find(item => item.id !== state.prefs.activeId)?.id || state.prefs.activeId;
    }
    if (!LIMITS.some(([value]) => value === state.prefs.limit)) state.prefs.limit = '2500';
    // One-time upgrade for existing users whose saved default was the old 500.
    if (!saved || !saved.defaultLimitMigrated) {
      if (!saved || !saved.limit || saved.limit === '500') state.prefs.limit = '2500';
      state.prefs.defaultLimitMigrated = true;
      writeJSON(PREF_KEY, state.prefs);
    }
    if (!LANGUAGES.some(([value]) => value === state.prefs.language)) state.prefs.language = 'auto';
    if (!['dark', 'light'].includes(state.prefs.theme)) state.prefs.theme = 'dark';
  }

  function savePrefs() {
    writeJSON(PREF_KEY, state.prefs);
    updateApiCount();
  }

  function activeProfile() {
    return state.prefs.profiles.find(item => item.id === state.prefs.activeId) || state.prefs.profiles[0] || null;
  }

  function currentLanguage() {
    const value = String(state.prefs.language || 'auto').toLowerCase();
    return ['auto', 'ru', 'en'].includes(value) ? value : 'auto';
  }

  function mapProfile() {
    return state.prefs.profiles.find(item => item.id === state.prefs.mapId) || null;
  }

  function profileToLLM(profile) {
    return {
      provider: profile.provider,
      api_key: profile.api_key || '',
      model: profile.model || '',
      base_url: profile.base_url || null,
      enable_thinking: !!profile.enable_thinking
    };
  }

  // ---------------------------------------------------------------- sessions
  function normalizeSession(session) {
    session.id = session.id || uid();
    session.videoId = String(session.videoId || '');
    session.title = String(session.title || '');
    session.channel = String(session.channel || '');
    session.thumbnail = String(session.thumbnail || '');
    session.analysisId = String(session.analysisId || '');
    session.createdAt = Number(session.createdAt) || Date.now();
    session.updatedAt = Number(session.updatedAt) || session.createdAt;
    session.messages = Array.isArray(session.messages) ? session.messages : [];
    return session;
  }

  function loadSessions() {
    const saved = readJSON(CHAT_KEY, null);
    state.sessions = Array.isArray(saved?.sessions)
      ? saved.sessions.filter(item => item && typeof item === 'object').map(normalizeSession)
      : [];
    state.activeSessionId = saved?.activeId && state.sessions.some(item => item.id === saved.activeId)
      ? saved.activeId
      : (state.sessions[0]?.id || '');
  }

  function saveSessions() {
    state.sessions.sort((a, b) => b.updatedAt - a.updatedAt);
    state.sessions = state.sessions.slice(0, MAX_SESSIONS);
    writeJSON(CHAT_KEY, { sessions: state.sessions, activeId: state.activeSessionId });
  }

  function activeSession() {
    return state.sessions.find(item => item.id === state.activeSessionId) || null;
  }

  function ensureSession() {
    let session = activeSession();
    if (!session) session = newSession();
    return session;
  }

  function newSession(silent = false) {
    if (state.busy && state.abort) state.abort.abort();
    const session = normalizeSession({ id: uid(), messages: [], createdAt: Date.now(), updatedAt: Date.now() });
    state.sessions.unshift(session);
    state.activeSessionId = session.id;
    saveSessions();
    if (!silent) {
      renderThread();
      renderHistory();
      closeSidebar();
      note('');
      requestAnimationFrame(() => $('#input')?.focus());
    }
    return session;
  }

  function touch(session) {
    session.updatedAt = Date.now();
    saveSessions();
    renderHistory();
  }

  function userMessage(text) {
    return { id: uid(), role: 'user', text: String(text || ''), ts: Date.now() };
  }

  function pushMessage(session, message) {
    session.messages.push({ id: uid(), ts: Date.now(), ...message });
    touch(session);
    return message;
  }

  // ---------------------------------------------------------------- markdown
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  }

  function inlineMarkup(text) {
    return text
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/\*([^*]+)\*/g, '<em>$1</em>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  }

  function markdownToHtml(input) {
    const safe = escapeHtml(typeof input === 'string' ? input : JSON.stringify(input, null, 2));
    const lines = safe.split(/\r?\n/);
    const out = [];
    let list = null;
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (const raw of lines) {
      const line = raw.trim();
      if (!line) { closeList(); continue; }
      let match;
      if ((match = line.match(/^(#{1,4})\s+(.*)$/))) {
        closeList();
        const level = match[1].length;
        out.push(`<h${level}>${inlineMarkup(match[2])}</h${level}>`);
        continue;
      }
      if (/^([-*_])\1{2,}$/.test(line)) { closeList(); out.push('<hr>'); continue; }
      if ((match = line.match(/^[-*]\s+(.*)$/))) {
        if (list !== 'ul') { closeList(); out.push('<ul>'); list = 'ul'; }
        out.push(`<li>${inlineMarkup(match[1])}</li>`);
        continue;
      }
      if ((match = line.match(/^\d+[.)]\s+(.*)$/))) {
        if (list !== 'ol') { closeList(); out.push('<ol>'); list = 'ol'; }
        out.push(`<li>${inlineMarkup(match[1])}</li>`);
        continue;
      }
      closeList();
      if ((match = line.match(/^&gt;\s?(.*)$/))) { out.push(`<blockquote><p>${inlineMarkup(match[1])}</p></blockquote>`); continue; }
      out.push(`<p>${inlineMarkup(line)}</p>`);
    }
    closeList();
    return out.join('');
  }

  // ---------------------------------------------------------------- rendering
  function scrollBottom(smooth = false) {
    const scroller = $('#thread-scroll');
    if (!scroller) return;
    requestAnimationFrame(() => scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'auto' }));
  }

  function thumbnail(videoId, candidate = '') {
    const id = String(videoId || '');
    if (/^[\w-]{11}$/.test(id)) return `https://i.ytimg.com/vi/${id}/hqdefault.jpg`;
    return /^https:\/\//.test(candidate) ? candidate : '';
  }

  function renderThread() {
    const session = activeSession();
    const messages = $('#messages');
    messages.replaceChildren();
    const hasMessages = !!(session && session.messages.length);
    $('#empty').hidden = hasMessages;
    if (hasMessages) {
      for (const message of session.messages) messages.append(messageElement(session, message));
    }
    scrollBottom();
  }

  function messageElement(session, message) {
    if (message.role === 'user') {
      const wrap = el('div', 'msg user');
      wrap.append(el('div', 'bubble', message.text || ''));
      return wrap;
    }
    if (message.type === 'video') return videoElement(session, message);
    if (message.type === 'result') return resultElement(session, message);
    const wrap = el('div', 'msg assistant');
    const body = el('div', `assistant-body${message.type === 'error' ? ' error' : ' md'}`);
    if (message.type === 'error') body.textContent = message.text || 'Something went wrong.';
    else body.innerHTML = markdownToHtml(message.text || '');
    wrap.append(body);
    return wrap;
  }

  function videoElement(session, message) {
    const video = message.video || {};
    const videoId = video.video_id || session.videoId;
    const watchUrl = `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`;
    const wrap = el('div', 'msg assistant');

    const card = el('div', 'video-card');
    const link = el('a');
    link.href = watchUrl;
    link.target = '_blank';
    link.rel = 'noreferrer';
    const img = el('img', 'video-thumb');
    img.alt = '';
    img.loading = 'lazy';
    img.referrerPolicy = 'no-referrer';
    const src = thumbnail(videoId, video.thumbnail || session.thumbnail);
    if (src) img.src = src;
    link.append(img);
    const meta = el('div', 'video-meta');
    meta.append(el('strong', '', video.title || session.title || 'YouTube video'));
    meta.append(el('span', '', video.channel_title || session.channel || ''));
    const openLink = el('a', '', 'Open on YouTube ↗');
    openLink.href = watchUrl;
    openLink.target = '_blank';
    openLink.rel = 'noreferrer';
    meta.append(openLink);
    card.append(link, meta);
    wrap.append(card);

    const lens = el('div', 'lens');
    const chips = el('div', 'lens-chips');
    LENSES.forEach(lensItem => {
      chips.append(button(lensItem.label, 'chip', () => runAnalysis(session, lensItem.preset, lensItem.label)));
    });
    lens.append(chips);

    const options = el('div', 'lens-options');
    const limitLabel = el('label');
    limitLabel.append(el('span', '', 'Comments'));
    const limitSelect = el('select');
    LIMITS.forEach(([value, label]) => limitSelect.append(new Option(label, value)));
    limitSelect.value = state.prefs.limit;
    limitSelect.onchange = () => { state.prefs.limit = limitSelect.value; savePrefs(); };
    limitLabel.append(limitSelect);

    const languageLabel = el('label');
    languageLabel.append(el('span', '', 'Language'));
    const languageSelect = el('select');
    LANGUAGES.forEach(([value, label]) => languageSelect.append(new Option(label, value)));
    languageSelect.value = state.prefs.language;
    languageSelect.onchange = () => { state.prefs.language = languageSelect.value; savePrefs(); };
    languageLabel.append(languageSelect);

    const refreshLabel = el('label', 'lens-refresh');
    refreshLabel.title = 'Re-download comments from YouTube instead of using the cache';
    const refreshBox = el('input');
    refreshBox.type = 'checkbox';
    refreshBox.checked = !!state.forceRefresh;
    refreshBox.onchange = () => { state.forceRefresh = refreshBox.checked; };
    refreshLabel.append(refreshBox, el('span', '', 'Refresh'));

    options.append(limitLabel, refreshLabel, languageLabel);
    lens.append(options);

    const cachedCount = Number(message.commentCount) || 0;
    if (cachedCount) lens.append(el('div', 'lens-note', `${formatNumber(cachedCount)} comments already cached`));
    wrap.append(lens);
    return wrap;
  }

  function resultElement(session, message) {
    const wrap = el('div', 'msg assistant');
    const body = el('div', 'assistant-body md');
    body.innerHTML = markdownToHtml(message.report || '');

    const summary = message.summary || {};
    const video = message.video || summary.video || {};
    const videoId = video.video_id || session.videoId;
    const total = Number(summary.comment_count ?? message.commentCount ?? 0);
    const meta = el('div', 'result-meta');
    if (total) meta.append(el('span', '', `${formatNumber(total)} comments`));
    const avgLikes = Number(summary.avg_likes) || 0;
    if (avgLikes) meta.append(el('span', '', `${avgLikes.toLocaleString(undefined, { maximumFractionDigits: 1 })} avg likes`));
    if (message.model) meta.append(el('span', '', message.model));
    wrap.append(meta);

    const sentiment = summary.sentiment || {};
    const positive = Number(sentiment.positive) || 0;
    const neutral = Number(sentiment.neutral) || 0;
    const negative = Number(sentiment.negative) || 0;
    const totalSentiment = positive + neutral + negative;
    if (totalSentiment > 0) {
      const block = el('div', 'sentiment');
      const bar = el('div', 'sentiment-bar');
      const share = (value) => `${Math.round(value / totalSentiment * 1000) / 10}%`;
      const pos = el('i', 'pos'); pos.style.width = share(positive);
      const neu = el('i', 'neu'); neu.style.width = share(neutral);
      const neg = el('i', 'neg'); neg.style.width = share(negative);
      bar.append(pos, neu, neg);
      const legend = el('div', 'sentiment-legend');
      [['Positive', positive], ['Neutral', neutral], ['Negative', negative]].forEach(([label, value]) => {
        const item = el('span');
        item.append(el('b', '', share(value)), document.createTextNode(` ${label}`));
        legend.append(item);
      });
      block.append(bar, legend);
      wrap.append(block);
    }
    wrap.append(body);

    const topics = Array.isArray(summary.topics) ? summary.topics.slice(0, 6) : [];
    if (topics.length) {
      const details = el('details', 'topics');
      details.append(el('summary', '', 'Top topics'));
      const max = Math.max(...topics.map(topic => Number(topic.mentions) || 1), 1);
      topics.forEach(topic => {
        const line = el('div', 'topic-row');
        const track = el('div', 'topic-track');
        const fill = el('i');
        fill.style.width = `${Math.max(4, (Number(topic.mentions) || 1) / max * 100)}%`;
        track.append(fill);
        line.append(track);
        line.append(el('span', 'topic-name', topic.name || 'Theme'));
        line.append(el('span', 'topic-count', formatNumber(topic.mentions || 0)));
        details.append(line);
      });
      wrap.append(details);
    }

    const actions = el('div', 'msg-actions');
    const copy = button('Copy');
    copy.classList.add('msg-action');
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(message.report || '');
        copy.textContent = 'Copied';
        copy.classList.add('copied');
        setTimeout(() => { copy.textContent = 'Copy'; copy.classList.remove('copied'); }, 1600);
      } catch { copy.textContent = 'Copy unavailable'; }
    };
    actions.append(copy);
    if (message.analysis_id) {
      const md = el('a', 'msg-action', 'Export .md');
      md.href = `/api/export/${encodeURIComponent(message.analysis_id)}?format=md`;
      actions.append(md);
    }
    if (videoId) {
      const csv = el('a', 'msg-action', 'Export .csv');
      csv.href = `/api/export/${encodeURIComponent(videoId)}?format=csv`;
      actions.append(csv);
    }
    wrap.append(actions);
    return wrap;
  }

  // ------------------------------------------------------------ work status
  function createWork(container, modelName) {
    const box = el('div', 'work');
    const head = el('button', 'work-head');
    head.type = 'button';
    const spinner = el('span', 'spinner');
    const title = el('span', 'work-title', `${truncate(modelName || 'Model', 40)} is working…`);
    const time = el('span', 'work-time', '0:00');
    const toggle = el('span', 'work-toggle', 'Hide');
    head.append(spinner, title, time, toggle);

    const body = el('div', 'work-body');
    const steps = {};
    [['video', 'Video'], ['comments', 'Comments'], ['cleaning', 'Cleaning'], ['batches', 'Analysis'], ['report', 'Report']]
      .forEach(([key, label]) => {
        const row = el('div', 'wstep');
        const dot = el('span', 'wdot', '·');
        const text = el('span', 'wstep-text', label);
        row.append(dot, text);
        body.append(row);
        steps[key] = { row, dot, text, status: 'pending', label };
      });
    const log = el('div', 'work-log');
    body.append(log);
    box.append(head, body);
    container.append(box);

    const work = {
      box, head, title, time, toggle, body, steps, log,
      startedAt: Date.now(), lastLog: '', collapsed: false, mapDone: 0, mapTotal: 0, timer: null
    };
    work.timer = setInterval(() => { work.time.textContent = clock(Date.now() - work.startedAt); }, 1000);
    head.onclick = () => {
      work.collapsed = !work.collapsed;
      box.classList.toggle('collapsed', work.collapsed);
      toggle.textContent = work.collapsed ? 'Details' : 'Hide';
    };
    return work;
  }

  function setStep(work, key, status, detail) {
    const step = work.steps[key];
    if (!step) return;
    step.status = status;
    step.row.className = `wstep ${status}`;
    step.dot.textContent = status === 'done' ? '✓' : status === 'active' ? '•' : status === 'error' ? '!' : '·';
    if (detail != null) step.text.textContent = detail;
  }

  function workLog(work, message, kind = '', timestamp = '') {
    if (!message) return;
    const signature = `${kind}\u0000${message}`;
    if (work.lastLog === signature) return;
    work.lastLog = signature;
    const line = el('div', `logline${kind ? ` ${kind}` : ''}`);
    line.append(el('span', '', timestamp || new Date().toLocaleTimeString([], { hour12: false })));
    line.append(el('span', '', String(message)));
    work.log.append(line);
    while (work.log.childElementCount > 220) work.log.firstElementChild.remove();
    work.log.scrollTop = work.log.scrollHeight;
    scrollBottom();
  }

  function handleWorkEvent(work, stage, data) {
    const meta = data.meta || {};
    const logMessage = data.log_message || data.message || '';
    const count = Number(data.fetched_count ?? meta.fetched_count ?? 0);
    if (stage === 'youtube_connect') {
      setStep(work, 'video', 'active', 'Reading video');
    } else if (stage === 'youtube_metadata') {
      setStep(work, 'video', 'done', 'Video found');
      setStep(work, 'comments', 'active', 'Comments');
    } else if (stage === 'youtube_page') {
      setStep(work, 'comments', 'active', count ? `Comments · ${formatNumber(count)}` : 'Comments');
    } else if (stage === 'youtube_fallback') {
      workLog(work, logMessage, 'warn', data.timestamp);
    } else if (stage === 'youtube_complete') {
      setStep(work, 'comments', 'done', count ? `Comments · ${formatNumber(count)}` : 'Comments');
    } else if (stage === 'youtube_cache_hit') {
      setStep(work, 'video', 'done', 'Video found');
      setStep(work, 'comments', 'done', 'Comments · cached');
      setStep(work, 'cleaning', 'active', 'Cleaning');
    } else if (stage === 'fetching') {
      if (data.comment_count != null) {
        setStep(work, 'video', 'done', 'Video found');
        setStep(work, 'comments', 'done', `Comments · ${formatNumber(data.comment_count)}`);
        setStep(work, 'cleaning', 'active', 'Cleaning');
      }
    } else if (stage === 'filtering') {
      setStep(work, 'cleaning', 'done', 'Cleaning');
    } else if (stage === 'chunking') {
      const total = Number(meta.total_chunks ?? data.total_chunks ?? data.estimated_chunks ?? 0);
      if (total) work.mapTotal = total;
      setStep(work, 'cleaning', 'done', 'Cleaning');
      setStep(work, 'batches', 'active', `Analysis · 0/${work.mapTotal || '…'}`);
    } else if (stage === 'map_start') {
      const total = Number(meta.total ?? data.total ?? 0);
      if (total) work.mapTotal = total;
      setStep(work, 'batches', 'active', `Analysis · ${work.mapDone}/${work.mapTotal || '…'}`);
    } else if (stage === 'map_done') {
      const done = Number(meta.batch ?? data.batch ?? data.chunk ?? work.mapDone + 1);
      const total = Number(meta.total ?? data.total ?? 0);
      work.mapDone = Math.max(work.mapDone, done);
      if (total) work.mapTotal = total;
      setStep(work, 'batches', 'active', `Analysis · ${work.mapDone}/${work.mapTotal || '…'}`);
    } else if (stage === 'map_retry' || stage === 'chunk_failed' || stage === 'warning') {
      workLog(work, logMessage, 'warn', data.timestamp);
    } else if (stage === 'reduce_start') {
      setStep(work, 'video', 'done', 'Video found');
      setStep(work, 'comments', 'done', work.steps.comments.text.textContent);
      setStep(work, 'cleaning', 'done', 'Cleaning');
      setStep(work, 'batches', 'done', `Analysis · ${work.mapTotal || 'done'}`);
      setStep(work, 'report', 'active', 'Writing report');
    } else if (stage === 'complete') {
      ['video', 'comments', 'cleaning', 'batches'].forEach(key => setStep(work, key, 'done'));
      setStep(work, 'report', 'done', 'Report ready');
    } else if (stage === 'error') {
      const active = Object.entries(work.steps).find(([, step]) => step.status === 'active');
      if (active) setStep(work, active[0], 'error');
    }
    if (logMessage && stage !== 'youtube_fallback') {
      const kind = stage === 'error' ? 'error'
        : (stage === 'map_retry' || stage === 'chunk_failed' || stage === 'warning') ? 'warn' : '';
      workLog(work, logMessage, kind, data.timestamp);
    }
  }

  function collapseWork(work, ok) {
    clearInterval(work.timer);
    work.box.classList.toggle('done', ok);
    if (!ok) {
      work.box.classList.add('error');
      work.box.classList.remove('collapsed');
      work.toggle.textContent = 'Hide';
      work.title.textContent = 'Stopped';
      return;
    }
    work.title.textContent = `Done · ${clock(Date.now() - work.startedAt)}`;
    work.collapsed = true;
    work.box.classList.add('collapsed');
    work.toggle.textContent = 'Details';
  }

  function failWork(work, message) {
    collapseWork(work, false);
    workLog(work, message, 'error');
  }

  // ------------------------------------------------------------------ notes
  let noteTimer = null;
  function note(message, warn = false) {
    const node = $('#composer-note');
    if (!node) return;
    node.textContent = message || '';
    node.classList.toggle('warn', !!warn);
    clearTimeout(noteTimer);
    if (message) noteTimer = setTimeout(() => { node.textContent = ''; node.classList.remove('warn'); }, 9000);
  }

  // ------------------------------------------------------------- thread ops
  function appendPending(text) {
    const wrap = el('div', 'msg assistant');
    const body = el('div', 'assistant-body pending', text);
    wrap.append(body);
    $('#messages').append(wrap);
    scrollBottom();
    return wrap;
  }

  function extractVideoId(value) {
    const text = String(value || '').trim();
    if (/^[\w-]{11}$/.test(text)) return text;
    const match = text.match(/(?:https?:\/\/)?(?:www\.)?(?:youtube\.com\/(?:watch\?[^\s]*v=|shorts\/|live\/|embed\/)|youtu\.be\/)([\w-]{11})/i);
    if (match) return match[1];
    try {
      const url = new URL(text);
      if (url.hostname === 'youtu.be' || url.hostname.endsWith('.youtu.be')) return url.pathname.split('/').filter(Boolean)[0] || '';
      if (url.pathname === '/watch') return url.searchParams.get('v') || '';
      const parts = url.pathname.split('/').filter(Boolean);
      const marker = parts.findIndex(part => ['shorts', 'live', 'embed'].includes(part));
      return marker >= 0 ? (parts[marker + 1] || '') : '';
    } catch { return ''; }
  }

  function applyAnalysis(session, analysis, video = null) {
    if (!analysis || !analysis.report) return;
    const summary = analysis.summary || {};
    const summaryVideo = summary.video || {};
    const videoInfo = video || summaryVideo;
    session.analysisId = analysis.analysis_id || analysis.id || session.analysisId;
    if (videoInfo.title) session.title = videoInfo.title;
    if (videoInfo.channel_title) session.channel = videoInfo.channel_title;
    session.messages.push({
      id: uid(),
      role: 'assistant',
      type: 'result',
      report: analysis.report,
      summary,
      analysis_id: analysis.analysis_id || analysis.id || '',
      model: analysis.model || '',
      video: videoInfo,
      ts: Date.now()
    });
    session.updatedAt = Date.now();
  }

  async function handleVideoUrl(raw, videoId) {
    let session = activeSession();
    if (!session || session.messages.length) session = newSession(true);
    session.videoId = videoId;
    session.messages.push(userMessage(raw));
    session.updatedAt = Date.now();
    saveSessions();
    renderThread();
    renderHistory();
    scrollBottom();

    const pending = appendPending('Reading video…');
    try {
      const data = await api('/api/youtube/info', jsonOptions({
        url: raw,
        api_key: state.prefs.youtubeKey,
        proxy: state.prefs.youtubeProxy || '',
        cookies_from_browser: state.prefs.youtubeCookies || ''
      }));
      const video = data.video || {};
      session.title = video.title || videoId;
      session.channel = video.channel_title || '';
      session.thumbnail = video.thumbnail || '';
      session.messages.push({
        id: uid(),
        role: 'assistant',
        type: 'video',
        video: {
          video_id: videoId,
          title: video.title || '',
          channel_title: video.channel_title || '',
          thumbnail: video.thumbnail || ''
        },
        commentCount: Number(data.comment_count) || 0,
        ts: Date.now()
      });
      // A cached analysis from an earlier chat must never leak into a fresh
      // branch: the new session keeps the same video, limit and language the
      // user picked here. Users can still open old results from history.
      pending.remove();
      session.updatedAt = Date.now();
      saveSessions();
      renderThread();
      renderHistory();
      scrollBottom();
      loadServerHistory();
    } catch (error) {
      pending.remove();
      session.messages.push({ id: uid(), role: 'assistant', type: 'error', text: `Could not read that video: ${error.message}`, ts: Date.now() });
      session.updatedAt = Date.now();
      saveSessions();
      renderThread();
      note(error.message, true);
    }
  }

  async function handleText(text) {
    const session = ensureSession();
    if (!session.videoId) {
      session.messages.push(userMessage(text));
      session.messages.push({ id: uid(), role: 'assistant', text: 'Send a YouTube link first — then ask me anything about its comments.', ts: Date.now() });
      session.updatedAt = Date.now();
      saveSessions();
      renderThread();
      return;
    }
    if (!session.analysisId) {
      await runAnalysis(session, 'custom', text, text);
      return;
    }
    await followUp(session, text);
  }

  function buildAnalysisBody(session, preset, customGoal, language = currentLanguage()) {
    const profile = activeProfile();
    const mapper = state.prefs.split ? mapProfile() : null;
    return {
      video_id: session.videoId,
      youtube_api_key: state.prefs.youtubeKey,
      proxy: state.prefs.youtubeProxy || '',
      cookies_from_browser: state.prefs.youtubeCookies || '',
      llm: profileToLLM(profile),
      map_llm: mapper ? profileToLLM(mapper) : null,
      max_comments: state.prefs.limit === 'all' ? null : Number(state.prefs.limit),
      order: 'relevance',
      filter_spam: true,
      use_cache: !state.forceRefresh,
      goal: customGoal || '',
      goal_preset: preset || '',
      language
    };
  }

  async function runAnalysis(session, preset, label, customGoal = '') {
    if (state.busy) { note('An analysis is already running. Stop it first.', true); return; }
    const profile = activeProfile();
    if (!profile || !profile.model) {
      openApiModal();
      note('Add an API connection to run the analysis.', true);
      return;
    }

    session.messages.push(userMessage(label));
    session.updatedAt = Date.now();
    saveSessions();
    renderThread();
    renderHistory();
    scrollBottom();

    const wrap = el('div', 'msg assistant');
    $('#messages').append(wrap);
    const work = createWork(wrap, profile.name || profile.model);
    scrollBottom();

    state.abort = new AbortController();
    setBusy(true);
    note('');
    // Read the selector at click time, not at render time, so changing the
    // language/limit always applies to this run.
    const payload = buildAnalysisBody(session, preset, customGoal, currentLanguage());
    state.forceRefresh = false;
    try {
      const response = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream, application/json' },
        body: JSON.stringify(payload),
        signal: state.abort.signal
      });
      if (!response.ok) {
        const raw = await response.text();
        let parsed = raw;
        try { parsed = JSON.parse(raw); } catch { /* keep text */ }
        throw new Error(errorText(parsed, response.status));
      }

      const contentType = response.headers.get('content-type') || '';
      let completed = null;
      if (contentType.includes('application/json')) {
        const data = await response.json();
        completed = data.result || data.analysis || data;
      } else {
        if (!response.body) throw new Error('This browser cannot read the analysis stream.');
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const blocks = buffer.split(/\r?\n\r?\n/);
          buffer = blocks.pop() || '';
          for (const block of blocks) {
            const event = parseSSE(block);
            if (!event) continue;
            handleWorkEvent(work, event.stage, event.data);
            if (event.stage === 'error') throw new Error(event.data.message || event.data.log_message || 'Analysis failed.');
            if (event.stage === 'complete') completed = event.data.result || event.data;
          }
        }
        if (buffer.trim()) {
          const event = parseSSE(buffer);
          if (event) {
            handleWorkEvent(work, event.stage, event.data);
            if (event.stage === 'error') throw new Error(event.data.message || event.data.log_message || 'Analysis failed.');
            if (event.stage === 'complete') completed = event.data.result || event.data;
          }
        }
      }
      if (!completed || (!completed.report && !completed.summary)) throw new Error('The analysis ended without a report.');

      collapseWork(work, true);
      workLog(work, 'Report ready.', '');
      applyAnalysis(session, completed, completed.summary?.video || null);
      saveSessions();
      renderThread();
      renderHistory();
      scrollBottom(true);
      loadServerHistory();
    } catch (error) {
      if (error.name === 'AbortError') {
        failWork(work, 'Stopped.');
        note('Analysis stopped.');
      } else {
        failWork(work, error.message);
        note(error.message, true);
      }
    } finally {
      state.abort = null;
      setBusy(false);
    }
  }

  function parseSSE(block) {
    let stage = 'message';
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith('event:')) stage = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));
    }
    if (!dataLines.length) return null;
    const raw = dataLines.join('\n');
    let data;
    try { data = JSON.parse(raw); } catch { data = { log_message: raw }; }
    return { stage: data.stage || data.event || stage, data };
  }

  async function followUp(session, question) {
    const profile = activeProfile();
    if (!profile || !profile.model) {
      openApiModal();
      note('Add an API connection to ask follow-up questions.', true);
      return;
    }
    session.messages.push(userMessage(question));
    session.updatedAt = Date.now();
    saveSessions();
    renderThread();
    renderHistory();
    const pending = appendPending('Thinking…');
    try {
      const data = await api('/api/chat', jsonOptions({
        video_id: session.videoId,
        question,
        analysis_id: session.analysisId || null,
        llm: profileToLLM(profile)
      }));
      pending.remove();
      session.messages.push({ id: uid(), role: 'assistant', text: data.answer || 'No answer returned.', ts: Date.now() });
      session.updatedAt = Date.now();
      saveSessions();
      renderThread();
      scrollBottom(true);
    } catch (error) {
      pending.remove();
      session.messages.push({ id: uid(), role: 'assistant', type: 'error', text: error.message, ts: Date.now() });
      session.updatedAt = Date.now();
      saveSessions();
      renderThread();
      note(error.message, true);
    }
  }

  function setBusy(busy) {
    state.busy = !!busy;
    const send = $('#send');
    send.classList.toggle('stop', state.busy);
    send.textContent = state.busy ? '■' : '↑';
    send.setAttribute('aria-label', state.busy ? 'Stop' : 'Send');
  }

  // ----------------------------------------------------------------- history
  function sessionTitle(session) {
    return session.title || session.videoId || 'New chat';
  }

  function renderHistory() {
    const root = $('#history');
    root.replaceChildren();
    const locals = state.sessions
      .filter(session => Array.isArray(session.messages) && session.messages.length)
      .map(session => ({
        kind: 'local',
        session,
        id: session.id,
        title: sessionTitle(session),
        sub: session.channel || shortDate(session.updatedAt),
        active: session.id === state.activeSessionId,
        updatedAt: session.updatedAt
      }));
    const localVideos = new Set(locals.map(item => item.session.videoId).filter(Boolean));
    const servers = state.serverHistory
      .filter(video => video.video_id && !localVideos.has(video.video_id))
      .map(video => ({
        kind: 'server',
        video,
        title: video.title || video.video_id,
        sub: `${formatNumber(video.comment_count)} comments · ${shortDate(video.fetched_at)}`,
        active: false,
        updatedAt: parseStamp(video.fetched_at)
      }));
    const items = [...locals, ...servers].sort((a, b) => b.updatedAt - a.updatedAt).slice(0, 30);
    if (!items.length) {
      root.append(el('div', 'history-empty', 'Your analyzed videos will appear here.'));
      return;
    }
    for (const item of items) {
      const node = el('button', `history-item${item.active ? ' active' : ''}`);
      node.type = 'button';
      node.append(el('strong', '', item.title));
      node.append(el('small', '', item.sub));
      if (item.kind === 'local') node.onclick = () => openSession(item.session.id);
      else node.onclick = () => openCachedVideo(item.video);
      root.append(node);
    }
  }

  function openSession(id) {
    if (state.busy && state.abort) state.abort.abort();
    state.activeSessionId = id;
    saveSessions();
    renderThread();
    renderHistory();
    closeSidebar();
  }

  async function openCachedVideo(video) {
    let session = state.sessions.find(item => item.videoId === video.video_id);
    if (!session) {
      session = newSession(true);
      session.videoId = video.video_id;
      session.title = video.title || video.video_id;
      session.channel = video.channel_title || '';
      session.messages.push({
        id: uid(),
        role: 'assistant',
        type: 'video',
        video: {
          video_id: video.video_id,
          title: video.title || '',
          channel_title: video.channel_title || '',
          thumbnail: ''
        },
        commentCount: Number(video.comment_count) || 0,
        ts: Date.now()
      });
      session.updatedAt = Date.now();
    } else {
      state.activeSessionId = session.id;
    }
    saveSessions();
    renderThread();
    renderHistory();
    closeSidebar();

    try {
      const data = await api(`/api/youtube/cached/${encodeURIComponent(video.video_id)}`);
      if (data.analysis && !session.messages.some(message => message.type === 'result')) {
        applyAnalysis(session, data.analysis, data.video);
      }
      const videoMessage = session.messages.find(message => message.type === 'video');
      if (videoMessage && Array.isArray(data.comments)) videoMessage.commentCount = data.comments.length;
      session.updatedAt = Date.now();
      saveSessions();
      if (state.activeSessionId === session.id) renderThread();
      renderHistory();
    } catch { /* keep the cached card */ }
  }

  async function loadServerHistory() {
    try {
      const data = await api('/api/youtube/history?limit=50');
      state.serverHistory = Array.isArray(data.videos) ? data.videos : [];
      renderHistory();
    } catch { /* sidebar still works with local chats */ }
  }

  // ------------------------------------------------------------- API profiles
  function updateApiCount() {
    const node = $('#api-count');
    if (node) node.textContent = state.prefs.profiles.length ? String(state.prefs.profiles.length) : '';
  }

  function renderModelLabel() {
    const profile = activeProfile();
    const label = profile
      ? `${profile.name || PROVIDERS[profile.provider]?.name || 'Model'}${profile.model ? ` · ${truncate(profile.model, 42)}` : ''}`
      : 'Choose model';
    $('#model-label').textContent = label;
    $('#model-dot').classList.toggle('ready', !!profile);
    updateApiCount();
  }

  function closeMenu() {
    $('#model-popover').hidden = true;
    $('#model-btn').setAttribute('aria-expanded', 'false');
  }

  function openMenu() {
    renderModelMenu();
    $('#model-popover').hidden = false;
    $('#model-btn').setAttribute('aria-expanded', 'true');
  }

  function renderModelMenu() {
    const menu = $('#model-popover');
    menu.replaceChildren();
    const profiles = state.prefs.profiles;
    if (!profiles.length) {
      menu.append(el('div', 'menu-head', 'Model'));
      menu.append(el('div', 'history-empty', 'No connections yet.'));
      const add = button('+ Add API connection', 'menu-link', () => { closeMenu(); openApiModal(); });
      menu.append(add);
      return;
    }
    menu.append(el('div', 'menu-head', 'Model'));
    profiles.forEach(profile => {
      const item = button('', `menu-item${profile.id === activeProfile()?.id ? ' active' : ''}`, () => {
        state.prefs.activeId = profile.id;
        savePrefs();
        renderModelLabel();
        closeMenu();
        note(`Using ${profile.name}.`);
      });
      item.append(el('span', 'menu-radio'));
      const text = el('span', 'menu-text');
      text.append(el('b', '', profile.name || PROVIDERS[profile.provider]?.name || 'Connection'));
      text.append(el('small', '', `${PROVIDERS[profile.provider]?.name || profile.provider} · ${truncate(profile.model || 'no model', 34)}`));
      item.append(text);
      menu.append(item);
    });

    if (profiles.length > 1) {
      menu.append(el('div', 'menu-sep'));
      const splitRow = el('label', 'menu-split');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.checked = !!state.prefs.split;
      checkbox.onchange = () => {
        state.prefs.split = checkbox.checked;
        if (state.prefs.split && !mapProfile()) state.prefs.mapId = profiles.find(item => item.id !== activeProfile()?.id)?.id || profiles[0].id;
        savePrefs();
        renderModelMenu();
      };
      splitRow.append(checkbox, el('span', '', 'Split Map/Reduce'));
      menu.append(splitRow);
      if (state.prefs.split) {
        const panel = el('div', 'split-panel');
        panel.append(el('span', '', 'Batch model'));
        const select = document.createElement('select');
        profiles.forEach(profile => {
          const option = new Option(`${profile.name} · ${truncate(profile.model || '', 26)}`, profile.id);
          select.append(option);
        });
        select.value = mapProfile()?.id || profiles[0].id;
        select.onchange = () => { state.prefs.mapId = select.value; savePrefs(); };
        panel.append(select);
        menu.append(panel);
      }
    }
    menu.append(el('div', 'menu-sep'));
    menu.append(button('Manage connections…', 'menu-link', () => { closeMenu(); openApiModal(); }));
  }

  function providerField(profile, card) {
    const wrap = el('label', 'field');
    wrap.append(el('span', '', 'Provider'));
    const select = el('select', 'p-provider');
    Object.entries(PROVIDERS).forEach(([id, def]) => select.append(new Option(def.name, id)));
    select.value = profile.provider;
    select.onchange = () => {
      const fresh = PROVIDERS[select.value];
      profile.provider = select.value;
      profile.base_url = fresh.base || '';
      profile.model = fresh.models[0] || '';
      savePrefs();
      renderProfiles();
      renderModelLabel();
    };
    wrap.append(select);
    return wrap;
  }

  function baseUrlField(profile) {
    if (profile.provider === 'alibaba_qwen') {
      const wrap = el('label', 'field full');
      wrap.append(el('span', '', 'Region / Base URL'));
      const select = el('select', 'p-base');
      const regions = [...QWEN_REGIONS];
      if (!regions.some(([value]) => value === profile.base_url)) regions.unshift([profile.base_url, 'Custom / current']);
      regions.forEach(([value, label]) => select.append(new Option(label, value)));
      select.value = profile.base_url;
      select.onchange = () => { profile.base_url = select.value; savePrefs(); };
      wrap.append(select);
      return wrap;
    }
    if (profile.provider === 'anthropic' || profile.provider === 'google_genai') return null;
    const wrap = el('label', 'field full');
    wrap.append(el('span', '', 'Base URL'));
    const input = el('input', 'p-base');
    input.type = 'url';
    input.value = profile.base_url || '';
    input.placeholder = PROVIDERS[profile.provider]?.base || 'https://…';
    input.oninput = () => { profile.base_url = input.value.trim(); savePrefs(); };
    wrap.append(input);
    return wrap;
  }

  function fillModelSelect(select, provider, selected, extra = []) {
    select.replaceChildren();
    const def = PROVIDERS[provider] || { models: [] };
    const presets = def.models || [];
    const combined = [...new Set([...presets, ...extra.filter(Boolean)])];
    if (provider === 'nvidia_nim') {
      const groups = [
        ['Nemotron · Small / Lightning', combined.slice(0, 3)],
        ['Nemotron · Super', combined.slice(3, 5)],
        ['Nemotron · Ultra', combined.slice(5, 6)],
        ['Other NIM models', combined.slice(6)]
      ];
      groups.forEach(([label, models]) => {
        if (!models.length) return;
        const group = document.createElement('optgroup');
        group.label = label;
        models.forEach(model => group.append(new Option(model, model)));
        select.append(group);
      });
    } else {
      const group = document.createElement('optgroup');
      group.label = extra.length ? 'Models' : 'Presets';
      combined.forEach(model => group.append(new Option(model, model)));
      if (group.childElementCount) select.append(group);
    }
    if (selected && ![...select.options].some(option => option.value === selected)) {
      select.append(new Option(selected, selected));
    }
    if (selected) select.value = selected;
  }

  function modelField(profile, card) {
    const wrap = el('label', 'field full');
    wrap.append(el('span', '', 'Model'));
    const row = el('div', 'model-row');
    const select = el('select', 'p-model');
    fillModelSelect(select, profile.provider, profile.model, state.modelsCache[profile.id] || []);
    select.onchange = () => {
      profile.model = select.value;
      const custom = card.querySelector('.p-custom');
      if (custom) custom.value = '';
      savePrefs();
      updateProfileSummary(card, profile);
      renderModelLabel();
    };
    row.append(select);
    if (PROVIDERS[profile.provider]?.listing) {
      row.append(button('↻', 'ghost-btn', () => refreshProfileModels(profile, card, select)));
    }
    wrap.append(row);
    return wrap;
  }

  function customModelField(profile, card) {
    const wrap = el('label', 'field full');
    wrap.append(el('span', '', 'Custom model ID (optional)'));
    const input = el('input', 'p-custom');
    input.placeholder = 'Enter a model ID';
    input.value = (PROVIDERS[profile.provider]?.models || []).includes(profile.model) ? '' : profile.model;
    input.oninput = () => {
      const value = input.value.trim();
      const select = card.querySelector('.p-model');
      if (value) profile.model = value;
      else if (select) profile.model = select.value;
      savePrefs();
      updateProfileSummary(card, profile);
      renderModelLabel();
    };
    wrap.append(input);
    return wrap;
  }

  function updateProfileSummary(card, profile) {
    const strong = card.querySelector('.profile-text strong');
    const small = card.querySelector('.profile-text small');
    if (strong) strong.textContent = profile.name || 'Untitled';
    if (small) small.textContent = `${PROVIDERS[profile.provider]?.name || profile.provider} · ${profile.model || 'no model'}`;
  }

  function profileEditor(profile, card) {
    const editor = el('div', 'profile-edit');

    const nameField = el('label', 'field');
    nameField.append(el('span', '', 'Name'));
    const nameInput = el('input', 'p-name');
    nameInput.value = profile.name || '';
    nameInput.placeholder = 'e.g. NIM Lightning';
    nameInput.oninput = () => {
      profile.name = nameInput.value.trim() || PROVIDERS[profile.provider]?.name || 'Connection';
      savePrefs();
      updateProfileSummary(card, profile);
      renderModelLabel();
    };
    nameField.append(nameInput);

    const keyField = el('label', 'field');
    keyField.append(el('span', '', 'API key'));
    const keyRow = el('div', 'secret-row');
    const keyInput = el('input', 'p-key');
    keyInput.type = 'password';
    keyInput.value = profile.api_key || '';
    keyInput.placeholder = 'Paste your key';
    keyInput.autocomplete = 'off';
    keyInput.oninput = () => { profile.api_key = keyInput.value.trim(); savePrefs(); };
    const reveal = button('Show', 'ghost-btn');
    reveal.onclick = () => {
      keyInput.type = keyInput.type === 'password' ? 'text' : 'password';
      reveal.textContent = keyInput.type === 'password' ? 'Show' : 'Hide';
    };
    keyRow.append(keyInput, reveal);
    keyField.append(keyRow);

    editor.append(nameField, providerField(profile, card));
    const base = baseUrlField(profile);
    if (base) editor.append(base);
    editor.append(keyField, modelField(profile, card), customModelField(profile, card));

    const thinking = el('label', 'check-row full');
    const thinkingInput = document.createElement('input');
    thinkingInput.type = 'checkbox';
    thinkingInput.className = 'p-thinking';
    thinkingInput.checked = !!profile.enable_thinking;
    thinkingInput.onchange = () => { profile.enable_thinking = thinkingInput.checked; savePrefs(); };
    thinking.append(thinkingInput, el('span', '', 'Enable thinking / reasoning'));
    editor.append(thinking);

    const hint = el('div', 'field-result full');
    hint.textContent = PROVIDERS[profile.provider]?.listing
      ? 'Use ↻ to fetch the live model catalog. Keys are saved in this browser only.'
      : 'Preset models are built in; enter a custom model ID if yours differs.';
    editor.append(hint);
    return editor;
  }

  function profileCard(profile) {
    const card = el('article', 'profile');
    card.dataset.id = profile.id;
    const head = el('div', 'profile-head');
    const text = el('div', 'profile-text');
    text.append(el('strong', '', profile.name || 'Untitled'));
    text.append(el('small', '', `${PROVIDERS[profile.provider]?.name || profile.provider} · ${profile.model || 'no model'}`));
    const actions = el('div', 'profile-actions');
    if (profile.id === activeProfile()?.id) head.append(el('span', 'profile-badge', 'Active'));

    const test = button('Test', '', () => testProfile(profile, card));
    const edit = button(state.expandedProfile === profile.id ? 'Close' : 'Edit', '', () => {
      state.expandedProfile = state.expandedProfile === profile.id ? null : profile.id;
      renderProfiles();
    });
    const remove = button('Delete', 'danger', () => {
      if (!confirm(`Delete the connection “${profile.name}”?`)) return;
      state.prefs.profiles = state.prefs.profiles.filter(item => item.id !== profile.id);
      if (state.prefs.activeId === profile.id) state.prefs.activeId = state.prefs.profiles[0]?.id || '';
      if (state.prefs.mapId === profile.id) state.prefs.mapId = state.prefs.profiles[0]?.id || '';
      if (state.expandedProfile === profile.id) state.expandedProfile = null;
      delete state.profileResults[profile.id];
      savePrefs();
      renderProfiles();
      renderModelLabel();
      renderModelMenu();
    });
    actions.append(test, edit, remove);
    head.append(text, actions);
    card.append(head);

    const result = el('div', 'field-result');
    const known = state.profileResults[profile.id];
    if (known) { result.textContent = known.text; result.classList.add(known.ok ? 'ok' : 'err'); }
    else result.hidden = true;
    card.append(result);

    if (state.expandedProfile === profile.id) card.append(profileEditor(profile, card));
    return card;
  }

  function renderProfiles() {
    const root = $('#profiles');
    root.replaceChildren();
    if (!state.prefs.profiles.length) {
      root.append(el('p', 'history-empty', 'No connections yet. Add your first API key below.'));
      return;
    }
    state.prefs.profiles.forEach(profile => root.append(profileCard(profile)));
  }

  async function testProfile(profile, card) {
    const result = card.querySelector('.field-result');
    result.hidden = false;
    result.className = 'field-result';
    result.textContent = 'Testing…';
    state.profileResults[profile.id] = { text: 'Testing…', ok: false };
    try {
      const data = await api('/api/health/test-llm', jsonOptions({ llm: profileToLLM(profile) }));
      const text = data.response ? `Connected · ${truncate(String(data.response).replace(/\s+/g, ' '), 70)}` : 'Connected.';
      result.textContent = text;
      result.classList.add('ok');
      state.profileResults[profile.id] = { text, ok: true };
    } catch (error) {
      result.textContent = error.message;
      result.classList.add('err');
      state.profileResults[profile.id] = { text: error.message, ok: false };
    }
  }

  async function refreshProfileModels(profile, card, select) {
    const result = card.querySelector('.field-result');
    result.hidden = false;
    result.className = 'field-result';
    result.textContent = 'Loading models…';
    try {
      const data = await api('/api/models/list', jsonOptions({
        provider: profile.provider,
        api_key: profile.api_key,
        base_url: profile.base_url
      }));
      const models = Array.isArray(data.models) ? data.models : [];
      if (!models.length) throw new Error('No models returned.');
      state.modelsCache[profile.id] = models;
      fillModelSelect(select, profile.provider, profile.model, models);
      result.textContent = `${models.length} models loaded.`;
      result.classList.add('ok');
    } catch (error) {
      result.textContent = error.message;
      result.classList.add('err');
    }
  }

  function openApiModal() {
    $('#youtube-key').value = state.prefs.youtubeKey || '';
    $('#youtube-proxy').value = state.prefs.youtubeProxy || '';
    $('#youtube-cookies').value = state.prefs.youtubeCookies || '';
    renderProfiles();
    $('#api-modal').hidden = false;
    closeMenu();
    requestAnimationFrame(() => $('#api-close')?.focus());
  }

  function closeApiModal() {
    $('#api-modal').hidden = true;
    renderModelLabel();
    renderModelMenu();
  }

  async function testYoutube() {
    const stateNode = $('#youtube-state');
    stateNode.className = 'field-result';
    stateNode.textContent = 'Testing…';
    try {
      await api('/api/health/test-youtube', jsonOptions({
        api_key: state.prefs.youtubeKey || '',
        proxy: state.prefs.youtubeProxy || ''
      }));
      stateNode.textContent = state.prefs.youtubeKey ? 'Official API connected.' : 'Keyless scraper works.';
      stateNode.classList.add('ok');
    } catch (error) {
      stateNode.textContent = error.message;
      stateNode.classList.add('err');
    }
  }

  // ------------------------------------------------------------- connections
  async function loadConfig() {
    try {
      state.config = await api('/api/config');
      const aliases = { google: 'google_genai', alibaba: 'alibaba_qwen', gemini: 'google_genai', qwen: 'alibaba_qwen' };
      const providers = state.config.providers_with_server_keys || [];
      let added = false;
      for (const raw of providers) {
        const provider = aliases[raw] || raw;
        if (!PROVIDERS[provider]) continue;
        if (state.prefs.profiles.some(profile => profile.provider === provider)) continue;
        const def = PROVIDERS[provider];
        state.prefs.profiles.push(normalizeProfile({
          id: uid(),
          name: `${def.name} (server key)`,
          provider,
          api_key: '',
          base_url: def.base,
          model: def.models[0] || ''
        }));
        added = true;
      }
      if (added) {
        if (!state.prefs.activeId) state.prefs.activeId = state.prefs.profiles[0]?.id || '';
        if (!state.prefs.mapId) state.prefs.mapId = state.prefs.profiles.find(profile => profile.id !== state.prefs.activeId)?.id || state.prefs.activeId;
        savePrefs();
        renderModelLabel();
        renderModelMenu();
        renderProfiles();
      }
    } catch { /* settings still work */ }
  }

  // --------------------------------------------------------------- composer
  function resizeInput() {
    const input = $('#input');
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 190)}px`;
  }

  function closeSidebar() {
    $('#sidebar').classList.remove('open');
  }

  // ------------------------------------------------------------------- theme
  function applyTheme() {
    document.documentElement.dataset.theme = state.prefs.theme;
    $('#theme-label').textContent = state.prefs.theme === 'dark' ? 'Dark' : 'Light';
    $('#theme-icon').textContent = state.prefs.theme === 'dark' ? '◐' : '◑';
  }

  function toggleTheme() {
    state.prefs.theme = state.prefs.theme === 'dark' ? 'light' : 'dark';
    savePrefs();
    applyTheme();
  }

  // -------------------------------------------------------------------- init
  function bindEvents() {
    $('#composer').addEventListener('submit', event => {
      event.preventDefault();
      if (state.busy) {
        if (state.abort) state.abort.abort();
        return;
      }
      const input = $('#input');
      const text = input.value.trim();
      if (!text) return;
      input.value = '';
      resizeInput();
      note('');
      const videoId = extractVideoId(text);
      if (videoId) handleVideoUrl(text, videoId);
      else handleText(text);
    });

    $('#input').addEventListener('input', resizeInput);
    $('#input').addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        if (!state.busy) $('#composer').requestSubmit();
      }
    });

    $('#new-chat').addEventListener('click', () => newSession());
    $('#sidebar-toggle').addEventListener('click', () => $('#sidebar').classList.toggle('open'));
    $('#theme-toggle').addEventListener('click', toggleTheme);
    $('#open-api').addEventListener('click', openApiModal);
    $('#api-close').addEventListener('click', closeApiModal);
    $('#api-done').addEventListener('click', closeApiModal);
    $('#api-modal').addEventListener('click', event => { if (event.target === $('#api-modal')) closeApiModal(); });
    $('#add-profile').addEventListener('click', () => {
      const profile = normalizeProfile({ id: uid(), name: 'New connection', provider: 'nvidia_nim', model: PROVIDERS.nvidia_nim.models[1] });
      state.prefs.profiles.push(profile);
      if (!state.prefs.activeId) state.prefs.activeId = profile.id;
      if (!state.prefs.mapId) state.prefs.mapId = profile.id;
      state.expandedProfile = profile.id;
      savePrefs();
      renderProfiles();
      renderModelLabel();
      renderModelMenu();
      requestAnimationFrame(() => $(`#profiles .profile[data-id="${profile.id}"] .p-name`)?.focus());
    });
    $('#youtube-key').addEventListener('input', event => { state.prefs.youtubeKey = event.target.value.trim(); savePrefs(); });
    $('#youtube-proxy').addEventListener('input', event => { state.prefs.youtubeProxy = event.target.value.trim(); savePrefs(); });
    $('#youtube-cookies').addEventListener('change', event => { state.prefs.youtubeCookies = event.target.value; savePrefs(); });
    $('#test-youtube').addEventListener('click', testYoutube);

    $('#model-btn').addEventListener('click', event => {
      event.stopPropagation();
      if ($('#model-popover').hidden) openMenu();
      else closeMenu();
    });
    $('#model-popover').addEventListener('click', event => event.stopPropagation());
    document.addEventListener('click', () => closeMenu());
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        closeMenu();
        closeApiModal();
        closeSidebar();
      }
    });
  }

  function init() {
    loadPrefs();
    loadSessions();
    applyTheme();
    bindEvents();
    renderModelLabel();
    renderModelMenu();
    renderHistory();
    renderThread();
    updateApiCount();
    resizeInput();
    loadConfig();
    loadServerHistory();
  }

  init();
})();
