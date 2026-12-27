(() => {
  'use strict';

  const MALE_VOICE = 'km-KH-PisethNeural';
  const FEMALE_VOICE = 'km-KH-SreymomNeural';

  const rawInput = document.getElementById('srtv-raw-input');
  const fileInput = document.getElementById('srtv-file-input');
  const exampleBtn = document.getElementById('srtv-example-btn');
  const clearBtn = document.getElementById('srtv-clear-btn');
  const parseBtn = document.getElementById('srtv-parse-btn');
  const parseStatus = document.getElementById('srtv-parse-status');

  const defaultVoiceSelect = document.getElementById('srtv-default-voice');
  const characterListEl = document.getElementById('srtv-character-list');

  const subCountEl = document.getElementById('srtv-sub-count');
  const checkAllBox = document.getElementById('srtv-check-all');
  const selectAllBtn = document.getElementById('srtv-select-all-btn');
  const deselectAllBtn = document.getElementById('srtv-deselect-all-btn');
  const addRowBtn = document.getElementById('srtv-add-row-btn');
  const tableBody = document.getElementById('srtv-table-body');

  const genAllBtn = document.getElementById('srtv-gen-all-btn');
  const genSelectedBtn = document.getElementById('srtv-gen-selected-btn');
  const regenFailedBtn = document.getElementById('srtv-regen-failed-btn');
  const stopBtn = document.getElementById('srtv-stop-btn');
  const genStatusText = document.getElementById('srtv-gen-status-text');
  const progressBar = document.getElementById('srtv-progress-bar');
  const progressPct = document.getElementById('srtv-progress-pct');

  const dlCombinedBtn = document.getElementById('srtv-dl-combined-btn');
  const dlZipBtn = document.getElementById('srtv-dl-zip-btn');
  const dlSrtBtn = document.getElementById('srtv-dl-srt-btn');
  const combinedPlayerWrap = document.getElementById('srtv-combined-player-wrap');
  const combinedAudio = document.getElementById('srtv-combined-audio');

  let subtitles = [];
  let speakerMap = {};
  let currentJobId = null;
  let pollTimer = null;
  let nextRowId = 1;

  const EXAMPLE_SRT = `1
00:00:01,000 --> 00:00:04,200
Piseth: សួស្តី! ថ្ងៃនេះយើងនឹងសាកល្បងបង្កើតសំឡេងពីអក្សរ SRT។

2
00:00:04,600 --> 00:00:07,800
Sreymom: ចាស! សំឡេងបុរស និងសំឡេងស្រីអាចប្តូរគ្នាបានយ៉ាងរលូន។

3
00:00:08,200 --> 00:00:11,500
Piseth: Hello! Mixed English and 中文 also work seamlessly.`;

  function showToast(msg) {
    const toastEl = document.getElementById('toast');
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.remove('hidden');
    setTimeout(() => toastEl.classList.add('hidden'), 2800);
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderCharacterList() {
    const speakers = Object.keys(speakerMap);
    if (!speakers.length) {
      characterListEl.innerHTML =
        '<span class="srtv-muted">Parse an SRT with speaker labels (e.g. "Piseth:", "Sreymom:") to manage recurring characters.</span>';
      return;
    }
    characterListEl.innerHTML = speakers
      .map((spk) => {
        const v = speakerMap[spk];
        return `
          <div class="srtv-char-chip">
            <span class="srtv-char-name">${escapeHtml(spk)}</span>
            <select class="srtv-select srtv-char-select" data-speaker="${escapeHtml(spk)}">
              <option value="${MALE_VOICE}" ${v === MALE_VOICE ? 'selected' : ''}>Piseth (Male)</option>
              <option value="${FEMALE_VOICE}" ${v === FEMALE_VOICE ? 'selected' : ''}>Sreymom (Female)</option>
            </select>
          </div>
        `;
      })
      .join('');

    characterListEl.querySelectorAll('.srtv-char-select').forEach((sel) => {
      sel.addEventListener('change', (e) => {
        const spk = e.target.getAttribute('data-speaker');
        const newVoice = e.target.value;
        speakerMap[spk] = newVoice;
        subtitles.forEach((sub) => {
          if (sub.speaker === spk) {
            sub.voice = newVoice;
          }
        });
        renderTable();
      });
    });
  }

  function statusBadge(status, error) {
    const map = {
      pending: '<span class="srtv-st srtv-st-pending">Pending</span>',
      queued: '<span class="srtv-st srtv-st-queued">Queued</span>',
      generating: '<span class="srtv-st srtv-st-gen">Generating...</span>',
      done: '<span class="srtv-st srtv-st-done">Done</span>',
      failed: `<span class="srtv-st srtv-st-fail" title="${escapeHtml(error || 'Failed')}">Failed</span>`,
    };
    return map[status] || map.pending;
  }

  function renderTable() {
    subCountEl.textContent = String(subtitles.length);
    dlSrtBtn.disabled = subtitles.length === 0;

    if (!subtitles.length) {
      tableBody.innerHTML =
        '<tr><td colspan="8" class="srtv-empty-cell">No subtitles parsed yet. Paste SRT above and click "Parse SRT".</td></tr>';
      return;
    }

    tableBody.innerHTML = subtitles
      .map((sub, idx) => {
        const dlBtn =
          sub.has_audio && currentJobId
            ? `<a class="srtv-icon-btn" href="/api/srt-voice/download/individual/${currentJobId}/${sub.id}" download title="Download MP3">MP3</a>`
            : '';
        return `
          <tr data-id="${sub.id}">
            <td class="col-check">
              <input type="checkbox" class="srtv-row-check" ${sub.selected ? 'checked' : ''} />
            </td>
            <td class="col-no">${idx + 1}</td>
            <td class="col-time">
              <input type="text" class="srtv-input srtv-start" value="${escapeHtml(sub.start_time)}" />
            </td>
            <td class="col-time">
              <input type="text" class="srtv-input srtv-end" value="${escapeHtml(sub.end_time)}" />
            </td>
            <td class="col-text">
              <textarea class="srtv-input srtv-text-edit" rows="2">${escapeHtml(sub.text)}</textarea>
            </td>
            <td class="col-voice">
              <select class="srtv-select srtv-voice-select">
                <option value="${MALE_VOICE}" ${sub.voice === MALE_VOICE ? 'selected' : ''}>Male (Piseth)</option>
                <option value="${FEMALE_VOICE}" ${sub.voice === FEMALE_VOICE ? 'selected' : ''}>Female (Sreymom)</option>
              </select>
            </td>
            <td class="col-status">${statusBadge(sub.status, sub.error)}</td>
            <td class="col-actions">
              <div class="srtv-row-actions">
                ${dlBtn}
                <button type="button" class="srtv-icon-btn srtv-del-btn" title="Delete row">&times;</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join('');

    // Bind row events
    tableBody.querySelectorAll('tr[data-id]').forEach((tr) => {
      const id = tr.getAttribute('data-id');
      const sub = subtitles.find((s) => String(s.id) === String(id));
      if (!sub) return;

      tr.querySelector('.srtv-row-check').addEventListener('change', (e) => {
        sub.selected = e.target.checked;
      });
      tr.querySelector('.srtv-start').addEventListener('change', (e) => {
        sub.start_time = e.target.value.trim();
      });
      tr.querySelector('.srtv-end').addEventListener('change', (e) => {
        sub.end_time = e.target.value.trim();
      });
      tr.querySelector('.srtv-text-edit').addEventListener('input', (e) => {
        sub.text = e.target.value;
        sub.spoken_text = e.target.value;
      });
      tr.querySelector('.srtv-voice-select').addEventListener('change', (e) => {
        sub.voice = e.target.value;
      });
      tr.querySelector('.srtv-del-btn').addEventListener('click', () => {
        subtitles = subtitles.filter((s) => String(s.id) !== String(id));
        renderTable();
      });
    });
  }

  fileInput.addEventListener('change', (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      rawInput.value = String(reader.result || '');
      showToast(`Loaded ${file.name}`);
    };
    reader.readAsText(file, 'utf-8');
    fileInput.value = '';
  });

  exampleBtn.addEventListener('click', () => {
    rawInput.value = EXAMPLE_SRT;
    parseBtn.click();
  });

  clearBtn.addEventListener('click', () => {
    rawInput.value = '';
    subtitles = [];
    speakerMap = {};
    currentJobId = null;
    parseStatus.textContent = '';
    dlCombinedBtn.disabled = true;
    dlZipBtn.disabled = true;
    combinedPlayerWrap.classList.add('hidden');
    progressBar.style.width = '0%';
    progressPct.textContent = '0%';
    genStatusText.textContent = 'Ready';
    renderCharacterList();
    renderTable();
  });

  parseBtn.addEventListener('click', async () => {
    const text = rawInput.value.trim();
    if (!text) {
      showToast('Please paste or upload an SRT file first.');
      return;
    }
    parseBtn.disabled = true;
    parseStatus.textContent = 'Parsing...';
    try {
      const res = await fetch('/api/srt-voice/parse', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          srt_text: text,
          default_voice: defaultVoiceSelect.value,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Failed to parse SRT');

      subtitles = data.subtitles.map((s) => ({
        ...s,
        selected: true,
        status: 'pending',
        has_audio: false,
      }));
      nextRowId = subtitles.length + 1;
      speakerMap = data.speaker_map || {};
      currentJobId = null;
      parseStatus.textContent = `Parsed ${data.count} subtitles.`;
      renderCharacterList();
      renderTable();
    } catch (err) {
      parseStatus.textContent = err.message;
      showToast(err.message);
    } finally {
      parseBtn.disabled = false;
    }
  });

  checkAllBox.addEventListener('change', (e) => {
    const checked = e.target.checked;
    subtitles.forEach((s) => (s.selected = checked));
    renderTable();
  });

  selectAllBtn.addEventListener('click', () => {
    subtitles.forEach((s) => (s.selected = true));
    checkAllBox.checked = true;
    renderTable();
  });

  deselectAllBtn.addEventListener('click', () => {
    subtitles.forEach((s) => (s.selected = false));
    checkAllBox.checked = false;
    renderTable();
  });

  addRowBtn.addEventListener('click', () => {
    const last = subtitles[subtitles.length - 1];
    const start = last ? last.end_time : '00:00:00,000';
    subtitles.push({
      id: String(nextRowId++),
      start_time: start,
      end_time: start,
      text: '',
      spoken_text: '',
      voice: defaultVoiceSelect.value,
      selected: true,
      status: 'pending',
      has_audio: false,
    });
    renderTable();
  });

  function setGeneratingUI(isRunning) {
    genAllBtn.disabled = isRunning;
    genSelectedBtn.disabled = isRunning;
    regenFailedBtn.disabled = isRunning;
    stopBtn.disabled = !isRunning;
  }

  async function startGeneration(targetIds = null) {
    if (!subtitles.length) {
      showToast('No subtitles to generate.');
      return;
    }
    setGeneratingUI(true);
    dlCombinedBtn.disabled = true;
    dlZipBtn.disabled = true;
    genStatusText.textContent = 'Starting generation...';
    progressBar.style.width = '0%';
    progressPct.textContent = '0%';

    try {
      const res = await fetch('/api/srt-voice/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          job_id: currentJobId,
          subtitles: subtitles.map((s) => ({
            id: String(s.id),
            start_time: s.start_time,
            end_time: s.end_time,
            text: s.text,
            spoken_text: s.spoken_text || s.text,
            voice: s.voice,
          })),
          target_ids: targetIds,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Failed to start generation');
      currentJobId = data.job_id;
      pollJobStatus();
    } catch (err) {
      setGeneratingUI(false);
      genStatusText.textContent = err.message;
      showToast(err.message);
    }
  }

  function pollJobStatus() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      if (!currentJobId) return;
      try {
        const res = await fetch(`/api/srt-voice/status/${currentJobId}`);
        if (!res.ok) return;
        const data = await res.json();

        progressBar.style.width = `${data.progress}%`;
        progressPct.textContent = `${data.progress}%`;
        genStatusText.textContent = `Status: ${data.status} (${data.completed_count}/${data.total_target} done, ${data.failed_count} failed)`;

        // Update row statuses without losing user edits
        const statusById = new Map(data.subtitles.map((s) => [String(s.id), s]));
        subtitles.forEach((sub) => {
          const st = statusById.get(String(sub.id));
          if (st) {
            sub.status = st.status;
            sub.error = st.error;
            sub.has_audio = st.has_audio;
          }
        });
        renderTable();

        if (data.status !== 'running') {
          clearInterval(pollTimer);
          pollTimer = null;
          setGeneratingUI(false);
          dlCombinedBtn.disabled = !data.has_combined_mp3;
          dlZipBtn.disabled = !data.has_zip;
          if (data.has_combined_mp3) {
            combinedAudio.src = `/api/srt-voice/download/combined/${currentJobId}?t=${Date.now()}`;
            combinedPlayerWrap.classList.remove('hidden');
          }
          if (data.status === 'completed') {
            showToast('Voice generation completed!');
          } else if (data.status === 'stopped') {
            showToast('Generation stopped.');
          }
        }
      } catch (err) {
        console.error(err);
      }
    }, 800);
  }

  genAllBtn.addEventListener('click', () => startGeneration(null));

  genSelectedBtn.addEventListener('click', () => {
    const ids = subtitles.filter((s) => s.selected).map((s) => String(s.id));
    if (!ids.length) {
      showToast('Select at least one subtitle row first.');
      return;
    }
    startGeneration(ids);
  });

  regenFailedBtn.addEventListener('click', () => {
    const ids = subtitles.filter((s) => s.status === 'failed').map((s) => String(s.id));
    if (!ids.length) {
      showToast('No failed subtitles to regenerate.');
      return;
    }
    startGeneration(ids);
  });

  stopBtn.addEventListener('click', async () => {
    if (!currentJobId) return;
    stopBtn.disabled = true;
    await fetch(`/api/srt-voice/stop/${currentJobId}`, { method: 'POST' });
  });

  dlCombinedBtn.addEventListener('click', () => {
    if (currentJobId) {
      window.location.href = `/api/srt-voice/download/combined/${currentJobId}`;
    }
  });

  dlZipBtn.addEventListener('click', () => {
    if (currentJobId) {
      window.location.href = `/api/srt-voice/download/zip/${currentJobId}`;
    }
  });

  dlSrtBtn.addEventListener('click', async () => {
    if (!subtitles.length) return;
    const res = await fetch('/api/srt-voice/export-srt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ subtitles }),
    });
    if (!res.ok) return;
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'edited_subtitles.srt';
    a.click();
    URL.revokeObjectURL(url);
  });
})();
