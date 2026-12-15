const form = document.querySelector("#prepare-form");
const accessGate = document.querySelector("#access-gate");
const accessForm = document.querySelector("#access-form");
const inviteCodeInput = document.querySelector("#invite-code");
const accessFeedback = document.querySelector("#access-feedback");
const appCard = document.querySelector(".app-card");
const inputDeck = document.querySelector(".input-deck");
const dropOverlay = document.querySelector(".drop-overlay");
const prepareActionBand = document.querySelector(".prepare-action-band");
const submitButton = form.querySelector(".prepare-button");
const buttonProgressValue = document.querySelector("#button-progress-value");
const pasteButton = document.querySelector("#paste-button");
const urlInput = document.querySelector("#track-url");
const urlFeedback = document.querySelector("#url-feedback");
const searchInput = document.querySelector("#search-query");
const audioFormatSelect = document.querySelector("#audio-format");
const audioOptionGrid = document.querySelector(".audio-option-grid");
const audioNote = document.querySelector("#audio-note");
const mp3Note = audioNote.textContent;
const toolTitle = document.querySelector("#tool-title");
const audioBitrateSelect = document.querySelector("#audio-bitrate");
const audioSampleRateSelect = document.querySelector("#audio-sample-rate");
const advancedOptions = document.querySelector(".advanced-options");
const advancedToggle = document.querySelector("#advanced-toggle");
const advancedBody = document.querySelector("#advanced-body");
const statusPanel = document.querySelector("#status-panel");
const statusAnnouncement = document.querySelector("#status-announcement");
const stateText = document.querySelector("#job-state-text");
const message = document.querySelector("#message");
const statusDetail = document.querySelector("#status-detail");
const editLinkButton = document.querySelector("#edit-link-button");
const reconnectButton = document.querySelector("#reconnect-button");
const retryTaskButton = document.querySelector("#retry-task-button");
const cancelTaskButton = document.querySelector("#cancel-task-button");
const firstUseGuide = document.querySelector("#first-use-guide");
const dismissFirstUseButton = document.querySelector("#dismiss-first-use");
const elapsedTime = document.querySelector("#elapsed-time");
const progressLabel = document.querySelector("#progress-label");
const historyList = document.querySelector("#history");
const historyDetails = document.querySelector("#history-details");
const progressbar = document.querySelector("#progressbar");
const meterFill = document.querySelector("#meter-fill");
const stages = [...document.querySelectorAll("#stage-list li")];
const resultPanel = document.querySelector("#result");
const cover = document.querySelector("#cover");
const resultTitle = document.querySelector("#result-title");
const trackTitle = document.querySelector("#track-title");
const fileBadge = document.querySelector(".file-badge");
const outputFormat = document.querySelector("#output-format");
const downloadLabels = document.querySelectorAll(".download-button strong");
const sourceAudioSpec = document.querySelector("#source-audio-spec");
const outputAudioSpec = document.querySelector("#output-audio-spec");
const sourceDetails = document.querySelector(".source-details");
const sourceProvider = document.querySelector("#source-provider");
const sourceQuality = document.querySelector("#source-quality");
const downloadLink = document.querySelector("#download-link");
const protectedDownloadButton = document.querySelector("#protected-download-button");
const resultExpiry = document.querySelector(".result-expiry");
const newTaskButton = document.querySelector("#new-task-button");
const themeButtons = [...document.querySelectorAll("[data-theme-value]")];
const activeJobStorageKey = "sptomp3.activeJob";
const themeStorageKey = "dldl.theme";
const inviteStorageKey = "dldl.inviteCode";
const firstUseStorageKey = "dldl.firstUseSeen";
const systemThemeQuery = window.matchMedia("(prefers-color-scheme: dark)");
const noiseCanvas = document.querySelector("#ambient-noise");
const noiseContext = noiseCanvas.getContext("2d", { alpha: true });
const reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const lowPowerNoise = (navigator.hardwareConcurrency || 4) <= 2;
let noiseFrame = null;
let noiseLastDraw = 0;
let noiseSeed = Date.now() >>> 0;
let noiseCells = [];
let themeReleaseFrame = null;

function noiseRandom() {
  noiseSeed ^= noiseSeed << 13;
  noiseSeed ^= noiseSeed >>> 17;
  noiseSeed ^= noiseSeed << 5;
  return (noiseSeed >>> 0) / 4294967296;
}

function resizeNoiseCanvas() {
  const pixelRatio = Math.min(window.devicePixelRatio || 1, 1.5);
  const width = window.innerWidth;
  const height = window.innerHeight;
  noiseCanvas.width = Math.round(width * pixelRatio);
  noiseCanvas.height = Math.round(height * pixelRatio);
  noiseCanvas.style.width = `${width}px`;
  noiseCanvas.style.height = `${height}px`;
  noiseContext.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
  buildNoiseGrid(width, height);
  drawNoiseFrame();
}

function buildNoiseGrid(width, height) {
  const spacing = lowPowerNoise ? 14 : 10;
  noiseCells = [];
  for (let y = spacing / 2; y < height; y += spacing) {
    for (let x = spacing / 2; x < width; x += spacing) {
      noiseCells.push({
        x,
        y,
        intensity: noiseRandom(),
        accent: noiseRandom() < 0.018,
      });
    }
  }
}

function drawNoiseFrame() {
  const width = window.innerWidth;
  const height = window.innerHeight;
  const styles = getComputedStyle(document.documentElement);
  const dotColor = styles.getPropertyValue("--noise-dot").trim();
  const accentColor = styles.getPropertyValue("--noise-accent").trim();
  const baseOpacity = Number(styles.getPropertyValue("--noise-opacity")) || 0.1;
  noiseContext.clearRect(0, 0, width, height);
  noiseCells.forEach((cell) => {
    if (cell.intensity < 0.36) {
      return;
    }
    const size = cell.accent ? 1.8 + cell.intensity : 0.65 + cell.intensity * 1.35;
    noiseContext.globalAlpha = baseOpacity * (cell.accent ? 1.5 : 0.45 + cell.intensity * 0.7);
    noiseContext.fillStyle = cell.accent ? accentColor : dotColor;
    noiseContext.fillRect(
      Math.round(cell.x - size / 2),
      Math.round(cell.y - size / 2),
      size,
      size,
    );
  });
  noiseContext.globalAlpha = 1;
  noiseCanvas.dataset.cells = String(noiseCells.length);
  noiseCanvas.dataset.revision = String((Number(noiseCanvas.dataset.revision) || 0) + 1);
}

function randomizeNoiseGrid() {
  noiseCells.forEach((cell) => {
    if (noiseRandom() < 0.095) {
      cell.intensity = noiseRandom();
      cell.accent = noiseRandom() < 0.018;
    }
  });
}

function animateNoise(timestamp) {
  if (document.hidden) {
    noiseFrame = window.requestAnimationFrame(animateNoise);
    return;
  }
  if (timestamp - noiseLastDraw >= 150) {
    noiseSeed = (noiseSeed + 0x9e3779b9) >>> 0;
    randomizeNoiseGrid();
    drawNoiseFrame();
    noiseLastDraw = timestamp;
  }
  noiseFrame = window.requestAnimationFrame(animateNoise);
}

function startNoise() {
  resizeNoiseCanvas();
  if (!reducedMotionQuery.matches && !lowPowerNoise && noiseFrame === null) {
    noiseFrame = window.requestAnimationFrame(animateNoise);
  }
}

window.addEventListener("resize", resizeNoiseCanvas, { passive: true });
new MutationObserver(drawNoiseFrame).observe(document.documentElement, {
  attributes: true,
  attributeFilter: ["data-theme"],
});
reducedMotionQuery.addEventListener("change", () => {
  if (reducedMotionQuery.matches && noiseFrame !== null) {
    window.cancelAnimationFrame(noiseFrame);
    noiseFrame = null;
    drawNoiseFrame();
  } else {
    startNoise();
  }
});

startNoise();

function readSavedTheme() {
  try {
    const savedTheme = localStorage.getItem(themeStorageKey);
    return ["light", "dark"].includes(savedTheme) ? savedTheme : "system";
  } catch (_) {
    return "system";
  }
}

function syncThemeColor(mode) {
  const resolvedTheme = mode === "system" ? (systemThemeQuery.matches ? "dark" : "light") : mode;
  document.querySelector('meta[name="theme-color"]').content = resolvedTheme === "dark" ? "#1b1a17" : "#e9e4d8";
}

function beginAtomicThemeSwap() {
  document.documentElement.classList.add("is-theme-switching");
  if (themeReleaseFrame !== null) {
    window.cancelAnimationFrame(themeReleaseFrame);
  }
  themeReleaseFrame = window.requestAnimationFrame(() => {
    themeReleaseFrame = window.requestAnimationFrame(() => {
      document.documentElement.classList.remove("is-theme-switching");
      themeReleaseFrame = null;
    });
  });
}

function applyTheme(mode, persist = true) {
  beginAtomicThemeSwap();
  if (mode === "system") {
    delete document.documentElement.dataset.theme;
  } else {
    document.documentElement.dataset.theme = mode;
  }
  themeButtons.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.themeValue === mode));
  });
  syncThemeColor(mode);
  drawNoiseFrame();
  if (!persist) {
    return;
  }
  try {
    if (mode === "system") {
      localStorage.removeItem(themeStorageKey);
    } else {
      localStorage.setItem(themeStorageKey, mode);
    }
  } catch (_) {}
}

themeButtons.forEach((button) => {
  button.addEventListener("click", () => applyTheme(button.dataset.themeValue));
});

systemThemeQuery.addEventListener("change", () => {
  if (readSavedTheme() === "system") {
    syncThemeColor("system");
    drawNoiseFrame();
  }
});

applyTheme(readSavedTheme(), false);

cover.addEventListener("error", () => {
  cover.hidden = true;
  cover.removeAttribute("src");
  cover.alt = "";
});

const meterByStatus = {
  idle: 0,
  queued: 0,
  metadata: 34,
  downloading: 74,
  done: 100,
};

const labelByStatus = {
  idle: "待机",
  queued: "排队中",
  metadata: "识别中",
  downloading: "处理中",
  done: "已完成",
  error: "需要处理",
  reconnecting: "重新连接",
};

const detailByStatus = {
  idle: "贴入链接后，三个处理阶段会依次点亮。",
  queued: "如果已有任务正在运行，这里会短暂等待可用位置。",
  metadata: "正在确认歌曲身份；可靠信息不足时会停止，不会靠猜测下载。",
  downloading: "正在检查音源，较大的无损文件可能需要几分钟。",
  done: "文件已保存在本地临时目录，请及时下载。",
  error: "修改或更换链接后可以直接重新生成，之前的失败任务不会影响下一次。",
  reconnecting: "本地任务可能仍在后台运行，请不要重复提交。",
};

const progressLabelByStatus = {
  idle: "尚未开始",
  queued: "准备任务",
  metadata: "阶段 1 / 3",
  downloading: "阶段 2 / 3",
  done: "阶段 3 / 3",
  error: "已在当前阶段停止",
  reconnecting: "正在恢复任务状态",
};

const stageIndexByStatus = {
  queued: 0,
  metadata: 0,
  downloading: 1,
  done: 3,
};

let isRunning = false;
let formatChosen = false;
let elapsedTimer = null;
let startedAt = 0;
let dragDepth = 0;
let currentJobId = null;
let currentJobToken = null;
let completedDownload = null;
let pollFailureCount = 0;
let isCancelling = false;
let taskRunId = 0;
let pollTimer = null;
let pollingRunId = null;

const ERROR_PRESENTATIONS = {
  INVALID_URL: {
    message: "这个链接不是可处理的单曲页面。",
    detail: "请换成 Spotify、网易云音乐、YouTube Music 或其他平台的单曲链接。",
    retryable: false,
  },
  METADATA_FAILED: {
    message: "暂时无法读取这首歌的信息。",
    detail: "请稍后重试；如果仍然失败，可以更换平台链接。",
    retryable: true,
  },
  NO_MATCH: {
    message: "没有找到能够可靠确认的同一首歌。",
    detail: "请在高级选项中补充歌名和歌手，或更换更明确的单曲链接。",
    retryable: true,
  },
  SOURCE_UNAVAILABLE: {
    message: "当前没有可用的音频来源。",
    detail: "请稍后重试，或换一个音乐平台的单曲链接。",
    retryable: true,
  },
  CONVERSION_FAILED: {
    message: "音频文件生成失败。",
    detail: "请检查音源是否完整，或换一个音乐平台的单曲链接。",
    retryable: true,
  },
  ORIGINAL_UNSUPPORTED: {
    message: "暂不支持直接保存这种音轨。",
    detail: "请在高级选项中把输出格式改为 MP3，再重新生成。",
    retryable: false,
  },
  NATIVE_UNAVAILABLE: {
    message: "没有找到同一录音的原生 320 MP3 或无损文件。",
    detail: "本次没有降级。可在高级选项中选择「原始音轨」，自动保存可用音质。",
    retryable: false,
  },
  QUEUE_FULL: {
    message: "当前处理任务较多。",
    detail: "请等待片刻后重试，不需要重复快速点击。",
    retryable: true,
  },
  RATE_LIMITED: {
    message: "短时间内提交次数过多。",
    detail: "请根据提示等待一会儿，再重新提交任务。",
    retryable: true,
  },
  CANCELLED: {
    message: "任务已经取消。",
    detail: "你可以修改链接或直接开始一个新任务。",
    retryable: false,
  },
  INTERNAL_ERROR: {
    message: "服务暂时无法完成这次处理。",
    detail: "请稍后重试；如果问题持续出现，请把发生时间告诉维护者。",
    retryable: true,
  },
};

function storedInviteCode() {
  try {
    return window.sessionStorage.getItem(inviteStorageKey) || "";
  } catch {
    return "";
  }
}

function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  const inviteCode = storedInviteCode();
  if (inviteCode) {
    headers.set("X-DLDL-Invite", inviteCode);
  }
  return fetch(url, { ...options, headers });
}

function jobTokenHeaders(jobToken) {
  const headers = {};
  if (jobToken) {
    headers["X-DLDL-Job-Token"] = jobToken;
  }
  return headers;
}

function jobApiFetch(jobId, jobToken, action = "", options = {}) {
  const suffix = action ? `/${action}` : "";
  return apiFetch(`/api/jobs/${jobId}${suffix}`, {
    ...options,
    headers: {
      ...jobTokenHeaders(jobToken),
      ...(options.headers || {}),
    },
  });
}

async function initializeAccess() {
  try {
    const response = await fetch("/api/config");
    const config = await response.json();
    if (config.mode !== "shared") {
      updateUrlState();
      showFirstUseGuide();
      restoreActiveJob();
      return;
    }
    if (!config.invite_configured) {
      accessFeedback.textContent = "分享服务没有配置邀请口令，请联系分享者。";
    }
    const savedCode = storedInviteCode();
    if (savedCode && config.invite_configured && await verifyInviteCode(savedCode)) {
      unlockSharedApp();
      return;
    }
    appCard.inert = true;
    accessGate.hidden = false;
    inviteCodeInput.focus();
  } catch {
    accessGate.hidden = false;
    accessFeedback.textContent = "暂时无法连接分享服务，请稍后刷新页面。";
  }
}

async function verifyInviteCode(code) {
  const response = await fetch("/api/access", {method: "POST", headers: {"X-DLDL-Invite": code}});
  const data = await response.json();
  return Boolean(data.ok);
}

function unlockSharedApp() {
  accessGate.hidden = true;
  appCard.inert = false;
  updateUrlState();
  showFirstUseGuide();
  restoreActiveJob();
}

function showFirstUseGuide() {
  try {
    if (window.localStorage.getItem(firstUseStorageKey) === "true") {
      return;
    }
    firstUseGuide.hidden = false;
    window.localStorage.setItem(firstUseStorageKey, "true");
  } catch {
    firstUseGuide.hidden = false;
  }
}

dismissFirstUseButton.addEventListener("click", () => {
  firstUseGuide.hidden = true;
});

accessForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = inviteCodeInput.value.trim();
  accessFeedback.textContent = "正在验证…";
  try {
    if (!await verifyInviteCode(code)) {
      accessFeedback.textContent = "邀请口令不正确。";
      inviteCodeInput.select();
      return;
    }
    window.sessionStorage.setItem(inviteStorageKey, code);
    accessFeedback.textContent = "";
    unlockSharedApp();
  } catch {
    accessFeedback.textContent = "验证失败，请检查网络后重试。";
  }
});

urlInput.addEventListener("input", updateUrlState);

pasteButton.addEventListener("click", async () => {
  if (isRunning) {
    return;
  }
  try {
    const clipboardText = await navigator.clipboard.readText();
    const pastedUrl = extractFirstUrl(clipboardText);
    if (!pastedUrl) {
      throw new Error("剪贴板里没有可识别的网页链接");
    }
    setUrlValue(pastedUrl);
    pasteButton.textContent = "已粘贴";
    setTimeout(() => {
      pasteButton.textContent = "粘贴";
    }, 1400);
  } catch (error) {
    setUrlFeedback("无法读取剪贴板，请手动粘贴链接", "error");
    urlInput.focus();
  }
});

audioFormatSelect.addEventListener("change", () => {
  formatChosen = true;
  setSubmitting(isRunning);
  updateUrlState();
});
for (const control of [audioBitrateSelect, audioSampleRateSelect]) {
  control.addEventListener("change", () => { formatChosen = true; });
}

advancedToggle.addEventListener("click", () => {
  setAdvancedOptionsOpen(advancedToggle.getAttribute("aria-expanded") !== "true");
});

inputDeck.addEventListener("dragenter", (event) => {
  event.preventDefault();
  if (isRunning) {
    return;
  }
  dragDepth += 1;
  inputDeck.dataset.drop = "true";
  dropOverlay.hidden = false;
});

inputDeck.addEventListener("dragover", (event) => {
  event.preventDefault();
});

inputDeck.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) {
    inputDeck.dataset.drop = "false";
    dropOverlay.hidden = true;
  }
});

inputDeck.addEventListener("drop", (event) => {
  event.preventDefault();
  dragDepth = 0;
  inputDeck.dataset.drop = "false";
  dropOverlay.hidden = true;
  if (isRunning) {
    return;
  }
  const droppedText = event.dataTransfer.getData("text/uri-list") || event.dataTransfer.getData("text/plain");
  const droppedUrl = extractFirstUrl(droppedText);
  if (!droppedUrl) {
    setUrlFeedback("拖入的内容里没有网页链接", "error");
    window.setTimeout(updateUrlState, 1600);
    return;
  }
  setUrlValue(droppedUrl);
});

editLinkButton.addEventListener("click", () => {
  inputDeck.scrollIntoView({ behavior: preferredScrollBehavior(), block: "center" });
  urlInput.focus({ preventScroll: true });
  urlInput.setSelectionRange(0, urlInput.value.length);
});

reconnectButton.addEventListener("click", () => {
  if (!currentJobId) {
    return;
  }
  pollFailureCount = 0;
  setUi("重新连接", "正在重新读取本地任务状态。", "reconnecting");
  configureStatusActions();
  pollJob(currentJobId, currentJobToken, taskRunId);
});

newTaskButton.addEventListener("click", resetForNewTask);

cancelTaskButton.addEventListener("click", cancelActiveTask);

async function cancelActiveTask() {
  if (isCancelling || !isRunning || !currentJobId) {
    return;
  }
  isCancelling = true;
  cancelTaskButton.disabled = true;
  cancelTaskButton.textContent = "正在取消…";
  const jobId = currentJobId;
  const jobToken = currentJobToken;
  const runId = taskRunId;
  try {
    const response = await jobApiFetch(jobId, jobToken, "cancel", { method: "POST" });
    const data = await readApiPayload(response);
    if (runId !== taskRunId) return;
    if (!response.ok || !data?.ok || !data.job?.status) {
      throw createApiError(data, response.status);
    }
    // A job can finish while cancellation is in flight. Trust its actual state.
    renderJobState(data.job, jobId, jobToken);
  } catch (error) {
    if (runId !== taskRunId) return;
    setUi("取消失败", "暂时无法确认任务是否已经停止。", "reconnecting");
    statusDetail.textContent = "请重新连接任务状态，确认后再决定是否重新提交。";
    configureStatusActions({ reconnect: true });
  } finally {
    if (runId === taskRunId) {
      isCancelling = false;
      cancelTaskButton.disabled = false;
      cancelTaskButton.textContent = "取消任务";
    }
  }
}

protectedDownloadButton.addEventListener("click", downloadCompletedFile);

async function downloadCompletedFile() {
  const download = completedDownload;
  if (!download || protectedDownloadButton.getAttribute("aria-busy") === "true") return;
  protectedDownloadButton.setAttribute("aria-busy", "true");
  resultExpiry.dataset.tone = "neutral";
  resultExpiry.textContent = "正在准备受保护的下载文件…";
  try {
    const response = await apiFetch(download.url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: download.jobId,
        job_token: download.jobToken,
      }),
    });
    if (!response.ok) {
      let data = null;
      try {
        data = await response.json();
      } catch {
        // Non-JSON server errors use the generic message below.
      }
      throw new Error(apiErrorMessage(data, response.status));
    }
    const blob = await response.blob();
    if (completedDownload !== download) return;
    saveBlob(blob, download.fileName);
    resultExpiry.textContent = "下载已经开始，本地文件最多保留 24 小时。";
  } catch (error) {
    if (completedDownload !== download) return;
    resultExpiry.dataset.tone = "error";
    resultExpiry.textContent = friendlyErrorMessage(error.message);
  } finally {
    if (completedDownload === download) protectedDownloadButton.removeAttribute("aria-busy");
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  startTask();
});

retryTaskButton.addEventListener("click", () => {
  if (!isRunning) {
    startTask();
  }
});

async function startTask() {
  if (isRunning) {
    return;
  }

  const assessment = assessUrl(urlInput.value);
  if (!assessment.valid) {
    updateUrlState();
    urlInput.focus();
    return;
  }

  clearResultState();
  clearProcessingDetails();
  setUi("排队中", "任务正在进入本地处理队列。", "queued");
  setSubmitting(true);
  startElapsedTimer();

  const keepOriginal = audioFormatSelect.value !== "mp3";
  const qualityMode = audioFormatSelect.value === "native" ? "strict"
    : keepOriginal && assessment.platform === "Spotify" ? "auto" : "standard";
  const payload = {
    track_url: urlInput.value.trim(),
    search_query: searchInput.value.trim() || null,
    keep_original: keepOriginal,
    quality_mode: qualityMode,
    audio_bitrate_kbps: keepOriginal ? 0 : Number(audioBitrateSelect.value),
    audio_sample_rate_hz: keepOriginal ? 0 : Number(audioSampleRateSelect.value),
  };

  try {
    const response = await apiFetch("/api/prepare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await readApiPayload(response);
    if (!response.ok || !data?.ok || !data.job_id) {
      throw createApiError(data, response.status);
    }
    saveActiveJob({
      jobId: data.job_id,
      jobToken: data.job_token,
      trackUrl: payload.track_url,
      searchQuery: payload.search_query,
      keepOriginal,
      qualityMode,
      formatChosen,
      bitrate: audioBitrateSelect.value,
      sampleRate: audioSampleRateSelect.value,
      startedAt,
    });
    currentJobId = data.job_id;
    currentJobToken = data.job_token || null;
    setCancelActionVisible(true);
    taskRunId += 1;
    const runId = taskRunId;
    pollFailureCount = 0;
    pollJob(data.job_id, currentJobToken, runId);
  } catch (error) {
    handleTaskError(error.code, error.message, error.retryable);
  }
}

async function pollJob(jobId, jobToken = currentJobToken, runId = taskRunId) {
  if (runId !== taskRunId || pollingRunId === runId) return;
  window.clearTimeout(pollTimer);
  pollTimer = null;
  pollingRunId = runId;
  try {
    const response = await jobApiFetch(jobId, jobToken);
    const data = await readApiPayload(response);
    if (runId !== taskRunId) {
      return;
    }
    if (!response.ok || !data?.ok || !data.job?.status) {
      throw createApiError(data, response.status);
    }

    pollFailureCount = 0;
    if (renderJobState(data.job, jobId, jobToken)) return;
    pollTimer = window.setTimeout(() => pollJob(jobId, jobToken, runId), 1500);
  } catch (error) {
    if (runId !== taskRunId) {
      return;
    }
    pollFailureCount += 1;
    if (pollFailureCount <= 3) {
      setUi(
        "重新连接",
        `页面暂时无法读取任务状态，正在进行第 ${pollFailureCount} / 3 次重试。`,
        "reconnecting",
      );
      pollTimer = window.setTimeout(() => pollJob(jobId, jobToken, runId), pollFailureCount * 1500);
      return;
    }
    setUi("连接中断", "页面仍然无法读取本地任务状态，任务可能还在后台运行。", "reconnecting");
    statusDetail.textContent = "点击重新连接或刷新页面继续读取；请不要重复提交同一个链接。";
    configureStatusActions({ reconnect: true });
  } finally {
    if (pollingRunId === runId) pollingRunId = null;
  }
}

function renderJobState(job, jobId, jobToken) {
  configureStatusActions();
  const visibleMessage = job.status === "error" ? errorPresentation(job.error_code || job.code, job.message).message : job.message;
  setUi(labelByStatus[job.status] || job.status, visibleMessage, job.status);
  renderHistory(job.history);
  if (job.status === "done") {
    finishActiveTask();
    setSubmitting(false);
    renderResult(job.result, jobId, jobToken);
    return true;
  }
  if (job.status === "error") {
    finishActiveTask();
    historyDetails.open = false;
    presentTaskFailure(job.error_code || job.code, job.message, job.retryable);
    setSubmitting(false, true);
    return true;
  }
  if (job.status === "cancelled") {
    finishCancelledTask();
    return true;
  }
  return false;
}

function handleTaskError(code, rawMessage, retryable) {
  appCard.classList.remove("has-result");
  finishActiveTask();
  presentTaskFailure(code, rawMessage, retryable);
  setSubmitting(false, true);
}

function friendlyErrorMessage(rawMessage = "") {
  return errorPresentation(null, rawMessage).message;
}

function errorPresentation(code, rawMessage = "") {
  const normalizedCode = normalizeErrorCode(code, rawMessage);
  if (ERROR_PRESENTATIONS[normalizedCode]) {
    return { code: normalizedCode, ...ERROR_PRESENTATIONS[normalizedCode] };
  }
  const raw = String(rawMessage || "").trim();
  const exposesTechnicalDetail = /traceback|file\s+["']|\.py\b|\/users\/|\\[a-z]:\\|ffmpeg.*(?:error|failed)|\{[^}]+\}/i.test(raw);
  if (raw && raw.length <= 120 && !raw.includes("\n") && !exposesTechnicalDetail) {
    return {
      code: "LEGACY_ERROR",
      message: raw,
      detail: "请检查输入后重试；如果问题持续出现，可以更换平台链接。",
      retryable: true,
    };
  }
  return { code: "INTERNAL_ERROR", ...ERROR_PRESENTATIONS.INTERNAL_ERROR };
}

function normalizeErrorCode(code, rawMessage = "") {
  const normalized = String(code || "").trim().toUpperCase();
  if (ERROR_PRESENTATIONS[normalized]) {
    return normalized;
  }
  const raw = String(rawMessage || "").toLowerCase();
  if (raw.includes("取消") || raw.includes("cancel")) return "CANCELLED";
  if (raw.includes("频繁") || raw.includes("一分钟") || raw.includes("rate limit")) return "RATE_LIMITED";
  if (raw.includes("队列") || raw.includes("queue")) return "QUEUE_FULL";
  if (raw.includes("没有找到能严格确认") || raw.includes("没有候选通过严格匹配")) return "NO_MATCH";
  if (raw.includes("metadata") || raw.includes("歌曲信息") || raw.includes("匿名访问令牌")) return "METADATA_FAILED";
  if (raw.includes("音源") || raw.includes("source unavailable") || raw.includes("下载失败")) return "SOURCE_UNAVAILABLE";
  if (raw.includes("ffmpeg") || raw.includes("转换失败") || raw.includes("conversion")) return "CONVERSION_FAILED";
  if (raw.includes("链接") && (raw.includes("无效") || raw.includes("不支持"))) return "INVALID_URL";
  return normalized;
}

function presentTaskFailure(code, rawMessage, retryableOverride) {
  const presentation = errorPresentation(code, rawMessage);
  const retryable = typeof retryableOverride === "boolean" ? retryableOverride : presentation.retryable;
  setUi("需要处理", presentation.message, "error");
  statusDetail.textContent = presentation.detail;
  configureStatusActions({
    retry: retryable,
    edit: !retryable || ["INVALID_URL", "NO_MATCH"].includes(presentation.code),
  });
}

function configureStatusActions({ retry = false, edit = false, reconnect = false } = {}) {
  retryTaskButton.classList.toggle("hidden", !retry);
  editLinkButton.classList.toggle("hidden", !edit);
  reconnectButton.classList.toggle("hidden", !reconnect);
}

function clearProcessingDetails() {
  historyList.replaceChildren();
  historyDetails.open = false;
  configureStatusActions();
}

function clearResultState() {
  completedDownload = null;
  protectedDownloadButton.removeAttribute("aria-busy");
  protectedDownloadButton.hidden = true;
  downloadLink.hidden = true;
  downloadLink.removeAttribute("href");
  downloadLink.removeAttribute("download");
  resultTitle.textContent = "";
  resultTitle.removeAttribute("title");
  trackTitle.textContent = "";
  sourceAudioSpec.textContent = "";
  outputAudioSpec.textContent = "";
  renderSourceDetails({});
  cover.removeAttribute("src");
  cover.alt = "";
  cover.hidden = true;
  resultExpiry.dataset.tone = "neutral";
  resultExpiry.textContent = "本地文件最多保留 24 小时，请及时下载。";
  resultPanel.classList.add("hidden");
  appCard.classList.remove("has-result");
}

function setAdvancedOptionsOpen(open) {
  advancedToggle.setAttribute("aria-expanded", String(open));
  advancedToggle.setAttribute("aria-label", open ? "收起高级选项" : "展开高级选项");
  advancedBody.setAttribute("aria-hidden", String(!open));
  advancedBody.inert = !open;
  advancedOptions.classList.toggle("is-open", open);
}

function setCancelActionVisible(visible) {
  cancelTaskButton.classList.toggle("hidden", !visible);
  prepareActionBand.classList.toggle("has-cancel-action", visible);
}

function finishActiveTask({ resetElapsed = false } = {}) {
  taskRunId += 1;
  window.clearTimeout(pollTimer);
  pollTimer = null;
  currentJobId = null;
  currentJobToken = null;
  pollFailureCount = 0;
  clearActiveJob();
  stopElapsedTimer();
  if (resetElapsed) {
    startedAt = 0;
    elapsedTime.textContent = "00:00";
  }
}

function finishCancelledTask() {
  finishActiveTask({ resetElapsed: true });
  clearProcessingDetails();
  setSubmitting(false);
  setUi(labelByStatus.idle, "等待一条音乐单曲链接。", "idle");
  updateUrlState();
  urlInput.focus({ preventScroll: true });
}

function apiErrorMessage(data, status) {
  if (typeof data?.error === "string" && data.error.trim()) {
    return data.error;
  }
  const details = Array.isArray(data?.detail) ? data.detail : [];
  const fieldNames = details.flatMap((item) => Array.isArray(item?.loc) ? item.loc : []);
  if (fieldNames.includes("track_url") || fieldNames.includes("spotify_url")) {
    return "音乐链接过长，请检查是否粘贴了多余内容。";
  }
  if (fieldNames.includes("search_query")) {
    return "补充的歌名和歌手信息过长，请缩短后重试。";
  }
  if (status === 422) {
    return "输入内容不符合要求，请检查后重试。";
  }
  return "服务暂时无法处理这个请求，请稍后重试。";
}

async function readApiPayload(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function createApiError(data, status) {
  const error = new Error(apiErrorMessage(data, status));
  error.code = data?.code || data?.error_code || (status === 429 ? "RATE_LIMITED" : "");
  error.retryable = typeof data?.retryable === "boolean" ? data.retryable : undefined;
  return error;
}

function setSubmitting(running, retry = false) {
  isRunning = running;
  form.setAttribute("aria-busy", String(running));
  urlInput.readOnly = running;
  searchInput.readOnly = running;
  const original = audioFormatSelect.value !== "mp3";
  const native = audioFormatSelect.value === "native";
  const action = native ? "仅下载 320 或无损" : original ? "保留原始音轨" : "生成 MP3";
  audioOptionGrid.classList.toggle("is-original", original);
  audioFormatSelect.disabled = running;
  audioBitrateSelect.disabled = running || original;
  audioSampleRateSelect.disabled = running || original;
  toolTitle.textContent = "粘贴音乐链接，" + action;
  audioNote.textContent = native
    ? "只保存通过校验的原生 320 kbps MP3 或无损文件。没有合格音源时停止。"
    : original
    ? "Spotify 优先查找原生 320 kbps MP3 或无损文件。没有时保留可用原始音轨，显示实际码率，全程免转码。"
    : mp3Note;
  pasteButton.disabled = running;
  submitButton.classList.toggle("is-running", running);
  if (!running) {
    isCancelling = false;
    setCancelActionVisible(false);
    cancelTaskButton.disabled = false;
    cancelTaskButton.textContent = "取消任务";
  }

  submitButton.querySelector(".button-copy small").textContent = retry
    ? "检查或更换链接"
    : "开始严格匹配";
  submitButton.querySelector(".button-copy strong").textContent = retry
    ? "重新生成"
    : action;

  if (running) {
    setButtonProgress(Number(submitButton.dataset.progress) || 0);
  } else {
    submitButton.setAttribute("aria-label", retry ? "重新生成" : action);
    setButtonProgress(0, false);
  }

  syncSubmitAvailability();
}

function setUi(label, text, status) {
  const previousProgress = Number(progressbar.getAttribute("aria-valuenow")) || 0;
  const preserveProgress = status === "error" || status === "reconnecting";
  const progress = preserveProgress ? previousProgress : (meterByStatus[status] ?? 0);

  statusPanel.dataset.status = status;
  stateText.textContent = label;
  message.textContent = text;
  statusAnnouncement.textContent = `${label}。${text}`;
  statusDetail.textContent = detailByStatus[status] || "";
  progressLabel.textContent = progressLabelByStatus[status] || "处理中";
  progressbar.setAttribute("aria-valuenow", String(progress));
  progressbar.setAttribute("aria-valuetext", `${progressLabel.textContent}，${progress}%`);
  meterFill.style.width = `${progress}%`;
  setButtonProgress(progress);
  updateStages(status);
}

function setButtonProgress(progress, announce = true) {
  const safeProgress = Math.max(0, Math.min(100, Math.round(Number(progress) || 0)));
  submitButton.dataset.progress = String(safeProgress);
  submitButton.style.setProperty("--button-progress", `${safeProgress}%`);
  buttonProgressValue.textContent = `${safeProgress}%`;
  if (announce && isRunning) {
    submitButton.setAttribute("aria-label", `生成进度 ${safeProgress}%`);
  }
}

function updateStages(status) {
  const previousActiveIndex = stages.findIndex((stage) => stage.classList.contains("is-active"));
  const currentIndex = status === "error" || status === "reconnecting"
    ? Math.max(previousActiveIndex, 0)
    : (stageIndexByStatus[status] ?? -1);

  stages.forEach((stage, index) => {
    stage.classList.toggle("is-complete", status === "done" || currentIndex > index);
    stage.classList.toggle("is-active", status !== "done" && index === currentIndex);
  });
}

function updateUrlState() {
  const assessment = assessUrl(urlInput.value);
  if (!isRunning && !formatChosen) {
    const format = assessment.platform === "Spotify" ? "original" : "mp3";
    if (audioFormatSelect.value !== format) {
      audioFormatSelect.value = format;
      setSubmitting(false);
    }
  }
  const auto = assessment.platform === "Spotify" && audioFormatSelect.value === "original";
  setUrlFeedback(auto ? "Spotify 单曲 · 无损或原生 320 优先" : assessment.label, assessment.tone);
  urlInput.setCustomValidity(assessment.valid || !urlInput.value.trim() ? "" : assessment.label);
  syncSubmitAvailability(assessment);
}

function syncSubmitAvailability(assessment = assessUrl(urlInput.value)) {
  submitButton.disabled = isRunning || !assessment.valid;
  submitButton.setAttribute("aria-disabled", String(submitButton.disabled));
}

function assessUrl(rawValue) {
  const value = rawValue.trim();
  if (!value) {
    return { valid: false, tone: "neutral", label: "等待链接" };
  }

  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    return { valid: false, tone: "error", label: "链接还不完整" };
  }

  if (!['http:', 'https:'].includes(parsed.protocol)) {
    return { valid: false, tone: "error", label: "请使用 http 或 https 链接" };
  }

  const host = parsed.hostname.toLowerCase();
  const pathAndHash = `${parsed.pathname}${parsed.hash}`.toLowerCase();
  const knownPlatform = getKnownPlatform(host);
  const trackChecks = {
    Spotify: parsed.pathname.includes("/track/"),
    网易云音乐: pathAndHash.includes("/song") && (parsed.search.includes("id=") || parsed.hash.includes("id=")),
    "YouTube Music": parsed.pathname === "/watch" && parsed.searchParams.has("v"),
    Deezer: parsed.pathname.includes("/track/"),
  };

  if (knownPlatform && !trackChecks[knownPlatform]) {
    return { valid: false, tone: "error", label: `${knownPlatform}：请换成单曲页面` };
  }

  if (knownPlatform) {
    return { valid: true, tone: "success", platform: knownPlatform, label: `已识别：${knownPlatform} 单曲` };
  }

  return { valid: true, tone: "working", label: "将尝试跨平台识别" };
}

function getKnownPlatform(host) {
  if (host === "open.spotify.com") {
    return "Spotify";
  }
  if (host === "music.163.com" || host.endsWith(".music.163.com")) {
    return "网易云音乐";
  }
  if (host === "music.youtube.com") {
    return "YouTube Music";
  }
  if (host === "deezer.com" || host.endsWith(".deezer.com")) {
    return "Deezer";
  }
  return "";
}

function setUrlValue(value) {
  urlInput.value = value.trim();
  updateUrlState();
  urlInput.focus();
}

function setUrlFeedback(text, tone = "neutral") {
  if (urlFeedback.textContent !== text) {
    urlFeedback.textContent = text;
  }
  urlFeedback.dataset.tone = tone;
}

function extractFirstUrl(text = "") {
  const match = text.trim().match(/https?:\/\/[^\s<>"']+/i);
  return match ? match[0].replace(/[),.;，。；）]+$/, "") : "";
}

function startElapsedTimer(startTime = Date.now()) {
  stopElapsedTimer();
  startedAt = Number(startTime) || Date.now();
  updateElapsedTime();
  elapsedTimer = window.setInterval(updateElapsedTime, 1000);
}

function stopElapsedTimer() {
  if (elapsedTimer !== null) {
    window.clearInterval(elapsedTimer);
    elapsedTimer = null;
  }
}

function updateElapsedTime() {
  if (!startedAt) {
    elapsedTime.textContent = "00:00";
    return;
  }
  const totalSeconds = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
  const minutes = Math.floor(totalSeconds / 60).toString().padStart(2, "0");
  const seconds = (totalSeconds % 60).toString().padStart(2, "0");
  elapsedTime.textContent = `${minutes}:${seconds}`;
}

function resetForNewTask() {
  finishActiveTask({ resetElapsed: true });
  form.reset();
  formatChosen = false;
  setAdvancedOptionsOpen(false);
  dragDepth = 0;
  inputDeck.dataset.drop = "false";
  dropOverlay.hidden = true;
  clearResultState();
  clearProcessingDetails();
  setSubmitting(false);
  setUi(labelByStatus.idle, "等待一条音乐单曲链接。", "idle");
  updateUrlState();
  inputDeck.scrollIntoView({ behavior: preferredScrollBehavior(), block: "center" });
  urlInput.focus({ preventScroll: true });
}

function saveActiveJob(job) {
  try {
    window.sessionStorage.setItem(activeJobStorageKey, JSON.stringify(job));
  } catch {
    // Some private browser modes disable storage; the live task still works.
  }
}

function loadActiveJob() {
  try {
    const value = window.sessionStorage.getItem(activeJobStorageKey);
    return value ? JSON.parse(value) : null;
  } catch {
    return null;
  }
}

function clearActiveJob() {
  try {
    window.sessionStorage.removeItem(activeJobStorageKey);
  } catch {
    // Storage is optional and must not block the main flow.
  }
}

function restoreActiveJob() {
  const activeJob = loadActiveJob();
  if (!activeJob?.jobId || !activeJob.trackUrl) {
    return false;
  }

  urlInput.value = activeJob.trackUrl;
  searchInput.value = activeJob.searchQuery || "";
  formatChosen = activeJob.formatChosen ?? true;
  audioFormatSelect.value = activeJob.qualityMode === "strict" ? "native" : activeJob.keepOriginal ? "original" : "mp3";
  audioBitrateSelect.value = activeJob.bitrate || "0";
  audioSampleRateSelect.value = activeJob.sampleRate || "0";
  updateUrlState();
  setUi("恢复中", "正在接回刷新前的处理任务。", "queued");
  statusDetail.textContent = "任务仍在本机后台运行，页面会继续读取它的最新状态。";
  setSubmitting(true);
  startElapsedTimer(activeJob.startedAt);
  currentJobId = activeJob.jobId;
  currentJobToken = activeJob.jobToken || null;
  taskRunId += 1;
  setCancelActionVisible(true);
  pollFailureCount = 0;
  pollJob(activeJob.jobId, currentJobToken, taskRunId);
  return true;
}

function renderHistory(items = []) {
  const uniqueItems = items.filter((item, index) => item && item !== items[index - 1]);
  historyList.replaceChildren(
    ...uniqueItems.map((item) => {
      const li = document.createElement("li");
      li.textContent = item;
      return li;
    }),
  );
}

function renderResult(result, jobId, jobToken) {
  const format = String(result.audio_output_format || "mp3").toUpperCase();
  fileBadge.textContent = format;
  outputFormat.textContent = "输出 " + format;
  downloadLabels.forEach((label) => { label.textContent = format + " ↓"; });
  resultTitle.textContent = result.title;
  resultTitle.title = result.title;
  trackTitle.textContent = result.artist || "未知歌手";
  sourceAudioSpec.textContent = formatSourceAudioSpec(result);
  outputAudioSpec.textContent = formatOutputAudioSpec(result);
  renderSourceDetails(result);
  completedDownload = result.download_method === "POST"
    ? {
        url: result.download_url,
        fileName: result.file_name,
        jobId,
        jobToken,
      }
    : null;
  protectedDownloadButton.hidden = !completedDownload;
  downloadLink.hidden = Boolean(completedDownload);
  if (completedDownload) {
    downloadLink.removeAttribute("href");
    downloadLink.removeAttribute("download");
  } else {
    downloadLink.href = result.download_url;
    downloadLink.download = result.file_name;
  }
  resultExpiry.dataset.tone = "neutral";
  resultExpiry.textContent = "本地文件最多保留 24 小时，请及时下载。";

  if (result.thumbnail_url) {
    cover.src = result.thumbnail_url;
    cover.alt = `${result.title} 的专辑封面`;
    cover.hidden = false;
  } else {
    cover.removeAttribute("src");
    cover.alt = "";
    cover.hidden = true;
  }

  resultPanel.classList.remove("hidden");
  appCard.classList.add("has-result");
}

function saveBlob(blob, fileName) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function renderSourceDetails(result) {
  const providers = {
    provider_incompetech: ["Incompetech", "https://incompetech.com/"],
    provider_commons: ["Wikimedia Commons", "https://commons.wikimedia.org/"],
    provider_scott_buckley: ["Scott Buckley · CC BY 4.0", "https://www.scottbuckley.com.au/"],
    provider_audius: ["Audius", "https://audius.co/"],
    provider_free_to_use: ["Free To Use · 查看署名要求", "https://freetouse.com/"],
    provider_netease: ["网易云音乐", "https://music.163.com/song?id="],
  };
  const provider = providers[result.matched_source];
  sourceProvider.removeAttribute("href");
  sourceProvider.textContent = "";
  if (provider && result.source_url?.startsWith(provider[1])) {
    sourceProvider.href = result.source_url;
    sourceProvider.textContent = provider[0] + " ↗";
  }
  const notes = [];
  const sources = {
    provider_library: "个人曲库",
    youtube_music: "YouTube Music",
    youtube_music_spotdl: "YouTube Music",
    songlink_youtube_music: "YouTube Music",
    youtube_official: "YouTube",
    soundcloud: "SoundCloud",
    netease: "网易云音乐",
  };
  if (result.metadata_source === "spotify" && ["native", "original"].includes(result.audio_output_mode)
      && sources[result.matched_source]) {
    notes.push(sources[result.matched_source]);
  }
  if (result.isrc_verified) notes.push("录音编号一致");
  if (result.audio_output_mode === "native") {
    notes.push("原文件校验通过");
  } else if (result.audio_output_mode === "original" && result.metadata_source === "spotify") {
    notes.push(result.quality_search_incomplete ? "部分来源暂不可用，已保留当前音质" : "未找到原生 320 或无损，已保留当前音质");
  }
  sourceQuality.textContent = notes.join(" · ");
  sourceDetails.hidden = !sourceProvider.textContent && !notes.length;
}

function formatSourceAudioSpec(result) {
  const parts = [];
  const format = String(result.source_audio_format || "").split(",")[0].toUpperCase();
  const codec = String(result.source_audio_codec || "").toUpperCase();
  if (format) parts.push(format);
  if (codec && codec !== format) parts.push(codec);
  if (result.source_audio_bit_depth) parts.push(result.source_audio_bit_depth + " bit");
  if (result.source_audio_channels) parts.push(result.source_audio_channels + " 声道");
  if (result.source_audio_bitrate_kbps) parts.push(`约 ${result.source_audio_bitrate_kbps} kbps`);
  if (result.source_audio_sample_rate_hz) parts.push(formatSampleRate(result.source_audio_sample_rate_hz));
  return parts.length ? parts.join(" · ") : "来源未提供完整规格";
}

function formatOutputAudioSpec(result) {
  const parts = [];
  const bitrate = Number(result.audio_bitrate_kbps);
  const sampleRate = Number(result.audio_sample_rate_hz);
  if (result.audio_output_mode === "native") {
    return result.source_audio_codec === "mp3" ? "320 kbps · 原始 MP3" : "无损编码 · 原文件";
  }
  if (Number.isFinite(bitrate) && bitrate > 0) parts.push(`${bitrate} kbps`);
  if (Number.isFinite(sampleRate) && sampleRate > 0) parts.push(formatSampleRate(sampleRate));
  if (result.audio_output_mode === "copy" || result.audio_output_mode === "original") parts.push("免转码");
  if (!parts.length) return "未提供输出规格";
  if (result.audio_output_mode === "smart") parts.push("智能选择");
  if (result.audio_output_mode === "manual") parts.push("手动设置");
  return parts.join(" · ");
}

function formatSampleRate(value) {
  const khz = Number(value) / 1000;
  return `${Number.isInteger(khz) ? khz : khz.toFixed(1)} kHz`;
}

function preferredScrollBehavior() {
  return prefersReducedMotion() ? "auto" : "smooth";
}

function prefersReducedMotion() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

initializeAccess();
