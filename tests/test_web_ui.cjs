const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const {runInNewContext} = require("node:vm");

// 只測前端資料與請求狀態，避免依賴瀏覽器或本機服務。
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

test("基準、分段、未停流、杯量不足與重置", () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 33, 90, 168, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 5, 10, 15, 20];
  const custom = {
    starts: [0], curve, valid_cup: true, volume: 249, volume_time: 180, temp_time: 180,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5,
  };
  const baseline = {
    ...custom, temperature: 92, starts: [0, 33], pours: [[0, 43, 7], [33, 60, 10]],
    volume_time: 125, temp_time: 132, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [33], inlet: [5]},
  };
  app.reference = baseline;
  runInNewContext("baseline = reference; reset()", app);
  assert.match(get("readings").textContent, /125 s.*132 s.*249.00 mL/);
  assert.match(get("calibration").textContent, /11.50.*250.0 mL/);
  assert.equal(get("metrics").children[3].children[1].children[0].textContent, "11.70");
  app.fetch = () => assert.fail("選段不應送出模擬");
  const buttons = get("pours").children;
  assert.equal(buttons[1].children[0].textContent, "60");
  buttons[1].onclick();
  assert.equal(get("time").textContent, "33.0 s");
  assert.equal(get("server").textContent, "5.0");
  buttons[0].onclick();
  assert.equal(get("time").textContent, "0.0 s");
  get("timeline").children[1].onclick();
  assert.equal(get("time").textContent, "33.0 s");
  assert.equal(get("inlet").textContent, "5.0");
  assert.equal(get("resultState").textContent, "");
  assert.equal(get("start").value, 33);
  assert.equal(get("plots").hidden, false);
  get("volume").onpointermove({clientX: 398});
  assert.equal(get("time").textContent, "90.0 s");
  assert.equal(get("server").textContent, "10.0");
  get("cursor").value = 180;
  get("cursor").oninput();
  assert.equal(get("inlet").textContent, "20.0");
  get("slider").value = 93;
  const metrics = get("metrics").children;
  const readings = get("readings").textContent;
  get("slider").oninput();
  assert.equal(get("plots").hidden, false);
  assert.equal(get("metrics").children, metrics);
  assert.equal(get("overlay").hidden, false);
  assert.equal(get("readings").textContent, readings);
  assert.match(get("resultState").textContent, /上次結果.*計算中/);
  get("start").value = 45;
  get("start").oninput({target: get("start")});
  assert.equal(get("timeline").children[1].style.left, "25%");
  app.draw();
  assert.deepEqual(get("volume").lines.slice(-2), [38, 170]);
  assert.deepEqual(get("volume").points, [170]);
  get("start").value = 168;
  get("start").oninput({target: get("start")});
  assert.equal(get("time").textContent, "168.0 s");
  assert.equal(get("server").textContent, "15.0");
  get("amount").value = 300;
  get("amount").oninput({target: get("amount")});
  assert.match(get("resultState").textContent, /上次結果.*輸入錯誤/);
  assert.equal(get("metrics").children, metrics);
  get("thermal").onpointermove({clientX: 398});
  assert.equal(get("time").textContent, "90.0 s");
  app.cancel();
  app.show(custom);
  assert.equal(get("resultState").textContent, "");
  assert.equal(get("overlay").hidden, true);
  assert.equal(get("metrics").children[3].children.length, 1);
  assert.match(get("readings").textContent, /180 s/);
  app.show({...custom, stop: null, tds: null});
  assert.match(get("notice").textContent, /未停流/);
  assert.equal(get("metrics").children[3].children[0].textContent, "—");
  app.show({...custom, valid_cup: false, stop: null, cup_temp: null, tds: null});
  assert.match(get("notice").textContent, /不足/);
  get("reset").onclick();
  assert.equal(get("temperature").value, 92);
  assert.equal(get("overlay").hidden, false);
  assert.equal(get("points").checked, true);
  assert.equal(get("notice").textContent, "");
});

test("拖曳與中斷、增刪段落、非法欄位", () => {
  const app = script();
  const get = app.document.getElementById;
  app.reference = {
    temperature: 92, pours: [[0, 43, 7], [33, 60, 10]], measured: {},
  };
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  const track = get("timeline");
  const bar = track.children[1];
  const pointer = {button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: bar};
  bar.onpointerdown({...pointer, clientX: 200});
  track.onpointermove({...pointer, clientX: 0});
  assert.equal(get("start").value, 7);
  track.onpointercancel({...pointer, type: "pointercancel"});
  assert.equal(get("start").value, 33);
  get("add").onclick();
  assert.equal(track.children.length, 3);
  get("remove").onclick();
  assert.equal(track.children.length, 2);
  get("amount").value = 300;
  get("amount").oninput({target: get("amount")});
  assert.equal(get("pours").children[1].children[0].textContent, "300");
  assert.equal(get("amount")["aria-invalid"], true);
  assert.equal(get("simulate").disabled, true);
  assert.equal(get("add").disabled, true);
  assert.match(get("status").textContent, /20 mL\/s/);
  get("amount").value = 50;
  get("amount").oninput({target: get("amount")});
  assert.equal(get("add").disabled, false);
  app.cancel();
});

test("十段同時顯示水量及段次，時間軸僅顯示段次", () => {
  const app = script();
  const get = app.document.getElementById;
  app.reference = {
    temperature: 92, pours: Array.from({length: 10}, (_, i) => [i * 15, 40.5, 5]),
  };
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  assert.equal(get("add").disabled, true);
  assert.equal(get("pours").children.length, 10);
  assert.equal(get("pours").children[9].textContent, 10);
  assert.equal(get("pours").children[9].children[0].textContent, "40.5");
  assert.equal(get("timeline").children[9].children.length, 0);
});

test("時間軸單位只出現在標題，段落按鈕保留觸控高度", () => {
  const html = readFileSync("pour_over/web_assets/app.html", "utf8");
  const css = readFileSync("pour_over/web_assets/app.css", "utf8");
  assert.match(html, /注水時間軸 \(s\)/);
  assert.match(html, /注水段落 \(mL\)/);
  assert.match(html, /id="metrics"><\/div>\s*<p id="notice"/);
  assert.doesNotMatch(css, /#ticks::after/);
  assert.doesNotMatch(css, /#limits[^{}]*\{[^}]*float\s*:/);
  assert.match(css, /#pours button\s*\{[^}]*min-height: 44px/);
});

test("模擬失敗後取消拖曳或拖回原位，保留錯誤且不重送", async () => {
  const app = script();
  const get = app.document.getElementById;
  const recipe = {temperature: 92, pours: [[33, 60, 10]]};
  app.reference = recipe;
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  app.fetch = async () => ({ok: false, json: async () => ({error: "忙碌中"})});
  await app.simulate(recipe);
  const scheduled = [];
  app.setTimeout = fn => scheduled.push(fn);
  const track = get("timeline");
  const bar = track.children[0];
  const pointer = {button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: bar};
  for (const type of ["pointercancel", "pointerup"]) {
    bar.onpointerdown({...pointer, clientX: 100});
    track.onpointermove({...pointer, clientX: 200});
    if (type === "pointerup") track.onpointermove({...pointer, clientX: 100});
    track.onpointerup({...pointer, type});
    assert.equal(get("start").value, 33);
    assert.equal(get("status").textContent, "忙碌中");
    assert.match(get("resultState").textContent, /模擬失敗/);
    assert.equal(scheduled.length, 0);
  }
});

test("拖曳中斷時只恢復原本等待或執行中的模擬", () => {
  const app = script();
  const get = app.document.getElementById;
  app.reference = {temperature: 92, pours: [[33, 60, 10]]};
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  const timers = new Set();
  app.setTimeout = fn => timers.add(fn) && fn;
  app.clearTimeout = fn => timers.delete(fn);
  const track = get("timeline");
  const bar = track.children[0];
  const pointer = {button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: bar};
  for (const state of ["閒置", "等待", "執行中"]) {
    if (state === "等待") app.edited();
    if (state === "執行中") [...timers][0]();
    bar.onpointerdown({...pointer, clientX: 100});
    track.onpointermove({...pointer, clientX: 200});
    assert.equal(timers.size, 0);
    track.onpointercancel({...pointer, type: "pointercancel"});
    assert.equal(timers.size, state === "閒置" ? 0 : 1);
    assert.equal(get("start").value, 33);
  }
  app.cancel();
});

test("第 5 段從 98 s 拖至 168 s，遊標隨段首移動並在中斷時復原", () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 98, 168, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 5, 10, 20];
  app.reference = {
    temperature: 92, pours: [[0, 43, 7], [33, 60.6, 10], [56, 56, 8], [75, 59.2, 10], [98, 84.2, 12]],
  };
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  app.curve = curve;
  runInNewContext("current = {curve}", app);
  const track = get("timeline");
  const bar = track.children[4];
  const pointer = {button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: bar};
  bar.onpointerdown({...pointer, clientX: 100});
  assert.equal(get("time").textContent, "98.0 s");
  track.onpointermove({...pointer, clientX: 400});
  assert.equal(get("start").value, 168);
  assert.equal(get("time").textContent, "168.0 s");
  assert.equal(get("outlet").textContent, "10.0");
  track.onpointercancel({...pointer, type: "pointercancel"});
  assert.equal(get("time").textContent, "98.0 s");
});

test("注水欄位與 API 限制一致，允許首尾相接", () => {
  const {validate} = script();
  const check = (pours, temperature = 92) => validate({temperature, pours})?.field;
  assert.equal(check([[0, 200, 10], [165, 300, 15]]), undefined);
  assert.equal(check([[0, 10, 5]], 101), "temperature");
  assert.equal(check([[0, 10, 5], [4.9, 20, 2]]), "start");
  assert.equal(check([[179, 20, 2]]), "duration");
  assert.equal(check([[0, 20.1, 1]]), "amount");
  assert.equal(check([[0, 300, 15], [30, 201, 11]]), "amount");
  assert.equal(check([[0, NaN, 5]]), "amount");
});

test("拖曳受相鄰段落與 180 秒上限約束", () => {
  const {boundedStart} = script();
  const pours = [[0, 43, 7], [33, 60, 10], [56, 56, 8]];
  assert.equal(boundedStart(pours, 1, -4), 7);
  assert.equal(boundedStart(pours, 1, 60), 46);
  assert.equal(boundedStart(pours, 2, 190), 172);
  assert.equal(boundedStart(pours, 0, -1), 0);
});

test("遊標選取實際曲線樣本，包含兩端", () => {
  const {nearest} = script();
  const time = [0, 0.1, 1.01, 180];
  assert.equal(nearest(time, 0), 0);
  assert.equal(nearest(time, 1), 2);
  assert.equal(nearest(time, 180), 3);
});

test("重置或更新後忽略過期回應，失敗時保留編輯狀態", async () => {
  const app = script();
  const pending = [];
  const shown = [];
  app.fetch = () => new Promise(resolve => pending.push(resolve));
  app.show = data => shown.push(data);
  app.report = (message, error = true) => { if (error) shown.push(message); };
  const recipe = {temperature: 92, pours: [[0, 43, 7]]};
  const old = app.simulate(recipe);
  const latest = app.simulate(recipe);
  pending[1]({ok: true, json: async () => "新結果"});
  await latest;
  pending[0]({ok: true, json: async () => "舊結果"});
  await old;
  const interrupted = app.simulate(recipe);
  app.cancel();
  pending[2]({ok: true, json: async () => "已取消"});
  await interrupted;
  const failed = app.simulate(recipe);
  pending[3]({ok: false, json: async () => ({error: "忙碌中"})});
  await failed;
  assert.deepEqual(shown, ["新結果", "忙碌中"]);
  assert.match(app.document.getElementById("resultState").textContent, /上次結果.*模擬失敗/);
});

function samplePsd(overrides = {}) {
  return {
    source: "基準 · Kinu 29 4:12",
    is_baseline: true,
    particle_count: 1941,
    in_range_count: 1922,
    below_range_count: 19,
    above_range_count: 0,
    d32_mm: 1.069015517047765,
    dv50_mm: 1.3368195473225704,
    pixel_scale_px_per_mm: 34.2658,
    um_per_px: 29.18361748448891,
    detection_floor_mm: 0.07363413438531015,
    bin_edges_mm: [0.075, 0.125, 0.25, 0.4, 0.55, 0.75, 1.0, 1.4, 2.0, 3.0],
    bins: [
      {bin_index: 0, d_lo_mm: 0.075, d_hi_mm: 0.125, d_mid_mm: 0.1, particle_count: 107, num_fraction: 0.0557, volume_fraction: 0.0002, censored: false},
      {bin_index: 1, d_lo_mm: 0.125, d_hi_mm: 0.25, d_mid_mm: 0.1875, particle_count: 337, num_fraction: 0.1753, volume_fraction: 0.0033, censored: false},
      {bin_index: 2, d_lo_mm: 0.25, d_hi_mm: 0.4, d_mid_mm: 0.325, particle_count: 603, num_fraction: 0.3137, volume_fraction: 0.0285, censored: false},
      {bin_index: 3, d_lo_mm: 0.4, d_hi_mm: 0.55, d_mid_mm: 0.475, particle_count: 344, num_fraction: 0.1790, volume_fraction: 0.0461, censored: false},
      {bin_index: 4, d_lo_mm: 0.55, d_hi_mm: 0.75, d_mid_mm: 0.65, particle_count: 189, num_fraction: 0.0983, volume_fraction: 0.0668, censored: false},
      {bin_index: 5, d_lo_mm: 0.75, d_hi_mm: 1.0, d_mid_mm: 0.875, particle_count: 155, num_fraction: 0.0806, volume_fraction: 0.1386, censored: false},
      {bin_index: 6, d_lo_mm: 1.0, d_hi_mm: 1.4, d_mid_mm: 1.2, particle_count: 116, num_fraction: 0.0604, volume_fraction: 0.2487, censored: false},
      {bin_index: 7, d_lo_mm: 1.4, d_hi_mm: 2.0, d_mid_mm: 1.7, particle_count: 64, num_fraction: 0.0333, volume_fraction: 0.3486, censored: false},
      {bin_index: 8, d_lo_mm: 2.0, d_hi_mm: 3.0, d_mid_mm: 2.5, particle_count: 7, num_fraction: 0.0036, volume_fraction: 0.1191, censored: false},
    ],
    ...overrides,
  };
}

test("兩分頁切換與鍵盤操作、結構與英文圖表標記完整", () => {
  const html = readFileSync("pour_over/web_assets/app.html", "utf8");
  assert.match(html, /id="tab-brew"[^>]*>沖煮模擬<\/button>/);
  assert.match(html, /id="tab-psd"[^>]*>粒徑分析<\/button>/);
  assert.match(html, /id="applyPsd"/);
  assert.match(html, /id="psdChart"/);
  assert.doesNotMatch(html, /https?:\/\//);

  const app = script();
  const get = app.document.getElementById;
  assert.equal(get("tab-brew")["aria-selected"], "true");
  assert.equal(get("panel-brew").hidden, false);
  assert.equal(get("panel-psd").hidden, true);

  get("tab-psd").onclick();
  assert.equal(get("tab-psd")["aria-selected"], "true");
  assert.equal(get("panel-psd").hidden, false);
  assert.equal(get("panel-brew").hidden, true);

  get("tab-psd").onkeydown({key: "ArrowLeft", preventDefault() {}});
  assert.equal(get("tab-brew")["aria-selected"], "true");
  assert.equal(get("panel-brew").hidden, false);
  assert.equal(get("panel-psd").hidden, true);

  get("openPsd").onclick();
  assert.equal(get("tab-psd")["aria-selected"], "true");
});

test("粒徑分析顯示母體差異、切換數量與體積占比、保留空桶與截斷標記", async () => {
  const app = script();
  const get = app.document.getElementById;
  const legacy = samplePsd({
    source: "legacy.csv",
    is_baseline: false,
    particle_count: 4554,
    in_range_count: 4554,
    below_range_count: 0,
    above_range_count: 0,
    detection_floor_mm: 0.146394,
    bins: samplePsd().bins.map((b, i) => (
      i === 0 ? {...b, particle_count: 0, num_fraction: 0, volume_fraction: 0, censored: true}
      : i === 1 ? {...b, censored: true}
      : b
    )),
  });
  app.fetch = async (url) => {
    assert.equal(url, "/psd");
    return {ok: true, json: async () => legacy};
  };
  await app.uploadPsdCsv("PIXEL_SCALE,SHORT_AXIS,LONG_AXIS,SURFACE\n17.2,10,10,314\n", "legacy.csv");
  assert.equal(get("psdTableBody").children.length, 9);
  const firstRow = get("psdTableBody").children[0];
  assert.match(firstRow.children[4].textContent, /空桶/);
  assert.match(firstRow.children[4].textContent, /偵測下限截斷/);
  assert.match(get("psdPopulationNote").textContent, /全部偵測顆粒/);
  assert.match(get("psdPopulationNote").textContent, /0\.075–3\.00 mm/);
  assert.equal(get("psdModeVol")["aria-pressed"], "true");
  assert.match(get("psdChartTitle").textContent, /Volume Share \(%\)/);
  get("psdModeNum").onclick();
  assert.equal(get("psdModeNum")["aria-pressed"], "true");
  assert.match(get("psdChartTitle").textContent, /Number Share \(%\)/);
  // 基準尚未載入時禁止套用；僅上傳預覽不應自動套用至沖煮。
  assert.equal(get("applyPsd").disabled, true);
  assert.equal(get("revertBrewPsd").hidden, true);
});

test("僅按套用至沖煮才切 /simulate-psd、保留配方、錯誤保留合法結果且重置還原基準", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 33, 90, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 5, 10, 20];
  const baseSim = {
    starts: [0, 33], pours: [[0, 43, 7], [33, 60, 10]], temperature: 92,
    curve, valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [33], inlet: [5]},
  };
  const customPsdRes = samplePsd({source: "kinu28.csv", is_baseline: false, d32_mm: 0.912, dv50_mm: 1.135});
  const basePsdRes = samplePsd();
  const simPsdResult = {
    starts: [0, 33], curve, valid_cup: true, volume: 255, volume_time: 180, temp_time: 180,
    stop: 124, cup_temp: 73.5, tds: 12.2, ey: 15.5, psd: customPsdRes,
  };
  const calls = [];
  app.reference = baseSim;
  app.basePsdRef = basePsdRes;
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  // 修改水溫，尚未套用自訂 PSD 應走 /simulate。
  get("temperature").value = 88;
  get("slider").value = 88;
  app.fetch = async (url, opts) => {
    calls.push({url, body: opts?.body ? JSON.parse(opts.body) : null});
    if (url === "/psd") {
      if (JSON.parse(opts.body).csv === "BAD") {
        return {ok: false, json: async () => ({error: "這是統計摘要檔（_stats.csv）"})};
      }
      return {ok: true, json: async () => customPsdRes};
    }
    if (url === "/simulate-psd") {
      return {ok: true, json: async () => simPsdResult};
    }
    return {ok: true, json: async () => ({...simPsdResult, ey: 13.2})};
  };

  // 上傳有效樣本，不應自動觸發模擬。
  await app.uploadPsdCsv("VALID_CSV_28", "kinu28.csv");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/psd");

  // 上傳無效檔案應顯示錯誤，但保留剛剛成功的 kinu28.csv 預覽。
  await app.uploadPsdCsv("BAD", "stats.csv");
  assert.match(get("psdStatus").textContent, /_stats\.csv/);
  assert.match(get("psdSourceLine").textContent, /kinu28\.csv/);

  // 明確按下「套用至沖煮」：切回沖煮頁、保留 88 °C 與注水段落，改打 /simulate-psd。
  await app.applyCurrentPsd();
  const simCall = calls.find(c => c.url === "/simulate-psd");
  assert.ok(simCall, "應送出 /simulate-psd");
  assert.equal(simCall.body.temperature, 88);
  assert.deepEqual(simCall.body.pours, [[0, 43, 7], [33, 60, 10]]);
  assert.equal(simCall.body.csv, "VALID_CSV_28");
  assert.equal(get("tab-brew")["aria-selected"], "true");
  assert.equal(get("psdDisclosure").hidden, false);
  assert.match(get("psdDisclosure").textContent, /kinu28\.csv/);
  assert.match(get("psdDisclosure").textContent, /Kinu 29/);
  assert.match(get("psdDisclosure").textContent, /未校準/);
  assert.equal(get("revertBrewPsd").hidden, false);

  // 後續調整配方仍維持已套用的自訂 PSD。
  get("temperature").value = 90;
  await app.simulate(app.recipe());
  assert.equal(calls.at(-1).url, "/simulate-psd");
  assert.equal(calls.at(-1).body.temperature, 90);
  assert.equal(calls.at(-1).body.csv, "VALID_CSV_28");

  // 按退回基準粒徑：保留目前 90 °C 配方，改回打 /simulate（基準 PSD）。
  await app.revertToBaselinePsd();
  assert.equal(calls.at(-1).url, "/simulate");
  assert.equal(calls.at(-1).body.temperature, 90);
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("revertBrewPsd").hidden, true);

  // 再套用一次並按重置基準：恢復精確逐秒影片基準與基準粒徑。
  await app.applyCurrentPsd();
  get("reset").onclick();
  assert.equal(get("temperature").value, 92);
  assert.equal(get("overlay").hidden, false);
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("revertBrewPsd").hidden, true);
  assert.match(get("brewPsdSource").textContent, /Kinu 29/);
});

test("快速切換樣本忽略過期 PSD 回應，套用失敗時結果不混用來源", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
  app.reference = baseSim;
  app.basePsdRef = samplePsd();
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  const pendingPsd = [];
  app.fetch = () => new Promise(resolve => pendingPsd.push(resolve));
  const reqA = app.uploadPsdCsv("CSV_A", "sampleA.csv");
  const reqB = app.uploadPsdCsv("CSV_B", "sampleB.csv");
  pendingPsd[1]({ok: true, json: async () => samplePsd({source: "sampleB.csv", is_baseline: false})});
  await reqB;
  pendingPsd[0]({ok: true, json: async () => samplePsd({source: "sampleA.csv", is_baseline: false})});
  await reqA;
  assert.match(get("psdSourceLine").textContent, /sampleB\.csv/);

  // 套用 sampleB 若伺服器失敗，仍保留影片基準結果且不誤標為 sampleB 結果。
  app.fetch = async () => ({ok: false, json: async () => ({error: "模擬忙碌中"})});
  await app.applyCurrentPsd();
  assert.match(get("resultState").textContent, /上次結果.*模擬失敗/);
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("overlay").hidden, false);
});

test("照片分析子模式結構、座標換算與縮放不改變比例尺", () => {
  const html = readFileSync("pour_over/web_assets/app.html", "utf8");
  assert.match(html, /id="psdSubCsv"/);
  assert.match(html, /id="psdSubPhoto"/);
  assert.match(html, /id="photoCanvas"/);
  assert.match(html, /id="photoPixelScale"/);
  assert.match(html, /id="photoPreviewBtn"/);
  assert.match(html, /id="photoDetectBtn"/);
  assert.match(html, /id="photoExportCsv"/);
  assert.match(html, /id="photoSendToPsd"/);
  assert.doesNotMatch(html, /https?:\/\//);

  const app = script();
  const get = app.document.getElementById;
  get("tab-psd").onclick();
  assert.equal(get("psdCsvPane").hidden, false);
  assert.equal(get("psdPhotoPane").hidden, true);
  get("psdSubPhoto").onclick();
  assert.equal(get("psdCsvPane").hidden, true);
  assert.equal(get("psdPhotoPane").hidden, false);

  // 原圖座標與縮放/平移換算必須可逆，且不同縮放下量得相同 px/mm。
  const view1 = {imgW: 1000, imgH: 800, canvasW: 500, canvasH: 400, zoom: 1, panX: 0, panY: 0};
  const view4 = {imgW: 1000, imgH: 800, canvasW: 500, canvasH: 400, zoom: 4, panX: -120, panY: 75};
  const p1Img = {x: 100, y: 200};
  const p2Img = {x: 400, y: 600};
  const c1z1 = app.imageToCanvasCoord(p1Img.x, p1Img.y, view1);
  const c2z1 = app.imageToCanvasCoord(p2Img.x, p2Img.y, view1);
  const c1z4 = app.imageToCanvasCoord(p1Img.x, p1Img.y, view4);
  const c2z4 = app.imageToCanvasCoord(p2Img.x, p2Img.y, view4);
  const back1z1 = app.canvasToImageCoord(c1z1.x, c1z1.y, view1);
  const back2z1 = app.canvasToImageCoord(c2z1.x, c2z1.y, view1);
  const back1z4 = app.canvasToImageCoord(c1z4.x, c1z4.y, view4);
  const back2z4 = app.canvasToImageCoord(c2z4.x, c2z4.y, view4);
  const scaleZ1 = app.computeScalePxPerMm(back1z1, back2z1, 10);
  const scaleZ4 = app.computeScalePxPerMm(back1z4, back2z4, 10);
  assert.ok(Math.abs(scaleZ1 - 50) < 1e-9);
  assert.ok(Math.abs(scaleZ4 - 50) < 1e-9);
});

test("照片偵測、移除誤判、CSV 匯出、轉進粒徑分析與變更參數清除舊結果", async () => {
  const app = script();
  const get = app.document.getElementById;
  const calls = [];
  const fakeClusters = [
    {id: 0, x: 50, y: 60, bbox: [40, 50, 60, 70], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6.366, volume: 500},
    {id: 1, x: 150, y: 120, bbox: [140, 110, 160, 130], surface: 200, roundness: 0.7, short_axis: 7, long_axis: 9.094, volume: 1400},
    {id: 2, x: 220, y: 180, bbox: [210, 170, 230, 190], surface: 150, roundness: 0.75, short_axis: 6, long_axis: 7.957, volume: 900},
  ];
  app.fetch = async (url, opts) => {
    calls.push({url, body: opts?.body ? JSON.parse(opts.body) : null});
    if (url === "/photo/threshold") {
      return {
        ok: true,
        json: async () => ({
          width: 300, height: 240, background_median: 200, thresholded_pixels: 450,
          thresholded_fraction_pct: 0.625, analysis_pixels: 72000,
          max_analysis_pixels: 4000000, max_detect_thresholded_pixels: 250000,
          roi_required: false, exceeds_detect_workload: false, preview_png_base64: "AAAA",
        }),
      };
    }
    if (url === "/photo/detect") {
      return {
        ok: true,
        json: async () => ({
          width: 300, height: 240, pixel_scale: 50, background_median: 200,
          thresholded_pixels: 450, particle_count: 3, surface_sum_px2: 450,
          outlines_png_base64: "BBBB", clusters: fakeClusters,
          csv: "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE\n",
        }),
      };
    }
    if (url === "/psd") {
      return {
        ok: true,
        json: async () => samplePsd({source: "grind_photo_PSD_export_data.csv", is_baseline: false, particle_count: 2}),
      };
    }
    return {ok: true, json: async () => ({})};
  };

  // 載入測試照片狀態（原始尺寸 300x240）並設參考線 100 px = 2 mm -> 50 px/mm。
  app.setLoadedPhoto({base64: "FAKEIMG", name: "grind_photo.png", width: 300, height: 240});
  app.setPhotoRefLine({x: 20, y: 20}, {x: 120, y: 20});
  get("photoRefMm").value = 2;
  get("photoRefMm").oninput();
  assert.equal(get("photoPixelScale").value, "50");

  // 設 ROI 並執行閾值預覽與偵測。
  app.setPhotoRoi([[10, 10], [290, 10], [290, 230], [10, 230]]);
  await app.runPhotoThreshold();
  assert.equal(calls.at(-1).url, "/photo/threshold");
  assert.deepEqual(calls.at(-1).body.roi, [[10, 10], [290, 10], [290, 230], [10, 230]]);

  await app.runPhotoDetect();
  assert.equal(calls.at(-1).url, "/photo/detect");
  assert.equal(calls.at(-1).body.pixel_scale, 50);
  assert.equal(get("photoExportCsv").disabled, false);
  assert.equal(get("photoSendToPsd").disabled, false);

  // 移除誤判：點擊第 1 顆（50, 60）並確認不可移除全部顆粒。
  const erased1 = app.erasePhotoClustersAt({x: 50, y: 60}, 20);
  assert.equal(erased1.deleted, 1);
  const blockedAll = app.erasePhotoClustersAt({x: 185, y: 150}, 200);
  assert.equal(blockedAll.deleted, 0);
  assert.match(get("photoStatus").textContent, /無法移除全部/);

  // 驗證輸出的 raw CSV 只剩 2 顆且欄位正確。
  const csvOut = app.getActivePhotoCsv();
  const csvLines = csvOut.trim().split("\n");
  assert.equal(csvLines[0], "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE");
  assert.equal(csvLines.length, 3);
  assert.match(csvLines[1], /^0,200,/);
  assert.match(csvLines[2], /^1,150,/);

  // 一鍵轉進粒徑分析應送出剩餘 2 顆的 CSV 至 /psd 並切換回 CSV 分布頁。
  app.reference = {temperature: 92, pours: [[0, 43, 7]], curve: {time: [0, 180], inlet: [0, 43], outlet: [0, 30], retention: [0, 13], slurry: [90, 75], server: [70, 68]}, starts: [0], valid_cup: true, volume: 30, volume_time: 125, temp_time: 132, stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5, measured: {volume: 30, stop: 120, cup_temp: 74, tds: 11.6, time: [0], inlet: [0]}};
  runInNewContext("baseline = reference; reset()", app);
  await app.sendPhotoToPsd();
  const psdCall = calls.at(-1);
  assert.equal(psdCall.url, "/psd");
  assert.equal(psdCall.body.csv, csvOut);
  assert.equal(get("psdCsvPane").hidden, false);
  assert.equal(get("applyPsd").disabled, false);

  // 修改閾值或切換照片後，舊偵測結果必須立刻失效，禁止匯出或轉進分析。
  get("psdSubPhoto").onclick();
  get("photoThreshold").value = 50;
  get("photoThreshold").oninput();
  assert.equal(get("photoExportCsv").disabled, true);
  assert.equal(get("photoSendToPsd").disabled, true);
  assert.equal(app.getActivePhotoCsv(), null);
});

test("快速切換照片或重設參數時忽略過期偵測回應", async () => {
  const app = script();
  const get = app.document.getElementById;
  const pendingPhoto = [];
  app.fetch = () => new Promise(resolve => pendingPhoto.push(resolve));
  app.setLoadedPhoto({base64: "IMG1", name: "a.png", width: 200, height: 200});
  get("photoPixelScale").value = 40;
  get("photoPixelScale").oninput();

  const first = app.runPhotoDetect();
  // 還沒回應就換成另一張照片。
  app.setLoadedPhoto({base64: "IMG2", name: "b.png", width: 200, height: 200});
  pendingPhoto[0]({
    ok: true,
    json: async () => ({
      width: 200, height: 200, pixel_scale: 40, background_median: 200,
      thresholded_pixels: 100, particle_count: 1, surface_sum_px2: 50,
      outlines_png_base64: "OLD", clusters: [{id: 0, x: 50, y: 50, bbox: [45, 45, 55, 55], surface: 50, roundness: 0.9, short_axis: 4, long_axis: 4, volume: 200}],
      csv: "OLD",
    }),
  });
  await first;
  assert.equal(get("photoExportCsv").disabled, true);
  assert.equal(app.getActivePhotoCsv(), null);
});

test("Reviewer #1：file.text 與非同步讀圖競態、檢視基準與重置均不可被舊檔覆寫", async () => {
  const app = script();
  const get = app.document.getElementById;
  app.basePsdRef = samplePsd();
  runInNewContext("baselinePsd = basePsdRef; previewPsd = basePsdRef; renderPsdView()", app);

  let releaseA;
  const fileA = {name: "A.csv", size: 20, text: () => new Promise(r => { releaseA = r; })};
  const fileB = {name: "B.csv", size: 20, text: async () => "CSV_B"};
  const pendingPosts = [];
  app.fetch = (url, opts) => {
    const body = JSON.parse(opts.body);
    if (body.csv === "CSV_B") {
      return new Promise(resolve => pendingPosts.push({resolve, body}));
    }
    return Promise.resolve({ok: true, json: async () => samplePsd({source: body.filename, is_baseline: false})});
  };

  // A 正在讀檔時選入 B，B 完成後再放行 A，來源必須維持 B。
  const pA = app.handlePsdFile(fileA);
  const pB = app.handlePsdFile(fileB);
  await new Promise(r => setImmediate(r));
  pendingPosts[0].resolve({ok: true, json: async () => samplePsd({source: "B.csv", is_baseline: false})});
  await pB;
  assert.match(get("psdSourceLine").textContent, /^B\.csv（尚未套用至沖煮）$/);
  releaseA("CSV_A");
  await pA;
  assert.match(get("psdSourceLine").textContent, /^B\.csv（尚未套用至沖煮）$/);

  // POST 等待期間按「檢視基準」，晚到回應不可覆蓋基準。
  const pB2 = app.handlePsdFile(fileB);
  await new Promise(r => setImmediate(r));
  get("psdUseBaseline").onclick();
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);
  pendingPosts[1].resolve({ok: true, json: async () => samplePsd({source: "B.csv", is_baseline: false})});
  await pB2;
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);

  // 重置會取消晚到的 CSV 讀檔與照片 arrayBuffer 讀檔。
  let releaseCsvReset;
  const slowCsv = {name: "late.csv", size: 20, text: () => new Promise(r => { releaseCsvReset = r; })};
  let releasePhotoReset;
  const slowPhoto = {name: "late.png", size: 20, type: "image/png", arrayBuffer: () => new Promise(r => { releasePhotoReset = r; })};
  const pLateCsv = app.handlePsdFile(slowCsv);
  const pLatePhoto = app.handlePhotoFile(slowPhoto);
  get("reset").onclick();
  releaseCsvReset("LATE_CSV");
  releasePhotoReset(new Uint8Array([1, 2, 3]).buffer);
  await pLateCsv;
  await pLatePhoto;
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);
  assert.equal(get("photoFileMeta").textContent, undefined);
});

test("Reviewer #2 & #5 + 瀏覽器驗收：基準未載入禁止套用、套用/退回/重置同步文案、hover specificity 與 390px 精簡刻度", async () => {
  const css = readFileSync("pour_over/web_assets/app.css", "utf8");
  const baseHoverIdx = css.indexOf("button:enabled:hover");
  const selectedHoverIdx = css.indexOf(".tabs button[aria-selected=true]:enabled:hover");
  assert.ok(baseHoverIdx >= 0 && selectedHoverIdx > baseHoverIdx, "已選 tab hover 規則須位於 button:enabled:hover 之後且具更高 specificity");

  const app = script();
  const get = app.document.getElementById;
  get("inputs").disabled = true;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
  let resolveBaseline;
  app.fetch = (url) => {
    if (url === "/baseline") return new Promise(r => { resolveBaseline = r; });
    if (url === "/psd") return Promise.resolve({ok: true, json: async () => samplePsd({source: "A.csv", is_baseline: false})});
    return Promise.resolve({ok: true, json: async () => ({...baseSim, measured: undefined, calibrated_tds: undefined, volume_time: 180, temp_time: 180})});
  };

  // 先啟動基準載入（尚未完成），期間上傳 A.csv：applyPsd 必須停用且不會拋錯中斷初始化。
  const baseReq = app.simulate();
  await app.uploadPsdCsv("CSV_A", "A.csv");
  assert.equal(get("applyPsd").disabled, true);
  await app.applyCurrentPsd();
  assert.equal(get("inputs").disabled, true);

  // 基準完成載入後，applyPsd 自動啟用。
  resolveBaseline({ok: true, json: async () => baseSim});
  await baseReq;
  assert.equal(get("inputs").disabled, false);
  assert.equal(get("applyPsd").disabled, false);

  // 套用後：#psdSourceLine、#psdStatus 與 #psdApplyState 皆同步為已套用（無「尚未套用」衝突）。
  await app.applyCurrentPsd();
  assert.match(get("psdSourceLine").textContent, /A\.csv（已套用至沖煮）/);
  assert.match(get("psdApplyState").textContent, /已套用 · A\.csv/);
  assert.doesNotMatch(get("psdStatus").textContent, /尚未套用/);
  assert.match(get("psdStatus").textContent, /已套用 A\.csv/);

  // 重置基準後：兩處文字皆同步回未使用自訂粒徑。
  get("reset").onclick();
  assert.match(get("psdSourceLine").textContent, /A\.csv（尚未套用至沖煮）/);
  assert.match(get("psdApplyState").textContent, /使用基準/);
  assert.match(get("psdStatus").textContent, /已重置為基準粒徑/);

  // 再套用後按退回基準粒徑：兩處文字亦同步。
  await app.applyCurrentPsd();
  await app.revertToBaselinePsd();
  assert.match(get("psdSourceLine").textContent, /A\.csv（尚未套用至沖煮）/);
  assert.match(get("psdApplyState").textContent, /使用基準/);
  assert.match(get("psdStatus").textContent, /已退回基準粒徑/);

  // 390px 手機窄圖（canvas ~340px）改用 B1–B9 精簡刻度，並保留表與點擊區間讀值。
  get("psdChart").getBoundingClientRect = () => ({left: 0, width: 340, height: 210});
  app.drawPsd();
  assert.ok(get("psdChart").texts.includes("B1"));
  assert.ok(get("psdChart").texts.includes("B9"));
  assert.ok(!get("psdChart").texts.includes("0.075"));
  assert.match(get("psdAxisCaption").textContent, /B1–B9/);
  assert.match(get("psdTableBody").children[0].children[0].textContent, /B1 · 0\.075–0\.125/);
  app.selectPsdBin(0);
  assert.match(get("psdBinReadout").textContent, /B1（0\.075–0\.125 mm）/);
});

test("超大照片超過分析上限時仍可圈選 ROI 並完成偵測", async () => {
  const app = script();
  const get = app.document.getElementById;
  const calls = [];
  app.fetch = async (url, opts) => {
    calls.push({url, body: JSON.parse(opts.body)});
    if (url === "/photo/threshold") {
      return {
        ok: true,
        json: async () => ({
          width: 4000, height: 3000, background_median: 154, thresholded_pixels: 320000,
          thresholded_fraction_pct: 2.6, analysis_pixels: 12000000,
          max_analysis_pixels: 4000000, max_detect_thresholded_pixels: 250000,
          roi_required: true, exceeds_detect_workload: true, preview_png_base64: "AAAA",
        }),
      };
    }
    return {
      ok: true,
      json: async () => ({
        width: 4000, height: 3000, pixel_scale: 100, background_median: 154,
        thresholded_pixels: 78928, particle_count: 583, surface_sum_px2: 65632,
        outlines_png_base64: "BBBB",
        clusters: [{id: 0, x: 500, y: 700, bbox: [490, 690, 510, 710], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 400}],
        csv: "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE\n0,100,0.8,5,6,400,100\n",
      }),
    };
  };

  app.setLoadedPhoto({base64: "BIGIMG", name: "large_sample.png", width: 4000, height: 3000});
  get("photoPixelScale").value = 100;
  get("photoPixelScale").oninput();
  await app.runPhotoThreshold();
  assert.match(get("photoStatus").textContent, /ROI/);
  assert.equal(get("photoToolRoi").disabled, false);

  // 操作者直接在全圖上框選 ROI 並完成偵測。
  app.setPhotoRoi([[256, 512], [1280, 512], [1280, 1536], [256, 1536]]);
  await app.runPhotoDetect();
  assert.equal(calls.at(-1).url, "/photo/detect");
  assert.deepEqual(calls.at(-1).body.roi, [[256, 512], [1280, 512], [1280, 1536], [256, 1536]]);
  assert.equal(get("photoExportCsv").disabled, false);
});

test("第二輪審查 #1/#2/#5：偵測中改尺度撤銷舊結果、清空參考長度清尺度、ROI 連按保留原區域、改閾值清預覽、重置解除忙碌", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  app.reference = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
  runInNewContext("baseline = reference; reset()", app);

  const twoClusters = [
    {id: 0, x: 24, y: 24, bbox: [20, 20, 28, 28], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 400},
    {id: 1, x: 60, y: 50, bbox: [55, 45, 65, 55], surface: 120, roundness: 0.8, short_axis: 6, long_axis: 7, volume: 500},
  ];
  const pending = [];
  app.fetch = (url, opts) => new Promise(resolve => pending.push({url, body: opts?.body ? JSON.parse(opts.body) : null, resolve}));

  // #1a：首次偵測進行中將比例尺從 20 改為 40，原 20 px/mm 回應必須被撤銷。
  app.setLoadedPhoto({base64: "IMG", name: "a.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  const detReq = app.runPhotoDetect();
  get("photoPixelScale").value = "40";
  get("photoPixelScale").oninput();
  pending.shift().resolve({
    ok: true,
    json: async () => ({
      width: 100, height: 80, pixel_scale: 20, background_median: 200,
      thresholded_pixels: 220, particle_count: 2, surface_sum_px2: 220,
      outlines_png_base64: "OUT", clusters: twoClusters, csv: "OLD",
    }),
  });
  await detReq;
  assert.equal(get("photoExportCsv").disabled, true);
  assert.equal(app.getActivePhotoCsv(), null);

  // #1b：以參考線 40 px、長度 2 mm 完成偵測後清空參考長度，必須清除尺度與舊偵測。
  app.setPhotoRefLine({x: 10, y: 10}, {x: 50, y: 10});
  get("photoRefMm").value = "2";
  get("photoRefMm").oninput();
  assert.equal(get("photoPixelScale").value, "20");
  const detReq2 = app.runPhotoDetect();
  pending.shift().resolve({
    ok: true,
    json: async () => ({
      width: 100, height: 80, pixel_scale: 20, background_median: 200,
      thresholded_pixels: 220, particle_count: 2, surface_sum_px2: 220,
      outlines_png_base64: "OUT", clusters: twoClusters, csv: "OK",
    }),
  });
  await detReq2;
  assert.equal(get("photoExportCsv").disabled, false);
  get("photoRefMm").value = "";
  get("photoRefMm").oninput();
  assert.equal(get("photoPixelScale").value, "");
  assert.equal(get("photoExportCsv").disabled, true);
  assert.equal(app.getActivePhotoCsv(), null);

  // #2a：已確認 4 點 ROI 並完成偵測後，連按兩次「圈選 ROI」取消重畫，必須保留原 4 點 ROI。
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  app.setPhotoRoi([[10, 10], [70, 10], [70, 70], [10, 70]]);
  const thrReq = app.runPhotoThreshold();
  pending.shift().resolve({
    ok: true,
    json: async () => ({
      width: 100, height: 80, background_median: 200, thresholded_pixels: 100,
      thresholded_fraction_pct: 1.25, analysis_pixels: 3600,
      max_analysis_pixels: 4000000, max_detect_thresholded_pixels: 250000,
      roi_required: false, exceeds_detect_workload: false, preview_png_base64: "THR",
    }),
  });
  await thrReq;
  const detReq3 = app.runPhotoDetect();
  pending.shift().resolve({
    ok: true,
    json: async () => ({
      width: 100, height: 80, pixel_scale: 20, background_median: 200,
      thresholded_pixels: 100, particle_count: 2, surface_sum_px2: 220,
      outlines_png_base64: "OUT", clusters: twoClusters, csv: "OK",
    }),
  });
  await detReq3;
  get("photoToolRoi").onclick();
  get("photoToolRoi").onclick();
  assert.equal(get("photoRoiInfo").textContent, "已框選 4 點");
  assert.equal(get("photoExportCsv").disabled, false);

  // #2b：修改閾值必須同時清除舊閾值預覽與偵測結果。
  assert.equal(get("photoViewThr").disabled, false);
  get("photoThreshold").value = "80";
  get("photoThreshold").oninput();
  assert.equal(get("photoViewThr").disabled, true);
  assert.equal(get("photoViewOutlines").disabled, true);
  assert.equal(get("photoViewOrig")["aria-pressed"], "true");
  assert.equal(get("photoMetricThr").textContent, "—");

  // #5：偵測請求等待中按「重置基準」，必須解除按鈕忙碌鎖定與狀態。
  const detReq4 = app.runPhotoDetect();
  assert.equal(get("photoDetectBtn").disabled, true);
  assert.equal(get("photoPreviewBtn").disabled, true);
  get("reset").onclick();
  assert.equal(get("photoDetectBtn").disabled, false);
  assert.equal(get("photoPreviewBtn").disabled, false);
  assert.doesNotMatch(get("photoStatus").textContent, /正在偵測顆粒/);
  pending.shift().resolve({
    ok: true,
    json: async () => ({
      width: 100, height: 80, pixel_scale: 20, background_median: 200,
      thresholded_pixels: 100, particle_count: 2, surface_sum_px2: 220,
      outlines_png_base64: "OUT", clusters: twoClusters, csv: "LATE",
    }),
  });
  await detReq4;
  assert.equal(get("photoExportCsv").disabled, true);
});

test("第二輪審查 #3：照片修改使衍生待套用預覽與進行中轉入失效，但保留已套用沖煮樣本與獨立 CSV", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  app.reference = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
  app.basePsdRef = samplePsd();
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  const twoClusters = [
    {id: 0, x: 24, y: 24, bbox: [20, 20, 28, 28], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 400},
    {id: 1, x: 60, y: 50, bbox: [55, 45, 65, 55], surface: 120, roundness: 0.8, short_axis: 6, long_axis: 7, volume: 500},
  ];
  const pendingPsd = [];
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/photo/detect") {
      return Promise.resolve({
        ok: true,
        json: async () => ({
          width: 100, height: 80, pixel_scale: 20, background_median: 200,
          thresholded_pixels: 220, particle_count: 2, surface_sum_px2: 220,
          outlines_png_base64: "OUT", clusters: twoClusters, csv: "OK",
        }),
      });
    }
    if (url === "/psd" && body?.filename === "slow_photo_PSD_export_data.csv") {
      return new Promise(resolve => pendingPsd.push(resolve));
    }
    if (url === "/psd") {
      return Promise.resolve({ok: true, json: async () => samplePsd({source: body.filename, is_baseline: false})});
    }
    return Promise.resolve({
      ok: true,
      json: async () => ({
        starts: [0], curve, valid_cup: true, volume: 252, volume_time: 180, temp_time: 180,
        stop: 122, cup_temp: 74, tds: 13.5, ey: 15.0,
      }),
    });
  };

  // 1) 照片轉進粒徑分析（未套用）→ 回照片頁移除 1 顆 → 待套用的舊照片預覽立即失效。
  app.setLoadedPhoto({base64: "IMGB", name: "B.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  await app.runPhotoDetect();
  await app.sendPhotoToPsd();
  assert.match(get("psdSourceLine").textContent, /B_PSD_export_data\.csv/);
  assert.equal(get("applyPsd").disabled, false);

  app.erasePhotoClustersAt({x: 24, y: 24}, 5);
  assert.equal(get("applyPsd").disabled, true);
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);

  // 2) 重新轉入剩餘 1 顆並明確「套用至沖煮」→ 再載入新照片 C.png：
  //    已套用的沖煮樣本必須保留，但待套用預覽不可保留舊 B。
  await app.sendPhotoToPsd();
  await app.applyCurrentPsd();
  assert.match(get("psdApplyState").textContent, /已套用 · B_PSD_export_data\.csv/);
  app.setLoadedPhoto({base64: "IMGC", name: "C.png", width: 100, height: 80});
  assert.match(get("psdApplyState").textContent, /已套用 · B_PSD_export_data\.csv/);
  assert.equal(get("revertBrewPsd").hidden, false);
  assert.equal(get("applyPsd").disabled, true);
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);

  // 3) 進行中的照片轉入在照片變更後必須失效。
  app.setLoadedPhoto({base64: "IMGS", name: "slow_photo.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  await app.runPhotoDetect();
  const slowTransfer = app.sendPhotoToPsd();
  app.erasePhotoClustersAt({x: 24, y: 24}, 5);
  pendingPsd[0]({ok: true, json: async () => samplePsd({source: "slow_photo_PSD_export_data.csv", is_baseline: false})});
  await slowTransfer;
  assert.equal(get("applyPsd").disabled, true);

  // 4) 獨立上傳的 CSV 預覽不可被照片頁操作清除。
  await app.uploadPsdCsv("INDEPENDENT_CSV", "kinu28.csv");
  assert.match(get("psdSourceLine").textContent, /kinu28\.csv/);
  assert.equal(get("applyPsd").disabled, false);
  app.setLoadedPhoto({base64: "IMGD", name: "D.png", width: 100, height: 80});
  assert.match(get("psdSourceLine").textContent, /kinu28\.csv/);
  assert.equal(get("applyPsd").disabled, false);

  // 5) 覆核 #1：移除顆粒並轉進分析後，維持原參數直接重新「偵測顆粒」，
  //    新結果取代舊結果時必須立即使先前 1 顆的衍生預覽與進行中轉入失效。
  app.setLoadedPhoto({base64: "IMGE", name: "E.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  await app.runPhotoDetect();
  app.erasePhotoClustersAt({x: 24, y: 24}, 5);
  await app.sendPhotoToPsd();
  assert.match(get("psdSourceLine").textContent, /E_PSD_export_data\.csv/);
  assert.equal(get("applyPsd").disabled, false);
  await app.runPhotoDetect();
  assert.equal(get("applyPsd").disabled, true);
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);
});

test("覆核 #3：基準粒徑尚未載入時照片預覽失效必須清空數值、表格與圖表", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  app.reference = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
  // 僅載入沖煮基準，刻意讓 baselinePsd 維持 null（模擬 GET /psd 尚未完成或失敗）。
  runInNewContext("baseline = reference; baselinePsd = null; previewPsd = null; reset()", app);

  const twoClusters = [
    {id: 0, x: 24, y: 24, bbox: [20, 20, 28, 28], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 400},
    {id: 1, x: 60, y: 50, bbox: [55, 45, 65, 55], surface: 120, roundness: 0.8, short_axis: 6, long_axis: 7, volume: 500},
  ];
  app.fetch = async (url) => {
    if (url === "/photo/detect") {
      return {
        ok: true,
        json: async () => ({
          width: 100, height: 80, pixel_scale: 20, background_median: 200,
          thresholded_pixels: 220, particle_count: 2, surface_sum_px2: 220,
          outlines_png_base64: "OUT", clusters: twoClusters, csv: "OK",
        }),
      };
    }
    return {ok: true, json: async () => samplePsd({source: "F_PSD_export_data.csv", is_baseline: false})};
  };

  app.setLoadedPhoto({base64: "IMGF", name: "F.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  await app.runPhotoDetect();
  await app.sendPhotoToPsd();
  assert.equal(get("psdTableBody").children.length, 9);
  assert.equal(get("psdMetrics").children.length, 5);
  assert.ok(get("psdChart").texts.length > 0);

  // 移除一顆使照片衍生預覽失效：previewPsd 為 null，表格、指標、母體說明與圖表文字皆須清空。
  app.erasePhotoClustersAt({x: 24, y: 24}, 5);
  assert.equal(get("applyPsd").disabled, true);
  assert.equal(get("psdSourceLine").textContent, "尚無有效粒徑預覽");
  assert.equal(get("psdTableBody").children.length, 0);
  assert.equal(get("psdMetrics").children.length, 0);
  assert.equal(get("psdPopulationNote").textContent, "");
  assert.equal(get("psdChart").texts.length, 0);
});
