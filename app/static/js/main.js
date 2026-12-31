const config = window.appConfig || {};
const gridEl = document.getElementById("grid");
const toastContainer = document.getElementById("toast-container");
const debugPanel = document.getElementById("debug-panel");
const btnDebug = document.getElementById("btn-debug");
const btnDebugClose = document.getElementById("btn-debug-close");
const btnDebugRefresh = document.getElementById("btn-debug-refresh");
const toolsMenu = document.getElementById("tools-menu");
const roundStats = document.getElementById("round-stats");
const roundInfo = document.getElementById("round-info");
const roundInfoPanel = document.getElementById("round-info-panel");
const roundInfoLabel = document.getElementById("round-info-label");
const statusText = document.getElementById("status-text");
const gridPreset = document.getElementById("grid-preset");
const gridCustomValue = document.getElementById("grid-custom-value");
const gridCountInput = document.getElementById("grid-count");
const gridCustom = document.getElementById("grid-custom");
const themeSelect = document.getElementById("theme-select");
const filterSelect = document.getElementById("filter-mode");

const blurBackdrop = document.getElementById("blur-backdrop");
const blurLayerA = blurBackdrop ? blurBackdrop.querySelector(".layer-a") : null;
const blurLayerB = blurBackdrop ? blurBackdrop.querySelector(".layer-b") : null;

const dbgRange = document.getElementById("dbg-range");
const btnNext = document.getElementById("btn-next");
const btnPrev = document.getElementById("btn-prev");

let assets = [];
let markState = {}; // assetId -> 'delete' | 'album' | 'none'
let currentCount =
  Number(config.gridCount) ||
  (config.gridRows && config.gridCols ? config.gridRows * config.gridCols : 6);
let currentFilter = config.filterMode || "exclude-prescreen";
let currentTheme = config.theme || "rainbow";
let blurActive = 0;
let blurCurrentUrl = null;
let blurRequest = null;
let isPreviousView = false;
let prevAvailable = false;
const wipeDirections = ["left", "right", "up", "down"];

function pickWipeDirection() {
  return wipeDirections[Math.floor(Math.random() * wipeDirections.length)];
}

function clearWipeClasses(card) {
  card.classList.remove(
    "wipe-in",
    "wipe-out",
    "wipe-left",
    "wipe-right",
    "wipe-up",
    "wipe-down",
    "delete-out",
    "fav-out"
  );
}

function applyWipeIn(card) {
  clearWipeClasses(card);
  const dir = pickWipeDirection();
  card.classList.add("wipe-in", `wipe-${dir}`);
}

function applyWipeOut(card) {
  clearWipeClasses(card);
  const dir = pickWipeDirection();
  card.classList.add("wipe-out", `wipe-${dir}`);
}

function applyShatterOut(card) {
  clearWipeClasses(card);
  card.classList.remove("zoomed-150", "zoomed-200", "zoomed-300");
  card.dataset.scale = "1";
  card.classList.add("delete-out");
}

function applyFavOut(card) {
  clearWipeClasses(card);
  card.classList.remove("zoomed-150", "zoomed-200", "zoomed-300");
  card.dataset.scale = "1";
  card.classList.add("fav-out");
}

async function wipeOutGrid(mode = "normal") {
  const cards = [...gridEl.querySelectorAll(".card")];
  if (!cards.length) return;
  gridEl.classList.add("round-leaving");
  let delay = 450;
  cards.forEach((card) => {
    if (mode === "special") {
      const state = markState[card.dataset.id] || "none";
      if (state === "delete") {
        applyShatterOut(card);
        delay = Math.max(delay, 550);
        return;
      }
      if (state === "album") {
        applyFavOut(card);
        delay = Math.max(delay, 550);
        return;
      }
    }
    applyWipeOut(card);
  });
  await sleep(delay);
  // Release video connections as soon as the exit is invisible, before the
  // next round request competes with long-running streams for browser slots.
  if (gridEl.firstElementChild === cards[0] && gridEl.classList.contains("round-leaving")) {
    previews.forEach((preview) => preview.stop());
  }
}

function revealGrid() {
  // Allow the browser to paint the new layout at zero opacity before fading in.
  requestAnimationFrame(() => requestAnimationFrame(() => {
    gridEl.classList.remove("round-leaving");
  }));
}

function restoreGrid() {
  gridEl.querySelectorAll(".card").forEach(clearWipeClasses);
  syncPreviews();
  revealGrid();
}

function filterModeLabel(mode) {
  if (mode === "exclude-prescreen") return "预筛相册除外";
  if (mode === "exclude-albums") return "所有相册照片除外";
  return "全部媒体";
}

const themeOptions = ["rainbow", "gradient", "blur"];

function syncGridPresetUI() {
  const count = String(currentCount);
  const hasPreset = [...gridPreset.options].some(
    (option) => option !== gridCustomValue && option.value === count
  );
  gridCustomValue.hidden = hasPreset;
  gridCustomValue.disabled = hasPreset;
  gridCustomValue.value = hasPreset ? "" : count;
  gridCustomValue.textContent = `${count} 张`;
  if (gridCustom.hidden) gridPreset.value = count;
}

function closeCustomCount() {
  gridCustom.hidden = true;
  syncGridPresetUI();
}

// A load event can precede rasterization on mobile. If decode() is unavailable
// or rejects a usable image, keep the normal load-event fallback.
async function decodeImage(img) {
  try {
    await img.decode?.();
  } catch {
    // A detached or superseded request is checked again by the caller.
  }
}

function updateBlurBackground(list = assets) {
  const first = currentTheme === "blur" && list.find((item) => item?.id);
  const nextUrl = first ? "/thumb/" + encodeURIComponent(first.id) : null;
  if (blurRequest?.getAttribute("src") === nextUrl) return;
  if (blurRequest) {
    blurRequest.onload = blurRequest.onerror = null;
    blurRequest.removeAttribute("src");
    blurRequest = null;
  }
  if (!nextUrl) {
    blurCurrentUrl = null;
    blurBackdrop.classList.remove("has-image");
    return;
  }
  if (nextUrl === blurCurrentUrl) return;
  const nextLayer = blurActive === 0 ? blurLayerB : blurLayerA;
  const prevLayer = blurActive === 0 ? blurLayerA : blurLayerB;
  if (!nextLayer || !prevLayer) return;

  const img = new Image();
  blurRequest = img;
  img.onload = async () => {
    await decodeImage(img);
    if (img !== blurRequest) return;
    blurRequest = null;
    nextLayer.replaceChildren(img);
    nextLayer.classList.add("active");
    prevLayer.classList.remove("active");
    blurBackdrop.classList.add("has-image");
    blurActive = blurActive === 0 ? 1 : 0;
    blurCurrentUrl = nextUrl;
  };
  img.onerror = () => {
    blurRequest = null;
  };
  img.src = nextUrl;
}

function applyTheme(theme) {
  const next = themeOptions.includes(theme) ? theme : "rainbow";
  themeOptions.forEach((t) => document.body.classList.remove(`theme-${t}`));
  document.body.classList.add(`theme-${next}`);
  currentTheme = next;
  if (themeSelect) themeSelect.value = next;
  updateBlurBackground();
  renderDebugConfig();
}


function computeGridColumns(count) {
  const gridWidth = gridEl.clientWidth || (gridEl.parentElement ? gridEl.parentElement.clientWidth : 0) || window.innerWidth;
  const gridHeight = gridEl.clientHeight || window.innerHeight || 1;
  const gap = parseFloat(getComputedStyle(gridEl).gap) || 8;
  // Fit both dimensions, while keeping dense batches large enough to review.
  const minCardWidth = gridWidth <= 600 ? 100 : 140;
  const maxCols = Math.max(1, Math.min(count, Math.floor((gridWidth + gap) / (minCardWidth + gap))));
  const targetAspect = gridWidth <= 600 ? 1 : 4 / 3;
  let bestCols = 1;
  let bestScore = Infinity;
  for (let cols = 1; cols <= maxCols; cols += 1) {
    const rows = Math.ceil(count / cols);
    const width = (gridWidth - gap * (cols - 1)) / cols;
    const height = Math.max(76, (gridHeight - gap * (rows - 1)) / rows);
    const emptyFraction = (cols * rows - count) / count;
    const overflow = Math.max(0, (rows * 76 + gap * (rows - 1) - gridHeight) / gridHeight);
    const score = Math.abs(Math.log(width / height / targetAspect)) + emptyFraction * 0.8 + overflow;
    if (score < bestScore) {
      bestScore = score;
      bestCols = cols;
    }
  }
  return bestCols;
}

function applyGridLayout() {
  const count = gridEl.children.length || currentCount;
  const cols = computeGridColumns(count);
  gridEl.style.setProperty("--grid-cols", String(cols));
  gridEl.style.setProperty("--grid-rows", String(Math.ceil(count / cols)));
  gridEl.lastElementChild?.classList.toggle("orphan", cols > 1 && count > cols && count % cols === 1);
}

function toast(message, type = "success", timeout = 2400) {
  if (type !== "error") return;
  const div = document.createElement("div");
  div.className = `toast ${type}`;
  div.textContent = message;
  toastContainer.appendChild(div);
  setTimeout(() => {
    div.style.opacity = "0";
    div.style.transform = "translateX(20px)";
  }, timeout - 400);
  setTimeout(() => div.remove(), timeout);
}

function updateStatus(text, compactLabel = "统计") {
  statusText.textContent = text;
  statusText.title = text;
  roundInfoLabel.textContent = compactLabel;
}

function updateRoundStatus(data, info) {
  document.getElementById("seen-count").textContent = data.seen_count ?? "—";
  document.getElementById("deleted-total").textContent = data.deleted_total ?? 0;
  document.getElementById("favorited-total").textContent = data.favorited_total ?? 0;
  updateStatus(info.join(" · "));
}


function showMissingPlaceholder(card, label = "资源不可用") {
  if (card.querySelector(".missing-placeholder")) return;
  const sands = card.querySelectorAll(".sand-placeholder");
  sands.forEach(fadeOutSand);
  const placeholder = document.createElement("div");
  placeholder.className = "missing-placeholder";
  placeholder.textContent = label;
  card.appendChild(placeholder);
  requestAnimationFrame(() => {
    if (placeholder.isConnected) placeholder.classList.add("visible");
  });
}

function createSandPlaceholder(text = "加载中") {
  const placeholder = document.createElement("div");
  placeholder.className = "sand-placeholder";
  const label = document.createElement("span");
  label.className = "sand-text";
  label.textContent = text;
  placeholder.appendChild(label);
  return placeholder;
}

function fadeOutSand(placeholder) {
  if (!placeholder?.isConnected || placeholder.classList.contains("fade-out")) return;
  if (!placeholder.classList.contains("visible")) {
    placeholder.remove();
    return;
  }
  // Let the placeholder fade behind the photo without another DOM change later.
  placeholder.ariaHidden = "true";
  placeholder.classList.remove("visible");
  placeholder.classList.add("fade-out");
}

async function revealCardImage(card, img) {
  if (!card.isConnected) return;
  await decodeImage(img);
  if (!card.isConnected) return;
  // Commit the decoded image before the next paint. The surface is already
  // in the grid, so it can fade in without toggling the image's visibility.
  if (card.dataset.kind !== "photo" && img.naturalHeight) {
    card.style.setProperty("--cover-ratio", img.naturalWidth / img.naturalHeight);
  }
  card.querySelector(".media-surface").prepend(img);
  card.classList.add("img-loaded");
  fadeOutSand(card.querySelector(".sand-placeholder"));
  previews.get(card)?.coverReady();
}

function loadCardCover(card) {
  const img = new Image();
  img.className = "cover";
  img.alt = card.querySelector(".meta").textContent;
  img.decoding = "async";
  img.addEventListener("load", () => revealCardImage(card, img), { once: true });
  img.addEventListener("error", () => {
    if (!card.isConnected) return;
    showMissingPlaceholder(card, "封面不可用");
    previews.get(card)?.coverReady();
  }, { once: true });
  img.src = "/thumb/" + encodeURIComponent(card.dataset.id);
}

function applyMarkVisual(card, badge, state) {
  card.classList.remove("selected-delete", "selected-fav");
  badge.classList.add("hidden");
  if (state === "delete") {
    card.classList.add("selected-delete");
    badge.textContent = "待删除";
    badge.classList.remove("hidden");
  } else if (state === "album") {
    card.classList.add("selected-fav");
    badge.textContent = "收藏到相册";
    badge.classList.remove("hidden");
  }
}

function buildSnapshotAssets() {
  return (assets || []).map((item) => ({
    id: item.id,
    fileName: item.fileName,
    createdAt: item.createdAt,
    type: item.type,
    mimeType: item.mimeType,
    livePhotoVideoId: item.livePhotoVideoId || null,
    isGif: Boolean(item.isGif),
    mark: markState[item.id] || "none",
  }));
}

async function rememberCurrentRound() {
  if (!assets.length) return;
  try {
    await fetchJSON("/api/remember-round", {
      method: "POST",
      body: JSON.stringify({
        count: currentCount,
        filter_mode: currentFilter,
        theme: currentTheme,
        theme: currentTheme,
        assets: buildSnapshotAssets(),
      }),
    });
  } catch (err) {
    console.warn("remember round failed", err);
  }
}

async function rememberForwardRound() {
  if (!assets.length) return;
  try {
    await fetchJSON("/api/remember-forward", {
      method: "POST",
      body: JSON.stringify({
        count: currentCount,
        filter_mode: currentFilter,
        theme: currentTheme,
        assets: buildSnapshotAssets(),
      }),
    });
  } catch (err) {
    console.warn("remember forward failed", err);
  }
}

function applyRoundSettings(data) {
  if (data?.round_count) {
    currentCount = Number(data.round_count) || currentCount;
    syncGridPresetUI();
  }
  if (data?.round_filter) {
    currentFilter = data.round_filter;
    filterSelect.value = currentFilter;
  }
}

function updatePrevButtonState(data) {
  if (!btnPrev) return;
  isPreviousView = Boolean(data?.is_previous);
  prevAvailable = Boolean(data?.previous_available);
  const canPrev = prevAvailable && !isPreviousView;
  btnPrev.disabled = !canPrev;
}

function beginLoading(btn) {
  if (!btn) return;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
}

function endLoading(btn, finalDisabled = false) {
  btn.disabled = finalDisabled;
  btn.removeAttribute("aria-busy");
}

function attachPinchZoom(card, img) {
  let startDistance = 0;
  let pinching = false;
  let suppressClick = false;
  let releaseTimer;
  let clickTimer;
  const distance = (touches) => Math.hypot(
    touches[0].clientX - touches[1].clientX,
    touches[0].clientY - touches[1].clientY
  );
  card.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 2 ||
        ![...event.touches].every((touch) => card.contains(touch.target))) return;
    event.preventDefault();
    clearTimeout(releaseTimer);
    clearTimeout(clickTimer);
    pinching = true;
    suppressClick = true;
    startDistance = Math.max(1, distance(event.touches));
    const rect = img.getBoundingClientRect();
    const x = (event.touches[0].clientX + event.touches[1].clientX) / 2;
    const y = (event.touches[0].clientY + event.touches[1].clientY) / 2;
    card.classList.remove("zoomed-150", "zoomed-200", "zoomed-300");
    card.dataset.scale = "1";
    img.style.transformOrigin = `${((x - rect.left) / rect.width) * 100}% ${((y - rect.top) / rect.height) * 100}%`;
    card.classList.add("pinching");
  }, { passive: false });
  card.addEventListener("touchmove", (event) => {
    if (!pinching) return;
    event.preventDefault();
    if (event.touches.length !== 2) return;
    const scale = Math.max(1, Math.min(4, distance(event.touches) / startDistance));
    img.style.transform = `scale(${scale})`;
  }, { passive: false });
  const release = (event) => {
    if (pinching && (event.touches.length !== 2 || event.type === "touchcancel")) {
      pinching = false;
      card.classList.remove("pinching");
      img.style.transform = "";
      // Preserve the pinch origin until the return transition has finished.
      releaseTimer = setTimeout(() => {
        img.style.transformOrigin = "";
      }, 360);
    }
    if (suppressClick && !event.touches.length) {
      event.preventDefault();
      clickTimer = setTimeout(() => { suppressClick = false; }, 400);
    }
  };
  card.addEventListener("touchend", release, { passive: false });
  card.addEventListener("touchcancel", release, { passive: false });
  card.addEventListener("click", (event) => {
    if (!suppressClick) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
}

function mediaKind(item) {
  const mime = (item.mimeType || "").toLowerCase().split(";")[0];
  if (item.livePhotoVideoId) return "live";
  if (item.type?.toUpperCase() === "VIDEO" || mime.startsWith("video/") ||
      /\.(mp4|m4v|mov|webm|mkv|avi|3gp|mts|m2ts|mpg|mpeg|wmv)$/i.test(item.fileName)) return "video";
  if (item.isGif || mime === "image/gif" || /\.gif$/i.test(item.fileName)) return "gif";
  return "photo";
}

const mediaLabels = { video: "视频", live: "实况照片", gif: "GIF" };
const previews = new Map();

function syncPreviews() {
  previews.forEach((preview) => preview.sync());
}

function attachPreview(card, surface, item, kind) {
  const isVideo = kind !== "gif";
  const source = isVideo
    ? "/video/" + encodeURIComponent(item.livePhotoVideoId || item.id)
    : "/media/" + encodeURIComponent(item.id);
  let visible = !previewObserver;
  let player = null;
  let retry = null;
  let playedLive = false;
  let pointerX = null;
  let frame = 0;
  let pendingSeek = null;
  let resumeTime = 0;

  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
    pendingSeek = pointerX = null;
    retry?.remove();
    retry = null;
    if (!player) return;
    const old = player;
    player = null;
    if (isVideo) {
      if (!old.ended && !playedLive) resumeTime = old.currentTime;
      old.pause();
    }
    old.removeAttribute("src");
    if (isVideo) old.load();
    old.remove();
    surface.classList.remove("playing");
    card.style.removeProperty("--play-ratio");
  }

  function seek() {
    const node = player;
    if (!node || node.seeking || pendingSeek === null || !Number.isFinite(node.duration)) return;
    const time = Math.min(node.duration * pendingSeek, Math.max(0, node.duration - 0.01));
    pendingSeek = null;
    node.currentTime = time;
  }

  function scrub() {
    frame = 0;
    if (pointerX === null || !player || !player.videoWidth) return;
    // Letterboxing and zoom change the actual horizontal extent of the video.
    const rect = surface.getBoundingClientRect();
    const width = Math.min(rect.width, rect.height * player.videoWidth / player.videoHeight);
    if (!width) return;
    const left = rect.left + (rect.width - width) / 2;
    pendingSeek = Math.max(0, Math.min(1, (pointerX - left) / width));
    seek();
  }

  function play(node) {
    node.play().catch((error) => {
      if (player === node && pointerX === null && error.name !== "AbortError") {
        showRetry(node);
      }
    });
  }

  function showRetry(node) {
    if (player !== node) return;
    stop();
    // A user gesture can unlock playback in restrictive mobile WebViews.
    retry = document.createElement("button");
    retry.className = "preview-retry";
    retry.textContent = isVideo ? "播放" : "重试";
    retry.setAttribute("aria-label", "重试播放" + mediaLabels[kind]);
    retry.addEventListener("click", (event) => {
      event.stopPropagation();
      stop();
      start();
    });
    card.appendChild(retry);
  }

  function start() {
    const node = document.createElement(isVideo ? "video" : "img");
    player = node;
    node.className = "motion";
    node.setAttribute("aria-hidden", "true");
    function showFrame() {
      if (player !== node || !card.isConnected || surface.classList.contains("playing")) return;
      const ratio = isVideo ? node.videoWidth / node.videoHeight : node.naturalWidth / node.naturalHeight;
      if (Number.isFinite(ratio) && ratio > 0) card.style.setProperty("--play-ratio", ratio);
      surface.classList.add("playing");
      fadeOutSand(card.querySelector(".sand-placeholder"));
    }
    node.addEventListener("error", () => showRetry(node));
    if (isVideo) {
      node.defaultMuted = node.muted = true;
      node.playsInline = true;
      node.preload = "auto";
      node.loop = kind === "video" || touchPlayback.matches;
      node.setAttribute("webkit-playsinline", "");
      node.disablePictureInPicture = true;
      node.addEventListener("loadedmetadata", () => {
        if (node !== player) return;
        if (pointerX !== null) scrub();
        else if (resumeTime > 0 && resumeTime < node.duration) node.currentTime = resumeTime;
      });
      // "playing" can fire before the compositor has received a video frame.
      // Subscribe once, including when the first frame comes from a paused seek.
      if (node.requestVideoFrameCallback) {
        node.requestVideoFrameCallback(showFrame);
      } else {
        const afterPaint = () => requestAnimationFrame(() => requestAnimationFrame(showFrame));
        node.addEventListener("playing", afterPaint, { once: true });
        node.addEventListener("seeked", afterPaint, { once: true });
      }
      node.addEventListener("seeked", () => {
        if (player !== node || pointerX === null) return;
        seek(); // Drop intermediate pointer samples while a seek is in flight.
      });
      node.addEventListener("ended", () => {
        if (node !== player || pointerX !== null || node.loop) return;
        playedLive = true;
        resumeTime = 0;
        sync();
      });
    } else {
      node.addEventListener("load", async () => {
        await decodeImage(node);
        showFrame();
      }, { once: true });
    }
    surface.appendChild(node);
    node.src = source;
    if (isVideo && pointerX === null) play(node);
  }

  function sync() {
    const loop = kind === "video" || touchPlayback.matches;
    if (!visible || document.hidden) {
      stop();
    } else if (!loop && playedLive && pointerX === null) {
      // A short Live Photo may finish before its still has decoded.
      if (card.classList.contains("img-loaded") || card.querySelector(".missing-placeholder")) stop();
    } else if (!player && !retry && card.isConnected) {
      start();
    } else if (isVideo && player) {
      player.loop = loop;
    }
  }

  if (isVideo) {
    card.addEventListener("pointermove", (event) => {
      if (event.pointerType !== "mouse" || touchPlayback.matches || retry || !visible) return;
      if (pointerX === null) player?.pause();
      pointerX = event.clientX;
      if (!player) sync();
      if (!frame) frame = requestAnimationFrame(scrub);
    });
    const leave = () => {
      if (pointerX === null) return;
      pointerX = pendingSeek = null;
      if (playedLive && !touchPlayback.matches) sync();
      else if (player) play(player);
    };
    card.addEventListener("pointerleave", leave);
    card.addEventListener("pointercancel", leave);
  }
  previews.set(card, {
    stop, sync,
    coverReady() { if (playedLive && player) sync(); },
    setVisible(value) { visible = value; sync(); },
  });
  previewObserver?.observe(card);
  sync();
}

function syncNextAction() {
  const marked = Object.values(markState).some((state) => state !== "none");
  btnNext.classList.toggle("has-marks", marked);
  btnNext.setAttribute("aria-label", marked ? "下一轮（执行标记）" : "下一轮");
}

function renderGrid(list) {
  gridEl.classList.add("round-leaving");
  previewObserver?.disconnect();
  coverObserver?.disconnect();
  previews.forEach((preview) => preview.stop());
  previews.clear();
  gridEl.replaceChildren();
  const dense = list.length > 12;
  gridEl.classList.toggle("dense", dense);
  markState = {};
  updateBlurBackground(list);
  const fragment = document.createDocumentFragment();

  list.forEach((item) => {
    const initialMark = item.mark || "none";
    markState[item.id] = initialMark;
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.id = item.id;
    applyWipeIn(card);

    const kind = mediaKind(item);
    card.dataset.kind = kind;
    if (kind !== "photo") {
      const dot = document.createElement("span");
      dot.className = "media-dot";
      dot.title = mediaLabels[kind];
      dot.setAttribute("role", "img");
      dot.setAttribute("aria-label", dot.title);
      card.appendChild(dot);
    }
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = item.fileName || item.id;

    const badge = document.createElement("div");
    badge.className = "badge hidden";
    card.appendChild(badge);

    if (item.missing) {
      showMissingPlaceholder(card);
      card.appendChild(meta);
      applyMarkVisual(card, badge, initialMark);
      fragment.appendChild(card);
      return;
    }

    const sand = createSandPlaceholder();
    card.appendChild(sand);
    const surface = document.createElement("div");
    surface.className = "media-surface";
    card.append(surface, meta);
    if (coverObserver && dense) {
      card.classList.add("deferred");
      coverObserver.observe(card);
    } else {
      loadCardCover(card);
    }

    applyMarkVisual(card, badge, initialMark);

    attachPinchZoom(card, surface);
    card.addEventListener("click", () => {
      if (gridEl.hasAttribute("aria-busy")) return;
      const current = markState[item.id];
      let next = "delete";
      if (current === "delete") next = "album";
      else if (current === "album") next = "none";
      markState[item.id] = next;
      applyMarkVisual(card, badge, next);
      syncNextAction();
    });

    card.addEventListener("wheel", (e) => {
      e.preventDefault();
      const rect = card.getBoundingClientRect();
      const ox = rect.width ? ((e.clientX - rect.left) / rect.width) * 100 : 50;
      const oy = rect.height ? ((e.clientY - rect.top) / rect.height) * 100 : 50;
      const currentScale =
        card.dataset.scale === "3" ? 3 :
        card.dataset.scale === "2" ? 2 :
        card.dataset.scale === "1.5" ? 1.5 : 1;
      if (currentScale === 1) {
        const origin = `${ox}% ${oy}%`;
        card.dataset.originX = ox;
        card.dataset.originY = oy;
        card.style.transformOrigin = origin;
        surface.style.transformOrigin = origin;
      } else if (card.dataset.originX && card.dataset.originY) {
        const origin = `${card.dataset.originX}% ${card.dataset.originY}%`;
        card.style.transformOrigin = origin;
        surface.style.transformOrigin = origin;
      } else {
        card.style.transformOrigin = "50% 50%";
        surface.style.transformOrigin = "50% 50%";
      }

      if (e.deltaY < 0) {
        if (currentScale === 1) {
          card.dataset.scale = "1.5";
          card.classList.add("zoomed-150");
          card.classList.remove("zoomed-200", "zoomed-300");
        } else if (currentScale === 1.5) {
          card.dataset.scale = "2";
          card.classList.add("zoomed-200");
          card.classList.remove("zoomed-150", "zoomed-300");
        } else {
          card.dataset.scale = "3";
          card.classList.add("zoomed-300");
          card.classList.remove("zoomed-150", "zoomed-200");
        }
      } else {
        if (currentScale === 3) {
          card.dataset.scale = "2";
          card.classList.add("zoomed-200");
          card.classList.remove("zoomed-150", "zoomed-300");
        } else if (currentScale === 2) {
          card.dataset.scale = "1.5";
          card.classList.add("zoomed-150");
          card.classList.remove("zoomed-200", "zoomed-300");
        } else {
          const origin =
            card.dataset.originX && card.dataset.originY
              ? `${card.dataset.originX}% ${card.dataset.originY}%`
              : "50% 50%";
          card.style.transformOrigin = origin;
          surface.style.transformOrigin = origin;
          card.dataset.scale = "1";
          card.classList.remove("zoomed-150", "zoomed-200", "zoomed-300");

          if (card._resetOriginHandler) {
            card.removeEventListener("transitionend", card._resetOriginHandler);
          }
          const handler = () => {
            card.style.transformOrigin = "50% 50%";
            surface.style.transformOrigin = "50% 50%";
            delete card.dataset.originX;
            delete card.dataset.originY;
            card.removeEventListener("transitionend", handler);
            delete card._resetOriginHandler;
          };
          card._resetOriginHandler = handler;
          card.addEventListener("transitionend", handler);
          setTimeout(handler, 360);
        }
      }
    });

    fragment.appendChild(card);
    if (kind !== "photo") attachPreview(card, surface, item, kind);
  });

  gridEl.appendChild(fragment);
  // A first-frame class toggle can skip the CSS delay on mobile. Only show
  // placeholders still waiting for a decoded frame after the initial paint.
  const firstCard = gridEl.firstElementChild;
  setTimeout(() => {
    if (firstCard?.isConnected) {
      gridEl.querySelectorAll(".sand-placeholder:not(.fade-out)").forEach((sand) => sand.classList.add("visible"));
    }
  }, 250);
  if (!previewObserver) syncPreviews();
  syncNextAction();
  applyGridLayout();
  gridEl.parentElement.scrollTop = 0;
  revealGrid();
}

// Per-document identity, independent of tab storage and plain-HTTP support.
const galleryView = Date.now().toString(36) + Math.random().toString(36).slice(2);

async function fetchJSON(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }
  return res.json();
}

async function saveUiSettings() {
  try {
    await fetchJSON("/api/ui-settings", {
      method: "POST",
      body: JSON.stringify({
        count: currentCount,
        filter_mode: currentFilter,
        theme: currentTheme,
      }),
    });
  } catch (err) {
    console.warn("save ui settings failed", err);
  }
}

async function loadRandom() {
  updateStatus(statusText.textContent.includes("加载中…") ? statusText.textContent : "加载中...", "加载中");
  const wipePromise = wipeOutGrid();
  try {
    const data = await fetchJSON(
      `/api/random?count=${currentCount}&filter_mode=${currentFilter}&view=${galleryView}`
    );
    await wipePromise;
    applyRoundSettings(data);
    assets = data.assets || [];
    renderGrid(assets);
    updatePrevButtonState(data);
    const info = [
      `本轮 ${data.total_returned}/${data.requested}`,
      filterModeLabel(currentFilter),
    ];
    if (data.pages_used) {
      info.push(`页码 ${(data.pages_used || []).join(",")} / ${data.total_pages_considered || "?"}`);
    } else if (data.total_pages_considered) {
      info.push("共 " + data.total_pages_considered + " 页");
    }
    if (data.message) info.push(data.message);
    updateRoundStatus(data, info);
    renderDebugRange(data);
  } catch (err) {
    restoreGrid();
    updateStatus("加载失败", "失败");
    toast(`加载失败：${err.message}`, "error");
  }
}

async function refreshRound() {
  updateStatus("放弃本轮并重新抽取...", "抽取中");
  const wipePromise = wipeOutGrid();
  try {
    const data = await fetchJSON(
      `/api/refresh?count=${currentCount}&filter_mode=${currentFilter}&view=${galleryView}`,
      { method: "POST" }
    );
    await wipePromise;
    applyRoundSettings(data);
    assets = data.assets || [];
    renderGrid(assets);
    updatePrevButtonState(data);
    const info = [
      `本轮 ${data.total_returned}/${data.requested}`,
      filterModeLabel(currentFilter),
    ];
    if (data.pages_used) {
      info.push(`页码 ${(data.pages_used || []).join(",")} / ${data.total_pages_considered || "?"}`);
    } else if (data.total_pages_considered) {
      info.push("共 " + data.total_pages_considered + " 页");
    }
    if (data.message) info.push(data.message);
    updateRoundStatus(data, info);
    renderDebugRange(data);
  } catch (err) {
    restoreGrid();
    updateStatus("刷新失败", "失败");
    toast(`刷新失败：${err.message}`, "error");
  }
}

async function resetSeen() {
  if (!confirm("确定要清空已看记录吗？")) return;
  try {
    await fetchJSON("/api/reset-seen", { method: "POST" });
    await loadRandom();
  } catch (err) {
    toast(`重置失败：${err.message}`, "error");
  }
}

async function nextStep() {
  if (btnNext.disabled) return;
  const deleteIds = [];
  const albumIds = [];
  Object.entries(markState).forEach(([id, state]) => {
    if (state === "delete") deleteIds.push(id);
    if (state === "album") albumIds.push(id);
  });
  const snapshotAssets = buildSnapshotAssets();
  const wipePromise = wipeOutGrid("special");
  beginLoading(btnNext);
  scrollToTopAccelerate(900);
  try {
    await wipePromise;
    const data = await fetchJSON("/api/next?view=" + galleryView, {
      method: "POST",
      body: JSON.stringify({
        delete_ids: deleteIds,
        album_ids: albumIds,
        count: currentCount,
        filter_mode: currentFilter,
        theme: currentTheme,
        current_count: currentCount,
        current_filter: currentFilter,
        current_assets: snapshotAssets,
      }),
    });
    applyRoundSettings(data);
    assets = data.assets || [];
    renderGrid(assets);
    updatePrevButtonState(data);
    const info = [
      `本轮 ${data.total_returned}/${data.requested}`,
      filterModeLabel(currentFilter),
    ];
    if (data.pages_used) {
      info.push(`页码 ${(data.pages_used || []).join(",")} / ${data.total_pages_considered || "?"}`);
    } else if (data.total_pages_considered) {
      info.push("共 " + data.total_pages_considered + " 页");
    }
    if (data.message) info.push(data.message);
    updateRoundStatus(data, info);
    if (data.failed_delete?.length) toast(`删除失败 ${data.failed_delete.length} 张`, "error");
    if (data.failed_album?.length) toast(`加入相册失败 ${data.failed_album.length} 张`, "error");
    if (data.action_job_id) {
      watchActionJob(data.action_job_id);
    }
  } catch (err) {
    restoreGrid();
    toast(`操作失败：${err.message}`, "error");
  } finally {
    endLoading(btnNext);
  }
}

async function watchActionJob(jobId) {
  try {
    while (true) {
      await sleep(1500);
      const result = await fetchJSON(`/api/action-jobs/${jobId}`);
      if (!result.done) continue;
      if (result.failed_delete?.length) toast(`后台删除失败 ${result.failed_delete.length} 张，请检查调试日志`, "error", 6000);
      if (result.failed_album?.length) toast(`后台收藏失败 ${result.failed_album.length} 张，请检查调试日志`, "error", 6000);
      if (result.error) toast(`后台处理异常：${result.error}`, "error", 6000);
      return;
    }
  } catch (err) {
    toast(`后台结果查询失败，请检查调试日志：${err.message}`, "error", 6000);
  }
}

async function loadPrevious() {
  if (!btnPrev || btnPrev.disabled) return;
  const saving = rememberForwardRound();
  updateStatus("加载上一轮...", "加载中");
  const wipePromise = wipeOutGrid();
  beginLoading(btnPrev);
  scrollToTopAccelerate(900);
  let finalDisabled = false;
  try {
    await saving;
    const data = await fetchJSON("/api/previous");
    await wipePromise;
    applyRoundSettings(data);
    assets = data.assets || [];
    renderGrid(assets);
    updatePrevButtonState(data);
    finalDisabled = btnPrev.disabled;
    const info = [
      `本轮 ${data.total_returned}/${data.requested}`,
      filterModeLabel(currentFilter),
    ];
    if (data.message) info.push(data.message);
    updateRoundStatus(data, info);
    renderDebugRange(data);
  } catch (err) {
    restoreGrid();
    updateStatus("返回上一轮失败", "失败");
    toast(`返回上一轮失败：${err.message}`, "error");
  } finally {
    endLoading(btnPrev, finalDisabled);
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function scrollToTopAccelerate(duration = 900) {
  const start = window.scrollY || 0;
  if (start <= 0) return;
  const startTime = performance.now();
  const easeIn = (t) => t * t * t;
  function step(now) {
    const elapsed = (now - startTime) / duration;
    const t = Math.min(1, Math.max(0, elapsed));
    const eased = easeIn(t);
    window.scrollTo(0, Math.round(start * (1 - eased)));
    if (t < 1) requestAnimationFrame(step);
  }
  requestAnimationFrame(step);
}

function renderDebugConfig() {
  document.getElementById("dbg-base-url").textContent = config.immichBaseUrl || "未设置";
  document.getElementById("dbg-api-key").textContent = config.apiKeyConfigured ? "已配置" : "未配置";
  document.getElementById("dbg-grid").textContent = String(currentCount);
  const themeEl = document.getElementById("dbg-theme");
  if (themeEl) themeEl.textContent = currentTheme;
  document.getElementById("dbg-db-path").textContent = config.dbPath || "-";
}

async function loadDebugStatus() {
  const target = document.getElementById("dbg-health");
  try {
    const data = await fetchJSON("/api/debug/status");
    if (data.ok) {
      target.innerHTML = `<span class="log-status-ok">连接正常</span> (HTTP ${data.http_status || "-"})`;
    } else {
      target.innerHTML = `<span class="log-status-bad">连接异常</span> (HTTP ${data.http_status || "?"}) ${data.error || ""}`;
    }
  } catch (err) {
    target.innerHTML = `<span class="log-status-bad">请求失败</span> ${err.message}`;
  }
}

function formatLogLine(log) {
  const parts = [
    log.timestamp,
    log.method,
    log.path,
    log.status != null ? `HTTP ${log.status}` : "-",
  ];
  if (log.error) parts.push(log.error);
  if (log.correlation_id) parts.push(`cid=${log.correlation_id}`);
  const base = parts.join(" | ");
  if (log.raw_error) {
    return `${base}\n  ↳ ${JSON.stringify(log.raw_error).slice(0, 180)}`;
  }
  return base;
}

async function loadDebugLogs() {
  const target = document.getElementById("dbg-logs");
  try {
    const data = await fetchJSON("/api/debug/logs");
    if (!data.logs || !data.logs.length) {
      target.textContent = "暂无日志";
      return;
    }
    target.innerHTML = "";
    data.logs.forEach((log) => {
      const div = document.createElement("div");
      div.className = "log-line";
      div.innerHTML = formatLogLine(log).replace(/\n/g, "<br>");
      target.appendChild(div);
    });
  } catch (err) {
    target.textContent = `获取失败：${err.message}`;
  }
}

async function loadDebugDB() {
  const target = document.getElementById("dbg-db-info");
  try {
    const data = await fetchJSON("/api/debug/db");
    const parts = [
      `配置路径: ${data.db_path}`,
      `实际路径: ${data.active_db_path || data.db_path}`,
      `存在(实际): ${data.exists_active ? "是" : "否"}`,
      `存在(配置): ${data.exists_config ? "是" : "否"}`,
    ];
    if (data.size_bytes != null) parts.push(`大小: ${data.size_bytes} bytes`);
    if (data.mtime) parts.push(`修改时间: ${data.mtime}`);
    if (data.error) parts.push(`错误: ${data.error}`);
    target.textContent = parts.join(" | ");
  } catch (err) {
    target.textContent = `获取失败：${err.message}`;
  }
}

async function fixDebugDB() {
  const target = document.getElementById("dbg-db-info");
  target.textContent = "修复中...";
  try {
    const data = await fetchJSON("/api/debug/fix-db", { method: "POST" });
    if (data.success) {
      toast("数据库已修复/初始化", "success");
      loadDebugDB();
    } else {
      toast(`修复失败：${data.error || "未知错误"}`, "error");
      target.textContent = `修复失败：${data.error || "未知错误"}`;
    }
  } catch (err) {
    target.textContent = `修复失败：${err.message}`;
    toast(`修复失败：${err.message}`, "error");
  }
}

function toggleDebugPanel(show) {
  if (show === undefined) {
    debugPanel.classList.toggle("visible");
  } else if (show) {
    debugPanel.classList.add("visible");
  } else {
    debugPanel.classList.remove("visible");
  }
  if (debugPanel.classList.contains("hidden")) {
    debugPanel.classList.remove("hidden");
  }
  if (debugPanel.classList.contains("visible")) {
    renderDebugConfig();
    loadDebugStatus();
    loadDebugLogs();
    loadDebugDB();
  }
}

function closeMenu(menu) {
  menu.open = false;
  menu.querySelector("summary").focus({ preventScroll: true });
}

// All navigation paths share a lock, including the previous-round snapshot request.
async function changeRound(action) {
  if (gridEl.hasAttribute("aria-busy")) return;
  gridEl.setAttribute("aria-busy", "true");
  try {
    await action();
  } finally {
    gridEl.removeAttribute("aria-busy");
  }
}

function handleGalleryKey(event) {
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
      event.altKey || event.ctrlKey || event.metaKey) return;
  const target = event.target;
  if (!target?.closest || target.isContentEditable || target.closest("input, textarea, select, [role=textbox]") ||
      !gridCustom.hidden || toolsMenu.open || roundInfo.open || debugPanel.classList.contains("visible")) return;

  const previous = event.code === "Backquote" || ["`", "~", "～"].includes(event.key);
  if (event.shiftKey && !previous) return;
  const next = event.key === "Enter" || event.key === " ";
  const digit = /^[0-9]$/.test(event.key);
  if (!previous && !next && !digit) return;
  // Keep native Enter/Space activation for controls reached with Tab.
  if (next && target !== btnNext && target.closest("button, summary, a[href]")) return;

  event.preventDefault();
  if (event.repeat || gridEl.hasAttribute("aria-busy") || gridEl.classList.contains("round-leaving")) return;
  if (digit) {
    // DOM order is row-major even when the final card is centered.
    const index = event.key === "0" ? 9 : Number(event.key) - 1;
    gridEl.children[index]?.click();
  } else {
    (previous ? btnPrev : btnNext).click();
  }
}

document.getElementById("btn-refresh").addEventListener("click", () => changeRound(refreshRound));
document.addEventListener("keydown", handleGalleryKey);
document.getElementById("btn-reset").addEventListener("click", () => {
  closeMenu(toolsMenu);
  changeRound(resetSeen);
});
btnDebug.addEventListener("click", () => {
  closeMenu(toolsMenu);
  toggleDebugPanel(true);
  btnDebugClose.focus({ preventScroll: true });
});
btnDebugClose.addEventListener("click", () => {
  toggleDebugPanel(false);
  toolsMenu.querySelector("summary").focus({ preventScroll: true });
});
btnDebugRefresh.addEventListener("click", () => {
  loadDebugStatus();
  loadDebugLogs();
  loadDebugDB();
});
document.getElementById("btn-db-fix").addEventListener("click", fixDebugDB);
btnNext.addEventListener("click", () => changeRound(nextStep));
if (btnPrev) {
  btnPrev.addEventListener("click", () => changeRound(loadPrevious));
}

function applyGrid(count) {
  currentCount = count;
  syncGridPresetUI();
  applyGridLayout();
  toast(`已设置数量 ${count}，将在下一轮生效`);
  saveUiSettings();
}

gridPreset.addEventListener("change", () => {
  if (gridPreset.value === "custom") {
    gridCountInput.value = currentCount;
    gridCustom.hidden = false;
    gridCountInput.focus({ preventScroll: true });
    gridCountInput.select();
    return;
  }
  gridCustom.hidden = true;
  applyGrid(Number(gridPreset.value));
});

gridCustom.addEventListener("submit", (event) => {
  event.preventDefault();
  gridCustom.hidden = true;
  applyGrid(gridCountInput.valueAsNumber);
  gridPreset.focus({ preventScroll: true });
});

gridCustom.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.preventDefault();
    closeCustomCount();
    gridPreset.focus({ preventScroll: true });
  }
});

const menus = [roundInfo, toolsMenu];
for (const menu of menus) {
  menu.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && menu.open) {
      event.preventDefault();
      closeMenu(menu);
    }
  });
}

document.addEventListener("pointerdown", (event) => {
  if (!gridCustom.hidden && !gridCustom.contains(event.target) && !gridPreset.contains(event.target)) {
    closeCustomCount();
  }
  for (const menu of menus) {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  }
});

filterSelect.addEventListener("change", () => {
  currentFilter = filterSelect.value;
  toast(`已切换${filterModeLabel(currentFilter)}，将在下一轮生效`);
  saveUiSettings();
});

if (themeSelect) {
  themeSelect.addEventListener("change", () => {
    applyTheme(themeSelect.value);
    saveUiSettings();
    closeMenu(toolsMenu);
  });
}

// Fade the new background over an opaque previous one. Fading both layers
// simultaneously lets the white page show through halfway into the change.
function releaseOldBackground() {
  for (const layer of [blurLayerA, blurLayerB]) {
    if (!layer.classList.contains("active")) layer.replaceChildren();
  }
}
blurBackdrop.addEventListener("animationend", (event) => {
  if (event.animationName === "blur-in") releaseOldBackground();
});
blurBackdrop.addEventListener("transitionend", () => {
  if (blurCurrentUrl) return;
  blurLayerA.classList.remove("active");
  blurLayerB.classList.remove("active");
  releaseOldBackground();
});

const touchPlayback = window.matchMedia("(hover: none), (pointer: coarse)");
// Preload the next rows without downloading an entire large round offscreen.
const coverObserver = typeof IntersectionObserver === "undefined" ? null :
  new IntersectionObserver((entries, observer) => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting || !target.isConnected) continue;
      observer.unobserve(target);
      if (!target.classList.contains("deferred")) continue;
      target.classList.remove("deferred");
      loadCardCover(target);
    }
  }, { root: gridEl.parentElement, rootMargin: "180px 0px" });
const previewObserver = typeof IntersectionObserver === "undefined" ? null :
  new IntersectionObserver((entries) => {
    for (const entry of entries) previews.get(entry.target)?.setVisible(entry.isIntersecting);
  }, { root: gridEl.parentElement });
touchPlayback.addEventListener("change", syncPreviews);
document.addEventListener("visibilitychange", syncPreviews);
window.addEventListener("pagehide", () => previews.forEach((preview) => preview.stop()));
window.addEventListener("pageshow", syncPreviews);

const bottomControls = statusText.parentElement;
const compactToolbar = window.matchMedia("(max-width: 900px), (pointer: coarse) and (max-height: 500px)");

function syncToolbarLayout({ matches: compact }) {
  if (compact) {
    roundInfoPanel.append(roundStats, statusText);
  } else {
    roundInfo.open = false;
    roundInfo.before(roundStats);
    bottomControls.append(statusText);
  }

  for (const option of filterSelect.options) {
    if (option.dataset.compactLabel) {
      option.label = compact ? option.dataset.compactLabel : option.textContent;
    }
  }
}

function renderDebugRange(data) {
  if (!dbgRange) return;
  const pages = data.pages_used ? data.pages_used.join(",") : "-";
  const total = data.total_pages_considered || "?";
  dbgRange.textContent = `页码: ${pages} / ${total}`;
}

compactToolbar.addEventListener("change", syncToolbarLayout);
syncToolbarLayout(compactToolbar);
applyGridLayout();
syncGridPresetUI();
filterSelect.value = currentFilter;
applyTheme(currentTheme);
renderDebugConfig();
// Reflow cards when the available gallery height changes.
if (typeof ResizeObserver !== "undefined") {
  new ResizeObserver(() => applyGridLayout()).observe(gridEl);
} else {
  window.addEventListener("resize", applyGridLayout);
}
changeRound(loadRandom);
