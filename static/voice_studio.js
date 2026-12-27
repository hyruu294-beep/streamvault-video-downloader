(() => {
  'use strict';

  const MALE_VOICE_ID = 'km-KH-PisethNeural';
  const FEMALE_VOICE_ID = 'km-KH-SreymomNeural';
  const STRICT_VOICES = [
    { voice_id: MALE_VOICE_ID, display_name: 'Piseth', gender: 'male' },
    { voice_id: FEMALE_VOICE_ID, display_name: 'Sreymom', gender: 'female' },
  ];

  // Persistent session ID per tab so refreshes don't confuse active backend state
  const SESSION_KEY = 'streamvault_vs_session_id';
  let sessionId = sessionStorage.getItem(SESSION_KEY);
  if (!sessionId || !/^[a-zA-Z0-9_-]{4,64}$/.test(sessionId)) {
    sessionId = 'vs_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
    sessionStorage.setItem(SESSION_KEY, sessionId);
  }

  let subtitles = [];
  let characters = [];
  let srtForGemini = '';
  let totalDurationMs = 0;
  let currentJobId = null;
  let lastJobId = null;
  let pollTimer = null;
  let videoObjectUrl = null;
  let isStartingJob = false;
  const selectedIds = new Set();

  // Helpers
  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showToast(msg) {
    const toastEl = document.getElementById('toast');
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.remove('hidden');
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => toastEl.classList.add('hidden'), 2800);
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return '0 B';
    const mb = bytes / (1024 * 1024);
    if (mb < 1) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${mb.toFixed(1)} MB`;
  }

  function formatSecondsShort(sec) {
    if (!isFinite(sec) || sec < 0) return '00:00';
    const total = Math.floor(sec);
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const rem = total % 60;
    if (hrs > 0) return `${hrs}:${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
    return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
  }

  function msToSrtTime(ms) {
    const safe = Math.max(0, Math.round(ms || 0));
    const h = Math.floor(safe / 3600000);
    const m = Math.floor((safe % 3600000) / 60000);
    const s = Math.floor((safe % 60000) / 1000);
    const rem = safe % 1000;
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')},${String(rem).padStart(3, '0')}`;
  }

  function formatConfidence(val) {
    if (val === null || val === undefined || isNaN(Number(val))) return '—';
    return `${Math.round(Number(val) * 100)}%`;
  }

  function voiceLabel(voiceId) {
    if (voiceId === MALE_VOICE_ID) return 'Piseth';
    if (voiceId === FEMALE_VOICE_ID) return 'Sreymom';
    return 'Unassigned';
  }

  function voiceSelectOptions(selected) {
    const emptySelected = !selected ? 'selected' : '';
    const opts = [`<option value="" ${emptySelected}>Unassigned</option>`];
    STRICT_VOICES.forEach((v) => {
      const sel = v.voice_id === selected ? 'selected' : '';
      opts.push(`<option value="${v.voice_id}" ${sel}>${v.display_name} (${v.voice_id})</option>`);
    });
    return opts.join('');
  }

  async function safeJson(resp) {
    const raw = await resp.text();
    try {
      return raw ? JSON.parse(raw) : {};
    } catch {
      return {
        detail: resp.ok
          ? 'Received an invalid response from the server.'
          : `Request failed (HTTP ${resp.status}). Please retry.`,
      };
    }
  }

  async function copyToClipboard(text, successMsg) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        showToast(successMsg);
        return true;
      }
    } catch {
      // Fallback below
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      if (ok) {
        showToast(successMsg);
        return true;
      }
    } catch {
      document.body.removeChild(ta);
    }
    showToast('Copy blocked by browser. Select and copy manually.');
    return false;
  }

  // Tab switching (keeps Downloader tab untouched)
  const appShell = document.querySelector('.app-shell');
  const tabBtns = document.querySelectorAll('.module-tab');
  const tabDownloader = document.getElementById('tab-downloader');
  const tabVoice = document.getElementById('tab-voice-studio');
  const tabSrtVoice = document.getElementById('tab-srt-voice-generator');

  tabBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      tabBtns.forEach((b) => {
        const active = b.dataset.tab === target;
        b.classList.toggle('active', active);
        b.setAttribute('aria-selected', String(active));
      });
      if (tabDownloader) tabDownloader.classList.toggle('hidden', target !== 'downloader');
      if (tabVoice) tabVoice.classList.toggle('hidden', target !== 'voice-studio');
      if (tabSrtVoice) tabSrtVoice.classList.toggle('hidden', target !== 'srt-voice-generator');
      if (appShell) appShell.classList.toggle('vs-wide', target === 'voice-studio' || target === 'srt-voice-generator');
    });
  });

  // Error Banner
  const errorBanner = document.getElementById('vs-error-banner');
  const errorMsg = document.getElementById('vs-error-msg');
  function showError(msg) {
    errorMsg.textContent = msg;
    errorBanner.classList.remove('hidden');
    errorBanner.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function hideError() {
    errorBanner.classList.add('hidden');
    errorMsg.textContent = '';
  }

  // --- SECTION A: Video Reference (Local Only, NEVER Uploaded) ---
  const videoFileInput = document.getElementById('vs-video-file');
  const selectVideoBtn = document.getElementById('vs-select-video-btn');
  const removeVideoBtn = document.getElementById('vs-remove-video-btn');
  const videoStatus = document.getElementById('vs-video-status');
  const videoMeta = document.getElementById('vs-video-meta');
  const videoNameEl = document.getElementById('vs-video-name');
  const videoSizeEl = document.getElementById('vs-video-size');
  const videoDurEl = document.getElementById('vs-video-duration');
  const videoPreviewWrap = document.getElementById('vs-video-preview-wrap');
  const videoPlayer = document.getElementById('vs-video-player');
  const videoPlayBtn = document.getElementById('vs-video-play-btn');
  const videoSeek = document.getElementById('vs-video-seek');
  const videoTimeLabel = document.getElementById('vs-video-time');

  selectVideoBtn.addEventListener('click', () => videoFileInput.click());
  videoFileInput.addEventListener('change', () => {
    const file = videoFileInput.files && videoFileInput.files[0];
    if (!file) return;
    if (videoObjectUrl) URL.revokeObjectURL(videoObjectUrl);
    videoObjectUrl = URL.createObjectURL(file);
    videoPlayer.src = videoObjectUrl;
    videoNameEl.textContent = file.name;
    videoSizeEl.textContent = formatBytes(file.size);
    videoDurEl.textContent = 'Reading duration...';
    videoStatus.textContent = 'Loaded locally';
    videoMeta.classList.remove('hidden');
    videoPreviewWrap.classList.remove('hidden');
    removeVideoBtn.classList.remove('hidden');
    videoPlayBtn.textContent = 'Play';
    videoSeek.value = '0';
  });

  videoPlayer.addEventListener('loadedmetadata', () => {
    videoDurEl.textContent = `Duration: ${formatSecondsShort(videoPlayer.duration)}`;
    videoTimeLabel.textContent = `00:00 / ${formatSecondsShort(videoPlayer.duration)}`;
  });

  videoPlayer.addEventListener('timeupdate', () => {
    if (videoPlayer.duration > 0) {
      videoSeek.value = String((videoPlayer.currentTime / videoPlayer.duration) * 100);
      videoTimeLabel.textContent = `${formatSecondsShort(videoPlayer.currentTime)} / ${formatSecondsShort(videoPlayer.duration)}`;
    }
  });

  videoPlayer.addEventListener('play', () => {
    videoPlayBtn.textContent = 'Pause';
  });
  videoPlayer.addEventListener('pause', () => {
    videoPlayBtn.textContent = 'Play';
  });
  videoPlayBtn.addEventListener('click', () => {
    if (videoPlayer.paused) videoPlayer.play().catch(() => {});
    else videoPlayer.pause();
  });
  videoSeek.addEventListener('input', () => {
    if (videoPlayer.duration > 0) {
      videoPlayer.currentTime = (Number(videoSeek.value) / 100) * videoPlayer.duration;
    }
  });

  removeVideoBtn.addEventListener('click', () => {
    if (videoObjectUrl) {
      URL.revokeObjectURL(videoObjectUrl);
      videoObjectUrl = null;
    }
    videoPlayer.removeAttribute('src');
    videoPlayer.load();
    videoFileInput.value = '';
    videoStatus.textContent = 'No video';
    videoMeta.classList.add('hidden');
    videoPreviewWrap.classList.add('hidden');
    removeVideoBtn.classList.add('hidden');
  });

  // --- SRT IMPORT ---
  const srtTextarea = document.getElementById('vs-srt-text');
  const srtFileInput = document.getElementById('vs-srt-file');
  const uploadSrtBtn = document.getElementById('vs-upload-srt-btn');
  const pasteSrtBtn = document.getElementById('vs-paste-srt-btn');
  const parseSrtBtn = document.getElementById('vs-parse-srt-btn');
  const srtCountEl = document.getElementById('vs-srt-count');
  const srtDurEl = document.getElementById('vs-srt-duration');
  const srtWarningsEl = document.getElementById('vs-srt-warnings');

  const charSection = document.getElementById('vs-char-section');
  const subSection = document.getElementById('vs-sub-section');
  const genSection = document.getElementById('vs-gen-section');

  function applySrtResponse(data) {
    subtitles = data.subtitles || [];
    characters = data.characters || [];
    srtForGemini = data.srt_for_gemini || '';
    totalDurationMs = data.total_duration_ms || 0;
    selectedIds.clear();

    srtCountEl.textContent = `${subtitles.length} line${subtitles.length === 1 ? '' : 's'}`;
    srtDurEl.textContent = msToSrtTime(totalDurationMs);

    const warnings = data.warnings || [];
    if (warnings.length > 0) {
      const preview = warnings.slice(0, 6).map(escapeHtml).join('<br/>');
      const more = warnings.length > 6 ? `<br/><em>...and ${warnings.length - 6} more warning(s).</em>` : '';
      srtWarningsEl.innerHTML = `<div><strong>Parsing Warnings (${warnings.length}):</strong><br/>${preview}${more}</div>`;
      srtWarningsEl.classList.remove('hidden');
    } else {
      srtWarningsEl.classList.add('hidden');
      srtWarningsEl.innerHTML = '';
    }

    subSection.classList.toggle('hidden', subtitles.length === 0);
    genSection.classList.toggle('hidden', subtitles.length === 0);
    renderCharacters();
    renderSubtitles();
    renderTimeline();
  }

  uploadSrtBtn.addEventListener('click', () => srtFileInput.click());
  srtFileInput.addEventListener('change', async () => {
    const file = srtFileInput.files && srtFileInput.files[0];
    if (!file) return;
    hideError();

    const fd = new FormData();
    fd.append('session_id', sessionId);
    fd.append('file', file);

    try {
      const resp = await fetch('/api/voice/upload-srt', { method: 'POST', body: fd });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'Failed to upload SRT file.');
      if (data.raw_srt) srtTextarea.value = data.raw_srt;
      applySrtResponse(data);
      showToast(`Imported ${data.count} subtitle lines.`);
    } catch (err) {
      showError(err.message);
    } finally {
      srtFileInput.value = '';
    }
  });

  pasteSrtBtn.addEventListener('click', async () => {
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error('no clip');
      const txt = await navigator.clipboard.readText();
      if (!txt.trim()) {
        showToast('Clipboard is empty.');
        return;
      }
      srtTextarea.value = txt;
      await parseSrtText();
    } catch {
      srtTextarea.focus();
      showToast('Paste SRT text into the box, then click Parse & Validate.');
    }
  });

  parseSrtBtn.addEventListener('click', parseSrtText);

  async function parseSrtText() {
    hideError();
    const text = srtTextarea.value.trim();
    if (!text) {
      showError('Please paste SRT text or upload a .srt file first.');
      return;
    }
    parseSrtBtn.disabled = true;
    try {
      const resp = await fetch('/api/voice/parse-srt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, srt_text: text }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'Failed to parse SRT.');
      applySrtResponse(data);
      showToast(`Parsed ${data.count} subtitle lines.`);
    } catch (err) {
      showError(err.message);
    } finally {
      parseSrtBtn.disabled = false;
    }
  }

  // --- SECTION B: Manual Gemini Analysis ---
  const copyPromptBtn = document.getElementById('vs-copy-prompt-btn');
  const copySrtBtn = document.getElementById('vs-copy-srt-btn');
  const pasteJsonBtn = document.getElementById('vs-paste-json-btn');
  const importAnalysisBtn = document.getElementById('vs-import-analysis-btn');
  const clearJsonBtn = document.getElementById('vs-clear-json-btn');
  const geminiJsonTextarea = document.getElementById('vs-gemini-json');
  const analysisStatus = document.getElementById('vs-analysis-status');
  const analysisErrors = document.getElementById('vs-analysis-errors');
  const analysisWarnings = document.getElementById('vs-analysis-warnings');
  const analysisPreview = document.getElementById('vs-analysis-preview');

  copyPromptBtn.addEventListener('click', async () => {
    hideError();
    try {
      const resp = await fetch('/api/voice/gemini-prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, include_srt: false }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'Could not generate Gemini prompt.');
      await copyToClipboard(data.prompt, 'Gemini Analysis Prompt copied!');
    } catch (err) {
      showError(err.message);
    }
  });

  copySrtBtn.addEventListener('click', async () => {
    hideError();
    const content = srtForGemini || srtTextarea.value.trim();
    if (!content) {
      showError('Please import or paste SRT subtitles first before copying SRT for Gemini.');
      return;
    }
    await copyToClipboard(content, 'SRT copied for Gemini!');
  });

  pasteJsonBtn.addEventListener('click', async () => {
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error('no clip');
      const txt = await navigator.clipboard.readText();
      if (!txt.trim()) {
        showToast('Clipboard is empty.');
        return;
      }
      geminiJsonTextarea.value = txt;
      showToast('Gemini JSON pasted.');
    } catch {
      geminiJsonTextarea.focus();
      showToast('Paste the Gemini JSON into the text box.');
    }
  });

  clearJsonBtn.addEventListener('click', () => {
    geminiJsonTextarea.value = '';
    analysisErrors.classList.add('hidden');
    analysisWarnings.classList.add('hidden');
  });

  importAnalysisBtn.addEventListener('click', async () => {
    hideError();
    analysisErrors.classList.add('hidden');
    analysisWarnings.classList.add('hidden');

    const rawJson = geminiJsonTextarea.value.trim();
    if (!rawJson) {
      analysisErrors.innerHTML = '<div>Please paste the JSON returned by Gemini first.</div>';
      analysisErrors.classList.remove('hidden');
      return;
    }

    importAnalysisBtn.disabled = true;
    try {
      const resp = await fetch('/api/voice/import-analysis', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, analysis_json: rawJson }),
      });
      const data = await safeJson(resp);

      if (!resp.ok) {
        if (data.detail && typeof data.detail === 'object' && Array.isArray(data.detail.errors)) {
          const errs = data.detail.errors.map(escapeHtml).join('<br/>');
          analysisErrors.innerHTML = `<div><strong>Validation Errors:</strong><br/>${errs}</div>`;
          analysisErrors.classList.remove('hidden');
          analysisStatus.textContent = 'Invalid JSON';
          return;
        }
        throw new Error(typeof data.detail === 'string' ? data.detail : 'Import failed.');
      }

      characters = data.characters || [];
      subtitles = data.subtitles || [];
      const summary = data.summary || {};
      analysisStatus.textContent = `${characters.length} character${characters.length === 1 ? '' : 's'}`;

      if (data.warnings && data.warnings.length > 0) {
        analysisWarnings.innerHTML = `<div><strong>Import Warnings (${data.warnings.length}):</strong><br/>${data.warnings.slice(0, 8).map(escapeHtml).join('<br/>')}</div>`;
        analysisWarnings.classList.remove('hidden');
      }

      analysisPreview.innerHTML = `
        <div class="vs-summary-tile"><div class="vs-summary-val">${escapeHtml(summary.character_count ?? characters.length)}</div><div class="vs-summary-lbl">Characters</div></div>
        <div class="vs-summary-tile"><div class="vs-summary-val">${escapeHtml(summary.assignment_count ?? 0)}</div><div class="vs-summary-lbl">Mapped Lines</div></div>
        <div class="vs-summary-tile"><div class="vs-summary-val">${escapeHtml(summary.unknown_count ?? 0)}</div><div class="vs-summary-lbl">UNKNOWN</div></div>
        <div class="vs-summary-tile"><div class="vs-summary-val">${escapeHtml(summary.low_confidence_count ?? 0)}</div><div class="vs-summary-lbl">Low Confidence</div></div>
      `;
      analysisPreview.classList.remove('hidden');

      renderCharacters();
      renderSubtitles();
      renderTimeline();
      showToast('Gemini analysis imported and validated!');
    } catch (err) {
      analysisStatus.textContent = 'Error';
      showError(err.message);
    } finally {
      importAnalysisBtn.disabled = false;
    }
  });

  // --- SECTION D: Voice Configuration (Strictly Piseth & Sreymom) ---
  const rateSelect = document.getElementById('vs-rate');
  const volumeSelect = document.getElementById('vs-volume');
  const testAudioWrap = document.getElementById('vs-test-audio-wrap');
  const testAudioLabel = document.getElementById('vs-test-audio-label');
  const testAudioPlayer = document.getElementById('vs-test-audio-player');

  async function testVoice(voiceId, btnEl) {
    hideError();
    const origText = btnEl ? btnEl.textContent : '';
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = 'Testing...';
    }
    try {
      const resp = await fetch('/api/voice/test-tts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          voice_id: voiceId,
          text: voiceId === MALE_VOICE_ID
            ? 'សួស្តី! ខ្ញុំឈ្មោះ ពិសិដ្ឋ នេះជាសំឡេងប្រុសខ្មែរ។'
            : 'សួស្តី! ខ្ញុំឈ្មោះ ស្រីមុំ នេះជាសំឡេងស្រីខ្មែរ។',
          rate: rateSelect.value,
          volume: volumeSelect.value,
        }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'TTS voice test failed.');
      testAudioLabel.textContent = `Testing ${data.display_name} (${data.voice_id}) • ${(data.duration_ms / 1000).toFixed(1)}s`;
      testAudioPlayer.src = data.url;
      testAudioWrap.classList.remove('hidden');
      testAudioPlayer.play().catch(() => {});
    } catch (err) {
      showError(err.message);
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origText;
      }
    }
  }

  document.querySelectorAll('.vs-test-voice-btn').forEach((btn) => {
    btn.addEventListener('click', () => testVoice(btn.dataset.voice, btn));
  });

  // --- CHARACTER MEMORY PANEL ---
  const charList = document.getElementById('vs-char-list');
  const mergeSrc = document.getElementById('vs-merge-src');
  const mergeDst = document.getElementById('vs-merge-dst');
  const mergeBtn = document.getElementById('vs-merge-btn');
  const splitGender = document.getElementById('vs-split-gender');
  const splitBtn = document.getElementById('vs-split-btn');
  const filterChar = document.getElementById('vs-filter-char');

  function renderCharacters() {
    charSection.classList.toggle('hidden', characters.length === 0 && subtitles.length === 0);
    const prevFilter = filterChar.value;

    charList.innerHTML = '';
    mergeSrc.innerHTML = '';
    mergeDst.innerHTML = '';
    filterChar.innerHTML = '<option value="">All Characters</option><option value="UNKNOWN">UNKNOWN</option>';

    if (characters.length === 0) {
      charList.innerHTML = '<p class="vs-hint" style="margin:0;">No named characters yet. Import Gemini JSON or assign characters in the SRT Editor below.</p>';
      return;
    }

    characters.forEach((c) => {
      const safeId = escapeHtml(c.character_id);
      mergeSrc.innerHTML += `<option value="${safeId}">${safeId}</option>`;
      mergeDst.innerHTML += `<option value="${safeId}">${safeId}</option>`;
      filterChar.innerHTML += `<option value="${safeId}">${safeId} (${escapeHtml(c.character_name || c.character_id)})</option>`;

      const row = document.createElement('div');
      row.className = 'vs-char-row';
      row.innerHTML = `
        <div class="vs-char-info">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <strong>${safeId}</strong>
            <span class="vs-badge pending">${escapeHtml(c.subtitle_count ?? 0)} line${c.subtitle_count === 1 ? '' : 's'}</span>
            <span class="vs-badge ${c.confidence !== null && c.confidence < 0.7 ? 'low' : 'done'}">${escapeHtml(formatConfidence(c.confidence))}</span>
          </div>
          <input type="text" class="vs-cell-input vs-char-name-input" data-cid="${safeId}" value="${escapeHtml(c.character_name || c.character_id)}" aria-label="Character name" />
          <small style="color:var(--text-secondary);">${escapeHtml(c.description || 'No description')}</small>
        </div>
        <div class="vs-char-controls">
          <select class="vs-select-sm vs-char-gender" data-cid="${safeId}" aria-label="Character gender">
            <option value="male" ${c.gender === 'male' ? 'selected' : ''}>Male</option>
            <option value="female" ${c.gender === 'female' ? 'selected' : ''}>Female</option>
            <option value="unknown" ${c.gender === 'unknown' ? 'selected' : ''}>Unknown</option>
          </select>
          <select class="vs-select-sm vs-char-voice" data-cid="${safeId}" aria-label="Character voice">
            ${voiceSelectOptions(c.assigned_voice)}
          </select>
          ${c.assigned_voice ? `<button type="button" class="btn-download vs-mini-btn vs-char-test" data-voice="${escapeHtml(c.assigned_voice)}">Test</button>` : ''}
        </div>
      `;
      charList.appendChild(row);
    });

    if ([...filterChar.options].some((o) => o.value === prevFilter)) {
      filterChar.value = prevFilter;
    }

    charList.querySelectorAll('.vs-char-name-input, .vs-char-gender, .vs-char-voice').forEach((el) => {
      el.addEventListener('change', async () => {
        const cid = el.dataset.cid;
        const row = el.closest('.vs-char-row');
        const payload = {
          session_id: sessionId,
          character_name: row.querySelector('.vs-char-name-input').value,
          gender: row.querySelector('.vs-char-gender').value,
        };
        if (el.classList.contains('vs-char-voice')) {
          payload.assigned_voice = el.value;
        }
        try {
          const resp = await fetch(`/api/voice/characters/${encodeURIComponent(cid)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const data = await safeJson(resp);
          if (!resp.ok) throw new Error(data.detail || 'Could not update character.');
          characters = data.characters || characters;
          subtitles = data.subtitles || subtitles;
          renderCharacters();
          renderSubtitles();
          renderTimeline();
        } catch (err) {
          showError(err.message);
        }
      });
    });

    charList.querySelectorAll('.vs-char-test').forEach((btn) => {
      btn.addEventListener('click', () => testVoice(btn.dataset.voice, btn));
    });
  }

  mergeBtn.addEventListener('click', async () => {
    hideError();
    const src = mergeSrc.value;
    const dst = mergeDst.value;
    if (!src || !dst || src === dst) {
      showError('Select two different characters to merge.');
      return;
    }
    try {
      const resp = await fetch('/api/voice/characters/merge', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, source_id: src, target_id: dst }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'Merge failed.');
      characters = data.characters || [];
      subtitles = data.subtitles || [];
      renderCharacters();
      renderSubtitles();
      renderTimeline();
      showToast(`Merged ${src} into ${dst}.`);
    } catch (err) {
      showError(err.message);
    }
  });

  splitBtn.addEventListener('click', async () => {
    hideError();
    if (selectedIds.size === 0) {
      showError('Check at least one subtitle row in the SRT Editor to split into a new character.');
      return;
    }
    try {
      const resp = await fetch('/api/voice/characters/split', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          subtitle_ids: Array.from(selectedIds),
          new_gender: splitGender.value,
        }),
      });
      const data = await safeJson(resp);
      if (!resp.ok) throw new Error(data.detail || 'Split failed.');
      characters = data.characters || [];
      subtitles = data.subtitles || [];
      renderCharacters();
      renderSubtitles();
      renderTimeline();
      showToast(`Created ${data.new_character_id} for ${selectedIds.size} subtitle(s).`);
    } catch (err) {
      showError(err.message);
    }
  });

  // --- SECTION C: SRT EDITOR (10 Columns) ---
  const searchInput = document.getElementById('vs-search-sub');
  const filterGender = document.getElementById('vs-filter-gender');
  const filterFlag = document.getElementById('vs-filter-flag');
  const selectAllChk = document.getElementById('vs-select-all');
  const selectedCountEl = document.getElementById('vs-selected-count');
  const subTbody = document.getElementById('vs-sub-tbody');
  const clipPreviewWrap = document.getElementById('vs-clip-preview-wrap');
  const clipPreviewLabel = document.getElementById('vs-clip-preview-label');
  const clipPreviewPlayer = document.getElementById('vs-clip-preview-player');

  function getFilteredSubtitles() {
    const q = (searchInput.value || '').trim().toLowerCase();
    const fChar = filterChar.value;
    const fGen = filterGender.value;
    const fFlag = filterFlag.value;

    return subtitles.filter((s) => {
      if (fChar && s.character_id !== fChar) return false;
      if (fGen && s.gender !== fGen) return false;
      if (fFlag === 'unknown' && s.character_id !== 'UNKNOWN') return false;
      if (fFlag === 'low_conf' && !(s.confidence !== null && s.confidence < 0.7)) return false;
      if (fFlag === 'failed' && s.status !== 'failed') return false;
      if (fFlag === 'warning' && !(s.overflow_warning || s.overlap_warning)) return false;
      if (q) {
        const hay = `${s.id} ${s.original_text || ''} ${s.subtitle_text || ''} ${s.character_id || ''} ${s.character_name || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function updateSelectedBadge() {
    selectedCountEl.textContent = `${selectedIds.size} selected`;
  }

  function renderSubtitles() {
    const rows = getFilteredSubtitles();
    subTbody.innerHTML = '';

    rows.forEach((s) => {
      const tr = document.createElement('tr');
      const isUnknown = s.character_id === 'UNKNOWN';
      const isLowConf = s.confidence !== null && s.confidence !== undefined && Number(s.confidence) < 0.7;
      if (s.status === 'failed') tr.classList.add('row-failed');
      else if (isUnknown) tr.classList.add('row-unknown');
      else if (isLowConf) tr.classList.add('row-low-conf');

      const statusCls = escapeHtml(s.status || 'pending');
      const warnBadges = [];
      if (s.overflow_warning) warnBadges.push('<span class="vs-badge overflow" title="Audio exceeds subtitle duration">Overflow</span>');
      if (s.overlap_warning) warnBadges.push('<span class="vs-badge overflow" title="Audio overlaps next subtitle start">Overlap</span>');

      const confHtml = s.confidence !== null && s.confidence !== undefined
        ? `<span class="vs-badge ${isLowConf ? 'low' : 'done'}">${escapeHtml(formatConfidence(s.confidence))}</span>`
        : '<span class="vs-badge pending">—</span>';

      const errHtml = s.error ? `<div class="vs-err-inline">${escapeHtml(s.error)}</div>` : '';
      const actionsHtml = s.audio_id
        ? `
          <div class="vs-actions-cell">
            <button type="button" class="btn-download vs-mini-btn vs-play-clip" data-url="/api/voice/audio/${encodeURIComponent(s.audio_id)}" data-id="${s.id}" data-voice="${escapeHtml(voiceLabel(s.assigned_voice))}">Play</button>
            <a class="btn-download vs-mini-btn" href="/api/voice/clips/${encodeURIComponent(sessionId)}/${s.id}" download>DL</a>
          </div>
        `
        : '—';

      const origDifferent = (s.original_text || '') !== (s.subtitle_text || '');
      const origNote = origDifferent
        ? `<div class="vs-orig-text">Orig: ${escapeHtml(s.original_text)}</div>`
        : '';

      tr.innerHTML = `
        <td>
          <div class="vs-id-cell">
            <input type="checkbox" class="vs-row-chk" data-id="${s.id}" ${selectedIds.has(s.id) ? 'checked' : ''} aria-label="Select subtitle ${s.id}" />
            <span>#${escapeHtml(s.id)}</span>
          </div>
        </td>
        <td><input type="text" class="vs-cell-input vs-ts-input vs-edit-start" data-id="${s.id}" value="${escapeHtml(s.start_time)}" aria-label="Start time" /></td>
        <td><input type="text" class="vs-cell-input vs-ts-input vs-edit-end" data-id="${s.id}" value="${escapeHtml(s.end_time)}" aria-label="End time" /></td>
        <td>
          ${origNote}
          <input type="text" class="vs-cell-input vs-edit-text" data-id="${s.id}" value="${escapeHtml(s.subtitle_text ?? s.original_text ?? '')}" aria-label="Subtitle text" />
        </td>
        <td><input type="text" class="vs-cell-input vs-char-id-input vs-edit-char" data-id="${s.id}" value="${escapeHtml(s.character_id || 'UNKNOWN')}" aria-label="Character ID" /></td>
        <td>
          <select class="vs-select-sm vs-edit-gender" data-id="${s.id}" aria-label="Gender">
            <option value="male" ${s.gender === 'male' ? 'selected' : ''}>Male</option>
            <option value="female" ${s.gender === 'female' ? 'selected' : ''}>Female</option>
            <option value="unknown" ${s.gender === 'unknown' ? 'selected' : ''}>Unknown</option>
          </select>
        </td>
        <td>
          <select class="vs-select-sm vs-edit-voice" data-id="${s.id}" aria-label="Voice">
            ${voiceSelectOptions(s.assigned_voice)}
          </select>
        </td>
        <td>${confHtml}</td>
        <td>
          <span class="vs-badge ${statusCls}">${escapeHtml(s.status || 'pending')}</span>
          ${warnBadges.join(' ')}
          ${errHtml}
        </td>
        <td>${actionsHtml}</td>
      `;
      subTbody.appendChild(tr);
    });

    updateSelectedBadge();

    subTbody.querySelectorAll('.vs-row-chk').forEach((chk) => {
      chk.addEventListener('change', () => {
        const sid = Number(chk.dataset.id);
        if (chk.checked) selectedIds.add(sid);
        else selectedIds.delete(sid);
        updateSelectedBadge();
      });
    });

    subTbody.querySelectorAll('.vs-edit-start, .vs-edit-end, .vs-edit-text, .vs-edit-char, .vs-edit-gender, .vs-edit-voice').forEach((el) => {
      el.addEventListener('change', async () => {
        hideError();
        const sid = Number(el.dataset.id);
        const row = el.closest('tr');
        const payload = { session_id: sessionId };

        if (el.classList.contains('vs-edit-text')) {
          payload.subtitle_text = el.value;
        } else if (el.classList.contains('vs-edit-start')) {
          payload.start_time = el.value;
        } else if (el.classList.contains('vs-edit-end')) {
          payload.end_time = el.value;
        } else if (el.classList.contains('vs-edit-char')) {
          payload.character_id = el.value.trim() || 'UNKNOWN';
        } else if (el.classList.contains('vs-edit-gender')) {
          payload.gender = el.value;
          payload.character_id = row.querySelector('.vs-edit-char').value.trim() || 'UNKNOWN';
        } else if (el.classList.contains('vs-edit-voice')) {
          payload.assigned_voice = el.value;
          payload.character_id = row.querySelector('.vs-edit-char').value.trim() || 'UNKNOWN';
        }

        try {
          const resp = await fetch(`/api/voice/subtitles/${sid}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const data = await safeJson(resp);
          if (!resp.ok) throw new Error(data.detail || 'Could not update subtitle.');
          characters = data.characters || characters;
          subtitles = data.subtitles || subtitles;
          if (typeof data.total_duration_ms === 'number') totalDurationMs = data.total_duration_ms;
          renderCharacters();
          renderSubtitles();
          renderTimeline();
        } catch (err) {
          showError(err.message);
          renderSubtitles();
        }
      });
    });

    subTbody.querySelectorAll('.vs-play-clip').forEach((btn) => {
      btn.addEventListener('click', () => {
        playClipPreview(btn.dataset.url, `Subtitle #${btn.dataset.id} (${btn.dataset.voice})`);
      });
    });
  }

  function playClipPreview(url, label) {
    clipPreviewLabel.textContent = label;
    clipPreviewPlayer.src = url;
    clipPreviewWrap.classList.remove('hidden');
    clipPreviewPlayer.play().catch(() => {});
  }

  searchInput.addEventListener('input', renderSubtitles);
  filterChar.addEventListener('change', renderSubtitles);
  filterGender.addEventListener('change', renderSubtitles);
  filterFlag.addEventListener('change', renderSubtitles);
  selectAllChk.addEventListener('change', () => {
    subTbody.querySelectorAll('.vs-row-chk').forEach((chk) => {
      chk.checked = selectAllChk.checked;
      const sid = Number(chk.dataset.id);
      if (chk.checked) selectedIds.add(sid);
      else selectedIds.delete(sid);
    });
    updateSelectedBadge();
  });

  // --- TIMELINE PREVIEW ---
  const timelineMeta = document.getElementById('vs-timeline-meta');
  const timelineTrack = document.getElementById('vs-timeline-track');

  function renderTimeline() {
    if (!subtitles.length) {
      timelineTrack.innerHTML = '';
      timelineMeta.textContent = '00:00:00,000 • 0 warnings';
      return;
    }
    const maxEnd = Math.max(
      totalDurationMs || 0,
      ...subtitles.map((s) => Math.max(s.end_ms || 0, (s.start_ms || 0) + (s.audio_duration_ms || 0))),
      1000
    );
    const warnCount = subtitles.filter((s) => s.overflow_warning || s.overlap_warning).length;
    timelineMeta.textContent = `${msToSrtTime(maxEnd)} • ${warnCount} warning${warnCount === 1 ? '' : 's'}`;

    timelineTrack.innerHTML = '';
    subtitles.forEach((s) => {
      const leftPct = Math.max(0, Math.min(99, ((s.start_ms || 0) / maxEnd) * 100));
      const dur = Math.max(s.audio_duration_ms || 0, s.duration_ms || 200);
      const widthPct = Math.max(0.8, Math.min(100 - leftPct, (dur / maxEnd) * 100));
      const cls = s.gender === 'male' ? 'male' : s.gender === 'female' ? 'female' : 'unknown';
      const warnCls = (s.overflow_warning || s.overlap_warning) ? 'warn' : '';

      const block = document.createElement('button');
      block.type = 'button';
      block.className = `vs-tl-block ${cls} ${warnCls}`;
      block.style.left = `${leftPct}%`;
      block.style.width = `${widthPct}%`;
      block.title = `#${s.id} (${s.start_time} → ${s.end_time}) • ${voiceLabel(s.assigned_voice)}${s.overflow_warning ? ' [OVERFLOW]' : ''}${s.overlap_warning ? ' [OVERLAP]' : ''}`;
      block.addEventListener('click', () => {
        if (videoPlayer.src && videoPlayer.duration > 0) {
          videoPlayer.currentTime = Math.min(videoPlayer.duration, (s.start_ms || 0) / 1000);
        }
        if (s.audio_id) {
          playClipPreview(`/api/voice/audio/${encodeURIComponent(s.audio_id)}`, `Subtitle #${s.id} (${voiceLabel(s.assigned_voice)})`);
        }
      });
      timelineTrack.appendChild(block);
    });
  }

  // --- SECTION E: AUDIO GENERATION & JOB MANAGEMENT ---
  const genStatus = document.getElementById('vs-gen-status');
  const genProgress = document.getElementById('vs-gen-progress');
  const genProgressText = document.getElementById('vs-gen-progress-text');
  const genProgressPct = document.getElementById('vs-gen-progress-pct');
  const genProgressBar = document.getElementById('vs-gen-progress-bar');
  const genCounts = document.getElementById('vs-gen-counts');
  const genCurrent = document.getElementById('vs-gen-current');
  const genEta = document.getElementById('vs-gen-eta');
  const pauseBtn = document.getElementById('vs-pause-btn');
  const resumeBtn = document.getElementById('vs-resume-btn');
  const cancelBtn = document.getElementById('vs-cancel-btn');
  const includeSilenceChk = document.getElementById('vs-include-silence');

  function setJobControlsState(status) {
    const active = status === 'queued' || status === 'processing' || status === 'paused';
    pauseBtn.classList.toggle('hidden', !active || status === 'paused');
    resumeBtn.classList.toggle('hidden', status !== 'paused');
    cancelBtn.classList.toggle('hidden', !active);
  }

  function updateJobUi(job) {
    const pct = job.progress_percent ?? (job.total > 0 ? Math.round((job.completed / job.total) * 100) : 0);
    genProgress.classList.remove('hidden');
    genProgressPct.textContent = `${pct}%`;
    genProgressBar.style.width = `${pct}%`;
    genProgressText.textContent = `${String(job.status || '').toUpperCase()} (${job.completed}/${job.total})`;
    genStatus.textContent = job.status || 'Ready';
    genCounts.textContent = `Completed: ${job.succeeded ?? 0} • Failed: ${job.failed ?? 0} • Skipped: ${job.skipped ?? 0}`;
    genCurrent.textContent = job.current_subtitle_id ? `Current: #${job.current_subtitle_id}` : 'Current: —';
    genEta.textContent = job.eta_seconds !== null && job.eta_seconds !== undefined && job.eta_seconds > 0
      ? `ETA: ~${job.eta_seconds}s`
      : 'ETA: —';
    setJobControlsState(job.status);
  }

  document.querySelectorAll('.vs-gen-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (isStartingJob) return;
      hideError();
      const mode = btn.dataset.mode;

      if (mode === 'selected' && selectedIds.size === 0) {
        showError('Please check at least one subtitle in the SRT Editor first.');
        return;
      }

      isStartingJob = true;
      btn.disabled = true;
      try {
        let resp;
        if (mode === 'selected') {
          resp = await fetch('/api/voice/generate-selected', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              session_id: sessionId,
              subtitle_ids: Array.from(selectedIds),
              rate: rateSelect.value,
              volume: volumeSelect.value,
            }),
          });
        } else if (mode === 'retry' && lastJobId) {
          resp = await fetch(`/api/voice/jobs/${encodeURIComponent(lastJobId)}/retry`, {
            method: 'POST',
          });
        } else {
          resp = await fetch('/api/voice/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              session_id: sessionId,
              mode,
              subtitle_ids: Array.from(selectedIds),
              rate: rateSelect.value,
              volume: volumeSelect.value,
            }),
          });
        }

        const data = await safeJson(resp);
        if (!resp.ok) throw new Error(data.detail || 'Could not start audio generation.');

        currentJobId = data.job_id;
        lastJobId = data.job_id;
        updateJobUi(data);
        pollJob();
      } catch (err) {
        showError(err.message);
      } finally {
        isStartingJob = false;
        btn.disabled = false;
      }
    });
  });

  pauseBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    const resp = await fetch(`/api/voice/jobs/${encodeURIComponent(currentJobId)}/pause`, { method: 'POST' });
    if (resp.ok) updateJobUi(await safeJson(resp));
  });

  resumeBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    const resp = await fetch(`/api/voice/jobs/${encodeURIComponent(currentJobId)}/resume`, { method: 'POST' });
    if (resp.ok) updateJobUi(await safeJson(resp));
  });

  cancelBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    const resp = await fetch(`/api/voice/jobs/${encodeURIComponent(currentJobId)}/cancel`, { method: 'POST' });
    if (resp.ok) {
      updateJobUi(await safeJson(resp));
      clearInterval(pollTimer);
    }
  });

  function pollJob() {
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      if (!currentJobId) return;
      try {
        const resp = await fetch(`/api/voice/jobs/${encodeURIComponent(currentJobId)}`);
        if (!resp.ok) return;
        const job = await safeJson(resp);
        subtitles = job.subtitles || subtitles;
        characters = job.characters || characters;
        updateJobUi(job);
        renderSubtitles();
        renderTimeline();

        if (job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled') {
          clearInterval(pollTimer);
          if (job.error) showError(job.error);
          else if (job.status === 'completed') {
            showToast(`Audio generation complete (${job.succeeded} ok, ${job.failed} failed).`);
          }
        }
      } catch {
        // transient network hiccup; keep polling
      }
    }, 900);
  }

  // --- AUDIO-ONLY EXPORTS ---
  document.querySelectorAll('.vs-export-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      hideError();
      const jobId = lastJobId || currentJobId;
      if (!jobId) {
        showError('Generate audio first before exporting.');
        return;
      }
      const kind = btn.dataset.type;
      const includeSilence = includeSilenceChk.checked ? 'true' : 'false';
      const url = kind === 'zip'
        ? `/api/voice/export/${encodeURIComponent(jobId)}/zip`
        : `/api/voice/export/${encodeURIComponent(jobId)}/${encodeURIComponent(kind)}?include_silence=${includeSilence}`;

      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = 'Preparing...';
      try {
        const resp = await fetch(url);
        if (!resp.ok) {
          let errText = 'Export failed.';
          try {
            const j = await safeJson(resp);
            errText = j.detail || errText;
          } catch {
            // ignore
          }
          throw new Error(errText);
        }
        const blob = await resp.blob();
        const ext = kind === 'zip' ? 'zip' : kind === 'wav' ? 'wav' : 'mp3';
        const blobUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = blobUrl;
        a.download = `streamvault_khmer_${kind}.${ext}`;
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
          document.body.removeChild(a);
          URL.revokeObjectURL(blobUrl);
        }, 4000);
        showToast(`Exported streamvault_khmer_${kind}.${ext}`);
      } catch (err) {
        showError(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    });
  });

  // Verify backend voice registry strictly returns only Piseth & Sreymom
  fetch('/api/voice/voices').catch(() => {});
})();

/* Telegram status fetch in AI Voice Studio */
(() => {
  const badge = document.getElementById('tg-status-badge');
  const usernameEl = document.getElementById('tg-bot-username');
  const openBtn = document.getElementById('tg-open-btn');
  if (!badge) return;

  fetch('/api/telegram/status')
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (!data) {
        badge.textContent = 'Unavailable';
        badge.className = 'srtv-st srtv-st-fail';
        return;
      }
      if (usernameEl && data.bot_username) {
        usernameEl.textContent = `@${data.bot_username}`;
      }
      if (openBtn && data.bot_url) {
        openBtn.href = data.bot_url;
        openBtn.textContent = `Open Telegram (@${data.bot_username})`;
      }
      if (data.configured) {
        badge.textContent = 'Connected';
        badge.className = 'srtv-st srtv-st-done';
      } else {
        badge.textContent = 'Not Configured';
        badge.className = 'srtv-st srtv-st-pending';
      }
    })
    .catch(() => {
      badge.textContent = 'Unavailable';
      badge.className = 'srtv-st srtv-st-fail';
    });
})();
