(() => {
  'use strict';

  const HISTORY_KEY = 'streamvault_download_history_v1';

  const form = document.getElementById('inspect-form');
  const urlInput = document.getElementById('video-url');
  const clearInputBtn = document.getElementById('clear-input-btn');
  const pasteBtn = document.getElementById('paste-btn');
  const fetchBtn = document.getElementById('fetch-btn');
  const btnLabel = fetchBtn.querySelector('.btn-label');
  const btnSpinner = fetchBtn.querySelector('.spinner');
  const authCheckbox = document.getElementById('auth-checkbox');

  const detectedPill = document.getElementById('detected-platform');
  const platformChips = document.querySelectorAll('.plat-chip');

  const errorBanner = document.getElementById('error-banner');
  const errorMessage = document.getElementById('error-message');

  const resultSection = document.getElementById('result-section');
  const videoThumb = document.getElementById('video-thumb');
  const thumbFallback = document.getElementById('thumb-fallback');
  const videoDuration = document.getElementById('video-duration');
  const resultPlatformBadge = document.getElementById('result-platform-badge');
  const videoTitle = document.getElementById('video-title');
  const videoUploader = document.getElementById('video-uploader');

  const restrictedNotice = document.getElementById('restricted-notice');
  const restrictedReason = document.getElementById('restricted-reason');

  const progressBox = document.getElementById('progress-box');
  const progressStatus = document.getElementById('progress-status');
  const progressPercent = document.getElementById('progress-percent');
  const progressBar = document.getElementById('progress-bar');
  const progressBytes = document.getElementById('progress-bytes');

  const formatsContainer = document.getElementById('formats-container');
  const formatsList = document.getElementById('formats-list');

  const historyList = document.getElementById('history-list');
  const historyEmpty = document.getElementById('history-empty');
  const historyCount = document.getElementById('history-count');
  const clearHistoryBtn = document.getElementById('clear-history-btn');
  const toastEl = document.getElementById('toast');

  let currentVideo = null;
  let activeDownload = false;
  let toastTimer = null;

  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.add('hidden'), 2800);
  }

  function detectPlatformClient(raw) {
    const val = (raw || '').trim();
    if (!val) return null;

    let candidate = val;
    if (!/^https?:\/\//i.test(candidate)) {
      candidate = 'https://' + candidate;
    }

    try {
      const parsed = new URL(candidate);
      const host = parsed.hostname.toLowerCase().replace(/^www\./, '');
      if (['youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be', 'youtube-nocookie.com'].includes(host) || host.endsWith('.youtube.com')) {
        return 'youtube';
      }
      if (['facebook.com', 'm.facebook.com', 'web.facebook.com', 'fb.watch', 'fb.com'].includes(host) || host.endsWith('.facebook.com')) {
        return 'facebook';
      }
      if (['tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com'].includes(host) || host.endsWith('.tiktok.com')) {
        return 'tiktok';
      }
      if (host.includes('.')) {
        return 'unsupported';
      }
      return null;
    } catch {
      return null;
    }
  }

  function updatePlatformUI() {
    const val = urlInput.value.trim();
    clearInputBtn.classList.toggle('hidden', val.length === 0);

    const plat = detectPlatformClient(val);
    platformChips.forEach((chip) => {
      chip.classList.toggle('active', chip.dataset.plat === plat);
    });

    if (!plat) {
      detectedPill.classList.add('hidden');
      detectedPill.className = 'detected-pill hidden';
      detectedPill.textContent = '';
      return;
    }

    const labels = {
      youtube: 'YouTube Detected',
      facebook: 'Facebook Detected',
      tiktok: 'TikTok Detected',
      unsupported: 'Unsupported Link',
    };
    detectedPill.textContent = labels[plat];
    detectedPill.className = `detected-pill ${plat}`;
  }

  function formatDuration(seconds) {
    if (!seconds || isNaN(seconds)) return null;
    const total = Math.floor(Number(seconds));
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hrs > 0) {
      return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
    }
    return `${mins}:${String(secs).padStart(2, '0')}`;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return '0 MB';
    const mb = bytes / (1024 * 1024);
    if (mb < 1) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${mb.toFixed(1)} MB`;
  }

  function showError(msg) {
    errorMessage.textContent = msg;
    errorBanner.classList.remove('hidden');
  }

  function hideError() {
    errorBanner.classList.add('hidden');
    errorMessage.textContent = '';
  }

  function setLoading(isLoading) {
    fetchBtn.disabled = isLoading;
    btnLabel.textContent = isLoading ? 'Analyzing...' : 'Analyze Link';
    btnSpinner.classList.toggle('hidden', !isLoading);
  }

  function renderResult(data) {
    currentVideo = data;
    resultSection.classList.remove('hidden');
    progressBox.classList.add('hidden');

    const platNames = { youtube: 'YouTube', facebook: 'Facebook', tiktok: 'TikTok' };
    resultPlatformBadge.textContent = platNames[data.platform] || data.platform;
    videoTitle.textContent = data.title || 'Untitled Video';
    videoUploader.textContent = data.uploader ? `By ${data.uploader}` : '';

    const dur = formatDuration(data.duration);
    if (dur) {
      videoDuration.textContent = dur;
      videoDuration.classList.remove('hidden');
    } else {
      videoDuration.classList.add('hidden');
    }

    if (data.thumbnail) {
      videoThumb.src = data.thumbnail;
      videoThumb.classList.remove('hidden');
      thumbFallback.classList.add('hidden');
      videoThumb.onerror = () => {
        videoThumb.classList.add('hidden');
        thumbFallback.classList.remove('hidden');
      };
    } else {
      videoThumb.classList.add('hidden');
      thumbFallback.classList.remove('hidden');
    }

    if (!data.downloadable || !data.formats || data.formats.length === 0) {
      formatsContainer.classList.add('hidden');
      formatsList.innerHTML = '';
      restrictedReason.textContent = data.reason || 'This video cannot be downloaded.';
      restrictedNotice.classList.remove('hidden');
      return;
    }

    restrictedNotice.classList.add('hidden');
    formatsContainer.classList.remove('hidden');
    formatsList.innerHTML = '';

    data.formats.forEach((fmt) => {
      const row = document.createElement('div');
      row.className = 'format-row';

      const info = document.createElement('div');
      info.className = 'format-info';

      const qualityEl = document.createElement('span');
      qualityEl.className = 'format-quality';
      qualityEl.textContent = `${fmt.quality} • MP4`;

      const metaEl = document.createElement('span');
      metaEl.className = 'format-meta';
      const parts = [fmt.note || 'MP4'];
      if (fmt.filesize) parts.push(`~${fmt.filesize}`);
      if (fmt.fps) parts.push(`${fmt.fps} fps`);
      metaEl.textContent = parts.join(' • ');

      info.appendChild(qualityEl);
      info.appendChild(metaEl);

      const dlBtn = document.createElement('button');
      dlBtn.type = 'button';
      dlBtn.className = 'btn-download';
      dlBtn.innerHTML = `
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 3v12" />
          <path d="m7 10 5 5 5-5" />
          <path d="M5 20h14" />
        </svg>
        <span>Download MP4</span>
      `;
      dlBtn.addEventListener('click', () => startDownload(fmt));

      row.appendChild(info);
      row.appendChild(dlBtn);
      formatsList.appendChild(row);
    });
  }

  async function startDownload(fmt) {
    if (activeDownload) {
      showToast('A download is already in progress.');
      return;
    }
    if (!authCheckbox.checked) {
      showError('Please confirm you own this video or have permission to download it.');
      return;
    }
    if (!currentVideo) return;

    hideError();
    activeDownload = true;
    const downloadBtns = formatsList.querySelectorAll('.btn-download');
    downloadBtns.forEach((b) => (b.disabled = true));

    progressBox.classList.remove('hidden');
    progressStatus.textContent = `Preparing ${fmt.quality} MP4...`;
    progressPercent.textContent = '0%';
    progressBar.style.width = '0%';
    progressBytes.textContent = 'Connecting...';

    const params = new URLSearchParams({
      url: currentVideo.url,
      format_id: fmt.format_id,
      authorized: 'true',
    });

    try {
      const response = await fetch(`/api/download?${params.toString()}`);
      if (!response.ok) {
        let errText = 'Download failed.';
        try {
          const errJson = await response.json();
          errText = errJson.detail || errText;
        } catch {
          // ignore
        }
        throw new Error(errText);
      }

      const contentLength = Number(response.headers.get('Content-Length') || 0);
      const reader = response.body ? response.body.getReader() : null;

      let blob;
      if (reader) {
        const chunks = [];
        let received = 0;
        progressStatus.textContent = `Downloading ${fmt.quality} MP4...`;

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          chunks.push(value);
          received += value.byteLength;

          if (contentLength > 0) {
            const pct = Math.min(100, Math.round((received / contentLength) * 100));
            progressPercent.textContent = `${pct}%`;
            progressBar.style.width = `${pct}%`;
            progressBytes.textContent = `${formatBytes(received)} / ${formatBytes(contentLength)}`;
          } else {
            progressPercent.textContent = '...';
            progressBar.style.width = '65%';
            progressBytes.textContent = `${formatBytes(received)} downloaded`;
          }
        }
        blob = new Blob(chunks, { type: 'video/mp4' });
      } else {
        blob = await response.blob();
      }

      progressStatus.textContent = 'Download complete!';
      progressPercent.textContent = '100%';
      progressBar.style.width = '100%';

      const safeTitle = (currentVideo.title || 'video')
        .replace(/[\\/*?:"<>|\r\n]+/g, '')
        .trim()
        .slice(0, 60) || 'video';
      const filename = `${safeTitle} (${fmt.quality}).mp4`;

      const blobUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = blobUrl;
      anchor.download = filename;
      anchor.style.display = 'none';
      document.body.appendChild(anchor);
      anchor.click();
      setTimeout(() => {
        document.body.removeChild(anchor);
        URL.revokeObjectURL(blobUrl);
      }, 4000);

      saveToHistory({
        url: currentVideo.url,
        title: currentVideo.title || 'Untitled Video',
        platform: currentVideo.platform,
        thumbnail: currentVideo.thumbnail || '',
        quality: fmt.quality,
        timestamp: Date.now(),
      });
      showToast('MP4 saved!');
    } catch (err) {
      progressBox.classList.add('hidden');
      showError(err.message || 'Could not complete the download.');
    } finally {
      activeDownload = false;
      downloadBtns.forEach((b) => (b.disabled = false));
    }
  }

  function loadHistory() {
    try {
      const raw = localStorage.getItem(HISTORY_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  }

  function saveToHistory(entry) {
    const items = loadHistory().filter((i) => !(i.url === entry.url && i.quality === entry.quality));
    items.unshift(entry);
    const trimmed = items.slice(0, 20);
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(trimmed));
    } catch {
      // ignore storage quota errors
    }
    renderHistory();
  }

  function renderHistory() {
    const items = loadHistory();
    historyCount.textContent = String(items.length);
    clearHistoryBtn.classList.toggle('hidden', items.length === 0);
    historyEmpty.classList.toggle('hidden', items.length > 0);
    historyList.classList.toggle('hidden', items.length === 0);

    historyList.innerHTML = '';
    items.forEach((item) => {
      const li = document.createElement('li');
      li.className = 'history-item';

      const main = document.createElement('div');
      main.className = 'history-item-main';

      if (item.thumbnail) {
        const img = document.createElement('img');
        img.className = 'history-thumb';
        img.src = item.thumbnail;
        img.alt = '';
        img.referrerPolicy = 'no-referrer';
        main.appendChild(img);
      }

      const info = document.createElement('div');
      info.className = 'history-info';

      const title = document.createElement('div');
      title.className = 'history-title';
      title.textContent = item.title;

      const dateStr = new Date(item.timestamp).toLocaleDateString(undefined, {
        month: 'short',
        day: 'numeric',
      });
      const sub = document.createElement('div');
      sub.className = 'history-sub';
      sub.textContent = `${item.platform.toUpperCase()} • ${item.quality} • ${dateStr}`;

      info.appendChild(title);
      info.appendChild(sub);
      main.appendChild(info);

      const reuseBtn = document.createElement('button');
      reuseBtn.type = 'button';
      reuseBtn.className = 'history-reuse';
      reuseBtn.textContent = 'Load';
      reuseBtn.addEventListener('click', () => {
        urlInput.value = item.url;
        updatePlatformUI();
        urlInput.focus();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });

      li.appendChild(main);
      li.appendChild(reuseBtn);
      historyList.appendChild(li);
    });
  }

  // Event Listeners
  urlInput.addEventListener('input', () => {
    hideError();
    updatePlatformUI();
  });

  clearInputBtn.addEventListener('click', () => {
    urlInput.value = '';
    hideError();
    updatePlatformUI();
    urlInput.focus();
  });

  pasteBtn.addEventListener('click', async () => {
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        throw new Error('Clipboard API unavailable');
      }
      const text = await navigator.clipboard.readText();
      if (!text || !text.trim()) {
        showToast('Clipboard is empty.');
        return;
      }
      urlInput.value = text.trim();
      hideError();
      updatePlatformUI();
      showToast('Link pasted!');
    } catch {
      urlInput.focus();
      showToast('Tap the input field and choose Paste.');
    }
  });

  clearHistoryBtn.addEventListener('click', () => {
    localStorage.removeItem(HISTORY_KEY);
    renderHistory();
    showToast('Download history cleared.');
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const rawUrl = urlInput.value.trim();
    if (!rawUrl) {
      showError('Please paste a YouTube, Facebook, or TikTok video URL.');
      return;
    }

    const plat = detectPlatformClient(rawUrl);
    if (plat === 'unsupported') {
      showError('Unsupported link. Only YouTube, Facebook, and TikTok URLs are supported.');
      return;
    }

    hideError();
    setLoading(true);
    resultSection.classList.add('hidden');

    try {
      const resp = await fetch('/api/inspect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: rawUrl,
          authorized: authCheckbox.checked,
        }),
      });

      const rawText = await resp.text();
      let data = {};
      try {
        data = rawText ? JSON.parse(rawText) : {};
      } catch {
        throw new Error(
          resp.ok
            ? 'Received an invalid response from the server.'
            : `Request failed (HTTP ${resp.status}). Please check your connection or try again.`
        );
      }
      if (!resp.ok) {
        throw new Error(data.detail || data.error || 'Could not inspect this link.');
      }
      renderResult(data);
    } catch (err) {
      showError(err.message || 'Network error while analyzing the link.');
    } finally {
      setLoading(false);
    }
  });

  // Init
  updatePlatformUI();
  renderHistory();
})();
