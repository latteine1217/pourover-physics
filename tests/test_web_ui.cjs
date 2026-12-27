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
      return new Proxy({
        moveTo: x => this.lines.push(x),
        arc: x => this.points.push(x),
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
