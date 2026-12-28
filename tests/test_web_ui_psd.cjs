const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {test} = require("node:test");
const {runInNewContext} = require("node:vm");

// 粒徑分析分頁改版（資料來源分段控制、套用列狀態、揭露、照片步驟條）的前端狀態測試。
// harness 與 test_web_ui.cjs 相同：只測 DOM 狀態與請求，不依賴瀏覽器或本機服務。
const source = readFileSync("pour_over/web_assets/app.js", "utf8");
const html = readFileSync("pour_over/web_assets/app.html", "utf8");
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

function samplePsd(overrides = {}) {
  const bins = [0.075, 0.125, 0.25, 0.4, 0.55, 0.75, 1.0, 1.4, 2.0, 3.0].slice(0, -1).map((lo, i, all) => ({
    bin_index: i, d_lo_mm: lo, d_hi_mm: [0.125, 0.25, 0.4, 0.55, 0.75, 1.0, 1.4, 2.0, 3.0][i], d_mid_mm: lo,
    particle_count: 100, num_fraction: 1 / all.length, volume_fraction: 1 / all.length, censored: false,
  }));
  return {
    source: "基準 · Kinu 29 4:12", is_baseline: true, particle_count: 900, in_range_count: 900,
    below_range_count: 0, above_range_count: 0, d32_mm: 1.069, dv50_mm: 1.337,
    pixel_scale_px_per_mm: 34.2658, um_per_px: 29.18, detection_floor_mm: 0.0736,
    bin_edges_mm: [0.075, 0.125, 0.25, 0.4, 0.55, 0.75, 1.0, 1.4, 2.0, 3.0], bins,
    ...overrides,
  };
}

function brewBaseline() {
  const curve = {time: [0, 180]};
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) curve[key] = [0, 10];
  return {
    starts: [0], pours: [[0, 43, 7]], temperature: 92, curve,
    valid_cup: true, volume: 249, volume_time: 125, temp_time: 132,
    stop: 120, cup_temp: 74, tds: 11.6, ey: 14.5, calibrated_tds: 11.5,
    measured: {volume: 250, stop: 121, cup_temp: 75, tds: 11.7, time: [0], inlet: [0]},
  };
}

function loaded() {
  const app = script();
  app.reference = brewBaseline();
  app.basePsdRef = samplePsd();
  runInNewContext("baseline = reference; baselinePsd = basePsdRef; previewPsd = basePsdRef; reset(); renderPsdView()", app);
  return app;
}

test("版面：資料來源分段控制取代子分頁與「檢視基準」，揭露收起正確性資訊", () => {
  const panel = html.slice(html.indexOf('id="panel-psd"'));
  assert.match(panel, /id="psdSubBase"[^>]*aria-pressed="true"[^>]*>基準</);
  assert.match(panel, /id="psdSubCsv"[^>]*>CSV</);
  assert.match(panel, /id="psdSubPhoto"[^>]*>照片</);
  assert.doesNotMatch(html, /psdUseBaseline|檢視基準/);
  // 三個揭露，套用條件含完整限制內容。
  assert.match(panel, /<details id="psdBinsDetails">\s*<summary>分箱明細<\/summary>[\s\S]*id="psdTable"/);
  assert.match(panel, /<details id="psdCalcDetails">[\s\S]*id="psdRangeSummary"[\s\S]*id="psdPopulationNote"[\s\S]*id="psdFloorNote"[\s\S]*0\.075–3\.00 mm/);
  const applyDetails = panel.slice(panel.indexOf('<details id="psdApplyDetails">'), panel.indexOf("</details>", panel.indexOf('<details id="psdApplyDetails">')));
  for (const text of ["僅在按下「套用至沖煮」並完成模擬後生效", "固定 Kinu 29 滲透率與曲折度", "重算 k_beta", "流速與停流時間對研磨粗細的反應受到限制", "僅限探索"]) {
    assert.ok(applyDetails.includes(text), `套用條件缺少：${text}`);
  }
  // 刪除的操作說明不再出現。
  assert.doesNotMatch(html, /滑過或點選長條/);
  assert.doesNotMatch(html, /請先上傳咖啡粉照片|畫線量測已知物體|大圖可框選/);
  assert.doesNotMatch(source, /滑過或點選長條|Upload a PNG or JPEG/);
  // 照片每一步的控制列各自只有一個可見主按鈕（hidden 的互斥主按鈕除外）。
  for (const n of [1, 2, 3, 4]) {
    const start = panel.indexOf(`id="photoPanel${n}"`);
    const block = panel.slice(start, panel.indexOf('<div class="photo-step-panel"', start + 1) > 0 ? panel.indexOf('<div class="photo-step-panel"', start + 1) : panel.indexOf('id="photoFeedback"'));
    const visiblePrimaries = (block.match(/<button[^>]*class="primary"[^>]*>/g) || []).filter(tag => !/\shidden[\s>]/.test(tag));
    assert.equal(visiblePrimaries.length, 1, `步驟 ${n} 預設應只有一個主按鈕`);
  }
});

test("資料來源：預設基準不顯示套用；CSV 空狀態只有「選擇檔案」；上傳成功切至 CSV，切回基準再回 CSV 會還原", async () => {
  const app = loaded();
  const get = app.document.getElementById;
  assert.equal(get("psdSubBase")["aria-pressed"], "true");
  assert.equal(get("applyPsd").hidden, true);
  assert.equal(get("psdApplyKey").hidden, true);
  assert.equal(get("psdPick").hidden, true);

  get("psdSubCsv").onclick();
  assert.equal(get("psdEmpty").hidden, false);
  assert.equal(get("psdView").hidden, true);
  assert.equal(get("psdEmptyPick").textContent, "選擇檔案");
  assert.equal(get("psdPick").hidden, true);

  app.fetch = async () => ({ok: true, json: async () => samplePsd({source: "kinu28.csv", is_baseline: false})});
  get("psdSubBase").onclick();
  await app.uploadPsdCsv("CSV_28", "kinu28.csv");
  assert.equal(get("psdSubCsv")["aria-pressed"], "true", "從基準上傳成功應切至 CSV");
  assert.equal(get("psdEmpty").hidden, true);
  assert.equal(get("applyPsd").hidden, false);
  assert.equal(get("applyPsd").textContent, "套用至沖煮");
  assert.equal(get("psdApplyKey").textContent, "僅影響萃取，流速反應有限");
  assert.equal(get("psdPick").hidden, false);

  get("psdSubBase").onclick();
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);
  assert.equal(get("applyPsd").hidden, true);
  get("psdSubCsv").onclick();
  assert.match(get("psdSourceLine").textContent, /kinu28\.csv/);
  assert.equal(get("applyPsd").hidden, false);

  // 方向鍵切換資料來源（roving tabindex）。
  get("psdSubCsv").onkeydown({key: "ArrowRight", preventDefault() {}});
  assert.equal(get("psdSubPhoto")["aria-pressed"], "true");
  assert.equal(get("psdPhotoPane").hidden, false);
  assert.equal(get("psdSubPhoto").tabindex, "0");
  get("psdSubPhoto").onkeydown({key: "ArrowRight", preventDefault() {}});
  assert.equal(get("psdSubBase")["aria-pressed"], "true");
  get("psdModeVol").onkeydown({key: "ArrowRight", preventDefault() {}});
  assert.equal(get("psdModeNum")["aria-pressed"], "true");
});

test("套用列狀態：檔案錯誤改「重新選擇」、套用失敗改「重試」、套用中停用、成功後改「回到沖煮查看結果」且不重送", async () => {
  const app = loaded();
  const get = app.document.getElementById;
  const calls = [];
  let releaseSim;
  let failSim = true;
  app.fetch = (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    calls.push(url);
    if (url === "/psd") {
      if (body.csv === "BAD") return Promise.resolve({ok: false, json: async () => ({error: "這是統計摘要檔（_stats.csv）"})});
      return Promise.resolve({ok: true, json: async () => samplePsd({source: "A.csv", is_baseline: false})});
    }
    if (failSim) return Promise.resolve({ok: false, json: async () => ({error: "模擬忙碌中"})});
    return new Promise(resolve => { releaseSim = resolve; });
  };
  await app.uploadPsdCsv("CSV_A", "A.csv");

  // 檔案錯誤：保留 A.csv 預覽，「重新選擇」為主按鈕。
  await app.uploadPsdCsv("BAD", "A_stats.csv");
  assert.equal(get("psdPick").textContent, "重新選擇");
  assert.match(get("psdSourceLine").textContent, /A\.csv/);
  await app.uploadPsdCsv("CSV_A", "A.csv");
  assert.equal(get("psdPick").textContent, "選擇檔案");

  // 套用失敗：維持基準，套用鈕改為「重試」。
  await app.applyCurrentPsd();
  assert.equal(get("applyPsd").textContent, "重試");
  assert.equal(get("psdApplyState").textContent, "使用基準");

  // 套用中：主按鈕停用、位置不變（仍顯示）。
  failSim = false;
  const applying = app.applyCurrentPsd();
  assert.equal(get("applyPsd").textContent, "套用中…");
  assert.equal(get("applyPsd").disabled, true);
  assert.equal(get("applyPsd").hidden, false);
  assert.equal(get("revertPsd").disabled, true);
  releaseSim({ok: true, json: async () => ({...brewBaseline(), measured: undefined, calibrated_tds: undefined, volume_time: 180, temp_time: 180})});
  await applying;

  // 完成：主按鈕改為「回到沖煮查看結果」，按下只切分頁、不重送模擬。
  assert.equal(get("applyPsd").textContent, "回到沖煮查看結果");
  assert.equal(get("applyPsd").disabled, false);
  assert.match(get("psdApplyState").textContent, /已套用 · A\.csv/);
  assert.equal(get("revertPsd").hidden, false);
  get("tab-psd").onclick();
  const before = calls.length;
  get("applyPsd").onclick();
  assert.equal(calls.length, before);
  assert.equal(get("tab-brew")["aria-selected"], "true");
});

test("計算方式揭露：有區間外大顆粒時在收起的標題提示排除數量", async () => {
  const app = loaded();
  const get = app.document.getElementById;
  app.fetch = async () => ({ok: true, json: async () => samplePsd({
    source: "clumps.csv", is_baseline: false, above_range_count: 12,
    above_range_volume_fraction: 0.3, below_range_volume_fraction: 0, out_of_range_volume_fraction: 0.3,
  })});
  await app.uploadPsdCsv("CLUMPS", "clumps.csv");
  assert.match(get("psdCalcFlag").textContent, /已排除 12 顆 ≥ 3\.00 mm/);
  assert.match(get("psdRangeSummary").textContent, /黏連大團塊/);
  assert.equal(get("psdBinReadout").textContent, "");
  // 主指標 d32、Dv50 置前並標記 major。
  assert.equal(get("psdMetrics").children[0].className, "metric major");
  assert.equal(get("psdMetrics").children[1].className, "metric major");
  assert.equal(get("psdMetrics").children[2].className, "metric");
});

test("照片步驟條：空狀態、比例尺 → 範圍（略過）→ 偵測 → 修正與匯出，未到達步驟不顯示控制項", async () => {
  const app = script();
  const get = app.document.getElementById;
  // 空狀態：預覽區即拖放區，步驟全部未開始，所有步驟控制列與工具列隱藏。
  assert.equal(get("photoEmpty").hidden, false);
  assert.equal(get("photoToolbar").hidden, true);
  for (const n of [1, 2, 3, 4]) {
    assert.equal(get(`photoStepItem${n}`).className, "step todo");
    assert.equal(get(`photoPanel${n}`).hidden, true);
    assert.equal(get(`photoStep${n}`).hidden, true);
  }

  app.setLoadedPhoto({base64: "IMG", name: "grind.png", width: 300, height: 240});
  assert.equal(get("photoEmpty").hidden, true);
  assert.equal(get("photoToolbar").hidden, false);
  assert.equal(get("photoStepItem1").className, "step current");
  assert.equal(get("photoPanel1").hidden, false);
  assert.equal(get("photoPanel2").hidden, true);
  assert.equal(get("photoStepItem2").className, "step todo");
  assert.equal(get("photoMetrics").hidden, true);
  assert.equal(get("photoViewGroup").hidden, true);

  // 未設比例尺按下一步：在目前步驟說明如何修正。
  get("photoScaleNext").onclick();
  assert.equal(get("photoPanel1").hidden, false);
  assert.equal(get("photoPixelScale")["aria-invalid"], true);
  assert.match(get("photoStatus").textContent, /px\/mm/);

  get("photoPixelScale").value = "50";
  get("photoPixelScale").oninput();
  get("photoScaleNext").onclick();
  assert.equal(get("photoStepItem1").className, "step done");
  assert.equal(get("photoStepSum1").textContent, "50 px/mm");
  assert.equal(get("photoPanel2").hidden, false);
  assert.equal(get("photoRoiNext").textContent, "略過");
  assert.equal(get("photoClearRoi").hidden, true);

  // ROI 繪製中主按鈕為「完成圈選」，取代「略過」。
  get("photoToolRoi").onclick();
  assert.equal(get("photoCloseRoi").hidden, false);
  assert.equal(get("photoRoiNext").hidden, true);
  get("photoToolRoi").onclick();
  assert.equal(get("photoRoiNext").hidden, false);

  get("photoRoiNext").onclick();
  assert.equal(get("photoPanel3").hidden, false);
  assert.equal(get("photoStepSum2").textContent, "全圖");
  assert.equal(get("photoDetectBtn").hidden, false);
  assert.equal(get("photoFixRoi").hidden, true);

  // 閾值預覽回報超過單次上限：主按鈕改為修正操作「圈選 ROI」，錯誤訊息帶出上限。
  app.fetch = async url => ({
    ok: true,
    json: async () => url === "/photo/threshold"
      ? {
          width: 300, height: 240, background_median: 200, thresholded_pixels: 450,
          thresholded_fraction_pct: 0.6, analysis_pixels: 12000000, max_analysis_pixels: 4000000,
          max_detect_thresholded_pixels: 250000, roi_required: true, exceeds_detect_workload: false,
          preview_png_base64: "AAAA",
        }
      : {
          width: 300, height: 240, pixel_scale: 50, background_median: 200, thresholded_pixels: 450,
          particle_count: 2, surface_sum_px2: 300, outlines_png_base64: "BBBB", csv: "",
          clusters: [
            {id: 0, x: 50, y: 60, bbox: [40, 50, 60, 70], surface: 100, roundness: 0.8, short_axis: 5, long_axis: 6, volume: 500},
            {id: 1, x: 150, y: 120, bbox: [140, 110, 160, 130], surface: 200, roundness: 0.7, short_axis: 7, long_axis: 9, volume: 1400},
          ],
        },
  });
  await app.runPhotoThreshold();
  assert.equal(get("photoFixRoi").hidden, false);
  assert.equal(get("photoDetectBtn").hidden, true);
  assert.match(get("photoStatus").textContent, /400 萬像素/);
  assert.equal(get("photoViewGroup").hidden, false);
  assert.equal(get("photoViewThr").hidden, false);
  get("photoFixRoi").onclick();
  assert.equal(get("photoPanel2").hidden, false);
  assert.equal(get("photoToolRoi")["aria-pressed"], "true");
  app.setPhotoRoi([[10, 10], [290, 10], [290, 230], [10, 230]]);
  get("photoRoiNext").onclick();
  assert.equal(get("photoDetectBtn").hidden, false);

  // 偵測完成：進入步驟 4，主按鈕「轉進粒徑分析」，指標列出現。
  await app.runPhotoDetect();
  assert.equal(get("photoStepItem4").className, "step current");
  assert.equal(get("photoPanel4").hidden, false);
  assert.equal(get("photoStepSum3").textContent, "2 顆");
  assert.equal(get("photoStepSum2").textContent, "ROI 4 點");
  assert.equal(get("photoMetrics").hidden, false);
  assert.equal(get("photoSendToPsd").disabled, false);

  // 回到已完成步驟檢視，摘要保留；改比例尺使偵測失效，步驟 4 不再可到達。
  get("photoStep1").onclick();
  assert.equal(get("photoPanel1").hidden, false);
  assert.equal(get("photoStepSum4").textContent, "保留 2 顆");
  get("photoPixelScale").value = "40";
  get("photoPixelScale").oninput();
  assert.equal(get("photoStepItem4").className, "step todo");
  assert.equal(get("photoStep4").hidden, true);
  assert.equal(get("photoMetrics").hidden, true);
});

test("照片讀圖期間顯示進度；重置或換圖取消後解除忙碌", async () => {
  const app = script();
  const get = app.document.getElementById;
  let release;
  const slow = {name: "slow.png", size: 20, type: "image/png", arrayBuffer: () => new Promise(r => { release = r; })};
  const pending = app.handlePhotoFile(slow);
  assert.equal(get("photoBusy").hidden, false);
  assert.equal(get("photoBusyText").textContent, "讀取照片中…");
  assert.equal(get("photoEmpty").hidden, true);
  app.cancelPhotoRequest();
  assert.equal(get("photoBusy").hidden, true);
  assert.equal(get("photoEmpty").hidden, false);
  release(new Uint8Array([1, 2, 3]).buffer);
  await pending;
  assert.equal(get("photoToolbar").hidden, true, "取消後晚到的讀圖不可載入照片");
});

// ── 第二輪 review（codex）：重試目標、基準載入競態、選檔競態 ─────────────────

function customBrew() {
  return {...brewBaseline(), measured: undefined, calibrated_tds: undefined, volume_time: 180, temp_time: 180};
}

test("R2-1 沖煮頁「重試」沿用失敗的套用／退回與其目標粒徑；配方改變後作廢舊操作", async () => {
  const app = loaded();
  const get = app.document.getElementById;
  const sent = [];
  let fail = true;
  app.fetch = async (url, opts) => {
    const body = opts?.body ? JSON.parse(opts.body) : null;
    if (url === "/psd") return {ok: true, json: async () => samplePsd({source: body.filename, is_baseline: false})};
    sent.push([url, body?.csv]);
    return fail ? {ok: false, json: async () => ({error: "忙碌中"})} : {ok: true, json: async () => customBrew()};
  };

  // 套用 B 失敗 → 沖煮頁重試應再送 B，成功後已套用 B。
  await app.uploadPsdCsv("CSV_B", "B.csv");
  await app.applyCurrentPsd();
  assert.equal(get("retry").hidden, false);
  fail = false;
  await app.retry();
  assert.deepEqual(sent.at(-1), ["/simulate-psd", "CSV_B"]);
  assert.match(get("psdApplyState").textContent, /已套用 · B\.csv/);

  // 已套用 B、改水溫後退回失敗 → 重試應走退回（不帶 CSV），成功後回到基準。
  get("temperature").value = 91;
  get("temperature").oninput();
  fail = true;
  await app.revertToBaselinePsd();
  assert.equal(sent.at(-1)[0], "/simulate");
  assert.equal(get("retry").hidden, false);
  fail = false;
  await app.retry();
  assert.deepEqual(sent.at(-1), ["/simulate", undefined]);
  assert.equal(get("psdApplyState").textContent, "使用基準");

  // 套用 C 失敗後改配方：舊的套用操作作廢，重試只重送目前配方與目前粒徑（基準）。
  await app.uploadPsdCsv("CSV_C", "C.csv");
  fail = true;
  await app.applyCurrentPsd();
  get("temperature").value = 90;
  get("temperature").oninput();
  fail = false;
  await app.retry();
  assert.deepEqual(sent.at(-1), ["/simulate", undefined]);
  assert.equal(get("psdApplyState").textContent, "使用基準");
});

test("R2-3 基準粒徑尚未載入時切回「基準」：暫存 CSV、立即清空預覽，載入後依所選來源呈現", async () => {
  const app = loaded();
  const get = app.document.getElementById;
  runInNewContext("baselinePsd = null; previewPsd = null; renderPsdView()", app);
  let releaseGet;
  app.fetch = (url, opts) => (opts
    ? Promise.resolve({ok: true, json: async () => samplePsd({source: "A.csv", is_baseline: false})})
    : new Promise(resolve => { releaseGet = resolve; }));
  const loading = app.loadBaselinePsd();
  await app.uploadPsdCsv("CSV_A", "A.csv");
  assert.match(get("psdSourceLine").textContent, /A\.csv/);

  get("psdSubBase").onclick();
  assert.equal(get("applyPsd").hidden, true, "切到基準後不得仍顯示可套用的 A.csv");
  assert.doesNotMatch(get("psdSourceLine").textContent, /A\.csv/);
  releaseGet({ok: true, json: async () => samplePsd()});
  await loading;
  assert.equal(get("psdSubBase")["aria-pressed"], "true");
  assert.match(get("psdSourceLine").textContent, /基準 · Kinu 29 4:12/);
  assert.equal(get("applyPsd").hidden, true);

  get("psdSubCsv").onclick();
  assert.match(get("psdSourceLine").textContent, /A\.csv/);
  assert.equal(get("applyPsd").hidden, false);
});

test("R2-6 新選的空檔／超大檔先作廢進行中的 CSV 請求，舊回應不覆蓋錯誤", async () => {
  for (const size of [0, 5 * 1024 * 1024]) {
    const app = loaded();
    const get = app.document.getElementById;
    let release;
    app.fetch = () => new Promise(resolve => { release = resolve; });
    const first = app.handlePsdFile({name: "B.csv", size: 10, text: async () => "CSV_B"});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(typeof release, "function", "B.csv 的 POST 應已送出");
    await app.handlePsdFile({name: "bad.csv", size, text: async () => ""});
    const message = get("psdStatus").textContent;
    assert.match(message, size ? /4 MB/ : /為空/);
    release({ok: true, json: async () => samplePsd({source: "B.csv", is_baseline: false})});
    await first;
    assert.equal(get("psdStatus").textContent, message, `size ${size}`);
    assert.doesNotMatch(get("psdSourceLine").textContent, /B\.csv/);
    assert.equal(get("psdPick").textContent, "重新選擇");
  }
});
