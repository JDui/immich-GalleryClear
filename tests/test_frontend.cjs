const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

// Load functions without booting the page or making network requests.
const source = fs.readFileSync(path.join(__dirname, "../app/static/js/main.js"), "utf8");
const gridClasses = new Set();
const grid = {
  clientWidth: 780,
  clientHeight: 620,
  classList: {
    add: (name) => gridClasses.add(name),
    remove: (name) => gridClasses.delete(name),
  },
};
const toastNodes = [];
const keys = [];
const controls = {
  "btn-next": { click: () => keys.push("next") },
  "btn-prev": { click: () => keys.push("prev") },
  "grid-custom": { hidden: true },
  "round-info": { open: false },
  "tools-menu": { open: false },
  "debug-panel": { classList: { contains: () => false } },
};
const context = vm.createContext({
  window: { innerWidth: 800, innerHeight: 800 },
  document: {
    getElementById: (id) => id === "grid" ? grid :
      id === "toast-container" ? { appendChild: (node) => toastNodes.push(node) } : controls[id] || null,
    createElement: () => ({ style: {}, remove() {} }),
  },
  getComputedStyle: () => ({ gap: "10px" }),
  setTimeout: (fn) => { timers.push(fn); return timers.length; },
  clearTimeout: () => {},
});
const timers = [];
vm.runInContext(source.slice(0, source.indexOf('document.getElementById("btn-refresh").addEventListener')), context);

assert.equal(context.mediaKind({ type: "IMAGE", fileName: "still.jpg" }), "photo");
assert.equal(context.mediaKind({ type: "VIDEO" }), "video");
assert.equal(context.mediaKind({ mimeType: "video/mp4" }), "video");
assert.equal(context.mediaKind({ fileName: "MOVIE.MOV" }), "video");
assert.equal(context.mediaKind({ type: "IMAGE", livePhotoVideoId: "clip" }), "live");
assert.equal(context.mediaKind({ fileName: "animation.GIF" }), "gif");
assert.equal(context.mediaKind({ mimeType: "image/gif" }), "gif");

grid.children = Array.from({ length: 10 }, (_, index) => ({ click: () => keys.push(index + 1) }));
grid.hasAttribute = () => false;
grid.classList.contains = (name) => gridClasses.has(name);
const press = (key, options = {}) => context.handleGalleryKey({
  key, target: { closest: () => null }, preventDefault() {}, ...options,
});
for (const key of "1234567890") press(key);
press("Enter");
press(" ");
press("~", { shiftKey: true });
press("`");
press("1", { repeat: true });
press("Enter", { isComposing: true });
press("2", { ctrlKey: true });
press("3", { target: { closest: () => true } });
controls["tools-menu"].open = true;
press(" ");
controls["tools-menu"].open = false;
grid.children.pop();
press("0");
gridClasses.add("round-leaving");
press("Enter");
gridClasses.clear();
assert.deepEqual(keys, [1,2,3,4,5,6,7,8,9,10,"next","next","prev","prev"]);

grid.clientWidth = 360;
grid.clientHeight = 480;
assert.equal(context.computeGridColumns(6), 2, "Portrait phones should fit six cards in two columns");
grid.clientWidth = 1360;
grid.clientHeight = 580;
assert.equal(context.computeGridColumns(6), 3, "Wide galleries should use the available width");
grid.clientWidth = 780;
grid.clientHeight = 620;
assert.equal(context.computeGridColumns(1), 1);
assert.ok(context.computeGridColumns(25) > context.computeGridColumns(6), "Dense batches need more columns");

const listeners = {};
const classes = new Set();
const card = {
  contains: (target) => target === img,
  dataset: {},
  classList: {
    add: (...items) => items.forEach((item) => classes.add(item)),
    remove: (...items) => items.forEach((item) => classes.delete(item)),
  },
  addEventListener: (type, fn) => { listeners[type] = fn; },
};
const img = { style: {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 300, height: 300 }) };
const touch = (x) => ({ clientX: x, clientY: 100, target: img });
const event = (type, touches) => ({ type, touches, preventDefault() { this.prevented = true; } });
context.attachPinchZoom(card, img);
listeners.touchstart(event("touchstart", [touch(50), touch(150)]));
assert.equal(classes.has("pinching"), true);
listeners.touchmove(event("touchmove", [touch(0), touch(200)]));
assert.equal(img.style.transform, "scale(2)");
listeners.touchend(event("touchend", [touch(0)]));
assert.equal(img.style.transform, "");
assert.equal(classes.has("pinching"), false);
let blocked = false;
listeners.click({ preventDefault() {}, stopImmediatePropagation() { blocked = true; } });
assert.equal(blocked, true, "Pinch must not change the card's mark");
listeners.touchend(event("touchend", []));
timers.splice(0).forEach((fn) => fn());
blocked = false;
listeners.click({ preventDefault() {}, stopImmediatePropagation() { blocked = true; } });
assert.equal(blocked, false, "Ordinary taps must remain usable after release");
listeners.touchstart(event("touchstart", [touch(50), touch(150)]));
listeners.touchmove(event("touchmove", [touch(0), touch(250)]));
listeners.touchcancel(event("touchcancel", []));
assert.equal(img.style.transform, "", "Cancelled gestures must also restore the image");

context.toast("Background processing");
context.toast("Done", "success");
assert.equal(toastNodes.length, 0, "Normal operations must stay quiet");
context.toast("Failed", "error");
assert.equal(toastNodes.length, 1, "Errors must still be shown");

const frames = [];
context.requestAnimationFrame = (fn) => frames.push(fn);
gridClasses.add("round-leaving");
context.revealGrid();
frames.shift()();
assert.equal(gridClasses.has("round-leaving"), true);
frames.shift()();
assert.equal(gridClasses.has("round-leaving"), false);

async function checkImageHandoff() {
  let finishDecode;
  img.decode = () => new Promise((resolve) => { finishDecode = resolve; });
  const mounted = [];
  const surface = { prepend: (node) => mounted.unshift(node) };
  const sandClasses = new Set(["visible"]);
  const sand = { isConnected: true, classList: {
    contains: (name) => sandClasses.has(name),
    add: (name) => sandClasses.add(name),
    remove: (name) => sandClasses.delete(name),
  } };
  card.querySelector = (selector) => selector === ".media-surface" ? surface : sand;
  card.dataset.kind = "photo";
  card.isConnected = true;
  classes.add("delete-out");
  const timerCount = timers.length;
  const pending = context.revealCardImage(card, img);
  assert.equal(mounted.length, 0, "An undecoded image must stay outside the painted surface");
  assert.equal(sandClasses.has("visible"), true);
  finishDecode();
  await pending;
  assert.equal(frames.length, 0, "Use the decoded frame without waiting two more paints");
  assert.equal(mounted[0], img);
  assert.equal(sandClasses.has("fade-out"), true);
  assert.equal(timers.length, timerCount, "No delayed removal should repaint the finished card");
  assert.equal(classes.has("img-loaded"), true);
  assert.equal(classes.has("delete-out"), true, "Late loads must never restart an exiting card");

  const oldRound = context.revealCardImage(card, img);
  card.isConnected = false;
  finishDecode();
  await oldRound;
  assert.equal(mounted.length, 1, "Discard late decodes from the previous round");
}

checkImageHandoff().then(() => {
  console.log("Layout, touch zoom, error-only notifications and fade handoff checks passed");
}).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
