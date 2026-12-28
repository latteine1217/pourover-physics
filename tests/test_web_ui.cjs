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
  const buttons = get("timeline").children;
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
  assert.equal(get("metrics").children[3].children.length, 2);
  assert.equal(get("metrics").children[3].children[1].className, "ref");
  assert.equal(get("metrics").children[3].children[1].textContent, "11.70");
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
  assert.equal(get("timeline").children[1].children[0].textContent, "300");
  assert.equal(get("amount")["aria-invalid"], true);
  assert.equal(get("retry").disabled, true);
  assert.equal(get("add").disabled, true);
  assert.match(get("pourError").textContent, /20 mL\/s/);
  get("amount").value = 50;
  get("amount").oninput({target: get("amount")});
  assert.equal(get("add").disabled, false);
  app.cancel();
});

test("十段時間軸區塊標註水量、段次在可存取名稱，達上限時停用新增並說明", () => {
  const app = script();
  const get = app.document.getElementById;
  app.reference = {
    temperature: 92, pours: Array.from({length: 10}, (_, i) => [i * 15, 40.5, 5]),
  };
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  assert.equal(get("add").disabled, true);
  assert.equal(get("add").title, "最多 10 段");
  assert.equal(get("timeline").children.length, 10);
  assert.match(get("timeline").children[9]["aria-label"], /^第 10 段/);
  assert.equal(get("timeline").children[9].children[0].textContent, "40.5");
});

test("時間軸單位只出現在標題，配方只在時間軸出現一次且段落保留觸控高度", () => {
  const html = readFileSync("pour_over/web_assets/app.html", "utf8");
  const css = readFileSync("pour_over/web_assets/app.css", "utf8");
  assert.match(html, /注水時間軸 \(s\)/);
  assert.doesNotMatch(html, /id="pours"/);
  assert.match(html, /id="metrics"><\/div>\s*<p id="notice"/);
  assert.doesNotMatch(css, /#ticks::after/);
  assert.doesNotMatch(css, /#limits[^{}]*\{[^}]*float\s*:/);
  const height = Number(css.match(/#panel-brew #timeline button\.pour\s*\{[^}]*min-height: (\d+)px/)?.[1]);
  assert.ok(height >= 44);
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
  assert.match(html, /id="psdSubBase"/);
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

  // POST 等待期間切到資料來源「基準」（取代舊「檢視基準」按鈕），晚到回應不可覆蓋基準。
  const pB2 = app.handlePsdFile(fileB);
  await new Promise(r => setImmediate(r));
  get("psdSubBase").onclick();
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

test("修復 #1–#4：模型採用值、排除體積占比、同配方基準比較與 min_surface 截斷顯示", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 121.13, cup_temp: 74.61, tds: 11.64, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 120.9, cup_temp: 75.0, tds: 11.56, time: [0], inlet: [0]},
  };
  const clumpedPsd = samplePsd({
    source: "clumps_4mm.csv",
    is_baseline: false,
    particle_count: 1961,
    in_range_count: 1922,
    below_range_count: 19,
    above_range_count: 20,
    d32_mm: 1.979794508246,
    dv50_mm: 4.0,
    model_d32_mm: 1.06916000512,
    model_dv50_mm: 1.34814516983,
    below_range_volume_fraction: 0.00000372,
    above_range_volume_fraction: 0.62782609,
    out_of_range_volume_fraction: 0.62782981,
    detection_floor_surface_px: 5.0,
    detection_floor_assumed: true,
  });
  const basePsd = samplePsd({
    model_d32_mm: 1.06916000512,
    model_dv50_mm: 1.34814516983,
    below_range_volume_fraction: 0.00001,
    above_range_volume_fraction: 0.0,
    out_of_range_volume_fraction: 0.00001,
    detection_floor_surface_px: 5.0,
    detection_floor_assumed: true,
  });
  app.reference = baseSim;
  app.basePsdRef = basePsd;
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  const calls = [];
  app.fetch = async (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    calls.push({url, body});
    if (url === "/psd") {
      if (body.min_surface === 100) {
        return {
          ok: true,
          json: async () => samplePsd({
            source: "photo_100_PSD_export_data.csv",
            is_baseline: false,
            model_d32_mm: 0.92,
            model_dv50_mm: 1.12,
            below_range_volume_fraction: 0,
            above_range_volume_fraction: 0,
            out_of_range_volume_fraction: 0,
            pixel_scale_px_per_mm: 100,
            detection_floor_mm: 0.1128379167,
            detection_floor_surface_px: 100,
            detection_floor_assumed: false,
            bins: samplePsd().bins.map((b, i) => (i === 0 ? {...b, censored: true} : b)),
          }),
        };
      }
      return {ok: true, json: async () => clumpedPsd};
    }
    if (url === "/simulate-psd") {
      return {
        ok: true,
        json: async () => ({
          starts: [0], curve, valid_cup: true, volume: 252.0, volume_time: 180, temp_time: 180,
          stop: 128.33, cup_temp: 73.67, tds: 11.62, ey: 14.64,
          psd: clumpedPsd,
          baseline_comparison: {
            stop: 128.33, volume: 252.0, volume_time: 180, temp_time: 180,
            valid_cup: true, cup_temp: 73.67, tds: 11.62, ey: 14.64,
          },
        }),
      };
    }
    if (url === "/photo/detect") {
      return {
        ok: true,
        json: async () => ({
          width: 200, height: 200, pixel_scale: 100, min_surface_px: 100,
          background_median: 200, thresholded_pixels: 400, particle_count: 2, surface_sum_px2: 400,
          outlines_png_base64: "OUT",
          clusters: [
            {id: 0, x: 40, y: 40, bbox: [30, 30, 50, 50], surface: 200, roundness: 1, short_axis: 8, long_axis: 8, volume: 1600},
            {id: 1, x: 100, y: 100, bbox: [80, 80, 120, 120], surface: 200, roundness: 1, short_axis: 8, long_axis: 8, volume: 1600},
          ],
          csv: "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE\n0,200,1,8,8,1600,100\n",
        }),
      };
    }
    return {ok: true, json: async () => ({})};
  };

  // 1) 粒徑頁維持全樣本 d32/Dv50 並標示模型採用值，套用前顯示排除體積比例與團塊提示。
  await app.uploadPsdCsv("CLUMP_CSV", "clumps_4mm.csv");
  // 指標列 d32、Dv50 為主指標並置前（索引 0、1）。
  assert.match(get("psdMetrics").children[0].textContent, /全樣本/);
  assert.equal(get("psdMetrics").children[0].children[0].textContent, "1.980");
  assert.match(get("psdMetrics").children[0].children[1].textContent, /1\.069/);
  assert.equal(get("psdMetrics").children[1].children[0].textContent, "4.000");
  assert.match(get("psdMetrics").children[1].children[1].textContent, /1\.348/);
  assert.match(get("psdRangeSummary").textContent, /62\.78%/);
  assert.match(get("psdRangeSummary").textContent, /0\.075–3\.00 mm/);
  assert.match(get("psdFloorNote").textContent, /5 px²/);

  // 2) 套用後沖煮來源卡與揭露使用模型值並顯示入箱數；同配方比較並列差值且明示重播差異與流速限制。
  await app.applyCurrentPsd();
  assert.match(get("brewPsdMeta").textContent, /1\.069/);
  assert.match(get("brewPsdMeta").textContent, /1\.348/);
  assert.match(get("brewPsdMeta").textContent, /1,922/);
  assert.doesNotMatch(get("brewPsdMeta").textContent, /1\.980/);
  assert.match(get("psdDisclosure").textContent, /1\.069/);
  assert.match(get("psdDisclosure").textContent, /1,922/);
  assert.match(get("psdDisclosure").textContent, /分段等速/);
  assert.match(get("psdDisclosure").textContent, /180 s/);
  assert.match(get("psdDisclosure").textContent, /反應受到限制/);
  assert.doesNotMatch(get("psdDisclosure").textContent, /完全無影響/);
  // 同配方基準比較（原 Kinu 29 條件下 Δ 為 0）。
  assert.match(get("metrics").children[0].children[1].textContent, /128\.3/);
  assert.match(get("metrics").children[0].children[1].children[0].textContent, /0\.0/);

  // 缺值不得造數字（stop / tds 為 null 或缺少 baseline_comparison 時皆應顯示 —）。
  app.show({
    starts: [0], curve, valid_cup: true, volume: 210, volume_time: 180, temp_time: 180,
    stop: null, cup_temp: 74, tds: null, ey: 12.1,
    baseline_comparison: {
      stop: 128.3, volume: 252, volume_time: 180, temp_time: 180,
      valid_cup: true, cup_temp: 73.7, tds: 11.62, ey: 14.64,
    },
  }, clumpedPsd);
  assert.equal(get("metrics").children[0].children[0].textContent, "—");
  assert.match(get("metrics").children[0].children[1].children[0].textContent, /—/);
  assert.equal(get("metrics").children[3].children[0].textContent, "—");
  assert.match(get("metrics").children[3].children[1].children[0].textContent, /—/);
  app.show({
    starts: [0], curve, valid_cup: true, volume: 210, volume_time: 180, temp_time: 180,
    stop: 128.3, cup_temp: 74, tds: 11.6, ey: 14.6,
  }, clumpedPsd);
  assert.match(get("metrics").children[0].children[1].textContent, /—/);
  assert.match(get("metrics").children[0].children[1].children[0].textContent, /—/);

  // 3) 照片 min_surface=100、100 px/mm 延續至 /psd 與 /simulate-psd；空值與非法 min_surface 皆被攔截。
  app.setLoadedPhoto({base64: "IMG", name: "photo_100.png", width: 200, height: 200});
  get("photoPixelScale").value = "100";
  get("photoPixelScale").oninput();
  for (const badVal of ["", "0", "10001"]) {
    get("photoMinSurface").value = badVal;
    const countBeforeBad = calls.length;
    await app.runPhotoDetect();
    assert.equal(calls.length, countBeforeBad, `非法 min_surface (${badVal}) 不應送出請求`);
    assert.equal(get("photoMinSurface")["aria-invalid"], true);
    assert.match(get("photoStatus").textContent, /最小面積/);
  }

  get("photoMinSurface").value = "100";
  await app.runPhotoDetect();
  await app.sendPhotoToPsd();
  const psdPhotoCall = calls.filter(c => c.url === "/psd").at(-1);
  assert.equal(psdPhotoCall.body.min_surface, 100);
  assert.equal(get("psdMetrics").children[4].children[0].textContent, "112.84");
  assert.match(get("psdFloorNote").textContent, /100 px²/);
  assert.match(get("psdTableBody").children[0].children[4].textContent, /偵測下限截斷/);
  await app.applyCurrentPsd();
  const simPhotoCall = calls.filter(c => c.url === "/simulate-psd").at(-1);
  assert.equal(simPhotoCall.body.min_surface, 100);
});

test("修復 #5：102°C 或網路失敗不可標示已套用、A→B 失敗維持 A、退回失敗與快速切換不混用狀態", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 121.1, cup_temp: 74.6, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 120.9, cup_temp: 75.0, tds: 11.56, time: [0], inlet: [0]},
  };
  const psdA = samplePsd({source: "sampleA.csv", is_baseline: false, model_d32_mm: 0.91, model_dv50_mm: 1.13});
  const psdB = samplePsd({source: "sampleB.csv", is_baseline: false, model_d32_mm: 0.78, model_dv50_mm: 0.98});
  const simResA = {
    starts: [0], curve, valid_cup: true, volume: 252, volume_time: 180, temp_time: 180,
    stop: 128.5, cup_temp: 73.7, tds: 13.5, ey: 16.2, psd: psdA,
    baseline_comparison: {stop: 128.3, volume: 252, volume_time: 180, temp_time: 180, valid_cup: true, cup_temp: 73.7, tds: 11.6, ey: 14.6},
  };
  const simResBase90 = {
    starts: [0], curve, valid_cup: true, volume: 251, volume_time: 180, temp_time: 180,
    stop: 129.0, cup_temp: 72.1, tds: 11.2, ey: 14.1,
  };
  app.reference = baseSim;
  app.basePsdRef = samplePsd({model_d32_mm: 1.069, model_dv50_mm: 1.348});
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  const calls = [];
  let mode = "ok";
  app.fetch = async (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    calls.push({url, body});
    if (url === "/psd") {
      return {ok: true, json: async () => (body.filename === "sampleA.csv" ? psdA : psdB)};
    }
    if (mode === "network_error") throw new Error("offline");
    if (mode === "server_error") return {ok: false, json: async () => ({error: "模擬忙碌中"})};
    if (url === "/simulate-psd") return {ok: true, json: async () => simResA};
    return {ok: true, json: async () => simResBase90};
  };

  // Case 1：102°C 無效水溫按套用 A -> 不可顯示已套用、不發請求、修正為 90°C 後應走基準 /simulate（不可偷套 A）。
  await app.uploadPsdCsv("CSV_A", "sampleA.csv");
  get("temperature").value = "102";
  get("slider").value = "102";
  const beforeInvalid = calls.length;
  await app.applyCurrentPsd();
  assert.equal(calls.length, beforeInvalid);
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.match(get("brewPsdSource").textContent, /Kinu 29/);
  assert.equal(get("revertBrewPsd").hidden, true);
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.match(get("psdSourceLine").textContent, /sampleA\.csv（尚未套用至沖煮）/);
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("overlay").hidden, false);
  assert.match(get("resultState").textContent, /輸入錯誤/);

  // 修正水溫回 90°C 並模擬 -> 必須打 /simulate，而非 /simulate-psd。
  get("temperature").value = "90";
  get("slider").value = "90";
  await app.simulate(app.recipe());
  assert.equal(calls.at(-1).url, "/simulate");
  assert.equal(get("brewPsdBadge").textContent, "基準");

  // Case 2：網路失敗按套用 A -> 不可顯示已套用，後續編輯仍走 /simulate。
  mode = "network_error";
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.equal(get("psdDisclosure").hidden, true);
  assert.match(get("resultState").textContent, /連線失敗/);
  assert.equal(get("metrics").children[3].children[0].textContent, "11.20");
  mode = "ok";
  get("temperature").value = "89";
  await app.simulate(app.recipe());
  assert.equal(calls.at(-1).url, "/simulate");

  // Case 3：先成功套用 A，再預覽 B 並在套用 B 時失敗（伺服器錯誤與 102°C）-> 維持 A，後續編輯維持打 CSV_A。
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdBadge").textContent, "已套用");
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("metrics").children[3].children[0].textContent, "13.50");

  await app.uploadPsdCsv("CSV_B", "sampleB.csv");
  mode = "server_error";
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdBadge").textContent, "已套用");
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("psdApplyState").textContent, "已套用 · sampleA.csv");
  assert.match(get("psdDisclosure").textContent, /sampleA\.csv/);
  assert.equal(get("metrics").children[3].children[0].textContent, "13.50");
  assert.match(get("resultState").textContent, /模擬失敗.*維持 sampleA\.csv/);

  // 102°C 時再按套用 B -> 仍維持 A。
  get("temperature").value = "102";
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("psdApplyState").textContent, "已套用 · sampleA.csv");

  // 102°C 時按退回基準粒徑 -> 失敗，仍維持 A，不可清空為基準。
  await app.revertToBaselinePsd();
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("revertBrewPsd").hidden, false);

  // 改回合法 91°C 後模擬：仍必須維持已套用之 sampleA.csv（不可偷偷變 B 或基準）。
  mode = "ok";
  get("temperature").value = "91";
  await app.simulate(app.recipe());
  assert.equal(calls.at(-1).url, "/simulate-psd");
  assert.equal(calls.at(-1).body.csv, "CSV_A");

  // Case 4：自訂配方 91°C 下按退回基準粒徑若網路失敗 -> 維持 sampleA.csv。
  mode = "network_error";
  await app.revertToBaselinePsd();
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("psdApplyState").textContent, "已套用 · sampleA.csv");
  assert.match(get("resultState").textContent, /連線失敗.*維持 sampleA\.csv/);

  // Case 5：快速切換（套用 B 進行中改編輯配方或重置，晚到舊回應不可覆寫狀態）。
  const deferred = [];
  app.fetch = (url, opts) => new Promise(resolve => deferred.push({url, body: JSON.parse(opts.body), resolve}));
  const applyBReq = app.applyCurrentPsd();
  assert.match(get("psdApplyState").textContent, /套用中 · sampleB\.csv/);
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv", "請求尚未成功前來源卡不可先切換為 B");
  // 在 B 回應前按重置基準，隨後舊 B 回應到達，必須完全忽略。
  get("reset").onclick();
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdApplyState").textContent, "使用基準");
  deferred.shift().resolve({
    ok: true,
    json: async () => ({...simResA, tds: 99.9, psd: psdB}),
  });
  await applyBReq;
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("metrics").children[3].children[0].textContent, "11.60");

  // Case 6：套用 A 後，套用 B 進行中改編輯水溫或拖曳中斷 -> 取消 B、維持 A、晚到 B 回應忽略，且新配方同步更新同配方比較。
  app.fetch = async (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/psd") return {ok: true, json: async () => (body.filename === "sampleA.csv" ? psdA : psdB)};
    return {ok: true, json: async () => simResA};
  };
  await app.uploadPsdCsv("CSV_A", "sampleA.csv");
  await app.applyCurrentPsd();
  await app.uploadPsdCsv("CSV_B", "sampleB.csv");

  const raceQueue = [];
  app.fetch = (url, opts) => new Promise(resolve => raceQueue.push({url, body: JSON.parse(opts.body), resolve}));
  const pendingB = app.applyCurrentPsd();
  assert.match(get("psdApplyState").textContent, /套用中 · sampleB\.csv/);

  // 拖曳開始並取消：應取消套用 B 且維持 A，不可卡在套用中。
  const track = get("timeline");
  const bar = track.children[0];
  const ptr = {button: 0, isPrimary: true, pointerId: 7, pointerType: "mouse", currentTarget: bar};
  bar.onpointerdown({...ptr, clientX: 100});
  track.onpointermove({...ptr, clientX: 220});
  track.onpointercancel({...ptr, type: "pointercancel"});
  assert.equal(get("psdApplyState").textContent, "已套用 · sampleA.csv");
  assert.match(get("resultState").textContent, /已取消粒徑切換/);

  // 後續編輯水溫 88°C 並成功回應 -> 應以 CSV_A 計算並同步更新同配方比較。
  get("temperature").value = "88";
  const edit88 = app.simulate(app.recipe());
  assert.equal(raceQueue.at(-1).url, "/simulate-psd");
  assert.equal(raceQueue.at(-1).body.csv, "CSV_A");
  assert.equal(raceQueue.at(-1).body.temperature, 88);
  raceQueue[1].resolve({
    ok: true,
    json: async () => ({
      ...simResA, tds: 12.8,
      baseline_comparison: {stop: 130.1, volume: 251, volume_time: 180, temp_time: 180, valid_cup: true, cup_temp: 71.2, tds: 10.9, ey: 13.8},
    }),
  });
  await edit88;
  // 晚到的 B 回應必須被忽略。
  raceQueue[0].resolve({ok: true, json: async () => ({...simResA, tds: 88.8, psd: psdB})});
  await pendingB;
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("metrics").children[3].children[0].textContent, "12.80");
  assert.match(get("metrics").children[3].children[1].textContent, /10\.90/);
  assert.match(get("metrics").children[3].children[1].children[0].textContent, /\+1\.90/);

  // Case 7：自訂配方 88°C 下退回基準粒徑成功 -> 同步切回基準且移除同配方基準比較副標。
  app.fetch = async (url, opts) => {
    assert.equal(url, "/simulate");
    assert.equal(JSON.parse(opts.body).temperature, 88);
    return {ok: true, json: async () => simResBase90};
  };
  await app.revertToBaselinePsd();
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.equal(get("psdDisclosure").hidden, true);
  assert.deepEqual(get("metrics").children[3].children.map(child => child.className), [undefined, "ref"]);
});

test("回歸：cancelRequest 清除殘留套用／退回提示、拖曳中斷、不覆蓋新樣本提示與照片變更作廢待決套用", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 121.1, cup_temp: 74.6, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 120.9, cup_temp: 75.0, tds: 11.56, time: [0], inlet: [0]},
  };
  const psdK28 = samplePsd({source: "PSD_export_data.csv", is_baseline: false, model_d32_mm: 0.91, model_dv50_mm: 1.13});
  const psdOther = samplePsd({source: "other.csv", is_baseline: false, model_d32_mm: 0.80, model_dv50_mm: 1.01});
  const simCustomBase91 = {
    starts: [0], curve, valid_cup: true, volume: 251, volume_time: 180, temp_time: 180,
    stop: 128.8, cup_temp: 73.1, tds: 11.5, ey: 14.4,
  };
  const simCustomPsd = {
    starts: [0], curve, valid_cup: true, volume: 252, volume_time: 180, temp_time: 180,
    stop: 128.5, cup_temp: 73.6, tds: 13.6, ey: 16.5, psd: psdK28,
    baseline_comparison: {stop: 128.3, volume: 252, volume_time: 180, temp_time: 180, valid_cup: true, cup_temp: 73.7, tds: 11.6, ey: 14.6},
  };
  app.reference = baseSim;
  app.basePsdRef = samplePsd({model_d32_mm: 1.069, model_dv50_mm: 1.348});
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);

  // 1) 瀏覽器重現情境：預覽 Kinu28 -> 按套用（延遲 /simulate-psd）-> 立即改水溫為 91 -> 新配方以基準粒徑完成模擬。
  const timers = [];
  app.setTimeout = fn => { timers.push(fn); return timers.length; };
  app.clearTimeout = () => {};
  const deferred = [];
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/psd") return Promise.resolve({ok: true, json: async () => psdK28});
    return new Promise(resolve => deferred.push({url, body, resolve}));
  };
  await app.uploadPsdCsv("CSV_K28", "PSD_export_data.csv");
  const delayedApply = app.applyCurrentPsd();
  assert.match(get("psdStatus").textContent, /正在套用 PSD_export_data\.csv/);

  // 立即改水溫為 91，應立即取消套用並清理 #psdStatus。
  get("temperature").value = "91";
  get("temperature").oninput();
  assert.doesNotMatch(get("psdStatus").textContent, /正在套用/);
  assert.match(get("psdStatus").textContent, /已取消套用 PSD_export_data\.csv（維持基準粒徑）/);
  assert.equal(get("psdApplyState").textContent, "使用基準");

  // 觸發 91°C debounce 模擬並完成（必須走 /simulate 基準粒徑），隨後晚到 /simulate-psd 回應被忽略。
  const sim91Promise = timers.pop()();
  assert.equal(deferred.at(-1).url, "/simulate");
  assert.equal(deferred.at(-1).body.temperature, 91);
  deferred[1].resolve({ok: true, json: async () => simCustomBase91});
  await sim91Promise;
  deferred[0].resolve({ok: true, json: async () => simCustomPsd});
  await delayedApply;
  assert.doesNotMatch(get("psdStatus").textContent, /正在套用/);
  assert.match(get("psdSourceLine").textContent, /PSD_export_data\.csv（尚未套用至沖煮）/);
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdDisclosure").hidden, true);

  // 2) 退回中以改水溫或拖曳中斷，須清理「正在退回基準粒徑」殘留狀態文字。
  deferred.length = 0;
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/simulate-psd") return Promise.resolve({ok: true, json: async () => simCustomPsd});
    return new Promise(resolve => deferred.push({url, body, resolve}));
  };
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdSource").textContent, "PSD_export_data.csv");

  // 88°C 下啟動退回基準，再以拖曳中斷 -> 應清掉「正在退回」並顯示維持原樣本。
  const revertDrag = app.revertToBaselinePsd();
  assert.match(get("psdStatus").textContent, /正在退回基準粒徑/);
  const track = get("timeline");
  const bar = track.children[0];
  const ptr = {button: 0, isPrimary: true, pointerId: 9, pointerType: "mouse", currentTarget: bar};
  bar.onpointerdown({...ptr, clientX: 100});
  track.onpointermove({...ptr, clientX: 220});
  assert.doesNotMatch(get("psdStatus").textContent, /正在退回/);
  assert.match(get("psdStatus").textContent, /已取消退回基準粒徑（維持 PSD_export_data\.csv）/);
  track.onpointercancel({...ptr, type: "pointercancel"});
  deferred.shift().resolve({ok: true, json: async () => simCustomBase91});
  await revertDrag;
  assert.equal(get("brewPsdSource").textContent, "PSD_export_data.csv");

  // 3) 套用 A 進行中已開始載入不同樣本 B 時，cancelRequest 不可覆蓋新樣本 B 的提示。
  deferred.length = 0;
  const pendingPsdLoad = [];
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/psd") return new Promise(resolve => pendingPsdLoad.push({body, resolve}));
    return new Promise(resolve => deferred.push({url, body, resolve}));
  };
  const applyAgain = app.applyCurrentPsd();
  assert.match(get("psdStatus").textContent, /正在套用 PSD_export_data\.csv/);
  const loadOther = app.uploadPsdCsv("CSV_OTHER", "other.csv");
  assert.match(get("psdStatus").textContent, /正在分析 other\.csv/);
  // 編輯水溫觸發 cancelRequest：#psdStatus 仍必須保留 other.csv 載入提示。
  get("temperature").value = "90";
  get("temperature").oninput();
  assert.match(get("psdStatus").textContent, /正在分析 other\.csv/);
  pendingPsdLoad.shift().resolve({ok: true, json: async () => psdOther});
  await loadOther;
  assert.match(get("psdStatus").textContent, /已解析 other\.csv/);
  deferred.shift().resolve({ok: true, json: async () => simCustomPsd});
  await applyAgain;

  // 4) 照片衍生預覽在 pending 套用期間因照片變更失效 -> 立即取消待決套用，且晚到回應不可套用過期照片樣本。
  get("reset").onclick();
  const photoClusters = [
    {id: 0, x: 24, y: 24, bbox: [20, 20, 28, 28], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 400},
    {id: 1, x: 60, y: 50, bbox: [55, 45, 65, 55], surface: 120, roundness: 0.8, short_axis: 6, long_axis: 7, volume: 500},
  ];
  const photoSimDeferred = [];
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/photo/detect") {
      return Promise.resolve({
        ok: true,
        json: async () => ({
          width: 100, height: 80, pixel_scale: 20, min_surface_px: 5, background_median: 200,
          thresholded_pixels: 220, particle_count: 2, surface_sum_px2: 220,
          outlines_png_base64: "OUT", clusters: photoClusters, csv: "PHOTO_CSV",
        }),
      });
    }
    if (url === "/psd") {
      return Promise.resolve({
        ok: true,
        json: async () => samplePsd({source: "P_PSD_export_data.csv", is_baseline: false, model_d32_mm: 0.85, model_dv50_mm: 1.05}),
      });
    }
    return new Promise(resolve => photoSimDeferred.push({url, body, resolve}));
  };
  app.setLoadedPhoto({base64: "IMGP", name: "P.png", width: 100, height: 80});
  get("photoPixelScale").value = "20";
  get("photoPixelScale").oninput();
  await app.runPhotoDetect();
  await app.sendPhotoToPsd();
  const pendingPhotoApply = app.applyCurrentPsd();
  assert.match(get("psdApplyState").textContent, /套用中 · P_PSD_export_data\.csv/);

  // 尚未回應前在照片頁移除一顆使照片預覽失效 -> 應立即取消待決照片套用，晚到回應完全忽略。
  app.erasePhotoClustersAt({x: 24, y: 24}, 5);
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.doesNotMatch(get("psdStatus").textContent, /正在套用/);
  assert.match(get("resultState").textContent, /照片變更已取消套用/);

  photoSimDeferred.shift().resolve({
    ok: true,
    json: async () => ({...simCustomPsd, tds: 77.7, psd: samplePsd({source: "P_PSD_export_data.csv", is_baseline: false})}),
  });
  await pendingPhotoApply;
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdApplyState").textContent, "使用基準");
  assert.equal(get("psdDisclosure").hidden, true);
  assert.equal(get("metrics").children[3].children[0].textContent, "11.60");

  // 5) Codex #1 精確重現：照片進階參數 min_surface 變更作廢待決套用，晚到回應忽略且後續配方編輯不誤套舊樣本。
  const photoMinDeferred = [];
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/psd") {
      return Promise.resolve({
        ok: true,
        json: async () => samplePsd({source: "photo_min100.csv", is_baseline: false, model_d32_mm: 0.85, model_dv50_mm: 1.05}),
      });
    }
    return new Promise(resolve => photoMinDeferred.push({url, body, resolve}));
  };
  await app.uploadPsdCsv("CSV_PHOTO_MIN100", "photo_min100.csv", null, runInNewContext("photoSourceVersion", app), 100);
  const pendingPhotoMin = app.applyCurrentPsd();
  assert.match(get("psdApplyState").textContent, /套用中 · photo_min100\.csv/);
  get("tab-psd").onclick();
  get("psdSubPhoto").onclick();
  get("photoMinSurface").value = "5";
  get("photoMinSurface").oninput();
  assert.equal(get("psdApplyState").textContent, "使用基準");
  photoMinDeferred.shift().resolve({ok: true, json: async () => ({...simCustomPsd, tds: 55.5})});
  await pendingPhotoMin;
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("psdDisclosure").hidden, true);
  // 後續配方編輯須走基準 /simulate，不可偷偷套用失效照片樣本。
  get("temperature").value = "89";
  const afterInvalidateEdit = app.simulate(app.recipe());
  assert.equal(photoMinDeferred.at(-1).url, "/simulate");
  photoMinDeferred.shift().resolve({ok: true, json: async () => simCustomBase91});
  await afterInvalidateEdit;
  assert.equal(get("brewPsdBadge").textContent, "基準");
});

test("Codex #2 & #4：基準粒徑尚未取得時重置／退回清空來源卡與長條；小於 0.0001% 非零占比不顯示為零", async () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  const baseSim = {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 121.1, cup_temp: 74.6, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 120.9, cup_temp: 75.0, tds: 11.56, time: [0], inlet: [0]},
  };
  const psdA = samplePsd({
    source: "sampleA.csv",
    is_baseline: false,
    model_d32_mm: 0.91,
    model_dv50_mm: 1.13,
    below_range_count: 1,
    above_range_count: 0,
    below_range_volume_fraction: 1e-9,
    above_range_volume_fraction: 0,
    out_of_range_volume_fraction: 1e-9,
  });
  const simResA = {
    starts: [0], curve, valid_cup: true, volume: 252, volume_time: 180, temp_time: 180,
    stop: 128.5, cup_temp: 73.7, tds: 13.5, ey: 16.2, psd: psdA,
    baseline_comparison: {stop: 128.3, volume: 252, volume_time: 180, temp_time: 180, valid_cup: true, cup_temp: 73.7, tds: 11.6, ey: 14.6},
  };
  app.reference = baseSim;
  runInNewContext("baseline = reference; baselinePsd = null; previewPsd = null; reset()", app);

  // GET /psd 失敗，但使用者仍可上傳並套用自訂 CSV。
  app.fetch = async (url) => {
    if (url === "/psd") throw new Error("offline");
    return {ok: true, json: async () => simResA};
  };
  await app.loadBaselinePsd();
  assert.equal(get("brewPsdSource").textContent, "Kinu 29 4:12");
  assert.match(get("brewPsdMeta").textContent, /尚未取得/);
  assert.equal(get("brewPsdBars").children.length, 0);

  // #4：formatSharePct 對極小正值 1e-9 / 5e-7 顯示 <0.0001%，對 0 顯示 0.00%，並正確反映於粒徑摘要與揭露。
  assert.equal(app.formatSharePct(0), "0.00%");
  assert.equal(app.formatSharePct(1e-9), "<0.0001%");
  assert.equal(app.formatSharePct(5e-7), "<0.0001%");
  assert.equal(app.formatSharePct(1e-6), "0.0001%");
  assert.equal(app.formatSharePct(0.62782609), "62.78%");

  app.fetch = async (url) => {
    if (url === "/psd") return {ok: true, json: async () => psdA};
    return {ok: true, json: async () => simResA};
  };
  await app.uploadPsdCsv("CSV_A", "sampleA.csv");
  assert.match(get("psdRangeSummary").textContent, /<0\.0001%/);
  assert.doesNotMatch(get("psdRangeSummary").textContent, /低於 0\.075 mm 占 0\.0000%/);
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("brewPsdBars").children.length, 9);
  assert.match(get("psdDisclosure").textContent, /<0\.0001%/);

  // #2a：重置基準後，即使 baselinePsd 為 null，來源卡也必須還原基準名稱、標明尚未取得並清空 9 根長條。
  get("reset").onclick();
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("brewPsdSource").textContent, "Kinu 29 4:12");
  assert.match(get("brewPsdMeta").textContent, /尚未取得/);
  assert.equal(get("brewPsdBars").children.length, 0);

  // #2b：再套用一次並於原基準配方按退回基準粒徑，來源卡亦須同步清空，不殘留 sampleA.csv。
  await app.applyCurrentPsd();
  assert.equal(get("brewPsdSource").textContent, "sampleA.csv");
  assert.equal(get("brewPsdBars").children.length, 9);
  await app.revertToBaselinePsd();
  assert.equal(get("brewPsdBadge").textContent, "基準");
  assert.equal(get("brewPsdSource").textContent, "Kinu 29 4:12");
  assert.match(get("brewPsdMeta").textContent, /尚未取得/);
  assert.equal(get("brewPsdBars").children.length, 0);
});

test("移開濾杯：欄位驗證、請求帶出、非基準、重置清空、讀值文案與濾杯殘留", async () => {
  const app = script();
  const get = app.document.getElementById;
  const pours = [[0, 60, 10], [45, 240, 35]];
  const check = remove_at => app.validate({temperature: 92, pours, remove_at});
  for (const ok of [null, 80, 100.5, 180]) assert.equal(check(ok), undefined);
  for (const bad of [0, 0.5, 181, NaN, 79.9]) assert.equal(check(bad)?.field, "removeAt");
  assert.match(check(79).message, /不得早於最後一段注水結束（80 s）/);
  assert.equal(app.validate({temperature: 92, pours}), undefined);

  const curve = {time: [0, 33, 90, 100]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 5, 10, 55.06];
  const removedResult = {
    starts: [0, 33], curve, valid_cup: true, volume: 244.88, volume_time: 100, temp_time: 100,
    stop: null, cup_temp: 72.3, tds: 10.38, ey: 12.71, remove_at: 100, left_in_dripper: 55.06,
  };
  app.reference = {
    ...removedResult, temperature: 92, pours: [[0, 43, 7], [33, 60, 10]], volume_time: 125, temp_time: 132,
    stop: 121, calibrated_tds: 11.5, remove_at: undefined, left_in_dripper: undefined,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [33], inlet: [5]},
  };
  const track = get("timeline");
  const marks = {};
  track.classList = {toggle(name, on) { marks[name] = on; }};
  track.style = {setProperty(key, value) { marks[key] = value; }};
  const metricsBox = get("metrics");
  metricsBox.classList = {toggle(name, on) { metricsBox[`class:${name}`] = on; }};
  runInNewContext("baseline = reference; reset()", app);
  assert.equal(app.isBaselineRecipe(), true);
  assert.equal("remove_at" in app.recipe(), false);
  assert.equal(marks.removed, false);

  const calls = [];
  const scheduled = [];
  app.setTimeout = fn => scheduled.push(fn) && fn;
  app.fetch = async (url, opts) => {
    calls.push({url, body: JSON.parse(opts.body)});
    return {ok: true, json: async () => (url === "/simulate-psd"
      ? {...removedResult, psd: samplePsd({source: "kinu28.csv", is_baseline: false}),
        baseline_comparison: {...removedResult, tds: 10.2}}
      : removedResult)};
  };

  // 非空即切換為自訂模擬，請求帶出 remove_at。
  get("removeAt").value = "100";
  get("removeAt").oninput();
  assert.equal(app.isBaselineRecipe(), false);
  assert.equal(marks.removed, true);
  assert.equal(marks["--remove"], `${100 * 100 / 180}%`);
  assert.match(get("resultState").textContent, /計算中/);
  await scheduled.at(-1)();
  assert.equal(calls.at(-1).url, "/simulate");
  assert.deepEqual(calls.at(-1).body, {temperature: 92, pours: [[0, 43, 7], [33, 60, 10]], remove_at: 100});

  // 讀值文案、未停流提示與濾杯殘留。
  assert.match(get("readings").textContent, /取移開濾杯時 100 s.*濾杯殘留 55\.1 mL/);
  assert.match(get("readings").textContent, /不含出口暫存/);
  assert.match(get("notice").textContent, /移開濾杯時仍在出液.*55\.1 mL/);
  assert.doesNotMatch(get("notice").textContent, /180/);
  assert.match(get("notes").textContent, /移開濾杯（100 s）/);
  const tiles = get("metrics").children;
  assert.equal(tiles.length, 6);
  assert.equal(metricsBox["class:removed"], true);
  assert.equal(tiles[5]["data-label"], "濾杯殘留 (mL)");
  assert.equal(tiles[5].children[0].textContent, "55.1");
  assert.equal(tiles[3].children[0].textContent, "10.38");
  app.draw();
  assert.ok(get("volume").lines.includes(38 + 100 / 180 * (772 - 14 - 38)));
  assert.ok(get("volume").texts.includes("Remove"));

  // 自訂粒徑亦帶出 remove_at，對照文案改用移開時刻；濾杯殘留不顯示同配方差值。
  app.psdRef = {source: "kinu28.csv", csvText: "CSV28", minSurface: null};
  runInNewContext("appliedPsd = psdRef", app);
  await app.simulate(app.recipe());
  assert.equal(calls.at(-1).url, "/simulate-psd");
  assert.equal(calls.at(-1).body.remove_at, 100);
  assert.equal(calls.at(-1).body.csv, "CSV28");
  assert.match(get("psdDisclosure").textContent, /移開濾杯時 100 s 讀值/);
  assert.doesNotMatch(get("psdDisclosure").textContent, /180 s/);
  assert.equal(get("metrics").children[5].children.length, 1);
  assert.match(get("metrics").children[3].children[1].textContent, /同配方基準 10\.20/);
  runInNewContext("appliedPsd = null", app);

  // 非法值：早於注水結束、超出範圍、非數字輸入；皆擋下且不送出。
  const sent = calls.length;
  for (const [value, badInput, pattern] of [["30", false, /不得早於/], ["181", false, /1–180/], ["", true, /1–180/]]) {
    get("removeAt").value = value;
    get("removeAt").validity = {badInput};
    get("removeAt").oninput();
    assert.match(get("conditionError").textContent, pattern);
    assert.equal(get("removeAt")["aria-invalid"], true);
    assert.equal(get("retry").disabled, true);
    assert.match(get("resultState").textContent, /輸入錯誤/);
  }
  get("removeAt").validity = {badInput: false};
  assert.equal(calls.length, sent);

  // 注水改到移開之後也被擋下（拖曳上限仍為 180 s）。
  get("removeAt").value = "100";
  get("removeAt").oninput();
  assert.equal(get("retry").disabled, false);
  assert.equal(app.boundedStart(app.recipe().pours, 1, 175), 170);
  get("start").value = 95;
  app.select(1);
  get("start").value = 95;
  get("start").oninput({target: get("start")});
  assert.match(get("conditionError").textContent, /不得早於最後一段注水結束（105 s）/);

  // 重置基準清空欄位並回到重播。
  get("reset").onclick();
  assert.equal(get("removeAt").value, "");
  assert.equal(app.isBaselineRecipe(), true);
  assert.equal("remove_at" in app.recipe(), false);
  assert.equal(marks.removed, false);
  assert.equal(get("overlay").hidden, false);
  assert.equal(get("metrics").children.length, 5);
  assert.equal(metricsBox["class:removed"], false);
  assert.match(get("readings").textContent, /125 s.*132 s/);
});

test("移開濾杯浮點邊界：小數相等可接受、確實早於結束被拒", () => {
  const {validate} = script();
  const check = remove_at => validate({temperature: 92, pours: [[0.1, 10, 1.1]], remove_at});
  assert.equal(0.1 + 1.1 > 1.2, true);
  assert.equal(check(1.2), undefined);
  assert.equal(check(1.1999)?.field, "removeAt");
  assert.equal(check(1.2 - 1e-6)?.field, "removeAt");
});

test("移開濾杯時拖曳夾在移開時間內，越界後仍能拖回並恢復可送出", () => {
  const app = script();
  const get = app.document.getElementById;
  app.reference = {temperature: 92, pours: [[0, 43, 7], [33, 60, 10]]};
  app.show = () => {};
  runInNewContext("baseline = reference; reset()", app);
  const scheduled = [];
  app.setTimeout = fn => scheduled.push(fn) && fn;
  app.clearTimeout = () => {};
  // 上限：未填為 180 s；填寫後段落結束不得超過移開時間。
  const pours = [[0, 43, 7], [33, 60, 10]];
  assert.equal(app.boundedStart(pours, 1, 175), 170);
  assert.equal(app.boundedStart(pours, 1, 175, 60), 50);
  get("removeAt").value = "60";
  get("removeAt").oninput();
  assert.equal(get("retry").disabled, false);

  const track = get("timeline");
  const bar = track.children[1];
  const pointer = {button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", currentTarget: bar};
  bar.onpointerdown({...pointer, clientX: 100});
  track.onpointermove({...pointer, clientX: 400});
  assert.equal(get("start").value, 50);
  track.onpointerup({...pointer, type: "pointerup"});
  assert.equal(get("retry").disabled, false);
  assert.deepEqual([...app.recipe().pours[1]], [50, 60, 10]);

  // 用文字欄位讓段落越過移開時間：只剩移開時間錯誤，仍可拖曳並被夾回。
  get("start").value = 70;
  get("start").oninput({target: get("start")});
  assert.equal(get("retry").disabled, true);
  assert.match(get("conditionError").textContent, /不得早於最後一段注水結束（80 s）/);
  const before = scheduled.length;
  bar.onpointerdown({...pointer, clientX: 100});
  track.onpointermove({...pointer, clientX: 90});
  assert.equal(get("start").value, 50);
  track.onpointerup({...pointer, type: "pointerup"});
  assert.equal(get("retry").disabled, false);
  assert.equal(get("removeAt")["aria-invalid"], false);
  assert.match(get("resultState").textContent, /計算中/);
  assert.equal(scheduled.length, before + 1);

  // 其他欄位錯誤時仍不允許拖曳。
  get("amount").value = 300;
  get("amount").oninput({target: get("amount")});
  bar.onpointerdown({...pointer, clientX: 100});
  track.onpointermove({...pointer, clientX: 50});
  assert.equal(get("start").value, 50);
  app.cancel();
});

test("移開時間為小數時滑桿可選到曲線終點，不移開時維持整秒", () => {
  const app = script();
  const get = app.document.getElementById;
  const curve = {time: [0, 33, 89.6, 100, 100.25]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 5, 10, 15, 20];
  const removed = {
    starts: [0], curve, valid_cup: true, volume: 200, volume_time: 100.25, temp_time: 100.25,
    stop: null, cup_temp: 72, tds: 11, ey: 13, remove_at: 100.25, left_in_dripper: 60,
  };
  const cursor = get("cursor");
  cursor.value = 180;
  app.show(removed);
  assert.equal(cursor.max, 100.25);
  assert.equal(cursor.step, "any");
  assert.equal(cursor.value, 100.25);
  assert.equal(get("outlet").textContent, "20.0");
  for (let i = 0; i < 2; i++) {
    cursor.oninput();
    assert.equal(cursor.value, 100.25);
    assert.equal(get("outlet").textContent, "20.0");
  }
  get("volume").onpointermove({clientX: 771});
  assert.equal(cursor.value, 100.25);
  cursor.value = 100;
  cursor.oninput();
  assert.equal(cursor.value, 100);
  assert.equal(get("outlet").textContent, "15.0");

  // 不移開：上限 180 s、整秒步進，讀值時間四捨五入寫回。
  app.show({...removed, remove_at: null, left_in_dripper: null, volume_time: 180, temp_time: 180});
  assert.equal(cursor.max, 180);
  assert.equal(cursor.step, 1);
  cursor.value = 90;
  cursor.oninput();
  assert.equal(cursor.value, 90);
  assert.equal(get("time").textContent, "89.6 s");
});
