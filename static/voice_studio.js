(() => {
  'use strict';

  const sessionId = 'vs_' + Math.random().toString(36).slice(2, 12);
  let subtitles = [];
  let characters = [];
  let voices = [];
  let currentJobId = null;
  let pollTimer = null;

  // Tab switching
  const tabBtns = document.querySelectorAll('.module-tab');
  const tabDownloader = document.getElementById('tab-downloader');
  const tabVoice = document.getElementById('tab-voice-studio');

  tabBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.tab;
      tabBtns.forEach((b) => {
        const active = b.dataset.tab === target;
        b.classList.toggle('active', active);
        b.setAttribute('aria-selected', String(active));
      });
      tabDownloader.classList.toggle('hidden', target !== 'downloader');
      tabVoice.classList.toggle('hidden', target !== 'voice-studio');
    });
  });

  // Elements
  const videoFileInput = document.getElementById('vs-video-file');
  const uploadBtn = document.getElementById('vs-upload-btn');
  const removeVideoBtn = document.getElementById('vs-remove-video-btn');
  const videoMeta = document.getElementById('vs-video-meta');
  const videoNameEl = document.getElementById('vs-video-name');
  const videoSizeEl = document.getElementById('vs-video-size');
  const uploadProgress = document.getElementById('vs-upload-progress');
  const uploadPct = document.getElementById('vs-upload-pct');
  const uploadBar = document.getElementById('vs-upload-bar');
  const geminiStatus = document.getElementById('vs-gemini-status');

  const srtTextarea = document.getElementById('vs-srt-text');
  const srtFileInput = document.getElementById('vs-srt-file');
  const uploadSrtBtn = document.getElementById('vs-upload-srt-btn');
  const pasteSrtBtn = document.getElementById('vs-paste-srt-btn');
  const validateSrtBtn = document.getElementById('vs-validate-srt-btn');
  const srtCount = document.getElementById('vs-srt-count');
  const srtWarnings = document.getElementById('vs-srt-warnings');

  const defaultMaleSelect = document.getElementById('vs-default-male');
  const rateSelect = document.getElementById('vs-rate');
  const volumeSelect = document.getElementById('vs-volume');
  const analyzeBtn = document.getElementById('vs-analyze-btn');
  const analysisStatus = document.getElementById('vs-analysis-status');
  const errorBanner = document.getElementById('vs-error-banner');
  const errorMsg = document.getElementById('vs-error-msg');

  const charSection = document.getElementById('vs-char-section');
  const charList = document.getElementById('vs-char-list');
  const mergeSrc = document.getElementById('vs-merge-src');
  const mergeDst = document.getElementById('vs-merge-dst');
  const mergeBtn = document.getElementById('vs-merge-btn');

  const subSection = document.getElementById('vs-sub-section');
  const subTbody = document.getElementById('vs-sub-tbody');
  const filterChar = document.getElementById('vs-filter-char');
  const filterGender = document.getElementById('vs-filter-gender');
  const selectAllChk = document.getElementById('vs-select-all');

  const genSection = document.getElementById('vs-gen-section');
  const genStatus = document.getElementById('vs-gen-status');
  const genProgress = document.getElementById('vs-gen-progress');
  const genProgressText = document.getElementById('vs-gen-progress-text');
  const genProgressPct = document.getElementById('vs-gen-progress-pct');
  const genProgressBar = document.getElementById('vs-gen-progress-bar');
  const pauseBtn = document.getElementById('vs-pause-btn');
  const resumeBtn = document.getElementById('vs-resume-btn');
  const exportSection = document.getElementById('vs-export-section');

  function showError(msg) {
    errorMsg.textContent = msg;
    errorBanner.classList.remove('hidden');
  }

  function hideError() {
    errorBanner.classList.add('hidden');
  }

  async function loadVoices() {
    try {
      const resp = await fetch('/api/voice/voices');
      const data = await resp.json();
      voices = data.voices || [];
    } catch {
      voices = [];
    }
  }

  function voiceOptionsHtml(selected) {
    return voices
      .map((v) => {
        const label = v.available ? v.display_name : `${v.display_name} (Unavailable)`;
        return `<option value="${v.voice_id}" ${v.voice_id === selected ? 'selected' : ''}>${label}</option>`;
      })
      .join('');
  }

  // Video Upload
  uploadBtn.addEventListener('click', () => videoFileInput.click());
  videoFileInput.addEventListener('change', () => {
    const file = videoFileInput.files[0];
    if (!file) return;
    hideError();
    uploadProgress.classList.remove('hidden');
    uploadPct.textContent = '0%';
    uploadBar.style.width = '0%';

    const formData = new FormData();
    formData.append('session_id', sessionId);
    formData.append('file', file);

    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/voice/upload');
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        uploadPct.textContent = `${pct}%`;
        uploadBar.style.width = `${pct}%`;
      }
    };
    xhr.onload = () => {
      uploadProgress.classList.add('hidden');
      if (xhr.status >= 200 && xhr.status < 300) {
        const res = JSON.parse(xhr.responseText);
        videoNameEl.textContent = res.video_name;
        videoSizeEl.textContent = `${(res.video_size / (1024 * 1024)).toFixed(1)} MB`;
        videoMeta.classList.remove('hidden');
        removeVideoBtn.classList.remove('hidden');
        geminiStatus.textContent = res.gemini_configured ? 'Gemini Ready' : 'GEMINI_API_KEY Missing';
      } else {
        try {
          const err = JSON.parse(xhr.responseText);
          showError(err.detail || 'Upload failed.');
        } catch {
          showError('Upload failed.');
        }
      }
    };
    xhr.onerror = () => {
      uploadProgress.classList.add('hidden');
      showError('Network error during video upload.');
    };
    xhr.send(formData);
  });

  removeVideoBtn.addEventListener('click', async () => {
    await fetch(`/api/voice/video/${sessionId}`, { method: 'DELETE' });
    videoFileInput.value = '';
    videoMeta.classList.add('hidden');
    removeVideoBtn.classList.add('hidden');
  });

  // SRT Input
  uploadSrtBtn.addEventListener('click', () => srtFileInput.click());
  srtFileInput.addEventListener('change', async () => {
    const file = srtFileInput.files[0];
    if (!file) return;
    srtTextarea.value = await file.text();
    await parseSrt();
  });

  pasteSrtBtn.addEventListener('click', async () => {
    try {
      srtTextarea.value = await navigator.clipboard.readText();
      await parseSrt();
    } catch {
      srtTextarea.focus();
    }
  });

  validateSrtBtn.addEventListener('click', parseSrt);

  async function parseSrt() {
    hideError();
    const text = srtTextarea.value.trim();
    if (!text) {
      showError('Please paste or upload an SRT subtitle file.');
      return;
    }
    const resp = await fetch('/api/voice/srt/parse', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, srt_text: text }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      showError(data.detail || 'Failed to parse SRT.');
      return;
    }
    subtitles = data.subtitles || [];
    srtCount.textContent = `${subtitles.length} lines`;
    if (data.warnings && data.warnings.length > 0) {
      srtWarnings.textContent = data.warnings.slice(0, 3).join(' | ');
      srtWarnings.classList.remove('hidden');
    } else {
      srtWarnings.classList.add('hidden');
    }
    renderSubtitles();
    subSection.classList.remove('hidden');
    genSection.classList.remove('hidden');
    exportSection.classList.remove('hidden');
  }

  // Gemini Analysis
  analyzeBtn.addEventListener('click', async () => {
    hideError();
    analyzeBtn.disabled = true;
    analysisStatus.textContent = 'Analyzing with Gemini...';
    try {
      const resp = await fetch('/api/voice/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          default_male_voice: defaultMaleSelect.value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || 'Analysis failed.');
      characters = data.characters || [];
      subtitles = data.subtitles || [];
      analysisStatus.textContent = `${characters.length} Characters`;
      renderCharacters();
      renderSubtitles();
    } catch (err) {
      analysisStatus.textContent = 'Error';
      showError(err.message);
    } finally {
      analyzeBtn.disabled = false;
    }
  });

  function renderCharacters() {
    charSection.classList.toggle('hidden', characters.length === 0);
    charList.innerHTML = '';
    mergeSrc.innerHTML = '';
    mergeDst.innerHTML = '';
    filterChar.innerHTML = '<option value="">All Characters</option><option value="UNKNOWN">UNKNOWN</option>';

    characters.forEach((c) => {
      mergeSrc.innerHTML += `<option value="${c.character_id}">${c.character_id}</option>`;
      mergeDst.innerHTML += `<option value="${c.character_id}">${c.character_id}</option>`;
      filterChar.innerHTML += `<option value="${c.character_id}">${c.character_id}</option>`;

      const row = document.createElement('div');
      row.className = 'vs-char-row';
      row.innerHTML = `
        <div class="vs-char-info">
          <strong>${c.character_id} <span class="vs-badge pending">${c.confidence}</span></strong>
          <small style="color: var(--text-secondary);">${c.description || 'No description'}</small>
        </div>
        <div class="vs-char-controls">
          <select class="vs-select-sm vs-char-gender" data-cid="${c.character_id}">
            <option value="male" ${c.gender === 'male' ? 'selected' : ''}>Male</option>
            <option value="female" ${c.gender === 'female' ? 'selected' : ''}>Female</option>
            <option value="unknown" ${c.gender === 'unknown' ? 'selected' : ''}>Unknown</option>
          </select>
          <select class="vs-select-sm vs-char-voice" data-cid="${c.character_id}">
            ${voiceOptionsHtml(c.assigned_voice)}
          </select>
          <button type="button" class="btn-download vs-preview-voice" data-voice="${c.assigned_voice}">Preview</button>
        </div>
      `;
      charList.appendChild(row);
    });

    charList.querySelectorAll('.vs-char-gender, .vs-char-voice').forEach((el) => {
      el.addEventListener('change', async () => {
        const cid = el.dataset.cid;
        const genderEl = charList.querySelector(`.vs-char-gender[data-cid="${cid}"]`);
        const voiceEl = charList.querySelector(`.vs-char-voice[data-cid="${cid}"]`);
        const resp = await fetch(`/api/voice/characters/${cid}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            session_id: sessionId,
            gender: genderEl.value,
            assigned_voice: voiceEl.value,
          }),
        });
        const data = await resp.json();
        if (resp.ok) {
          characters = data.characters;
          subtitles = data.subtitles;
          renderCharacters();
          renderSubtitles();
        }
      });
    });

    charList.querySelectorAll('.vs-preview-voice').forEach((btn) => {
      btn.addEventListener('click', () => previewVoice(btn.dataset.voice));
    });
  }

  mergeBtn.addEventListener('click', async () => {
    const src = mergeSrc.value;
    const dst = mergeDst.value;
    if (!src || !dst || src === dst) return;
    const resp = await fetch('/api/voice/characters/merge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, source_id: src, target_id: dst }),
    });
    const data = await resp.json();
    if (resp.ok) {
      characters = data.characters;
      subtitles = data.subtitles;
      renderCharacters();
      renderSubtitles();
    }
  });

  async function previewVoice(voiceId, text = 'សួស្តី! នេះជាការសាកល្បងសំឡេងខ្មែរ។') {
    hideError();
    const resp = await fetch('/api/voice/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        voice_id: voiceId,
        text,
        rate: rateSelect.value,
        volume: volumeSelect.value,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      showError(data.detail || 'Voice preview failed.');
      return;
    }
    const audio = new Audio(data.url);
    audio.play();
  }

  function renderSubtitles() {
    const fChar = filterChar.value;
    const fGen = filterGender.value;
    subTbody.innerHTML = '';

    subtitles
      .filter((s) => (!fChar || s.character_id === fChar) && (!fGen || s.gender === fGen))
      .forEach((s) => {
        const tr = document.createElement('tr');
        const statusCls = s.status === 'done' ? 'done' : s.status === 'failed' ? 'failed' : 'pending';
        const overflowBadge = s.overflow_warning ? '<span class="vs-badge overflow">Overflow</span>' : '';
        tr.innerHTML = `
          <td><input type="checkbox" class="vs-row-chk" data-id="${s.id}" /></td>
          <td>${s.id}</td>
          <td>${s.start_time}</td>
          <td>${s.end_time}</td>
          <td>${s.original_text}</td>
          <td><input type="text" class="vs-cell-input vs-edit-khmer" data-id="${s.id}" value="${(s.khmer_text || '').replace(/"/g, '&quot;')}" /></td>
          <td><input type="text" class="vs-cell-input vs-edit-char" style="min-width:90px" data-id="${s.id}" value="${s.character_id}" /></td>
          <td>
            <select class="vs-select-sm vs-edit-gender" data-id="${s.id}">
              <option value="male" ${s.gender === 'male' ? 'selected' : ''}>Male</option>
              <option value="female" ${s.gender === 'female' ? 'selected' : ''}>Female</option>
              <option value="unknown" ${s.gender === 'unknown' ? 'selected' : ''}>Unknown</option>
            </select>
          </td>
          <td>
            <select class="vs-select-sm vs-edit-voice" data-id="${s.id}">
              ${voiceOptionsHtml(s.assigned_voice)}
            </select>
          </td>
          <td><span class="vs-badge ${statusCls}">${s.status}</span> ${overflowBadge}</td>
          <td>${s.audio_id ? `<button type="button" class="btn-download vs-play-clip" data-url="/api/voice/audio/${s.audio_id}">Play</button>` : '—'}</td>
        `;
        subTbody.appendChild(tr);
      });

    subTbody.querySelectorAll('.vs-edit-khmer, .vs-edit-char, .vs-edit-gender, .vs-edit-voice').forEach((el) => {
      el.addEventListener('change', async () => {
        const sid = Number(el.dataset.id);
        const row = el.closest('tr');
        await fetch('/api/voice/subtitles/update', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            session_id: sessionId,
            subtitle_id: sid,
            khmer_text: row.querySelector('.vs-edit-khmer').value,
            character_id: row.querySelector('.vs-edit-char').value,
            gender: row.querySelector('.vs-edit-gender').value,
            assigned_voice: row.querySelector('.vs-edit-voice').value,
          }),
        });
      });
    });

    subTbody.querySelectorAll('.vs-play-clip').forEach((btn) => {
      btn.addEventListener('click', () => new Audio(btn.dataset.url).play());
    });
  }

  filterChar.addEventListener('change', renderSubtitles);
  filterGender.addEventListener('change', renderSubtitles);
  selectAllChk.addEventListener('change', () => {
    subTbody.querySelectorAll('.vs-row-chk').forEach((c) => (c.checked = selectAllChk.checked));
  });

  // Generation
  document.querySelectorAll('.vs-gen-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      hideError();
      const mode = btn.dataset.mode;
      const selectedIds = Array.from(subTbody.querySelectorAll('.vs-row-chk:checked')).map((c) => Number(c.dataset.id));
      const resp = await fetch('/api/voice/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          mode,
          subtitle_ids: selectedIds,
          rate: rateSelect.value,
          volume: volumeSelect.value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showError(data.detail || 'Could not start generation.');
        return;
      }
      currentJobId = data.job_id;
      genProgress.classList.remove('hidden');
      pauseBtn.classList.remove('hidden');
      resumeBtn.classList.add('hidden');
      pollJob();
    });
  });

  pauseBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    await fetch(`/api/voice/jobs/${currentJobId}/pause`, { method: 'POST' });
    pauseBtn.classList.add('hidden');
    resumeBtn.classList.remove('hidden');
  });

  resumeBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    await fetch(`/api/voice/jobs/${currentJobId}/resume`, { method: 'POST' });
    resumeBtn.classList.add('hidden');
    pauseBtn.classList.remove('hidden');
  });

  function pollJob() {
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      if (!currentJobId) return;
      const resp = await fetch(`/api/voice/jobs/${currentJobId}`);
      if (!resp.ok) return;
      const job = await resp.json();
      subtitles = job.subtitles || subtitles;
      const pct = job.total > 0 ? Math.round((job.completed / job.total) * 100) : 0;
      genProgressPct.textContent = `${pct}%`;
      genProgressBar.style.width = `${pct}%`;
      genProgressText.textContent = `${job.status.toUpperCase()} (${job.completed}/${job.total})`;
      genStatus.textContent = job.status;
      renderSubtitles();

      if (job.status === 'completed' || job.status === 'cancelled') {
        clearInterval(pollTimer);
        pauseBtn.classList.add('hidden');
        resumeBtn.classList.add('hidden');
      }
    }, 800);
  }

  // Export
  document.querySelectorAll('.vs-export-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      hideError();
      const resp = await fetch('/api/voice/export', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, export_type: btn.dataset.type }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showError(data.detail || 'Export failed.');
        return;
      }
      const a = document.createElement('a');
      a.href = data.download_url;
      a.download = data.filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    });
  });

  loadVoices();
})();
