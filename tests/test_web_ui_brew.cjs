const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const {runInNewContext} = require("node:vm");

// 沖煮模擬分頁改版（docs/design.md「沖煮模擬」）的前端行為測試；harness 與 test_web_ui.cjs 相同。
const source = readFileSync("pour_over/web_assets/app.js", "utf8");
function element() {
  return {
    children: [], style: {setProperty() {}}, classList: {toggle() {}},
    append(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
    setAttribute(key, value) { this[key] = value; },
    get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); },
    getBoundingClientRect: () => ({left: 0, width: 772, height: 192}),
    getContext() {
      this.lines = [];
      this.points = [];
      this.texts = [];
      return new Proxy({
        moveTo: x => this.lines.push(x),
        arc: x => this.points.push(x),
        fillText: text => this.texts.push(String(text)),
      }, {get: (target, key) => target[key] ?? (() => {})});
    },
    setPointerCapture() {},
  };
}

function script() {
  const elements = {};
  const context = {
    document: {getElementById: id => elements[id] ??= element(), createElement: element, querySelector: element},
    window: {devicePixelRatio: 1},
    getComputedStyle: () => ({getPropertyValue: () => "#12584f"}),
    matchMedia: () => ({matches: true}),
    ResizeObserver: class { observe() {} },
    AbortController, clearTimeout, setTimeout,
    fetch: () => new Promise(() => {}),
  };
  runInNewContext(source, context);
  return context;
}

const html = readFileSync("pour_over/web_assets/app.html", "utf8");
const css = readFileSync("pour_over/web_assets/app.css", "utf8");
const brewHtml = html.slice(html.indexOf('id="panel-brew"'), html.indexOf('id="panel-psd"'));

function curve() {
  const data = {time: [0, 33, 90, 168, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) data[key] = [0, 5, 10, 15, 20];
  return data;
}

function baselineResult() {
  return {
    starts: [0, 33], curve: curve(), valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 121, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    temperature: 92, pours: [[0, 43, 7], [33, 60, 10]],
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [33], inlet: [5]},
  };
}

function customResult(overrides = {}) {
  return {
    starts: [0, 33], curve: curve(), valid_cup: true, volume: 240.5, volume_time: 180, temp_time: 180,
    stop: 130, cup_temp: 70.2, tds: 12.3, ey: 15.1, ...overrides,
  };
}

// 以基準配方啟動；setTimeout 收集排程，便於確認改配方會自動重算。
function started(reference = baselineResult()) {
  const app = script();
  app.reference = reference;
  const scheduled = [];
  app.setTimeout = fn => scheduled.push(fn) && fn;
  app.clearTimeout = () => {};
  runInNewContext("baseline = reference; reset()", app);
  // pours 為 let 宣告，不是 context 屬性，需在 context 內求值。
  const pours = () => runInNewContext("pours", app);
  return {app, get: app.document.getElementById, scheduled, pours};
}

const mouse = (target, extra = {}) => ({
  button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: target, ...extra,
});

test("結構：本屏無主按鈕、刪除段落按鈕列與操作說明、讀值說明為揭露且保留四段正確性資訊", () => {
  assert.doesNotMatch(brewHtml, /class="[^"]*\bprimary\b/);
  assert.doesNotMatch(brewHtml, /id="(pours|simulate|switch|dragHint|limits)"/);
  for (const removed of [
    "調整水溫或注水設定會自動切換", "點選段落，拖曳調整開始時間", "留空＝不移開", "60 °C</span>",
    "重播完整逐秒注水曲線", "已套用分段注水與水溫",
  ]) {
    assert.ok(!brewHtml.includes(removed) && !source.includes(removed), removed);
  }
  const notes = brewHtml.match(/<details id="readingNotes">([\s\S]*?)<\/details>/)?.[1] ?? "";
  for (const id of ["readings", "calibration", "notes", "scopeNote", "psdDisclosure"]) {
    assert.match(notes, new RegExp(`id="${id}"`), id);
  }
  // 移開濾杯為分段控制，預設「排到停流」；時間欄位預設隱藏。
  assert.match(brewHtml, /role="radiogroup"[\s\S]*id="removeOff"[^>]*aria-checked="true"[^>]*>排到停流</);
  assert.match(brewHtml, /id="removeOn"[^>]*aria-checked="false"[^>]*>指定時間移開</);
  assert.match(brewHtml, /id="removeField" hidden/);
  // 首次載入結果卡即顯示骨架，不先隱藏。
  assert.match(brewHtml, /<section id="results" class="loading"/);
  assert.doesNotMatch(brewHtml, /<section id="results"[^>]*hidden/);
  // 主指標字級（下限）大於結果卡其他數字與水溫輸入。
  const primary = Number(css.match(/#metrics \.metric\.lead strong \{ font-size: clamp\((\d+)px/)?.[1]);
  assert.ok(primary > 18 && primary > 15);
  assert.match(css, /\/\* === 沖煮模擬 版面 === \*\//);
});

test("基準重播只有一欄（附實測），自訂模式每格並列基準杯實測與這杯，主次指標分級", () => {
  const {app, get} = started();
  let tiles = get("metrics").children;
  assert.equal(get("mode").textContent, "影片基準 · 逐秒重播");
  assert.equal(tiles.length, 5);
  assert.ok(tiles.every(tile => !tile.className.includes("paired")));
  assert.equal(tiles[1].children[1].children[0].textContent, "250.00");
  assert.equal(get("status").textContent, "");

  app.show(customResult());
  tiles = get("metrics").children;
  assert.equal(get("mode").textContent, "自訂配方 · 分段等速注水");
  const byKey = Object.fromEntries(tiles.map(tile => [tile["data-key"], tile]));
  for (const key of ["volume", "tds", "ey"]) assert.match(byKey[key].className, /\blead\b/);
  for (const key of ["stop", "cup_temp"]) assert.match(byKey[key].className, /\bminor\b/);
  for (const tile of tiles) {
    assert.match(tile.className, /\bpaired\b/);
    assert.equal(tile["aria-label"], tile["data-label"]);
    assert.equal(tile.children.at(-1).className, "ref");
  }
  assert.equal(byKey.volume.children[0].textContent, "240.50");
  assert.equal(byKey.volume.children[1].textContent, "250.00");
  assert.equal(byKey.tds.children[1].textContent, "11.70");
  assert.equal(byKey.stop.children[1].textContent, "121.0");
  assert.equal(byKey.cup_temp.children[1].textContent, "75.0");
  // 萃取率無實測值：顯示「—」並以資訊圖示說明。
  assert.equal(byKey.ey.children[1].textContent, "—");
  assert.match(byKey.ey.children[1].children[0]["data-tip"], /未量測萃取率/);
  // 讀值說明補上基準杯實測值的讀值時間。
  assert.match(get("calibration").textContent, /基準杯（實測）.*125 s.*132 s/);
  // 手機頂部結果列同步主指標。
  assert.deepEqual([get("sumVolume"), get("sumTds"), get("sumEy")].map(el => el.textContent), ["240.5", "12.30", "15.1"]);
});

test("TDS 不顯示時格內為「—」加資訊圖示，原因只在 tooltip 與螢幕閱讀器文字", () => {
  const {app, get} = started();
  app.show(customResult({stop: null, tds: null}));
  const tiles = get("metrics").children;
  const tds = tiles.find(tile => tile["data-key"] === "tds");
  const stop = tiles.find(tile => tile["data-key"] === "stop");
  for (const tile of [tds, stop]) {
    assert.equal(tile.children[0].textContent, "—");
    const tip = tile.children[0].children[0];
    assert.equal(tip.className, "info");
    assert.equal(tip.tabindex, "0");
    assert.match(tip["aria-label"], /180 秒內未停流，暫不顯示 TDS/);
  }
  assert.equal(get("sumTds").textContent, "—");
  assert.match(get("notice").textContent, /未停流/);
  assert.match(brewHtml, /<p id="notice" class="sr-only"/);

  app.show(customResult({valid_cup: false, stop: null, cup_temp: null, tds: null}));
  const cup = get("metrics").children.find(tile => tile["data-key"] === "cup_temp");
  assert.match(cup.children[0].children[0]["data-tip"], /杯量或峰值流率不足/);
});

test("載入骨架在第一次結果出現時移除；伺服器失敗顯示原因與唯一的重試，重試重送同一配方", async () => {
  const app = script();
  const get = app.document.getElementById;
  const classes = {loading: true};
  get("results").classList = {toggle(name, on) { classes[name] = on; }};
  let calls = 0;
  app.fetch = async () => {
    calls++;
    return calls === 1
      ? {ok: false, json: async () => ({error: "需要 Kinu 29 4:12 影片量測與校準資料"})}
      : {ok: true, json: async () => baselineResult()};
  };
  // 首次載入失敗：無上一份結果，維持骨架並提供重試（重新取得基準）。
  await app.simulate();
  assert.equal(get("status").textContent, "需要 Kinu 29 4:12 影片量測與校準資料");
  assert.equal(get("retry").hidden, false);
  assert.equal(classes.loading, true);
  await app.retry();
  assert.equal(calls, 2);
  assert.equal(classes.loading, false);
  assert.equal(get("results")["aria-busy"], "false");
  assert.equal(get("retry").hidden, true);

  // 自訂配方失敗：保留上一份結果並標示，重試以目前配方重送。
  const sent = [];
  app.fetch = async (url, opts) => {
    sent.push([url, JSON.parse(opts.body)]);
    return sent.length === 1
      ? {ok: false, json: async () => ({error: "忙碌中"})}
      : {ok: true, json: async () => customResult()};
  };
  const scheduled = [];
  app.setTimeout = fn => scheduled.push(fn) && fn;
  get("temperature").value = 90;
  get("temperature").oninput();
  assert.match(get("resultState").textContent, /上次結果 · 計算中/);
  await scheduled.at(-1)();
  assert.match(get("resultState").textContent, /上次結果 · 模擬失敗/);
  assert.equal(get("retry").hidden, false);
  // 重試立即重送，不再等待 350 ms 排程。
  const pendingBefore = scheduled.length;
  get("retry").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(scheduled.length, pendingBefore);
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[1], ["/simulate", {temperature: 90, pours: [[0, 43, 7], [33, 60, 10]]}]);
  assert.equal(get("resultState").textContent, "");
  assert.equal(get("retry").hidden, true);
});

test("輸入錯誤：訊息顯示在出錯欄位旁、結果卡標示上次結果、不出現重試", () => {
  const {get, scheduled} = started();
  get("temperature").value = 101;
  get("temperature").oninput();
  assert.match(get("conditionError").textContent, /60–100 °C/);
  assert.equal(get("pourError").textContent, "");
  assert.match(get("resultState").textContent, /上次結果 · 輸入錯誤/);
  assert.equal(get("retry").hidden, true);
  assert.equal(get("retry").disabled, true);
  assert.equal(scheduled.length, 0);
  get("temperature").value = 92;
  get("temperature").oninput();
  get("duration").value = 0;
  get("duration").oninput({target: get("duration")});
  assert.equal(get("conditionError").textContent, "");
  assert.match(get("pourError").textContent, /第 1 段至少持續 1 秒/);
});

test("移開濾杯分段控制：預設排到停流；指定時間帶入最後一段結束後 30 s（上限 180 s）並可用方向鍵切換", () => {
  const {app, get, scheduled, pours} = started();
  assert.equal(get("removeOff")["aria-checked"], "true");
  assert.equal(get("removeField").hidden, true);
  assert.equal(get("removeMarker").hidden, true);
  assert.equal("remove_at" in app.recipe(), false);

  get("removeOn").onclick();
  assert.equal(get("removeOn")["aria-checked"], "true");
  assert.equal(get("removeOn").tabindex, "0");
  assert.equal(get("removeOff").tabindex, "-1");
  assert.equal(get("removeField").hidden, false);
  assert.equal(get("removeAt").value, "73");
  assert.equal(app.recipe().remove_at, 73);
  assert.equal(get("removeMarker").hidden, false);
  assert.equal(get("removeMarker").style.left, `${100 * 73 / 180}%`);
  assert.equal(get("removeMarker")["aria-valuenow"], "73");
  assert.equal(scheduled.length, 1);

  // 指定時間模式下清空欄位視為不合法，而不是悄悄改回不移開。
  get("removeAt").value = "";
  get("removeAt").oninput();
  assert.match(get("conditionError").textContent, /1–180 秒/);
  assert.equal(get("removeAt")["aria-invalid"], true);

  // 方向鍵在兩個選項間切換，切回「排到停流」清除欄位與錯誤。
  const keys = [];
  get("removeMode").onkeydown({key: "ArrowLeft", preventDefault() { keys.push("prevented"); }});
  assert.deepEqual(keys, ["prevented"]);
  assert.equal(get("removeOff")["aria-checked"], "true");
  assert.equal(get("removeAt").value, "");
  assert.equal(get("conditionError").textContent, "");
  assert.equal("remove_at" in app.recipe(), false);

  // 最後一段結束很晚時初值不超過 180 s。
  runInNewContext("pours[1][0] = 160", app);
  get("removeOn").onclick();
  assert.equal(get("removeAt").value, "180");
  get("reset").onclick();
  assert.equal(get("removeOff")["aria-checked"], "true");
  assert.equal(get("removeField").hidden, true);
});

test("移開標記：方向鍵與拖曳調整，夾在最後一段注水結束與 180 s 之間；取消拖曳還原", () => {
  const {app, get, scheduled} = started();
  get("removeOn").onclick();
  const marker = get("removeMarker");
  const key = (name, shiftKey = false) => marker.onkeydown({key: name, shiftKey, preventDefault() {}});
  key("ArrowRight");
  assert.equal(get("removeAt").value, "74");
  key("ArrowLeft", true);
  assert.equal(get("removeAt").value, "64");
  key("Home");
  assert.equal(get("removeAt").value, "43");
  key("ArrowLeft");
  assert.equal(get("removeAt").value, "43");
  key("End");
  assert.equal(get("removeAt").value, "180");
  const before = scheduled.length;

  // 拖曳：以時間軸寬度換算秒數；放開後才重算，取消則還原。
  marker.onpointerdown(mouse(marker, {clientX: 700}));
  marker.onpointermove(mouse(marker, {clientX: 386}));
  assert.equal(get("removeAt").value, "90");
  marker.onpointermove(mouse(marker, {clientX: 10}));
  assert.equal(get("removeAt").value, "43");
  marker.onpointercancel(mouse(marker, {type: "pointercancel"}));
  assert.equal(get("removeAt").value, "180");
  marker.onpointerdown(mouse(marker, {clientX: 700}));
  marker.onpointermove(mouse(marker, {clientX: 386}));
  marker.onpointerup(mouse(marker, {type: "pointerup"}));
  assert.equal(app.recipe().remove_at, 90);
  assert.ok(scheduled.length > before);
});

test("段落鍵盤操作：方向鍵移動 1 s（Shift 10 s）受相鄰段落約束，Delete 刪除，只剩一段時不可刪", () => {
  const {app, get, pours} = started();
  const bars = () => get("timeline").children;
  const press = (index, name, shiftKey = false) => bars()[index].onkeydown({key: name, shiftKey, preventDefault() {}});
  press(1, "ArrowRight");
  assert.deepEqual([...pours()[1]], [34, 60, 10]);
  assert.equal(get("start").value, 34);
  assert.equal(get("selection").textContent, "第 2 段");
  press(1, "ArrowLeft", true);
  assert.equal(pours()[1][0], 24);
  press(1, "ArrowLeft", true);
  press(1, "ArrowLeft", true);
  assert.equal(pours()[1][0], 7);
  press(0, "ArrowLeft");
  assert.equal(pours()[0][0], 0);
  press(1, "Delete");
  assert.equal(bars().length, 1);
  assert.equal(get("remove").disabled, true);
  press(0, "Delete");
  assert.equal(bars().length, 1);
});

test("段落左右把手：右把手調整持續時間、左把手調整開始且結束不動，受流率與相鄰段落約束，取消還原", () => {
  const {app, get, scheduled, pours} = started();
  const track = get("timeline");
  const bar = track.children[1];
  // 第 2 段 33–43 s：時間軸 772 px 對應 180 s，區塊約 43 px 寬。
  bar.getBoundingClientRect = () => ({left: 141.5, width: 42.9});
  bar.onpointerdown(mouse(bar, {clientX: 182}));
  track.onpointermove(mouse(bar, {clientX: 182 + 86}));
  assert.deepEqual([...pours()[1]], [33, 60, 30]);
  assert.equal(get("duration").value, 30);
  track.onpointermove(mouse(bar, {clientX: 182 - 300}));
  assert.deepEqual([...pours()[1]], [33, 60, 3], "流率上限 20 mL/s → 至少 3 s");
  track.onpointercancel(mouse(bar, {type: "pointercancel"}));
  assert.deepEqual([...pours()[1]], [33, 60, 10]);

  bar.onpointerdown(mouse(bar, {clientX: 144}));
  track.onpointermove(mouse(bar, {clientX: 144 - 200}));
  assert.deepEqual([...pours()[1]], [7, 60, 36], "開始不早於前一段結束，結束維持 43 s");
  const before = scheduled.length;
  track.onpointerup(mouse(bar, {type: "pointerup"}));
  assert.equal(scheduled.length, before + 1);
  assert.equal(get("start").value, 7);
});

test("新增段落預設：前一段結束後 15 s、持續 10 s、60 mL，接近 180 s 時依可用空間縮短；＋跟在最後一段之後", () => {
  const {app, get, pours} = started();
  assert.equal(get("add").style.left, `${100 * 43 / 180}%`);
  get("add").onclick();
  assert.deepEqual([...pours()[2]], [58, 60, 10]);
  assert.equal(get("selection").textContent, "第 3 段");
  assert.equal(get("add").style.left, `${100 * 68 / 180}%`);
  runInNewContext("pours[2][0] = 165", app);
  get("add").onclick();
  assert.deepEqual([...pours()[3]], [175, 60, 5]);
  get("add").onclick();
  assert.equal(pours().length, 4);
  assert.match(get("pourError").textContent, /至少需要 1 秒與 1 mL/);
});

test("粒徑來源併入名稱：「Kinu 29 4:12（基準）」，模型採用值收進 tooltip", async () => {
  const app = script();
  const get = app.document.getElementById;
  const psd = {
    source: "基準 · Kinu 29 4:12", is_baseline: true, particle_count: 1941, in_range_count: 1922,
    below_range_count: 19, above_range_count: 0, d32_mm: 1.069, dv50_mm: 1.337,
    bins: [{d_lo_mm: 0.075, d_hi_mm: 0.125, particle_count: 1, volume_fraction: 1, censored: false}],
  };
  app.fetch = async url => ({ok: true, json: async () => (url === "/psd" ? psd : new Promise(() => {}))});
  await app.loadBaselinePsd();
  assert.equal(get("brewPsdSource").textContent, "Kinu 29 4:12");
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.match(brewHtml, /\.psd-badge|class="psd-badge"/);
  assert.match(css, /\.psd-badge::before \{ content: "（" \}/);
  assert.match(get("openPsd").title, /d32 1\.069 mm · Dv50 1\.337 mm · 入箱 1,922 \/ 1,941 顆/);
  assert.equal(get("revertBrewPsd").hidden, true);
});

// ── 第二輪 review（codex）：互動競態與無效段落入口 ─────────────────────────

test("R2-2 移開標記拖曳中重置或改排到停流：作廢舊拖曳，之後的 lostpointercapture／pointercancel 不寫回移開時間", () => {
  for (const interrupt of ["reset", "removeOff"]) {
    for (const ending of ["lostpointercapture", "pointercancel"]) {
      const {app, get} = started();
      get("removeOn").onclick();
      assert.equal(get("removeAt").value, "73");
      const marker = get("removeMarker");
      marker.onpointerdown(mouse(marker, {clientX: 700}));
      marker.onpointermove(mouse(marker, {clientX: 386}));
      assert.equal(get("removeAt").value, "90");
      get(interrupt).onclick();
      marker[`on${ending}`](mouse(marker, {type: ending}));
      const label = `${interrupt} → ${ending}`;
      assert.equal(get("removeField").hidden, true, label);
      assert.equal(get("removeMarker").hidden, true, label);
      assert.equal(app.recipe().remove_at, undefined, label);
    }
  }
  // 「排到停流」模式下，欄位即使殘留數值也一律視為不移開。
  const {app, get} = started();
  get("removeAt").value = "73";
  assert.equal(app.removeAt(), null);
  assert.equal(app.recipe().remove_at, undefined);
});

test("R2-4 無效段落（持續 0 或開始空白）仍保留可選取的時間軸入口", () => {
  const {get} = started();
  const bars = () => get("timeline").children;
  const input = (id, value) => {
    get(id).value = value;
    get(id).oninput({target: get(id)});
  };
  bars()[0].onclick();
  input("duration", "0");
  assert.match(get("pourError").textContent, /第 1 段至少持續 1 秒/);
  bars()[1].onclick();
  assert.equal(get("selection").textContent, "第 2 段");
  assert.equal(bars()[0].hidden, false, "持續 0 的段落仍要可見");
  assert.match(bars()[0].style.left, /%$/);
  assert.match(bars()[0].style.width, /%$/);
  bars()[0].onclick();
  assert.equal(get("selection").textContent, "第 1 段");
  assert.equal(get("duration").value, 0);

  input("duration", "7");
  bars()[1].onclick();
  input("start", "");
  bars()[0].onclick();
  assert.equal(bars()[1].hidden, false, "開始空白的段落仍要可見");
  assert.match(bars()[1].style.left, /^\d+(\.\d+)?%$/);
  assert.match(bars()[1]["aria-label"], /請補齊注水設定/);
  bars()[1].onclick();
  assert.equal(get("selection").textContent, "第 2 段");
});

test("R2-5 取消移開標記拖曳：保留原錯誤與重試，只在原本有待執行的模擬時恢復", async () => {
  const {app, get, scheduled} = started();
  app.fetch = async () => ({ok: false, json: async () => ({error: "busy"})});
  get("removeOn").onclick();
  await scheduled.at(-1)();
  assert.equal(get("status").textContent, "busy");
  assert.equal(get("retry").hidden, false);
  const marker = get("removeMarker");
  const before = scheduled.length;
  marker.onpointerdown(mouse(marker, {clientX: 700}));
  marker.onpointermove(mouse(marker, {clientX: 386}));
  marker.onpointercancel(mouse(marker, {type: "pointercancel"}));
  assert.equal(get("removeAt").value, "73");
  assert.equal(get("status").textContent, "busy");
  assert.equal(get("retry").hidden, false);
  assert.equal(scheduled.length, before, "取消拖曳不應重送失敗的配方");

  // 原本有待執行的排程：取消拖曳後恢復該次模擬。
  get("temperature").value = 91;
  get("temperature").oninput();
  const queued = scheduled.length;
  marker.onpointerdown(mouse(marker, {clientX: 700}));
  marker.onpointermove(mouse(marker, {clientX: 386}));
  marker.onpointercancel(mouse(marker, {type: "pointercancel"}));
  assert.equal(get("removeAt").value, "73");
  assert.equal(scheduled.length, queued + 1);
});
