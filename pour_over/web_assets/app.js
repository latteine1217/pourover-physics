const byId = id => document.getElementById(id);
const temp = byId("temperature");
const slider = byId("slider");
const points = byId("points");
const cursor = byId("cursor");
const track = byId("timeline");
const removeInput = byId("removeAt");
const fields = ["start", "amount", "duration"];
const horizon = 180;
// 與後端 web.REMOVE_TOL_S 一致：段落結束為浮點和，判定「不早於注水結束」需容許捨入誤差。
const REMOVE_TOL_S = 1e-9;
const MAX_PSD_BYTES = 4 * 1024 * 1024;
const MAX_PHOTO_BYTES = 16 * 1024 * 1024;
const percent = seconds => `${100 * seconds / horizon}%`;
// 無效段落在時間軸上的佔位寬度（s）：約為 1440 px 版面的 35 px，足以點選；只用於顯示，不寫回配方。
const INVALID_BAR_S = 6;
// 圖表配色讀 app.css :root 的 CSS 變數，圖與介面共用同一份色票（label 仍為英文）。
const themeColor = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const tabOrder = ["brew", "psd"];
let activeTab = "brew";
let psdSubMode = "baseline"; // 粒徑頁資料來源："baseline" | "csv" | "photo"
let heldCsvPsd = null;       // 切到「基準」時暫存的 CSV 預覽；回到「CSV」時還原，避免使用者重選檔案
let psdFileError = false;    // 最近一次 CSV 讀取或解析失敗：主按鈕改為「重新選擇」
let psdApplyFailedPsd = null; // 最近一次套用失敗的候選樣本：套用鈕改為「重試」
// 最近一次失敗的粒徑操作 {type: "apply" | "revert", psd}；沖煮頁「重試」沿用它。配方或候選樣本改變時作廢。
let failedBrewAction = null;
let baseline;
let current;
let pours = [];
let selected = 0;
let timer;
let pending;
let revision = 0;
let drag;
// 移開濾杯分段控制：true＝「指定時間移開」。此模式下欄位空白視為不合法，而非「不移開」。
let removeMode = false;
let markerDrag;
// 粒徑分析狀態只存在本分頁記憶體中，避免跨分頁或伺服器共用狀態。
let baselinePsd = null;
let baselinePsdFailed = false;
let previewPsd = null;
let appliedPsd = null;
let pendingPsdAction = null; // {type: "apply" | "revert", psd: object | null} | null
let psdStatusFromPendingAction = false;
let shownPsd = null;
let psdShareMode = "volume";
let psdSelectedBin = -1;
let psdPending = null;
let psdPendingFromPhoto = false;
let psdRevision = 0;
// 照片分析狀態（純當次頁籤記憶體，儲存原始像素座標，與顯示縮放完全分離）。
let photoState = null;       // {base64, mime, name, width, height, imgEl}
let photoThresholdRes = null;
let photoThresholdImg = null;
let photoDetection = null;
let photoOutlinesImg = null;
let photoExcluded = new Set();
let photoRefLine = null;     // [{x, y}, {x, y}] in original image pixels
let photoRefDraft = null;    // first point while drawing
let photoRoi = null;         // [[x, y], ...] confirmed closed vertices
let photoRoiDraft = [];      // vertices while drawing ROI
let photoTool = "pan";       // "pan" | "ref" | "roi" | "erase"
let photoViewMode = "original"; // "original" | "threshold" | "outlines"
let photoZoom = 1;
let photoPanX = 0;
let photoPanY = 0;
let photoDrag = null;
let photoCursorImg = null;
let photoPending = null;
let photoRevision = 0;
let photoSourceVersion = 0;
let photoStep = 1;           // 目前展開的步驟（1 比例尺、2 範圍、3 偵測、4 修正與匯出）
let photoMaxStep = 1;        // 已到達的最遠步驟；實際可用步驟另受比例尺與偵測結果限制
let photoLoading = false;    // 讀圖與解碼期間（尚未有 photoPending 請求）
let photoBusyText = "處理中…";

function validate({temperature, pours, remove_at = null}) {
  if (!(temperature >= 60 && temperature <= 100)) {
    return {field: "temperature", message: "水溫須為 60–100 °C。"};
  }
  let end = 0;
  let total = 0;
  for (const [index, [start, amount, duration]] of pours.entries()) {
    const error = (field, message) => ({field, index, message: `第 ${index + 1} 段${message}`});
    if (!(start >= end && start < horizon)) {
      return error("start", "請在前段結束後、180 秒前開始。");
    }
    if (!(duration >= 1 && start + duration <= horizon)) {
      return error("duration", "至少持續 1 秒，並於 180 秒內結束。");
    }
    if (!(amount >= 1)) return error("amount", "水量須至少 1 mL。");
    if (amount / duration > 20) return error("amount", "流率上限為 20 mL/s。");
    total += amount;
    if (total > 500) return error("amount", "使總量超過 500 mL，請減少水量。");
    end = start + duration;
  }
  // 與後端一致：移開後注入的水不會經過粉床，因此注水不得晚於移開。
  if (remove_at !== null) {
    if (!(remove_at >= 1 && remove_at <= horizon)) {
      return {field: "removeAt", message: "移開濾杯時間須為 1–180 秒。"};
    }
    if (remove_at < end - REMOVE_TOL_S) {
      return {field: "removeAt", message: `移開濾杯時間不得早於最後一段注水結束（${+end.toFixed(2)} s）。`};
    }
  }
}

// 「排到停流」時一律回傳 null（不移開），不讀可能殘留的隱藏欄位；
// 「指定時間移開」時空白與非數字輸入（badInput）皆視為非法值。
function removeAt() {
  if (!removeMode) return null;
  if (removeInput.validity?.badInput) return NaN;
  if (removeInput.value === "" || removeInput.value == null) return NaN;
  return removeInput.valueAsNumber;
}

function pourEnd() {
  return pours.reduce((end, [start, , duration]) => Math.max(end, start + duration), 0);
}

// What：切換移開濾杯模式。Why：選「指定時間移開」時直接帶入最常用的初值（最後一段結束後 30 s，
// 不超過 180 s），使用者不必先讀說明或手動輸入即可看到結果（設計文件規則 5、6）。
function setRemoveMode(on, moveFocus = false) {
  markerDrag = null;
  removeMode = on;
  if (on) {
    const end = pourEnd();
    removeInput.value = String(Number.isFinite(end) ? Math.min(horizon, Math.max(1, +(end + 30).toFixed(2))) : horizon);
  } else {
    removeInput.value = "";
  }
  if (moveFocus) byId(on ? "removeOn" : "removeOff").focus?.();
  edited();
}

// limit：段落結束上限，預設 180 s；有合法移開時間時改為移開時刻。
function boundedStart(pours, index, value, limit = horizon) {
  const previous = pours[index - 1];
  const low = previous ? previous[0] + previous[2] : 0;
  const high = Math.min(pours[index + 1]?.[0] ?? horizon, limit) - pours[index][2];
  return Math.max(low, Math.min(high, value));
}

function dragLimit() {
  const at = removeAt();
  return Number.isFinite(at) && at >= 1 && at <= horizon ? at : horizon;
}

function nearest(times, time) {
  let index = 0;
  while (index < times.length - 1 && times[index + 1] <= time) index++;
  if (index < times.length - 1 && time - times[index] > times[index + 1] - time) index++;
  return index;
}

function recipe() {
  const data = {temperature: temp.valueAsNumber, pours};
  const at = removeAt();
  // 未移開時不帶欄位，請求與既有 API 完全相同。
  if (at !== null) data.remove_at = at;
  return data;
}

function isBaselineRecipe() {
  if (!baseline || removeAt() !== null) return false;
  if (temp.valueAsNumber !== baseline.temperature || pours.length !== baseline.pours.length) return false;
  return pours.every((row, i) => row.every((val, j) => val === baseline.pours[i][j]));
}

// 結果卡頂端的狀態列：只有伺服器或模擬失敗時可見，並附唯一的「重試」；
// 輸入錯誤時「重試」不出現（修正欄位後會自動重算）。
function report(message, error = true) {
  const status = byId("status");
  status.textContent = message;
  status.classList.toggle("error", error);
  byId("retry").hidden = !error || Boolean(baseline && validate(recipe()));
}

function retry() {
  if (!baseline) return simulate();
  // What：失敗的是套用或退回時，重試沿用原操作與目標粒徑。
  // Why：simulate() 預設改送目前已套用的粒徑，會讓「套用 B 失敗 → 重試」變成以基準重算。
  const failed = failedBrewAction;
  if (failed?.type === "apply") return applyCurrentPsd(failed.psd);
  if (failed?.type === "revert") return revertToBaselinePsd();
  if (prepare()) simulate(recipe());
}

function reportPsd(message, error = false, {fromPendingAction = false, fileError = false, failedApply = null} = {}) {
  const status = byId("psdStatus");
  status.textContent = message;
  status.classList.toggle("error", error);
  psdStatusFromPendingAction = fromPendingAction;
  // What: 記錄錯誤種類。Why: 檔案錯誤時主按鈕改為「重新選擇」，套用失敗時套用鈕改為「重試」。
  psdFileError = Boolean(error && fileError);
  psdApplyFailedPsd = error ? failedApply : null;
  syncPsdApplyControls();
}

function modelD32Of(psd) {
  return psd?.model_d32_mm ?? psd?.d32_mm;
}

function modelDv50Of(psd) {
  return psd?.model_dv50_mm ?? psd?.dv50_mm;
}

function isSamePsd(a, b) {
  return Boolean(a && b && a.csvText === b.csvText && (a.minSurface ?? null) === (b.minSurface ?? null));
}

function formatSharePct(fraction) {
  if (!Number.isFinite(fraction)) return "—";
  if (fraction <= 0) return "0.00%";
  if (fraction < 1e-6) return "<0.0001%";
  const pct = fraction * 100;
  return `${fraction < 1e-4 ? pct.toFixed(4) : pct.toFixed(2)}%`;
}

function formatDelta(cur, ref, digits) {
  if (!(Number.isFinite(cur) && Number.isFinite(ref))) return "—";
  const diff = cur - ref;
  const clean = Math.abs(diff) < 0.5 * 10 ** -digits ? 0 : diff;
  if (clean === 0) return (0).toFixed(digits);
  return `${clean > 0 ? "+" : "-"}${Math.abs(clean).toFixed(digits)}`;
}

function cancelRequest() {
  revision++;
  clearTimeout(timer);
  timer = null;
  pending?.abort();
  pending = null;
  const cancelledAction = pendingPsdAction;
  if (cancelledAction) {
    pendingPsdAction = null;
    renderPsdView();
    // 僅在 #psdStatus 仍顯示此中斷套用／退回的進行中提示時清理，避免覆蓋新樣本載入或解析訊息。
    if (psdStatusFromPendingAction && !psdPending) {
      const kept = appliedPsd ? `維持 ${appliedPsd.source}` : "維持基準粒徑";
      if (cancelledAction.type === "apply" && cancelledAction.psd) {
        reportPsd(`已取消套用 ${cancelledAction.psd.source}（${kept}）。`, false);
      } else if (cancelledAction.type === "revert") {
        reportPsd(`已取消退回基準粒徑（${kept}）。`, false);
      }
    }
  }
}

function cancel() {
  cancelRequest();
  drag = null;
}

function cancelPsdRequest() {
  psdRevision++;
  psdPending?.abort();
  psdPending = null;
  psdPendingFromPhoto = false;
  syncPsdApplyControls();
}

function invalidatePhotoDerivedPsd(reason = null) {
  photoSourceVersion++;
  // 僅取消由照片觸發的未完成轉入、進行中未提交之照片粒徑套用與待套用預覽；
  // 保留獨立 CSV 與先前已成功提交至沖煮的樣本。
  if (psdPendingFromPhoto) {
    cancelPsdRequest();
  }
  const cancelledPhotoApply = Boolean(
    pendingPsdAction?.type === "apply" && pendingPsdAction.psd?.photoVersion != null,
  );
  if (cancelledPhotoApply) {
    cancelRequest();
    byId("resultState").textContent = appliedPsd
      ? `上次結果 · 照片變更已取消套用（維持 ${appliedPsd.source}）`
      : "上次結果 · 照片變更已取消套用";
    report("照片資料已變更，已取消進行中的照片粒徑套用。", false);
  }
  if (heldCsvPsd?.photoVersion != null) heldCsvPsd = null;
  if (failedBrewAction?.psd?.photoVersion != null) failedBrewAction = null;
  if (previewPsd && previewPsd.photoVersion != null) {
    previewPsd = baselinePsd;
    psdSelectedBin = -1;
    renderPsdView();
    reportPsd(reason || "照片資料已變更，先前的照片粒徑預覽已失效，請重新「轉進粒徑分析」。", false);
  } else if (cancelledPhotoApply) {
    reportPsd(reason || "照片資料已變更，進行中的照片粒徑套用已取消，請重新「轉進粒徑分析」。", false);
  }
}

function switchTab(name, moveFocus = false) {
  activeTab = name;
  for (const key of tabOrder) {
    const active = key === name;
    const tab = byId(`tab-${key}`);
    tab.setAttribute("aria-selected", String(active));
    tab.setAttribute("tabindex", active ? "0" : "-1");
    byId(`panel-${key}`).hidden = !active;
    if (active && moveFocus) tab.focus?.();
  }
  if (name === "brew") draw();
  else if (psdSubMode === "photo") drawPhotoCanvas();
  else drawPsd();
}

function switchPsdMode(mode) {
  const prev = psdSubMode;
  psdSubMode = mode;
  if (mode === "baseline" && prev !== "baseline") {
    // 「基準」取代舊「檢視基準」：中止未完成的解析，避免晚到回應覆蓋基準；暫存 CSV 預覽供回到「CSV」還原。
    cancelPsdRequest();
    if (previewPsd && !previewPsd.is_baseline) heldCsvPsd = previewPsd;
    // 基準尚未載入時也立即清空預覽（不殘留可套用的 CSV），loadBaselinePsd() 完成後再填入。
    previewPsd = baselinePsd;
    psdSelectedBin = -1;
    reportPsd("", false);
  } else if (mode === "csv" && heldCsvPsd && !(previewPsd && !previewPsd.is_baseline)) {
    previewPsd = heldCsvPsd;
    heldCsvPsd = null;
    psdSelectedBin = -1;
  }
  const isPhoto = mode === "photo";
  for (const [key, id] of [["baseline", "psdSubBase"], ["csv", "psdSubCsv"], ["photo", "psdSubPhoto"]]) {
    byId(id).setAttribute("aria-pressed", String(key === mode));
    byId(id).setAttribute("tabindex", key === mode ? "0" : "-1");
  }
  byId("psdCsvPane").hidden = isPhoto;
  byId("psdPhotoPane").hidden = !isPhoto;
  if (isPhoto) {
    syncPhotoUi();
    drawPhotoCanvas();
  } else {
    renderPsdView();
  }
}

// What: 分段控制的方向鍵切換（roving tabindex）。Why: 設計要求分段控制可用方向鍵切換。
function bindSegmentKeys(ids, activate) {
  ids.forEach((id, index) => {
    byId(id).onkeydown = event => {
      const delta = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1
        : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
      if (!delta) return;
      event.preventDefault();
      for (let k = 1; k < ids.length; k++) {
        const nextId = ids[(index + delta * k + ids.length * k) % ids.length];
        const next = byId(nextId);
        if (next.hidden || next.disabled) continue;
        activate(nextId);
        next.focus?.();
        return;
      }
    };
  });
}

function handleTabKey(event, currentKey) {
  const index = tabOrder.indexOf(currentKey);
  let target = null;
  if (event.key === "ArrowRight") target = tabOrder[(index + 1) % tabOrder.length];
  else if (event.key === "ArrowLeft") target = tabOrder[(index - 1 + tabOrder.length) % tabOrder.length];
  else if (event.key === "Home") target = tabOrder[0];
  else if (event.key === "End") target = tabOrder[tabOrder.length - 1];
  if (target) {
    event.preventDefault();
    switchTab(target, true);
  }
}

function select(index) {
  selected = index;
  fields.forEach((id, i) => {
    const value = pours[index][i];
    byId(id).value = Number.isFinite(value) ? value : "";
  });
  renderEditor();
  readTime(pours[index][0]);
}

// 時間軸是唯一的配方編輯器：每段一個可拖曳區塊，寬度＝持續時間，區塊內標註水量。
function makeButtons() {
  track.replaceChildren();
  pours.forEach((_, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pour";
    button.append(document.createElement("span"));
    button.onclick = () => select(index);
    button.onpointerdown = event => startDrag(event, index);
    button.onkeydown = event => pourKey(event, index);
    track.append(button);
  });
}

// What：鍵盤編輯段落。Why：拖曳只支援滑鼠，鍵盤需能完成同樣的移動與刪除（設計文件驗收）。
// 方向鍵移動 1 s（Shift 10 s），受相鄰段落與移開時刻約束；Delete / Backspace 刪除此段。
function pourKey(event, index) {
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    const error = validate(recipe());
    if (error && error.field !== "removeAt") return;
    const step = (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 10 : 1);
    const start = boundedStart(pours, index, pours[index][0] + step, dragLimit());
    selected = index;
    if (start === pours[index][0]) return select(index);
    pours[index][0] = start;
    select(index);
    edited();
  } else if ((event.key === "Delete" || event.key === "Backspace") && pours.length > 1) {
    event.preventDefault();
    removePour(index);
    track.children[selected]?.focus?.();
  }
}

function removePour(index) {
  pours.splice(index, 1);
  makeButtons();
  select(Math.min(index, pours.length - 1));
  edited();
}

function renderEditor() {
  const error = validate(recipe());
  const total = pours.reduce((sum, row) => sum + row[1], 0);
  const pouring = pours.reduce((sum, row) => sum + row[2], 0);
  const [, amount, duration] = pours[selected];
  byId("total").textContent = Number.isFinite(total)
    ? `總量 ${+total.toFixed(2)} mL${pouring > 0 ? ` · 平均 ${(total / pouring).toFixed(2)} mL/s` : ""}`
    : "請填入水量";
  byId("selection").textContent = `第 ${selected + 1} 段`;
  byId("rate").textContent = amount > 0 && duration > 0 ? `平均 ${(amount / duration).toFixed(2)} mL/s` : "—";
  byId("remove").disabled = pours.length === 1;
  const add = byId("add");
  add.disabled = Boolean(error) || pours.length === 10;
  add.title = pours.length === 10 ? "最多 10 段" : "增加一段注水";
  byId("retry").disabled = Boolean(error);
  for (const id of ["temperature", "removeAt", ...fields]) {
    const invalid = error?.field === id && (id === "temperature" || id === "removeAt" || error.index === selected);
    byId(id).setAttribute("aria-invalid", invalid);
  }
  // 錯誤訊息顯示在出錯欄位旁：水溫與移開濾杯在條件列下方，段落錯誤在時間軸編輯列下方。
  const conditionField = error?.field === "temperature" || error?.field === "removeAt";
  byId("conditionError").textContent = error && conditionField ? error.message : "";
  byId("pourError").textContent = error && !conditionField ? error.message : "";
  syncRemoveControls();
  const end = pourEnd();
  if (Number.isFinite(end)) {
    add.style.left = percent(Math.min(end, horizon));
    add.classList.toggle("at-end", end > horizon - 12);
  }
  pours.forEach(([begin, volume, length], index) => {
    const bar = track.children[index];
    bar.children[0].textContent = Number.isFinite(volume) ? String(+volume.toFixed(2)) : "—";
    const description = [begin, length, volume].every(Number.isFinite)
      ? `第 ${index + 1} 段，${begin} s 開始，持續 ${length} s，${volume} mL`
      : `第 ${index + 1} 段，請補齊注水設定`;
    bar.setAttribute("aria-pressed", index === selected);
    bar.setAttribute("aria-label", description);
    bar.title = description;
    // 時間軸是唯一的選取入口：開始空白、持續 ≤ 0 或超出 180 s 的段落仍保留可聚焦的佔位區塊
    // （放在前一段結束處、以錯誤樣式標示），使用者才能選回該段修正。
    const placed = begin >= 0 && begin < horizon && length > 0;
    bar.classList.toggle("invalid", error?.index === index || !placed);
    bar.hidden = false;
    if (placed) {
      bar.style.left = percent(begin);
      bar.style.width = percent(Math.min(length, horizon - begin));
    } else {
      const previousEnd = index > 0 ? pours[index - 1][0] + pours[index - 1][2] : 0;
      const anchor = Number.isFinite(begin) ? begin : (Number.isFinite(previousEnd) ? previousEnd : 0);
      bar.style.left = percent(Math.max(0, Math.min(horizon - INVALID_BAR_S, anchor)));
      bar.style.width = percent(INVALID_BAR_S);
    }
  });
  return error;
}

// 分段控制、移開時間欄位與時間軸上的移開標記，三者皆由 removeMode 與欄位值推得。
function syncRemoveControls() {
  for (const [id, on] of [["removeOff", !removeMode], ["removeOn", removeMode]]) {
    byId(id).setAttribute("aria-checked", String(on));
    byId(id).setAttribute("tabindex", on ? "0" : "-1");
  }
  byId("removeField").hidden = !removeMode;
  const at = removeAt();
  const marked = Number.isFinite(at) && at >= 0 && at <= horizon;
  track.classList.toggle("removed", marked);
  if (marked) track.style.setProperty("--remove", percent(at));
  const marker = byId("removeMarker");
  marker.hidden = !marked;
  if (marked) {
    marker.style.left = percent(at);
    marker.setAttribute("aria-valuenow", String(at));
    marker.setAttribute("aria-valuetext", `${at} s`);
  }
}

function prepare() {
  cancel();
  // 配方已改變：先前失敗的套用／退回不再對應目前配方，重試改為一般重算。
  failedBrewAction = null;
  const error = renderEditor();
  byId("resultState").textContent = error ? "上次結果 · 輸入錯誤" : "上次結果 · 計算中";
  // 輸入錯誤已顯示在欄位旁；狀態列只保留計算進度（供螢幕閱讀器）。
  report(error ? "" : (appliedPsd ? "準備自訂粒徑分段模擬…" : "準備分段等速模擬…"), false);
  return !error;
}

function edited() {
  if (prepare()) timer = setTimeout(() => simulate(recipe()), 350);
}

// 新增段落的預設：前一段結束後 15 s 開始、持續 10 s、60 mL；超出 180 s 或總量上限時依可用空間縮短。
function addPour() {
  if (validate(recipe())) return;
  const end = pourEnd();
  const remaining = Math.floor(horizon - end);
  const available = Math.floor(500 - pours.reduce((sum, row) => sum + row[1], 0));
  if (remaining < 1 || available < 1) {
    byId("pourError").textContent = "新增一段至少需要 1 秒與 1 mL，請先調整既有段落。";
    return;
  }
  const length = Math.min(10, remaining);
  const next = Math.min(horizon - length, end + Math.min(15, remaining - length));
  pours.push([next, Math.min(60, available, 20 * length), length]);
  makeButtons();
  select(pours.length - 1);
  edited();
}

// What：段落拖曳。中段拖曳移動開始時間；左右 8 px 把手調整開始或結束（另一端固定）。
// Why：段落區塊帶左右把手外觀，把手必須真的可調，否則外觀會誤導（設計文件規則 5）。
const HANDLE_PX = 8;
function startDrag(event, index) {
  if (event.button !== 0 || !event.isPrimary) return;
  select(index);
  // 唯一錯誤為移開時間時仍允許拖曳，讓段落能被拖回移開時刻之前；送出前驗證不變。
  const error = validate(recipe());
  if (event.pointerType !== "mouse" || !matchMedia("(min-width: 841px)").matches
      || (error && error.field !== "removeAt")) return;
  const rect = event.currentTarget.getBoundingClientRect();
  const offset = event.clientX - rect.left;
  let mode = "move";
  if (rect.width >= 3 * HANDLE_PX) {
    if (offset <= HANDLE_PX) mode = "start";
    else if (rect.width - offset <= HANDLE_PX) mode = "end";
  }
  event.currentTarget.setPointerCapture(event.pointerId);
  drag = {id: event.pointerId, x: event.clientX, start: pours[index][0], duration: pours[index][2], index, mode};
}

function dragged(seconds) {
  const {index, start, duration, mode} = drag;
  if (mode === "move") return [boundedStart(pours, index, start + seconds, dragLimit()), duration];
  // 流率上限 20 mL/s 決定最短持續時間。
  const shortest = Math.max(1, pours[index][1] / 20);
  const low = index > 0 ? pours[index - 1][0] + pours[index - 1][2] : 0;
  const high = Math.min(pours[index + 1]?.[0] ?? horizon, dragLimit());
  if (mode === "end") {
    return [start, Math.max(shortest, Math.min(high - start, duration + seconds))];
  }
  const end = start + duration;
  const begin = Math.max(low, Math.min(end - shortest, start + seconds));
  return [begin, end - begin];
}

function moveDrag(event) {
  if (event.pointerId !== drag?.id) return;
  const offset = event.clientX - drag.x;
  if (Math.abs(offset) < 3 && !drag.moved) return;
  const seconds = Math.round(offset * horizon / track.getBoundingClientRect().width);
  const [start, duration] = dragged(seconds);
  if (start === pours[drag.index][0] && duration === pours[drag.index][2]) return;
  if (!drag.moved) {
    // 拖曳期間只預覽段落，保留原本提示，避免取消時重送失敗的配方或未完成的粒徑切換。
    drag.cancelledPsd = Boolean(pendingPsdAction);
    drag.resume = Boolean(timer || (pending && !pendingPsdAction));
    cancelRequest();
    drag.moved = true;
  }
  pours[drag.index][0] = start;
  pours[drag.index][2] = duration;
  byId("start").value = start;
  byId("duration").value = duration;
  renderEditor();
  readTime(start);
}

function finishDrag(event) {
  if (event.pointerId !== drag?.id) return;
  const {moved, index, start, duration, resume, cancelledPsd} = drag;
  drag = null;
  if (!moved) return;
  if (event.type !== "pointerup" || (pours[index][0] === start && pours[index][2] === duration)) {
    pours[index][0] = start;
    pours[index][2] = duration;
    select(index);
    if (cancelledPsd) byId("resultState").textContent = "上次結果 · 已取消粒徑切換";
    if (!resume) return;
  }
  edited();
}

// 移開標記：可沿時間軸拖曳或以方向鍵調整，範圍為最後一段注水結束至 180 s。
function markerBounds() {
  const end = pourEnd();
  return [Math.max(1, Number.isFinite(end) ? end : 1), horizon];
}

function setMarker(seconds) {
  const [low, high] = markerBounds();
  removeInput.value = String(Math.max(low, Math.min(high, seconds)));
  renderEditor();
}

function markerKey(event) {
  const at = removeAt();
  if (!Number.isFinite(at)) return;
  const [low, high] = markerBounds();
  const step = event.shiftKey ? 10 : 1;
  const next = {ArrowLeft: at - step, ArrowDown: at - step, ArrowRight: at + step, ArrowUp: at + step,
    Home: low, End: high}[event.key];
  if (next === undefined) return;
  event.preventDefault();
  setMarker(Math.round(next * 100) / 100);
  edited();
}

function startMarkerDrag(event) {
  if (event.button !== 0 || !event.isPrimary) return;
  event.currentTarget.setPointerCapture?.(event.pointerId);
  markerDrag = {id: event.pointerId, value: removeInput.value, moved: false};
}

function moveMarkerDrag(event) {
  if (event.pointerId !== markerDrag?.id) return;
  const {left, width} = track.getBoundingClientRect();
  if (!(width > 0)) return;
  if (!markerDrag.moved) {
    // 與段落拖曳相同：記錄原本是否有待執行或進行中的模擬，取消拖曳時只在此情況恢復，
    // 避免清掉原本的錯誤並重送失敗的配方。
    markerDrag.cancelledPsd = Boolean(pendingPsdAction);
    markerDrag.resume = Boolean(timer || (pending && !pendingPsdAction));
    cancelRequest();
    markerDrag.moved = true;
  }
  setMarker(Math.round(horizon * (event.clientX - left) / width));
}

function finishMarkerDrag(event) {
  if (event.pointerId !== markerDrag?.id) return;
  const {moved, value, resume, cancelledPsd} = markerDrag;
  markerDrag = null;
  if (!moved) return;
  if (event.type !== "pointerup" || removeInput.value === value) {
    removeInput.value = value;
    renderEditor();
    if (cancelledPsd) byId("resultState").textContent = "上次結果 · 已取消粒徑切換";
    if (!resume) return;
  }
  edited();
}

function reset(cancelMedia = false) {
  const hadAppliedOrPending = Boolean(appliedPsd || pendingPsdAction);
  const statusWasPendingAction = psdStatusFromPendingAction;
  cancel();
  if (cancelMedia) {
    cancelPsdRequest();
    const hadPhotoPending = Boolean(photoPending);
    cancelPhotoRequest();
    if (hadPhotoPending) reportPhoto("已取消進行中的照片分析。", false);
  }
  appliedPsd = null;
  failedBrewAction = null;
  // 作廢進行中的移開標記拖曳：否則之後的 lostpointercapture／pointercancel 會把舊時間寫回欄位。
  markerDrag = null;
  removeMode = false;
  removeInput.value = "";
  if (!baseline) {
    renderPsdView();
    return simulate();
  }
  temp.value = slider.value = baseline.temperature;
  pours = baseline.pours.map(row => [...row]);
  makeButtons();
  select(0);
  points.checked = true;
  cursor.value = 0;
  show(baseline, null);
  renderPsdView();
  if (previewPsd && !previewPsd.is_baseline) {
    reportPsd(`已重置為基準粒徑；目前檢視 ${previewPsd.source}（尚未套用至沖煮）。`, false);
  } else if (hadAppliedOrPending && statusWasPendingAction) {
    reportPsd("已重置為基準粒徑（Kinu 29 4:12）。", false);
  }
}

async function simulate(data, {targetPsd = appliedPsd, action = null} = {}) {
  cancel();
  failedBrewAction = null;
  const id = revision;
  const request = new AbortController();
  pending = request;
  const options = {signal: request.signal};
  const psdSnapshot = data ? targetPsd : null;
  pendingPsdAction = data && action ? {type: action, psd: psdSnapshot} : null;
  if (pendingPsdAction) renderPsdView();
  let endpoint = "/baseline";
  if (data) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    if (psdSnapshot) {
      endpoint = "/simulate-psd";
      const payload = {
        temperature: data.temperature,
        pours: data.pours,
        csv: psdSnapshot.csvText,
      };
      if (psdSnapshot.minSurface != null) payload.min_surface = psdSnapshot.minSurface;
      if (data.remove_at != null) payload.remove_at = data.remove_at;
      options.body = JSON.stringify(payload);
      report(`正在以 ${psdSnapshot.source} 粒徑模擬分段注水…`, false);
    } else {
      endpoint = "/simulate";
      options.body = JSON.stringify(data);
      report(action === "revert" ? "正在退回基準粒徑並模擬分段注水…" : "正在模擬分段等速注水…", false);
    }
  } else {
    report("載入影片基準中…", false);
  }
  try {
    const response = await fetch(endpoint, options);
    const result = await response.json();
    if (id !== revision) return;
    if (action === "apply" && psdSnapshot?.photoVersion != null && psdSnapshot.photoVersion !== photoSourceVersion) return;
    if (!response.ok) {
      pendingPsdAction = null;
      if (data) {
        failedBrewAction = action ? {type: action, psd: psdSnapshot} : null;
        const kept = appliedPsd
          ? `維持 ${appliedPsd.source}`
          : (action === "apply" && psdSnapshot ? `未套用 ${psdSnapshot.source}` : "");
        byId("resultState").textContent = kept ? `上次結果 · 模擬失敗（${kept}）` : "上次結果 · 模擬失敗";
        renderPsdView();
        if (action === "apply" && psdSnapshot) {
          reportPsd(
            `套用 ${psdSnapshot.source} 失敗：${result.error || "模擬失敗"}（${appliedPsd ? `維持 ${appliedPsd.source}` : "維持基準粒徑"}）。`,
            true,
            {failedApply: psdSnapshot},
          );
        } else if (action === "revert") {
          reportPsd(
            `退回基準粒徑失敗：${result.error || "模擬失敗"}（${appliedPsd ? `維持 ${appliedPsd.source}` : "維持基準粒徑"}）。`,
            true,
          );
        }
      }
      report(result.error);
    } else if (data) {
      const committedPsd = psdSnapshot
        ? {
            ...psdSnapshot,
            ...(result.psd || {}),
            source: psdSnapshot.source,
            csvText: psdSnapshot.csvText,
            minSurface: psdSnapshot.minSurface ?? null,
            photoVersion: psdSnapshot.photoVersion ?? null,
          }
        : null;
      appliedPsd = committedPsd;
      pendingPsdAction = null;
      show(result, committedPsd);
      renderPsdView();
      if (action === "apply" && committedPsd) {
        reportPsd(`已套用 ${committedPsd.source} 至沖煮模擬。`, false);
      } else if (action === "revert") {
        reportPsd("已退回基準粒徑（Kinu 29 4:12）。", false);
      }
    } else {
      baseline = result;
      byId("inputs").disabled = false;
      reset();
    }
  } catch {
    if (id === revision) {
      pendingPsdAction = null;
      if (data) {
        failedBrewAction = action ? {type: action, psd: psdSnapshot} : null;
        const kept = appliedPsd
          ? `維持 ${appliedPsd.source}`
          : (action === "apply" && psdSnapshot ? `未套用 ${psdSnapshot.source}` : "");
        byId("resultState").textContent = kept ? `上次結果 · 連線失敗（${kept}）` : "上次結果 · 連線失敗";
        renderPsdView();
        if (action === "apply" && psdSnapshot) {
          reportPsd(
            `套用 ${psdSnapshot.source} 連線失敗（${appliedPsd ? `維持 ${appliedPsd.source}` : "維持基準粒徑"}）。`,
            true,
            {failedApply: psdSnapshot},
          );
        } else if (action === "revert") {
          reportPsd(
            `退回基準粒徑連線失敗（${appliedPsd ? `維持 ${appliedPsd.source}` : "維持基準粒徑"}）。`,
            true,
          );
        }
      }
      report("連線失敗，請確認本機服務後重試。");
    }
  } finally {
    if (id === revision) pending = null;
  }
}

function show(data, psdUsed = null) {
  current = data;
  shownPsd = data.measured ? null : psdUsed;
  const {measured, volume_time, temp_time} = data;
  const removed = Number.isFinite(data.remove_at);
  // 自訂情境的讀值時刻：移開濾杯時或 180 s。
  const readLabel = removed ? `移開濾杯時 ${volume_time} s 讀值` : `${volume_time} s 讀值`;
  // 移開時曲線止於可能非整數的移開時刻；滑桿改為連續並以曲線終點為上限，才能選到最後一筆。
  cursor.max = removed ? data.curve.time.at(-1) : horizon;
  cursor.step = removed ? "any" : 1;
  const results = byId("results");
  results.hidden = false;
  results.classList.toggle("loading", false);
  results.setAttribute("aria-busy", "false");
  byId("plots").hidden = false;
  byId("resultState").textContent = "";
  byId("mode").textContent = measured
    ? "影片基準 · 逐秒重播"
    : (shownPsd ? "自訂配方 · 分段等速注水 · 自訂粒徑（未校準）" : "自訂配方 · 分段等速注水");
  byId("overlay").hidden = !measured;
  // 成功時不顯示狀態文字；自訂粒徑的套用訊息只留給螢幕閱讀器（#status 非錯誤時視覺隱藏）。
  report(shownPsd ? `已套用 ${shownPsd.source} 粒徑與目前注水設定。` : "", false);
  let notice = "";
  if (!data.valid_cup) {
    notice = "杯量或峰值流率不足，無法判定停流、杯溫與 TDS。";
  } else if (data.stop === null) {
    notice = removed
      ? `移開濾杯時仍在出液，濾杯殘留 ${data.left_in_dripper.toFixed(1)} mL 不進杯。`
      : "180 秒內未停流，暫不顯示 TDS。";
  }
  // 主指標（杯量、TDS、萃取率）大字；次指標（停流、杯溫、濾杯殘留）小字。
  // DOM 順序維持既有欄位順序，視覺排列由 CSS 依 data-key 安排。
  const primary = new Set(["volume", "tds", "ey"]);
  const metrics = [
    ["停流", "stop", "s", 1], ["杯量", "volume", "mL", 2],
    ["杯溫", "cup_temp", "°C", 1], ["TDS", "tds", "g/L", 2], ["萃取率", "ey", "%", 2],
    ...(removed ? [["濾杯殘留", "left_in_dripper", "mL", 1]] : []),
  ];
  // 自訂模式每格左右並列「基準杯（實測）｜這杯」；基準重播模式只有一欄（附實測讀值）。
  const reference = measured ? null : (baseline?.measured ?? {});
  const values = metrics.map(([title, key, unit, digits]) => {
    const label = `${title} (${unit})`;
    const paired = Boolean(reference) && key !== "left_in_dripper";
    const metric = document.createElement("div");
    // 類名不用 primary：該名稱是全域主按鈕樣式。
    metric.className = `metric ${primary.has(key) ? "lead" : "minor"}${paired ? " paired" : ""}`;
    metric.setAttribute("data-key", key);
    metric.setAttribute("data-label", label);
    metric.setAttribute("role", "group");
    metric.setAttribute("aria-label", label);
    const value = document.createElement("strong");
    value.textContent = Number.isFinite(data[key]) ? data[key].toFixed(digits) : "—";
    if (!Number.isFinite(data[key]) && notice) value.append(infoTip(notice));
    metric.append(value);
    if (measured && key !== "ey") {
      const observed = document.createElement("small");
      observed.textContent = "實測 ";
      const reading = document.createElement("span");
      reading.textContent = measured[key].toFixed(digits);
      observed.append(reading);
      metric.append(observed);
    } else if (shownPsd && key !== "left_in_dripper") {
      const refVal = data.baseline_comparison?.[key];
      const compare = document.createElement("small");
      compare.className = "compare";
      compare.textContent = `同配方基準 ${Number.isFinite(refVal) ? refVal.toFixed(digits) : "—"} `;
      const delta = document.createElement("span");
      delta.textContent = `Δ ${formatDelta(data[key], refVal, digits)}`;
      compare.append(delta);
      metric.append(compare);
    }
    if (paired) {
      const ref = document.createElement("small");
      ref.className = "ref";
      const observedValue = reference[key];
      ref.textContent = Number.isFinite(observedValue) ? observedValue.toFixed(digits) : "—";
      if (!Number.isFinite(observedValue)) {
        ref.append(infoTip(key === "ey" ? "影片基準未量測萃取率，只有杯量、TDS、停流與杯溫實測值。" : "影片基準沒有這項實測值。"));
      }
      metric.append(ref);
    }
    return metric;
  });
  byId("metrics").replaceChildren(...values);
  byId("metrics").classList.toggle("removed", removed);
  byId("metrics").classList.toggle("paired", Boolean(reference));
  const summary = {sumVolume: ["volume", 1], sumTds: ["tds", 2], sumEy: ["ey", 1]};
  for (const [id, [key, digits]] of Object.entries(summary)) {
    byId(id).textContent = Number.isFinite(data[key]) ? data[key].toFixed(digits) : "—";
  }
  const timing = measured
    ? `杯量、TDS 與萃取率取 ${volume_time} s，杯溫取 ${temp_time} s。`
    : (removed
      ? `杯量、杯溫、TDS 與萃取率取移開濾杯時 ${volume_time} s；濾杯殘留 ${data.left_in_dripper.toFixed(1)} mL 未進杯。`
      : `杯量、杯溫、TDS 與萃取率取 ${volume_time} s。`);
  byId("notice").textContent = notice;
  const disclosure = byId("psdDisclosure");
  disclosure.hidden = !shownPsd;
  if (shownPsd) {
    const modelD32 = modelD32Of(shownPsd);
    const modelDv50 = modelDv50Of(shownPsd);
    const outText = Number.isFinite(shownPsd.out_of_range_volume_fraction)
      ? `，區間外排除體積 ${formatSharePct(shownPsd.out_of_range_volume_fraction)}`
      : "";
    disclosure.textContent =
      `已套用自訂粒徑（${shownPsd.source}，模型採用 d32 ${modelD32.toFixed(3)} mm · Dv50 ${modelDv50.toFixed(3)} mm · 入箱 ${shownPsd.in_range_count.toLocaleString()} / ${shownPsd.particle_count.toLocaleString()} 顆${outText}）。`
      + "固定 Kinu 29 滲透率與曲折度，重算 k_beta 與分箱會影響萃取，流速與停流時間對研磨粗細的反應受到限制，僅限未校準探索。"
      + `切換時已由逐秒重播改為分段等速注水與 ${readLabel}，重播與分段模擬差異不可直接視為粒徑效果，請看各指標「同配方基準（相同水溫、注水與 ${readLabel}）」差值。`;
  } else {
    disclosure.textContent = "";
  }
  byId("readings").textContent = timing + (data.tds === null ? ""
    : (removed
      ? `模擬 TDS 以已流入杯中的溶質（杯量對應的床層累積出液溶質，不含出口暫存）除以模擬杯量 ${data.volume.toFixed(2)} mL 估算。`
      : `模擬 TDS 以出口累積溶質除以延遲後的模擬杯量 ${data.volume.toFixed(2)} mL 估算。`));
  byId("calibration").textContent = measured
    ? `校準 TDS ${data.calibrated_tds.toFixed(2)} g/L，分母為實測杯量 ${measured.volume.toFixed(1)} mL。`
    : "有效杯量須大於 2 mL，峰值出流須高於 0.05 mL/s。" + (Number.isFinite(baseline?.volume_time)
      ? `「基準杯（實測）」為影片基準的實測值：杯量與 TDS 取 ${baseline.volume_time} s 的最終杯，杯溫取 ${baseline.temp_time} s，停流為實測停流時間；萃取率無實測值。`
      : "");
  byId("notes").textContent = measured
    ? "時間帶以分段等速近似注水。虛線標示注水起點，圓點為有效量測，壺溫僅顯示通過篩選的讀值。曲線延伸至 180 秒。"
    : (shownPsd
      ? `虛線標示注水起點。以液位趨穩判定停流。同配方基準對照採相同水溫、分段等速注水與 ${readLabel}搭配基準粒徑計算。`
      : "虛線標示注水起點。以液位趨穩判定停流。")
    + (removed ? `紅色實線標示移開濾杯（${data.remove_at} s），曲線止於此刻。` : "");
  byId("scopeNote").textContent = shownPsd
    ? `粉量與器具固定；固定 Kinu 29 滲透率與曲折度，依自訂粒徑（${shownPsd.source}）重算 k_beta 與分箱會影響萃取，流速與停流時間對研磨粗細的反應受到限制，僅限未校準探索，跨配方預測尚待實驗驗證。`
    : "粉量、器具與粒徑固定。自訂情境供探索注水節奏與水溫的影響，跨配方預測尚待實驗驗證。";
  draw();
  readTime(cursor.valueAsNumber);
}

// 資訊圖示：「—」旁的原因說明，滑過或鍵盤聚焦時以 tooltip 顯示（設計文件規則 4）。
function infoTip(text) {
  const tip = document.createElement("span");
  tip.className = "info";
  tip.textContent = "i";
  tip.setAttribute("tabindex", "0");
  tip.setAttribute("role", "img");
  tip.setAttribute("aria-label", text);
  tip.setAttribute("data-tip", text);
  tip.title = text;
  return tip;
}

function readTime(seconds) {
  if (!current || !Number.isFinite(seconds)) return;
  const {curve} = current;
  const index = nearest(curve.time, seconds);
  const time = curve.time[index];
  cursor.value = Number.isFinite(current.remove_at) ? time : Math.round(time);
  byId("time").textContent = `${time.toFixed(1)} s`;
  byId("plots").style.setProperty("--cursor", percent(time));
  for (const key of ["inlet", "outlet", "retention", "slurry", "server"]) {
    byId(key).textContent = curve[key][index].toFixed(1);
  }
}

function draw() {
  if (!current) return;
  chart("volume", ["inlet", "outlet", "retention"]);
  chart("thermal", ["slurry", "server"]);
}

function chart(id, keys) {
  const canvas = byId(id);
  const ctx = canvas.getContext("2d");
  const {width, height} = canvas.getBoundingClientRect();
  if (!(width > 0 && height > 0)) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  ctx.scale(ratio, ratio);
  const {curve, measured, starts} = current;
  const left = 38, right = width - 14, top = 10, bottom = height - 24;
  const observed = points.checked ? keys.flatMap(key => measured?.[key] ?? []) : [];
  const max = Math.max(...keys.flatMap(key => curve[key]), ...observed);
  const step = Math.max(10, Math.ceil(max / 50) * 10);
  const x = t => left + t / horizon * (right - left);
  const y = value => bottom - value / (step * 5) * (bottom - top);
  ctx.font = "12px system-ui";
  ctx.fillStyle = themeColor("--chart-text");
  ctx.textAlign = "right";
  ctx.strokeStyle = themeColor("--chart-grid");
  for (let i = 0; i <= 5; i++) {
    const level = y(i * step);
    ctx.fillText(i * step, left - 8, level + 4);
    ctx.beginPath();
    ctx.moveTo(left, level);
    ctx.lineTo(right, level);
    ctx.stroke();
  }
  ctx.textAlign = "center";
  for (let t = 0; t <= horizon; t += 30) ctx.fillText(t, x(t), bottom + 17);
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = themeColor("--chart-start");
  for (const start of starts) {
    ctx.beginPath();
    ctx.moveTo(x(start), top);
    ctx.lineTo(x(start), bottom);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  if (Number.isFinite(current.remove_at)) {
    ctx.strokeStyle = themeColor("--danger");
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(x(current.remove_at), top);
    ctx.lineTo(x(current.remove_at), bottom);
    ctx.stroke();
    ctx.fillStyle = themeColor("--danger");
    ctx.textAlign = x(current.remove_at) > right - 50 ? "right" : "left";
    ctx.fillText("Remove", x(current.remove_at) + (ctx.textAlign === "right" ? -4 : 4), top + 10);
  }
  ctx.lineWidth = 2;
  for (const key of keys) {
    const legend = document.querySelector("." + key);
    const color = getComputedStyle(legend).getPropertyValue("--line");
    ctx.strokeStyle = color;
    ctx.beginPath();
    curve[key].forEach((value, index) => ctx.lineTo(x(curve.time[index]), y(value)));
    ctx.stroke();
    if (!points.checked || !measured?.[key]) continue;
    const times = key === "server" ? measured.thermal_time : measured.time;
    ctx.fillStyle = color;
    measured[key].forEach((value, index) => {
      ctx.beginPath();
      ctx.arc(x(times[index]), y(value), key === "server" ? 3.5 : 2, 0, 2 * Math.PI);
      ctx.fill();
    });
  }
}

// ── 粒徑分析頁與沖煮頁粒徑預覽 ────────────────────────────────────────────

function formatBinRange(bin) {
  const fmt = v => (v < 0.2 ? v.toFixed(3) : v < 1 ? v.toFixed(2) : v.toFixed(1));
  return `${fmt(bin.d_lo_mm)}–${fmt(bin.d_hi_mm)}`;
}

function renderBrewPsdCard() {
  const active = appliedPsd ?? baselinePsd;
  const badge = byId("brewPsdBadge");
  badge.textContent = appliedPsd ? "已套用" : "基準";
  badge.classList.toggle("custom", Boolean(appliedPsd));
  byId("revertBrewPsd").hidden = !appliedPsd;
  // 來源名稱與狀態合併為「Kinu 29 4:12（基準）」；模型採用值收進按鈕 tooltip 與無障礙描述。
  const meta = byId("brewPsdMeta");
  if (!active) {
    byId("brewPsdSource").textContent = "Kinu 29 4:12";
    meta.textContent = baselinePsdFailed
      ? "基準粒徑分布尚未取得，沖煮仍使用 Kinu 29 基準粒徑。"
      : "載入基準粒徑分布中…";
    byId("openPsd").title = meta.textContent;
    byId("brewPsdBars").replaceChildren();
    return;
  }
  const modelD32 = modelD32Of(active);
  const modelDv50 = modelDv50Of(active);
  byId("brewPsdSource").textContent = active.is_baseline ? active.source.replace(/^基準 · /, "") : active.source;
  meta.textContent =
    `模型採用 d32 ${modelD32.toFixed(3)} mm · Dv50 ${modelDv50.toFixed(3)} mm · 入箱 ${active.in_range_count.toLocaleString()} / ${active.particle_count.toLocaleString()} 顆`;
  byId("openPsd").title = `${meta.textContent}。點擊檢視或更換粒徑。`;
  const maxFrac = Math.max(...active.bins.map(b => b.volume_fraction), 0.01);
  const bars = active.bins.map(bin => {
    const bar = document.createElement("span");
    const heightPct = bin.particle_count > 0 ? Math.max(8, Math.round(100 * bin.volume_fraction / maxFrac)) : 7;
    bar.style.height = `${heightPct}%`;
    bar.classList.toggle("empty", bin.particle_count === 0);
    bar.classList.toggle("censored", Boolean(bin.censored));
    bar.title = `${formatBinRange(bin)} mm · 體積 ${(bin.volume_fraction * 100).toFixed(1)}%`;
    return bar;
  });
  byId("brewPsdBars").replaceChildren(...bars);
}

function syncPsdApplyControls() {
  const applyBtn = byId("applyPsd");
  const stateTag = byId("psdApplyState");
  const revertBtn = byId("revertPsd");
  const isCustomPreview = Boolean(previewPsd && !previewPsd.is_baseline && previewPsd.csvText);
  const readyForBrew = Boolean(baseline && pours.length > 0);
  const isSameApplied = isSamePsd(appliedPsd, previewPsd);
  const applyingPreview = pendingPsdAction?.type === "apply" && isSamePsd(pendingPsdAction.psd, previewPsd);
  applyBtn.disabled = !(isCustomPreview && readyForBrew) || applyingPreview;
  // What: 主按鈕文案隨狀態變化，位置不變。Why: 每個狀態只有一個下一步（載入、錯誤、完成）。
  applyBtn.textContent = applyingPreview
    ? "套用中…"
    : isSameApplied
      ? "回到沖煮查看結果"
      : (psdApplyFailedPsd && isSamePsd(psdApplyFailedPsd, previewPsd) ? "重試" : "套用至沖煮");
  applyBtn.hidden = !isCustomPreview;
  // 檔案錯誤時「重新選擇」成為唯一主按鈕，套用鈕降為次按鈕。
  applyBtn.classList.toggle("primary", !psdFileError);
  const key = byId("psdApplyKey");
  key.textContent = isCustomPreview && !readyForBrew
    ? "等待影片基準載入完成後即可套用至沖煮。"
    : "僅影響萃取，流速反應有限";
  key.hidden = !isCustomPreview;
  revertBtn.hidden = !appliedPsd;
  revertBtn.disabled = Boolean(pendingPsdAction);
  if (pendingPsdAction?.type === "apply" && pendingPsdAction.psd) {
    stateTag.textContent = `套用中 · ${pendingPsdAction.psd.source}`;
    stateTag.classList.toggle("custom", false);
    stateTag.classList.toggle("pending", true);
  } else if (pendingPsdAction?.type === "revert") {
    stateTag.textContent = "退回基準中…";
    stateTag.classList.toggle("custom", false);
    stateTag.classList.toggle("pending", true);
  } else {
    stateTag.textContent = appliedPsd ? `已套用 · ${appliedPsd.source}` : "使用基準";
    stateTag.classList.toggle("custom", Boolean(appliedPsd));
    stateTag.classList.toggle("pending", false);
  }

  // 資料來源「CSV」尚未有自訂樣本時為空狀態：一行說明與唯一的「選擇檔案」主按鈕。
  const csvMode = psdSubMode === "csv";
  const empty = csvMode && !isCustomPreview && !psdPending;
  byId("psdEmpty").hidden = !empty;
  byId("psdView").hidden = empty;
  // CSV 來源只在已有自訂樣本時顯示來源名稱，解析中不沿用基準名稱以免誤讀。
  byId("psdSourceLine").hidden = csvMode && !isCustomPreview;
  const pickLabel = psdFileError ? "重新選擇" : "選擇檔案";
  const pick = byId("psdPick");
  pick.hidden = !csvMode || empty;
  pick.textContent = pickLabel;
  pick.classList.toggle("primary", psdFileError);
  byId("psdEmptyPick").textContent = pickLabel;
  // 解析 CSV 期間保留指標與分布圖骨架（降低不透明度），版面不跳動。
  byId("psdView").classList.toggle("loading", Boolean(psdPending));
}

function selectPsdBin(index) {
  psdSelectedBin = index;
  const rows = byId("psdTableBody").children;
  for (let i = 0; i < rows.length; i++) {
    rows[i].classList.toggle("active", i === index);
  }
  renderPsdReadout();
  drawPsd();
}

function renderPsdReadout() {
  const readout = byId("psdBinReadout");
  if (!previewPsd || psdSelectedBin < 0 || psdSelectedBin >= previewPsd.bins.length) {
    readout.textContent = "";
    return;
  }
  const bin = previewPsd.bins[psdSelectedBin];
  const flags = [];
  if (bin.particle_count === 0) flags.push("空桶");
  if (bin.censored) flags.push("偵測下限截斷");
  const suffix = flags.length ? ` · ${flags.join(" · ")}` : "";
  readout.textContent = `B${psdSelectedBin + 1}（${formatBinRange(bin)} mm）：${bin.particle_count.toLocaleString()} 顆 · 數量 ${(bin.num_fraction * 100).toFixed(2)}% · 體積 ${(bin.volume_fraction * 100).toFixed(2)}%${suffix}`;
}

function renderPsdView() {
  renderBrewPsdCard();
  syncPsdApplyControls();
  if (!previewPsd) {
    byId("psdSourceLine").textContent = "尚無有效粒徑預覽";
    byId("psdMetrics").replaceChildren();
    byId("psdTableBody").replaceChildren();
    byId("psdPopulationNote").textContent = "";
    byId("psdFloorNote").textContent = "";
    byId("psdRangeSummary").textContent = "";
    byId("psdRangeSummary").classList.toggle("warn", false);
    byId("psdCalcFlag").textContent = "";
    byId("psdBinReadout").textContent = "尚無有效粒徑預覽。";
    drawPsd();
    return;
  }
  const data = previewPsd;
  const outCount = data.below_range_count + data.above_range_count;
  const modelD32 = modelD32Of(data);
  const modelDv50 = modelDv50Of(data);
  const surfacePx = data.detection_floor_surface_px ?? 5;
  const floorAssumed = data.detection_floor_assumed !== false;
  const floorSub = floorAssumed
    ? `面積等效 · 預設 ${+Number(surfacePx).toFixed(2)} px²`
    : `面積等效 · 最小面積 ${+Number(surfacePx).toFixed(2)} px²`;
  const appliedSuffix = isSamePsd(appliedPsd, data) ? "（已套用至沖煮）" : (data.is_baseline ? "" : "（尚未套用至沖煮）");
  byId("psdSourceLine").textContent = `${data.source}${appliedSuffix}`;

  // d32、Dv50 為主指標（大字、置前）；顆粒數、比例尺、偵測下限為次指標。
  const metricSpecs = [
    ["全樣本 d32 (mm)", data.d32_mm.toFixed(3), `模型採用 ${modelD32.toFixed(3)} mm`, true],
    ["全樣本 Dv50 (mm)", data.dv50_mm.toFixed(3), `模型採用 ${modelDv50.toFixed(3)} mm`, true],
    ["總顆粒數", data.particle_count.toLocaleString(), `入箱 ${data.in_range_count.toLocaleString()} · 區間外 ${outCount.toLocaleString()}`, false],
    ["比例尺 (px/mm)", data.pixel_scale_px_per_mm.toFixed(2), `${data.um_per_px.toFixed(1)} μm/px`, false],
    ["偵測下限 (μm)", (data.detection_floor_mm * 1000).toFixed(2), floorSub, false],
  ];
  const metricNodes = metricSpecs.map(([label, main, sub, major]) => {
    const node = document.createElement("div");
    node.className = major ? "metric major" : "metric";
    node.textContent = label;
    const strong = document.createElement("strong");
    strong.textContent = main;
    const small = document.createElement("small");
    small.textContent = sub;
    node.append(strong);
    node.append(small);
    return node;
  });
  byId("psdMetrics").replaceChildren(...metricNodes);

  byId("psdModeVol").setAttribute("aria-pressed", String(psdShareMode === "volume"));
  byId("psdModeNum").setAttribute("aria-pressed", String(psdShareMode === "number"));
  byId("psdModeVol").setAttribute("tabindex", psdShareMode === "volume" ? "0" : "-1");
  byId("psdModeNum").setAttribute("tabindex", psdShareMode === "number" ? "0" : "-1");
  byId("psdChartTitle").textContent = psdShareMode === "volume"
    ? "Particle Size Distribution — Volume Share (%)"
    : "Particle Size Distribution — Number Share (%)";

  const rows = data.bins.map((bin, idx) => {
    const tr = document.createElement("tr");
    tr.classList.toggle("empty-bin", bin.particle_count === 0);
    tr.classList.toggle("active", idx === psdSelectedBin);
    const flags = [];
    if (bin.particle_count === 0) flags.push("空桶");
    if (bin.censored) flags.push("偵測下限截斷");
    const statusText = flags.length ? flags.join(" · ") : "正常";
    const cells = [
      `B${idx + 1} · ${formatBinRange(bin)}`,
      bin.particle_count.toLocaleString(),
      `${(bin.num_fraction * 100).toFixed(2)}%`,
      `${(bin.volume_fraction * 100).toFixed(2)}%`,
      statusText,
    ];
    cells.forEach((text, colIdx) => {
      const td = document.createElement("td");
      if (colIdx === 4) {
        const pill = document.createElement("span");
        pill.className = bin.censored ? "status-pill censored" : "status-pill";
        pill.textContent = text;
        td.textContent = text;
        td.replaceChildren(pill);
        // 保留 td.textContent 在精簡測試環境下可讀：若為真實 DOM pill 已提供 textContent。
        if (!("innerHTML" in td)) td.textContent = text;
      } else {
        td.textContent = text;
      }
      tr.append(td);
    });
    tr.setAttribute("tabindex", "0");
    tr.onmouseenter = () => selectPsdBin(idx);
    tr.onclick = () => selectPsdBin(idx);
    tr.onkeydown = event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectPsdBin(idx);
      }
    };
    return tr;
  });
  byId("psdTableBody").replaceChildren(...rows);

  const loEdge = data.bin_edges_mm[0].toFixed(3);
  const hiEdge = data.bin_edges_mm[data.bin_edges_mm.length - 1].toFixed(2);
  const belowVolText = formatSharePct(data.below_range_volume_fraction);
  const aboveVolText = formatSharePct(data.above_range_volume_fraction);
  const outVolText = formatSharePct(data.out_of_range_volume_fraction);
  const rangeSummaryEl = byId("psdRangeSummary");
  const clumpHint = data.above_range_count > 0
    ? ` 含 ${data.above_range_count.toLocaleString()} 顆大於等於 ${hiEdge} mm（占全樣本估算體積 ${aboveVolText}，可能為黏連大團塊），模型將排除；若來自照片分析可回照片頁移除後重轉。`
    : "";
  rangeSummaryEl.textContent =
    `模型採用範圍 ${loEdge}–${hiEdge} mm（入箱 ${data.in_range_count.toLocaleString()} / ${data.particle_count.toLocaleString()} 顆，模型 d32 ${modelD32.toFixed(3)} mm · Dv50 ${modelDv50.toFixed(3)} mm）；`
    + `區間外排除估算體積共 ${outVolText}（低於 ${loEdge} mm 占 ${belowVolText}、${data.below_range_count.toLocaleString()} 顆；高於等於 ${hiEdge} mm 占 ${aboveVolText}、${data.above_range_count.toLocaleString()} 顆）。${clumpHint}`;
  rangeSummaryEl.classList.toggle("warn", data.above_range_count > 0);
  // 收起時仍在「計算方式」標題提示有大團塊被排除（正確性資訊不因收起而消失）。
  byId("psdCalcFlag").textContent = data.above_range_count > 0
    ? ` · 已排除 ${data.above_range_count.toLocaleString()} 顆 ≥ ${hiEdge} mm`
    : "";

  byId("psdPopulationNote").textContent =
    `母體差異：上方「全樣本 d32 / Dv50」（總顆粒數 ${data.particle_count.toLocaleString()} 顆）以全部偵測顆粒計算；`
    + `模型分箱、分布占比與沖煮採用之 d32（${modelD32.toFixed(3)} mm）／Dv50（${modelDv50.toFixed(3)} mm）僅以落入 ${loEdge}–${hiEdge} mm 區間內的 ${data.in_range_count.toLocaleString()} 顆計算`
    + `（區間外依等效球體估算排除體積共 ${outVolText}：低於 ${loEdge} mm 共 ${data.below_range_count.toLocaleString()} 顆占 ${belowVolText}，大於等於 ${hiEdge} mm 共 ${data.above_range_count.toLocaleString()} 顆占 ${aboveVolText}）。`;
  byId("psdFloorNote").textContent = floorAssumed
    ? `偵測下限估算：以面積等效直徑 2√(A/π)/px_per_mm 計算。此原始 CSV 未提供最小面積設定，沿用 A = ${+Number(surfacePx).toFixed(2)} px² 預設假設（不以樣本最小值代替），對應下限 ${(data.detection_floor_mm * 1000).toFixed(2)} μm。`
    : `偵測下限估算：以面積等效直徑 2√(A/π)/px_per_mm 計算，延續照片進階設定最小面積 A = ${+Number(surfacePx).toFixed(2)} px²，對應下限 ${(data.detection_floor_mm * 1000).toFixed(2)} μm。`;
  renderPsdReadout();
  drawPsd();
}

function drawPsd() {
  const canvas = byId("psdChart");
  const ctx = canvas.getContext("2d");
  const {width, height} = canvas.getBoundingClientRect();
  if (!(width > 0 && height > 0)) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  ctx.scale(ratio, ratio);
  if (!previewPsd) {
    ctx.clearRect(0, 0, width, height);
    return;
  }

  const bins = previewPsd.bins;
  const values = bins.map(b => 100 * (psdShareMode === "volume" ? b.volume_fraction : b.num_fraction));
  const maxVal = Math.max(...values, 10);
  const step = maxVal <= 25 ? 5 : maxVal <= 50 ? 10 : 20;
  const ceil = Math.ceil(maxVal / step) * step;
  const left = 40, right = width - 12, top = 20;
  const plotW = right - left;
  const slotW = plotW / bins.length;
  // 窄螢幕（如 390px 手機）改顯示簡潔 B1–B9 刻度，並保留下方明細表與點擊區間讀值。
  const compact = slotW < 46;
  const bottom = height - (compact ? 26 : 42);
  const plotH = bottom - top;
  const barW = Math.max(10, Math.min(slotW * 0.68, 56));
  const y = v => bottom - (v / ceil) * plotH;
  byId("psdAxisCaption").textContent = compact
    ? "Model bins B1–B9 (equal-width bars; tap a bar or see table below for mm ranges)"
    : "Model bin intervals (mm, equal-width categorical bars; bar height = bin share %)";

  const colors = {
    text: themeColor("--chart-text"), grid: themeColor("--chart-grid"), ink: themeColor("--ink"),
    bar: themeColor("--coffee"), censored: themeColor("--amber"), censoredInk: themeColor("--amber-ink"),
    empty: themeColor("--slate"),
  };
  ctx.font = "11px system-ui";
  ctx.textAlign = "right";
  ctx.fillStyle = colors.text;
  ctx.strokeStyle = colors.grid;
  for (let v = 0; v <= ceil; v += step) {
    const py = y(v);
    ctx.fillText(`${v}%`, left - 6, py + 4);
    ctx.beginPath();
    ctx.moveTo(left, py);
    ctx.lineTo(right, py);
    ctx.stroke();
  }

  bins.forEach((bin, idx) => {
    const cx = left + (idx + 0.5) * slotW;
    const x0 = cx - barW / 2;
    const val = values[idx];
    const barH = (val / ceil) * plotH;
    const by = bottom - barH;

    // 截斷桶（含空桶）以淺琥珀區帶與裁切斜線清楚標記，不讓空桶被誤讀為零細粉。
    if (bin.censored) {
      const rx = left + idx * slotW + 2;
      const rw = slotW - 4;
      ctx.save();
      ctx.beginPath();
      ctx.rect(rx, top, rw, plotH);
      ctx.clip();
      ctx.fillStyle = colors.censored;
      ctx.globalAlpha = 0.12;
      ctx.fillRect(rx, top, rw, plotH);
      ctx.strokeStyle = colors.censored;
      ctx.globalAlpha = 0.42;
      ctx.lineWidth = 1;
      for (let d = -plotH; d < rw; d += 8) {
        ctx.beginPath();
        ctx.moveTo(rx + d, top);
        ctx.lineTo(rx + d + plotH, bottom);
        ctx.stroke();
      }
      ctx.restore();
    }

    if (idx === psdSelectedBin) {
      ctx.save();
      ctx.fillStyle = colors.bar;
      ctx.globalAlpha = 0.08;
      ctx.fillRect(left + idx * slotW + 1, top, slotW - 2, plotH);
      ctx.restore();
    }

    if (bin.particle_count > 0) {
      ctx.fillStyle = bin.censored ? colors.censored : colors.bar;
      ctx.fillRect(x0, by, barW, Math.max(barH, 1.5));
    } else {
      ctx.strokeStyle = bin.censored ? colors.censored : colors.empty;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(x0, bottom - 1);
      ctx.lineTo(x0 + barW, bottom - 1);
      ctx.stroke();
    }

    ctx.textAlign = "center";
    ctx.font = compact ? "10px system-ui" : "11px system-ui";
    ctx.fillStyle = bin.particle_count === 0 ? colors.text : (bin.censored ? colors.censoredInk : colors.ink);
    const pctText = bin.particle_count === 0
      ? "0%"
      : (compact ? (val < 1 ? `${val.toFixed(1)}%` : `${Math.round(val)}%`) : (val < 1 ? `${val.toFixed(2)}%` : `${val.toFixed(1)}%`));
    ctx.fillText(pctText, cx, Math.max(top - 4, by - 5));

    ctx.fillStyle = colors.text;
    if (compact) {
      ctx.fillText(`B${idx + 1}`, cx, bottom + 15);
    } else {
      const rangeParts = formatBinRange(bin).split("–");
      ctx.fillText(rangeParts[0], cx, bottom + 14);
      ctx.fillText(`–${rangeParts[1]}`, cx, bottom + 27);
    }
  });
}

async function loadBaselinePsd() {
  try {
    const response = await fetch("/psd");
    const result = await response.json();
    if (!response.ok) {
      baselinePsdFailed = true;
      renderBrewPsdCard();
      reportPsd(result.error || "無法載入基準粒徑資料。", true);
      return;
    }
    baselinePsd = result;
    baselinePsdFailed = false;
    if (!previewPsd) {
      previewPsd = result;
      reportPsd("", false);
    }
    renderPsdView();
  } catch {
    baselinePsdFailed = true;
    renderBrewPsdCard();
    reportPsd("無法連線取得基準粒徑資料。", true);
  }
}

async function uploadPsdCsv(csvText, filename, expectedRevision = null, photoVersion = null, minSurface = null) {
  if (expectedRevision !== null && expectedRevision !== psdRevision) return;
  if (photoVersion !== null && photoVersion !== photoSourceVersion) return;
  // 直接呼叫（非 handlePsdFile 轉入）時同樣先作廢舊請求，再檢查內容。
  if (expectedRevision === null) cancelPsdRequest();
  if (!csvText || !csvText.trim()) {
    reportPsd("CSV 檔案為空，請選擇 coffeegrindsize 匯出之 PSD_export_data.csv。", true, {fileError: true});
    return;
  }
  if (csvText.length > MAX_PSD_BYTES) {
    reportPsd("檔案超過 4 MB 上限，請確認是否為有效的 PSD_export_data.csv。", true, {fileError: true});
    return;
  }
  const id = psdRevision;
  const controller = new AbortController();
  psdPending = controller;
  psdPendingFromPhoto = photoVersion !== null;
  reportPsd(`正在分析 ${filename || "CSV"}…`, false);
  const reqBody = {csv: csvText, filename: filename || "自訂 CSV"};
  if (minSurface != null) reqBody.min_surface = minSurface;
  try {
    const response = await fetch("/psd", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(reqBody),
      signal: controller.signal,
    });
    const result = await response.json();
    if (id !== psdRevision || (photoVersion !== null && photoVersion !== photoSourceVersion)) return;
    if (!response.ok) {
      reportPsd(result.error || "CSV 驗證失敗，已保留目前合法結果。", true, {fileError: true});
      return;
    }
    previewPsd = {...result, csvText, photoVersion, minSurface: minSurface ?? null};
    heldCsvPsd = null;
    if (failedBrewAction?.type === "apply" && !isSamePsd(failedBrewAction.psd, previewPsd)) failedBrewAction = null;
    psdSelectedBin = -1;
    // 從「基準」拖放檔案時，解析成功即切到「CSV」來源。
    if (psdSubMode === "baseline") switchPsdMode("csv");
    reportPsd(`已解析 ${result.source}（${result.particle_count.toLocaleString()} 顆）。`, false);
    renderPsdView();
  } catch {
    if (id === psdRevision) {
      reportPsd("粒徑分析連線失敗，已保留目前結果，請重試。", true);
    }
  } finally {
    if (id === psdRevision) {
      psdPending = null;
      psdPendingFromPhoto = false;
      syncPsdApplyControls();
    }
  }
}

async function handlePsdFile(file) {
  if (!file) return;
  // 收到新檔案即遞增版本並中止舊請求，再檢查大小：否則較早的 POST 晚到時會覆蓋空檔／超大檔錯誤，
  // 也避免晚完成的舊讀檔覆蓋新樣本或基準。
  cancelPsdRequest();
  if (file.size === 0) {
    reportPsd("選取的檔案為空，請選擇有效的 PSD_export_data.csv。", true, {fileError: true});
    return;
  }
  if (file.size > MAX_PSD_BYTES) {
    reportPsd("檔案超過 4 MB 上限，請縮小檔案或確認來源。", true, {fileError: true});
    return;
  }
  const id = psdRevision;
  reportPsd(`正在讀取 ${file.name || "CSV"}…`, false);
  try {
    const text = await file.text();
    if (id !== psdRevision) return;
    await uploadPsdCsv(text, file.name, id);
  } catch {
    if (id === psdRevision) reportPsd("無法讀取所選檔案，請重試。", true, {fileError: true});
  }
}

// target：沖煮頁重試時沿用失敗的候選樣本；未指定時套用目前預覽。
async function applyCurrentPsd(target = null) {
  if (!baseline || pours.length === 0) return;
  const candidate = target ?? previewPsd;
  if (!candidate || candidate.is_baseline || !candidate.csvText) return;
  cancel();
  const error = renderEditor();
  if (error) {
    byId("resultState").textContent = appliedPsd
      ? `上次結果 · 輸入錯誤（維持 ${appliedPsd.source}）`
      : `上次結果 · 輸入錯誤（未套用 ${candidate.source}）`;
    report(`${error.message} 尚未套用 ${candidate.source}。`, true);
    reportPsd(`無法套用 ${candidate.source}：${error.message}`, true, {failedApply: candidate});
    switchTab("brew");
    renderPsdView();
    return;
  }
  byId("resultState").textContent = `上次結果 · 套用 ${candidate.source} 中`;
  reportPsd(`正在套用 ${candidate.source} 至沖煮模擬…`, false, {fromPendingAction: true});
  switchTab("brew");
  await simulate(recipe(), {targetPsd: candidate, action: "apply"});
}

async function revertToBaselinePsd() {
  if (baseline && isBaselineRecipe()) {
    cancel();
    appliedPsd = null;
    pendingPsdAction = null;
    points.checked = true;
    show(baseline, null);
    renderPsdView();
    reportPsd("已退回基準粒徑（Kinu 29 4:12）。", false);
    if (activeTab !== "brew") switchTab("brew");
    return;
  }
  cancel();
  const error = renderEditor();
  if (error) {
    byId("resultState").textContent = appliedPsd
      ? `上次結果 · 輸入錯誤（維持 ${appliedPsd.source}）`
      : "上次結果 · 輸入錯誤";
    report(`${error.message} 尚未退回基準粒徑。`, true);
    reportPsd(`無法退回基準粒徑：${error.message}`, true);
    if (activeTab !== "brew") switchTab("brew");
    renderPsdView();
    return;
  }
  byId("resultState").textContent = "上次結果 · 退回基準粒徑中";
  reportPsd("正在退回基準粒徑並重新模擬…", false, {fromPendingAction: true});
  if (activeTab !== "brew") switchTab("brew");
  await simulate(recipe(), {targetPsd: null, action: "revert"});
}

byId("tab-brew").onclick = () => switchTab("brew");
byId("tab-psd").onclick = () => switchTab("psd");
byId("tab-brew").onkeydown = event => handleTabKey(event, "brew");
byId("tab-psd").onkeydown = event => handleTabKey(event, "psd");
byId("openPsd").onclick = () => switchTab("psd");
byId("revertBrewPsd").onclick = revertToBaselinePsd;
byId("revertPsd").onclick = revertToBaselinePsd;
// 已套用同一樣本時，主按鈕改為「回到沖煮查看結果」：只切分頁，不重送模擬。
byId("applyPsd").onclick = () => {
  if (isSamePsd(appliedPsd, previewPsd) && !pendingPsdAction) switchTab("brew");
  else applyCurrentPsd();
};
const psdSourceIds = {psdSubBase: "baseline", psdSubCsv: "csv", psdSubPhoto: "photo"};
for (const [id, mode] of Object.entries(psdSourceIds)) byId(id).onclick = () => switchPsdMode(mode);
bindSegmentKeys(Object.keys(psdSourceIds), id => switchPsdMode(psdSourceIds[id]));
byId("psdModeVol").onclick = () => {
  psdShareMode = "volume";
  renderPsdView();
};
byId("psdModeNum").onclick = () => {
  psdShareMode = "number";
  renderPsdView();
};
bindSegmentKeys(["psdModeVol", "psdModeNum"], id => byId(id).onclick());
byId("psdPick").onclick = byId("psdEmptyPick").onclick = () => byId("psdFile").click?.();
byId("psdFile").onchange = event => {
  const file = event.target.files?.[0];
  event.target.value = "";
  handlePsdFile(file);
};
const dropzone = byId("psdDropzone");
dropzone.ondragover = event => {
  event.preventDefault();
  dropzone.classList.toggle("dragover", true);
};
dropzone.ondragleave = () => dropzone.classList.toggle("dragover", false);
dropzone.ondrop = event => {
  event.preventDefault();
  dropzone.classList.toggle("dragover", false);
  const file = event.dataTransfer?.files?.[0];
  handlePsdFile(file);
};
const psdCanvas = byId("psdChart");
const inspectBin = event => {
  if (!previewPsd) {
    byId("psdSourceLine").textContent = "尚無有效粒徑預覽";
    return;
  }
  const {left, width} = psdCanvas.getBoundingClientRect();
  const plotLeft = left + 40;
  const plotW = width - 52;
  if (!(plotW > 0)) return;
  const idx = Math.floor((event.clientX - plotLeft) / (plotW / previewPsd.bins.length));
  if (idx >= 0 && idx < previewPsd.bins.length && idx !== psdSelectedBin) {
    selectPsdBin(idx);
  }
};
psdCanvas.onpointermove = inspectBin;
psdCanvas.onpointerdown = inspectBin;

byId("recipe").onsubmit = event => {
  event.preventDefault();
  if (prepare()) simulate(recipe());
};
temp.oninput = () => {
  slider.value = temp.value;
  edited();
};
removeInput.oninput = () => {
  if (removeInput.value !== "" || removeInput.validity?.badInput) removeMode = true;
  edited();
};
byId("removeOff").onclick = () => removeMode && setRemoveMode(false);
byId("removeOn").onclick = () => !removeMode && setRemoveMode(true);
byId("removeMode").onkeydown = event => {
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
  event.preventDefault();
  setRemoveMode(!removeMode, true);
};
const marker = byId("removeMarker");
marker.onpointerdown = startMarkerDrag;
marker.onpointermove = moveMarkerDrag;
marker.onpointerup = marker.onpointercancel = marker.onlostpointercapture = finishMarkerDrag;
marker.onkeydown = markerKey;
byId("retry").onclick = retry;
slider.oninput = () => {
  temp.value = slider.value;
  edited();
};
fields.forEach((id, index) => {
  byId(id).oninput = event => {
    pours[selected][index] = event.target.valueAsNumber;
    edited();
    if (id === "start") readTime(pours[selected][index]);
  };
});
byId("reset").onclick = () => reset(true);
byId("add").onclick = addPour;
byId("remove").onclick = () => removePour(selected);
track.onpointermove = moveDrag;
track.onpointerup = track.onpointercancel = track.onlostpointercapture = finishDrag;
points.onchange = draw;
cursor.oninput = () => readTime(cursor.valueAsNumber);
for (const canvas of [byId("volume"), byId("thermal")]) {
  const locate = event => {
    const {left, width} = canvas.getBoundingClientRect();
    readTime(horizon * (event.clientX - left - 38) / (width - 52));
  };
  canvas.onpointerdown = locate;
  canvas.onpointermove = locate;
}
for (let t = 0; t <= horizon; t += 30) {
  const tick = document.createElement("span");
  tick.style.left = percent(t);
  tick.textContent = t;
  byId("ticks").append(tick);
}
switchTab("brew");
switchPsdMode("baseline");
new ResizeObserver(() => {
  draw();
  drawPsd();
  drawPhotoCanvas();
}).observe(byId("volume"));
new ResizeObserver(drawPsd).observe(psdCanvas);
new ResizeObserver(drawPhotoCanvas).observe(byId("photoCanvas"));
simulate();
loadBaselinePsd();

// ── 第二階段：照片粒徑分析工作區 ──────────────────────────────────────────

function reportPhoto(message, error = false) {
  const el = byId("photoStatus");
  el.textContent = message;
  el.classList.toggle("error", error);
}

function photoViewParams(canvasW, canvasH) {
  const imgW = photoState?.width ?? 1;
  const imgH = photoState?.height ?? 1;
  return {imgW, imgH, canvasW, canvasH, zoom: photoZoom, panX: photoPanX, panY: photoPanY};
}

function imageToCanvasCoord(imgX, imgY, view) {
  const fit = Math.min(view.canvasW / view.imgW, view.canvasH / view.imgH);
  const scale = fit * view.zoom;
  const originX = (view.canvasW - view.imgW * scale) / 2 + view.panX;
  const originY = (view.canvasH - view.imgH * scale) / 2 + view.panY;
  return {x: originX + imgX * scale, y: originY + imgY * scale, scale, originX, originY};
}

function canvasToImageCoord(canvasX, canvasY, view) {
  const fit = Math.min(view.canvasW / view.imgW, view.canvasH / view.imgH);
  const scale = fit * view.zoom;
  const originX = (view.canvasW - view.imgW * scale) / 2 + view.panX;
  const originY = (view.canvasH - view.imgH * scale) / 2 + view.panY;
  return {x: (canvasX - originX) / scale, y: (canvasY - originY) / scale, scale};
}

function computeScalePxPerMm(p1, p2, knownMm) {
  if (!p1 || !p2 || !(knownMm > 0)) return NaN;
  const pxLen = Math.hypot(p2.x - p1.x, p2.y - p1.y);
  return pxLen > 0 ? pxLen / knownMm : NaN;
}

function cancelPhotoRequest() {
  const wasBusy = Boolean(photoPending || photoLoading);
  photoRevision++;
  photoPending?.abort();
  photoPending = null;
  photoLoading = false;
  if (wasBusy) syncPhotoUi();
}

function invalidatePhotoDetection(reason = null) {
  cancelPhotoRequest();
  photoDetection = null;
  photoOutlinesImg = null;
  photoExcluded = new Set();
  invalidatePhotoDerivedPsd();
  if (photoViewMode === "outlines") {
    photoViewMode = photoThresholdRes ? "threshold" : "original";
  }
  if (photoTool === "erase") photoTool = "pan";
  if (reason) reportPhoto(reason, false);
  syncPhotoUi();
  drawPhotoCanvas();
}

function invalidatePhotoResults(reason = null) {
  photoThresholdRes = null;
  photoThresholdImg = null;
  photoViewMode = "original";
  invalidatePhotoDetection(reason);
}

function loadImageElement(dataUrl, onLoad) {
  if (typeof Image === "undefined") return null;
  const img = new Image();
  img.onload = () => onLoad?.(img);
  img.src = dataUrl;
  return img;
}

function setLoadedPhoto({base64, mime = "image/png", name = "photo.png", width, height, imgEl = null}) {
  cancelPhotoRequest();
  invalidatePhotoDerivedPsd();
  photoState = {base64, mime, name, width, height, imgEl};
  photoRefLine = null;
  photoRefDraft = null;
  photoRoi = null;
  photoRoiDraft = [];
  photoThresholdRes = null;
  photoThresholdImg = null;
  photoDetection = null;
  photoOutlinesImg = null;
  photoExcluded = new Set();
  photoTool = "pan";
  photoViewMode = "original";
  photoZoom = 1;
  photoPanX = 0;
  photoPanY = 0;
  photoCursorImg = null;
  photoStep = 1;
  photoMaxStep = 1;
  byId("photoRefMm").value = "";
  byId("photoPixelScale").value = "";
  byId("photoPixelScale").setAttribute("aria-invalid", false);
  byId("photoFileMeta").textContent = `${name} · ${width} × ${height} px`;
  reportPhoto(`已載入 ${name}（${width} × ${height} px）。`, false);
  syncPhotoUi();
  drawPhotoCanvas();
}

function setPhotoRefLine(p1, p2) {
  photoRefLine = [
    {x: Math.max(0, Math.min(photoState?.width ?? p1.x, p1.x)), y: Math.max(0, Math.min(photoState?.height ?? p1.y, p1.y))},
    {x: Math.max(0, Math.min(photoState?.width ?? p2.x, p2.x)), y: Math.max(0, Math.min(photoState?.height ?? p2.y, p2.y))},
  ];
  photoRefDraft = null;
  applyScaleFromRefLine();
  syncPhotoUi();
  drawPhotoCanvas();
}

function applyScaleFromRefLine() {
  if (!photoRefLine) return;
  const knownMm = byId("photoRefMm").valueAsNumber;
  const scale = computeScalePxPerMm(photoRefLine[0], photoRefLine[1], knownMm);
  const hadActive = Boolean(photoDetection || photoPending);
  if (Number.isFinite(scale) && scale > 0) {
    byId("photoPixelScale").value = String(+scale.toFixed(4));
    invalidatePhotoDetection(hadActive ? "比例尺已更新，請重新偵測顆粒。" : null);
  } else {
    byId("photoPixelScale").value = "";
    invalidatePhotoDetection(hadActive ? "參考長度已清空或無效，舊偵測結果已清除，請重新設定比例尺。" : null);
  }
}

function setPhotoRoi(pointsList) {
  if (!pointsList || pointsList.length < 3) {
    photoRoi = null;
  } else {
    photoRoi = pointsList.map(([x, y]) => [Number(x), Number(y)]);
  }
  photoRoiDraft = [];
  invalidatePhotoResults(photoRoi ? `已設定 ${photoRoi.length} 點 ROI 分析區域。` : "已清除 ROI，改為分析全圖。");
}

function validatePhotoParams() {
  const specs = [
    ["photoThreshold", 58.8, 0, 100, true, true, "閾值須介於 0–100%（不含端點）。"],
    ["photoMinSurface", 5, 1, 10000, false, false, "最小面積須為 1–10000 px²。"],
    ["photoMaxAxis", 100, 5, 500, false, false, "最大半徑須為 5–500 px。"],
    ["photoMinRoundness", 0, 0, 1, false, false, "最小圓度須為 0–1。"],
  ];
  const parsed = {};
  let firstError = null;
  for (const [id, fallback, lo, hi, strictLo, strictHi, msg] of specs) {
    const el = byId(id);
    const val = el.value === undefined ? fallback : el.valueAsNumber;
    const valid = Number.isFinite(val)
      && (strictLo ? val > lo : val >= lo)
      && (strictHi ? val < hi : val <= hi);
    el.setAttribute("aria-invalid", !valid);
    if (!valid && !firstError) firstError = msg;
    parsed[id] = val;
  }
  if (firstError) return {error: firstError};
  return {
    params: {
      threshold: parsed.photoThreshold,
      min_surface: parsed.photoMinSurface,
      max_cluster_axis: parsed.photoMaxAxis,
      min_roundness: parsed.photoMinRoundness,
      quick: Boolean(byId("photoQuick").checked),
    },
  };
}

function getPhotoAnalysisParams() {
  const checked = validatePhotoParams();
  if (checked.params) return checked.params;
  const num = (id, fallback) => {
    const v = byId(id).valueAsNumber;
    return Number.isFinite(v) ? v : fallback;
  };
  return {
    threshold: num("photoThreshold", 58.8),
    min_surface: num("photoMinSurface", 5),
    max_cluster_axis: num("photoMaxAxis", 100),
    min_roundness: num("photoMinRoundness", 0),
    quick: Boolean(byId("photoQuick").checked),
  };
}

function getActivePhotoCsv() {
  if (!photoDetection) return null;
  const remaining = photoDetection.clusters.filter(c => !photoExcluded.has(c.id));
  if (remaining.length === 0) return null;
  const scale = photoDetection.pixel_scale;
  const lines = ["ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE"];
  remaining.forEach((c, idx) => {
    lines.push([idx, c.surface, c.roundness, c.short_axis, c.long_axis, c.volume, scale].join(","));
  });
  return lines.join("\n") + "\n";
}

function erasePhotoClustersAt(imgPt, imgRadius) {
  if (!photoDetection) return {deleted: 0};
  const hits = photoDetection.clusters.filter(c => (
    !photoExcluded.has(c.id) && Math.hypot(c.x - imgPt.x, c.y - imgPt.y) <= imgRadius
  ));
  if (hits.length === 0) return {deleted: 0};
  const remainingAfter = photoDetection.clusters.length - photoExcluded.size - hits.length;
  if (remainingAfter < 1) {
    reportPhoto("無法移除全部顆粒，至少須保留 1 顆。", true);
    return {deleted: 0};
  }
  hits.forEach(c => photoExcluded.add(c.id));
  invalidatePhotoDerivedPsd("照片排除清單已變更，先前的照片粒徑預覽已失效，請重新「轉進粒徑分析」。");
  reportPhoto(`已移除 ${hits.length} 顆誤判（目前保留 ${remainingAfter} / ${photoDetection.clusters.length} 顆）。`, false);
  syncPhotoUi();
  drawPhotoCanvas();
  return {deleted: hits.length};
}

function syncPhotoUi() {
  const hasPhoto = Boolean(photoState);
  const hasThr = Boolean(photoThresholdRes);
  const hasDet = Boolean(photoDetection);
  const scaleVal = byId("photoPixelScale").valueAsNumber;
  const validScale = Number.isFinite(scaleVal) && scaleVal > 0;
  const busy = Boolean(photoPending);

  for (const id of ["photoToolPan", "photoToolRef", "photoToolRoi", "photoZoomOut", "photoZoomIn", "photoZoomFit", "photoZoom100", "photoViewOrig"]) {
    byId(id).disabled = !hasPhoto;
  }
  byId("photoViewThr").disabled = !hasThr;
  byId("photoViewOutlines").disabled = !hasDet;
  byId("photoCloseRoi").disabled = !(hasPhoto && photoRoiDraft.length >= 3);
  byId("photoClearRoi").disabled = !(hasPhoto && (photoRoi || photoRoiDraft.length > 0));
  byId("photoPreviewBtn").disabled = !hasPhoto || busy;
  byId("photoDetectBtn").disabled = !hasPhoto || !validScale || busy;
  byId("photoToolErase").disabled = !hasDet;
  byId("photoEraseRadius").disabled = !hasDet;
  byId("photoRestoreErased").hidden = !(hasDet && photoExcluded.size > 0);
  byId("photoExportCsv").disabled = !hasDet || !getActivePhotoCsv();
  byId("photoSendToPsd").disabled = !hasDet || !getActivePhotoCsv();

  for (const [toolName, id] of [["pan", "photoToolPan"], ["ref", "photoToolRef"], ["roi", "photoToolRoi"], ["erase", "photoToolErase"]]) {
    byId(id).setAttribute("aria-pressed", String(photoTool === toolName));
  }
  for (const [viewName, id] of [["original", "photoViewOrig"], ["threshold", "photoViewThr"], ["outlines", "photoViewOutlines"]]) {
    byId(id).setAttribute("aria-pressed", String(photoViewMode === viewName));
  }

  const canvas = byId("photoCanvas");
  canvas.classList.toggle("tool-draw", photoTool === "ref" || photoTool === "roi");
  canvas.classList.toggle("tool-erase", photoTool === "erase");

  byId("photoZoomLabel").textContent = `${Math.round(photoZoom * 100)}%`;
  if (photoRefLine) {
    const pxLen = Math.hypot(photoRefLine[1].x - photoRefLine[0].x, photoRefLine[1].y - photoRefLine[0].y);
    byId("photoRefInfo").textContent = `參考線長 ${pxLen.toFixed(1)} px`;
  } else {
    byId("photoRefInfo").textContent = "";
  }
  byId("photoRoiInfo").textContent = photoRoiDraft.length
    ? `繪製新區域 ${photoRoiDraft.length} 點`
    : (photoRoi ? `已框選 ${photoRoi.length} 點` : "全圖");

  byId("photoMetricDim").textContent = hasPhoto ? `${photoState.width}×${photoState.height}` : "—";
  byId("photoMetricScale").textContent = validScale ? scaleVal.toFixed(2) : "—";
  const thrCount = photoDetection?.thresholded_pixels ?? photoThresholdRes?.thresholded_pixels;
  byId("photoMetricThr").textContent = thrCount != null ? `${thrCount.toLocaleString()} px` : "—";
  if (hasDet) {
    const activeClusters = photoDetection.clusters.filter(c => !photoExcluded.has(c.id));
    const areaSum = activeClusters.reduce((s, c) => s + c.surface, 0);
    byId("photoMetricCount").textContent = photoExcluded.size > 0
      ? `${activeClusters.length} / ${photoDetection.clusters.length}`
      : String(activeClusters.length);
    byId("photoMetricArea").textContent = Math.round(areaSum).toLocaleString();
  } else {
    byId("photoMetricCount").textContent = "—";
    byId("photoMetricArea").textContent = "—";
  }
  syncPhotoSteps({hasPhoto, hasThr, hasDet, validScale, scaleVal, busy});
}

// What: 照片分析步驟條與各步控制列的顯示。
// Why: 只展開目前步驟、每步一個主按鈕；未到達的步驟不顯示任何（停用的）控制項。
function syncPhotoSteps({hasPhoto, hasThr, hasDet, validScale, scaleVal, busy}) {
  // 可到達的最遠步驟：需有照片；步驟 2 之後需有效比例尺；步驟 4 需偵測結果。
  const reachable = !hasPhoto ? 0 : Math.max(1, Math.min(photoMaxStep, !validScale ? 1 : (hasDet ? 4 : 3)));
  const current = hasPhoto ? Math.min(photoStep, reachable) : 0;
  const activeCount = hasDet ? photoDetection.clusters.length - photoExcluded.size : 0;
  const summaries = {
    1: validScale ? `${+scaleVal.toFixed(2)} px/mm` : "",
    2: photoRoi ? `ROI ${photoRoi.length} 點` : "全圖",
    3: hasDet ? `${photoDetection.clusters.length.toLocaleString()} 顆` : `閾值 ${byId("photoThreshold").value}%`,
    4: hasDet ? `保留 ${activeCount.toLocaleString()} 顆` : "",
  };
  for (let n = 1; n <= 4; n++) {
    const state = n === current ? "current" : (n <= reachable ? "done" : "todo");
    const item = byId(`photoStepItem${n}`);
    item.className = `step ${state}`;
    item.setAttribute("aria-current", state === "current" ? "step" : "false");
    byId(`photoStep${n}`).hidden = state === "todo";
    byId(`photoStepTodo${n}`).hidden = state !== "todo";
    byId(`photoStepSum${n}`).textContent = state === "done" ? summaries[n] : "";
    byId(`photoPanel${n}`).hidden = n !== current;
  }

  byId("photoEmpty").hidden = hasPhoto || photoLoading;
  byId("photoBusy").hidden = !(busy || photoLoading);
  byId("photoBusyText").textContent = photoBusyText;
  byId("photoToolbar").hidden = !hasPhoto;
  byId("photoStageFoot").hidden = !hasPhoto;
  byId("photoMetrics").hidden = !hasDet;
  byId("photoViewGroup").hidden = !(hasThr || hasDet);
  byId("photoViewThr").hidden = !hasThr;
  byId("photoViewOutlines").hidden = !hasDet;
  for (const [viewName, id] of [["original", "photoViewOrig"], ["threshold", "photoViewThr"], ["outlines", "photoViewOutlines"]]) {
    byId(id).setAttribute("tabindex", photoViewMode === viewName ? "0" : "-1");
  }

  const drawingRoi = photoTool === "roi";
  byId("photoClearRoi").hidden = !(photoRoi || photoRoiDraft.length > 0);
  byId("photoCloseRoi").hidden = !drawingRoi;
  byId("photoRoiNext").hidden = drawingRoi;
  byId("photoRoiNext").textContent = photoRoi ? "下一步" : "略過";
  // 分析區超過單次上限時，步驟 3 的主按鈕改為修正操作「圈選 ROI」。
  const needRoi = Boolean(photoThresholdRes?.roi_required && !photoRoi);
  byId("photoFixRoi").hidden = !needRoi;
  byId("photoDetectBtn").hidden = needRoi;
  byId("photoScaleNext").disabled = busy;
  // 比例尺由參考線換算填入後，清除先前「下一步」留下的欄位錯誤標示。
  if (validScale) byId("photoPixelScale").setAttribute("aria-invalid", false);
}

function goPhotoStep(step) {
  photoTool = "pan";
  photoRefDraft = null;
  photoRoiDraft = [];
  photoStep = step;
  photoMaxStep = Math.max(photoMaxStep, step);
  syncPhotoUi();
  drawPhotoCanvas();
}

function drawPhotoCanvas() {
  const canvas = byId("photoCanvas");
  const ctx = canvas.getContext("2d");
  const {width, height} = canvas.getBoundingClientRect();
  if (!(width > 0 && height > 0)) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  ctx.scale(ratio, ratio);

  ctx.fillStyle = themeColor("--stage");
  ctx.fillRect(0, 0, width, height);
  // 未上傳時預覽區即拖放區，空狀態由 #photoEmpty 呈現，畫布不重複繪製說明文字。
  if (!photoState) return;

  const view = photoViewParams(width, height);
  const topLeft = imageToCanvasCoord(0, 0, view);
  const drawW = photoState.width * topLeft.scale;
  const drawH = photoState.height * topLeft.scale;

  let displayImg = photoState.imgEl;
  if (photoViewMode === "outlines" && photoOutlinesImg) displayImg = photoOutlinesImg;
  else if (photoViewMode === "threshold" && photoThresholdImg) displayImg = photoThresholdImg;
  if (displayImg) {
    // 圖片區先以白色鋪底，使透明區域顯示與後端白色合成量測一致。
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(topLeft.originX, topLeft.originY, drawW, drawH);
    ctx.drawImage(displayImg, topLeft.originX, topLeft.originY, drawW, drawH);
  }

  // 移除誤判顆粒：以白底原圖補丁即時覆蓋排除區域並標示淡灰刪除記號。
  if (photoViewMode === "outlines" && photoDetection && photoExcluded.size > 0 && photoState.imgEl) {
    const sxRatio = photoState.imgEl.naturalWidth ? photoState.imgEl.naturalWidth / photoState.width : 1;
    const syRatio = photoState.imgEl.naturalHeight ? photoState.imgEl.naturalHeight / photoState.height : 1;
    for (const c of photoDetection.clusters) {
      if (!photoExcluded.has(c.id)) continue;
      const [bx0, by0, bx1, by1] = c.bbox;
      const px0 = Math.max(0, bx0 - 1);
      const py0 = Math.max(0, by0 - 1);
      const pw = Math.min(photoState.width - px0, bx1 - bx0 + 3);
      const ph = Math.min(photoState.height - py0, by1 - by0 + 3);
      const dst = imageToCanvasCoord(px0, py0, view);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(dst.x, dst.y, pw * topLeft.scale, ph * topLeft.scale);
      ctx.drawImage(
        photoState.imgEl,
        px0 * sxRatio, py0 * syRatio, pw * sxRatio, ph * syRatio,
        dst.x, dst.y, pw * topLeft.scale, ph * topLeft.scale,
      );
      const center = imageToCanvasCoord(c.x, c.y, view);
      ctx.strokeStyle = "rgba(85, 105, 99, 0.7)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(center.x, center.y, Math.max(3, 4), 0, 2 * Math.PI);
      ctx.stroke();
    }
  }

  // 繪製 ROI 多邊形（繪製中新草稿優先顯示，未完成前保留原已確認 ROI）。
  const isDraftingRoi = photoTool === "roi" && photoRoiDraft.length > 0;
  const roiPts = isDraftingRoi ? photoRoiDraft : photoRoi;
  if (roiPts && roiPts.length >= 1) {
    ctx.strokeStyle = "#b36b23";
    ctx.lineWidth = 2;
    ctx.setLineDash(isDraftingRoi ? [6, 4] : []);
    ctx.beginPath();
    roiPts.forEach(([rx, ry], idx) => {
      const pt = imageToCanvasCoord(rx, ry, view);
      if (idx === 0) ctx.moveTo(pt.x, pt.y);
      else ctx.lineTo(pt.x, pt.y);
    });
    if (!isDraftingRoi) ctx.closePath();
    else if (photoCursorImg) {
      const pt = imageToCanvasCoord(photoCursorImg.x, photoCursorImg.y, view);
      ctx.lineTo(pt.x, pt.y);
    }
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#b36b23";
    roiPts.forEach(([rx, ry]) => {
      const pt = imageToCanvasCoord(rx, ry, view);
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 4, 0, 2 * Math.PI);
      ctx.fill();
    });
  }

  // 繪製比例尺參考線。
  const refA = photoRefDraft ?? photoRefLine?.[0];
  const refB = photoRefDraft ? photoCursorImg : photoRefLine?.[1];
  if (refA && refB) {
    const a = imageToCanvasCoord(refA.x, refA.y, view);
    const b = imageToCanvasCoord(refB.x, refB.y, view);
    ctx.strokeStyle = "#d97706";
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
    ctx.fillStyle = "#d97706";
    for (const pt of [a, b]) {
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 4.5, 0, 2 * Math.PI);
      ctx.fill();
    }
  }

  // 移除誤判橡皮擦圈預覽。
  if (photoTool === "erase" && photoCursorImg) {
    const c = imageToCanvasCoord(photoCursorImg.x, photoCursorImg.y, view);
    const radius = byId("photoEraseRadius").valueAsNumber || 20;
    ctx.strokeStyle = "#973b21";
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.arc(c.x, c.y, radius, 0, 2 * Math.PI);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

async function handlePhotoFile(file) {
  if (!file) return;
  if (file.size === 0) {
    reportPhoto("所選照片檔為空，請重新選擇 PNG 或 JPEG。", true);
    return;
  }
  if (file.size > MAX_PHOTO_BYTES) {
    reportPhoto("照片超過 16 MB 上限，請縮小檔案後重試。", true);
    return;
  }
  const lower = (file.name || "").toLowerCase();
  const validMime = file.type === "image/png" || file.type === "image/jpeg";
  const validExt = lower.endsWith(".png") || lower.endsWith(".jpg") || lower.endsWith(".jpeg");
  if (!validMime && !validExt) {
    reportPhoto("僅支援 PNG 與 JPEG 圖片格式。", true);
    return;
  }
  // 在非同步讀檔與解碼前即遞增版本，避免重置或快速換圖時被舊照片覆寫。
  cancelPhotoRequest();
  const id = photoRevision;
  photoLoading = true;
  photoBusyText = "讀取照片中…";
  syncPhotoUi();
  reportPhoto(`正在讀取 ${file.name}…`, false);
  try {
    const buffer = await file.arrayBuffer();
    if (id !== photoRevision) return;
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
    }
    const base64 = btoa(binary);
    const mime = file.type === "image/jpeg" || lower.endsWith(".jpg") || lower.endsWith(".jpeg") ? "image/jpeg" : "image/png";
    const dataUrl = `data:${mime};base64,${base64}`;
    if (typeof Image === "undefined") {
      if (id !== photoRevision) return;
      setLoadedPhoto({base64, mime, name: file.name, width: 100, height: 100});
      return;
    }
    const img = new Image();
    img.onload = () => {
      if (id !== photoRevision) return;
      setLoadedPhoto({base64, mime, name: file.name, width: img.naturalWidth, height: img.naturalHeight, imgEl: img});
    };
    img.onerror = () => {
      if (id !== photoRevision) return;
      photoLoading = false;
      syncPhotoUi();
      reportPhoto("無法解碼此圖片，請確認為有效的 PNG 或 JPEG 照片。", true);
    };
    img.src = dataUrl;
  } catch {
    if (id !== photoRevision) return;
    photoLoading = false;
    syncPhotoUi();
    reportPhoto("無法讀取照片檔，請重試。", true);
  }
}

async function runPhotoThreshold() {
  if (!photoState) return;
  const checked = validatePhotoParams();
  if (checked.error) {
    reportPhoto(checked.error, true);
    return;
  }
  const params = checked.params;
  cancelPhotoRequest();
  const id = photoRevision;
  const controller = new AbortController();
  photoPending = controller;
  photoBusyText = "產生閾值預覽中…";
  syncPhotoUi();
  reportPhoto("正在產生閾值預覽…", false);
  try {
    const response = await fetch("/photo/threshold", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        image_base64: photoState.base64,
        threshold: params.threshold,
        roi: photoRoi,
        params,
      }),
      signal: controller.signal,
    });
    const result = await response.json();
    if (id !== photoRevision) return;
    if (!response.ok) {
      reportPhoto(result.error || "閾值預覽失敗。", true);
      return;
    }
    photoThresholdRes = result;
    photoThresholdImg = loadImageElement(`data:image/png;base64,${result.preview_png_base64}`, drawPhotoCanvas);
    photoViewMode = "threshold";
    if (result.roi_required) {
      reportPhoto(`閾值覆蓋 ${result.thresholded_pixels.toLocaleString()} px；分析區達 ${(result.analysis_pixels / 1e6).toFixed(1)} MP，超過單次偵測上限${Number.isFinite(result.max_analysis_pixels) ? `（${(result.max_analysis_pixels / 1e4).toLocaleString()} 萬像素）` : ""}，請先圈選 ROI。`, true);
    } else if (result.exceeds_detect_workload) {
      reportPhoto(`閾值覆蓋 ${result.thresholded_pixels.toLocaleString()} px，超過偵測上限（${result.max_detect_thresholded_pixels.toLocaleString()} px），請調低閾值或縮小 ROI。`, true);
    } else {
      reportPhoto(`閾值預覽完成：背景中位數 ${result.background_median.toFixed(0)}，覆蓋 ${result.thresholded_pixels.toLocaleString()} px（${result.thresholded_fraction_pct.toFixed(1)}%）。`, false);
    }
    syncPhotoUi();
    drawPhotoCanvas();
  } catch {
    if (id === photoRevision) reportPhoto("閾值預覽連線失敗，請確認本機服務後重試。", true);
  } finally {
    if (id === photoRevision) {
      photoPending = null;
      syncPhotoUi();
    }
  }
}

async function runPhotoDetect() {
  if (!photoState) return;
  const pixelScale = byId("photoPixelScale").valueAsNumber;
  if (!(Number.isFinite(pixelScale) && pixelScale > 0)) {
    reportPhoto("請先畫參考線輸入實際長度，或直接填入有效的 px/mm 比例尺。", true);
    return;
  }
  const checked = validatePhotoParams();
  if (checked.error) {
    reportPhoto(checked.error, true);
    return;
  }
  const params = checked.params;
  cancelPhotoRequest();
  const id = photoRevision;
  const controller = new AbortController();
  photoPending = controller;
  photoBusyText = "偵測顆粒中…";
  syncPhotoUi();
  reportPhoto("正在偵測顆粒（視顆粒數量可能需要數秒，期間不阻塞沖煮模擬）…", false);
  try {
    const response = await fetch("/photo/detect", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        image_base64: photoState.base64,
        pixel_scale: pixelScale,
        threshold: params.threshold,
        roi: photoRoi,
        params,
      }),
      signal: controller.signal,
    });
    const result = await response.json();
    if (id !== photoRevision) return;
    if (!response.ok) {
      reportPhoto(result.error || "顆粒偵測失敗。", true);
      return;
    }
    photoDetection = {...result, min_surface_px: result.min_surface_px ?? params.min_surface};
    photoExcluded = new Set();
    invalidatePhotoDerivedPsd("已完成新的顆粒偵測，請重新「轉進粒徑分析」。");
    photoOutlinesImg = loadImageElement(`data:image/png;base64,${result.outlines_png_base64}`, drawPhotoCanvas);
    photoViewMode = "outlines";
    photoStep = 4;
    photoMaxStep = 4;
    reportPhoto(`偵測完成：${result.particle_count.toLocaleString()} 顆，總面積 ${Math.round(result.surface_sum_px2).toLocaleString()} px²。`, false);
    syncPhotoUi();
    drawPhotoCanvas();
  } catch {
    if (id === photoRevision) reportPhoto("顆粒偵測連線失敗，請確認本機服務後重試。", true);
  } finally {
    if (id === photoRevision) {
      photoPending = null;
      syncPhotoUi();
    }
  }
}

function photoCsvFilename() {
  const stem = (photoState?.name || "photo").replace(/\.[^.]+$/, "") || "photo";
  return `${stem}_PSD_export_data.csv`;
}

function exportPhotoCsv() {
  const csv = getActivePhotoCsv();
  if (!csv) return;
  const filename = photoCsvFilename();
  const link = document.createElement("a");
  if (typeof Blob !== "undefined" && typeof URL !== "undefined" && URL.createObjectURL) {
    const url = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8"}));
    link.href = url;
    link.download = filename;
    link.click?.();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } else {
    link.href = `data:text/csv;charset=utf-8,${encodeURIComponent(csv)}`;
    link.download = filename;
    link.click?.();
  }
  reportPhoto(`已匯出 ${filename}。`, false);
}

async function sendPhotoToPsd() {
  const csv = getActivePhotoCsv();
  if (!csv) return;
  const filename = photoCsvFilename();
  const versionAtSend = photoSourceVersion;
  const minSurface = photoDetection?.min_surface_px ?? null;
  switchPsdMode("csv");
  await uploadPsdCsv(csv, filename, null, versionAtSend, minSurface);
}

byId("photoPick").onclick = byId("photoRepick").onclick = () => byId("photoFile").click?.();
for (let n = 1; n <= 4; n++) byId(`photoStep${n}`).onclick = () => goPhotoStep(n);
byId("photoScaleNext").onclick = () => {
  const scale = byId("photoPixelScale").valueAsNumber;
  if (!(Number.isFinite(scale) && scale > 0)) {
    byId("photoPixelScale").setAttribute("aria-invalid", true);
    reportPhoto("請先畫參考線並輸入實際長度，或直接填入 px/mm 比例尺。", true);
    return;
  }
  byId("photoPixelScale").setAttribute("aria-invalid", false);
  goPhotoStep(2);
};
byId("photoRoiNext").onclick = () => goPhotoStep(3);
byId("photoFixRoi").onclick = () => {
  goPhotoStep(2);
  byId("photoToolRoi").onclick();
};
byId("photoFile").onchange = event => {
  const file = event.target.files?.[0];
  event.target.value = "";
  handlePhotoFile(file);
};
const photoDrop = byId("photoDropzone");
photoDrop.ondragover = event => {
  event.preventDefault();
  photoDrop.classList.toggle("dragover", true);
};
photoDrop.ondragleave = () => photoDrop.classList.toggle("dragover", false);
photoDrop.ondrop = event => {
  event.preventDefault();
  photoDrop.classList.toggle("dragover", false);
  handlePhotoFile(event.dataTransfer?.files?.[0]);
};

byId("photoToolPan").onclick = () => { photoTool = "pan"; photoRefDraft = null; syncPhotoUi(); drawPhotoCanvas(); };
byId("photoToolRef").onclick = () => {
  photoTool = photoTool === "ref" ? "pan" : "ref";
  photoRefDraft = null;
  if (photoTool === "ref") reportPhoto("在圖片上依序點擊參考物的兩端點，並輸入實際長度 (mm)。", false);
  syncPhotoUi();
  drawPhotoCanvas();
};
byId("photoToolRoi").onclick = () => {
  if (photoTool === "roi") {
    photoTool = "pan";
    photoRoiDraft = [];
    reportPhoto(photoRoi ? `已取消重畫，保留原 ${photoRoi.length} 點 ROI。` : "已離開 ROI 繪製模式。", false);
  } else {
    photoTool = "roi";
    photoRoiDraft = [];
    reportPhoto("依序點擊圖片建立 ROI 多邊形頂點（至少 3 點），按「完成圈選」後套用新區域。", false);
  }
  syncPhotoUi();
  drawPhotoCanvas();
};
byId("photoCloseRoi").onclick = () => {
  if (photoRoiDraft.length < 3) {
    reportPhoto("ROI 至少需要 3 個頂點。", true);
    return;
  }
  photoTool = "pan";
  setPhotoRoi(photoRoiDraft);
};
byId("photoClearRoi").onclick = () => {
  photoTool = "pan";
  setPhotoRoi(null);
};
byId("photoToolErase").onclick = () => {
  if (!photoDetection) return;
  photoTool = photoTool === "erase" ? "pan" : "erase";
  if (photoTool === "erase") {
    photoViewMode = "outlines";
    reportPhoto("點選偵測圖中的誤判顆粒將其排除；可隨時按「復原全部移除」。", false);
  }
  syncPhotoUi();
  drawPhotoCanvas();
};
byId("photoEraseRadius").oninput = () => {
  byId("photoEraseRadiusOut").textContent = `${byId("photoEraseRadius").value} px`;
  drawPhotoCanvas();
};
byId("photoRestoreErased").onclick = () => {
  photoExcluded = new Set();
  invalidatePhotoDerivedPsd("已復原所有移除的顆粒，請重新「轉進粒徑分析」。");
  reportPhoto("已復原所有移除的顆粒。", false);
  syncPhotoUi();
  drawPhotoCanvas();
};

byId("photoViewOrig").onclick = () => { photoViewMode = "original"; syncPhotoUi(); drawPhotoCanvas(); };
byId("photoViewThr").onclick = () => { if (photoThresholdRes) { photoViewMode = "threshold"; syncPhotoUi(); drawPhotoCanvas(); } };
byId("photoViewOutlines").onclick = () => { if (photoDetection) { photoViewMode = "outlines"; syncPhotoUi(); drawPhotoCanvas(); } };
bindSegmentKeys(["photoViewOrig", "photoViewThr", "photoViewOutlines"], id => byId(id).onclick());

function zoomPhoto(nextZoom) {
  photoZoom = Math.max(0.5, Math.min(8, nextZoom));
  syncPhotoUi();
  drawPhotoCanvas();
}
byId("photoZoomOut").onclick = () => zoomPhoto(photoZoom / 1.25);
byId("photoZoomIn").onclick = () => zoomPhoto(photoZoom * 1.25);
byId("photoZoomFit").onclick = () => { photoZoom = 1; photoPanX = 0; photoPanY = 0; syncPhotoUi(); drawPhotoCanvas(); };
byId("photoZoom100").onclick = () => {
  if (!photoState) return;
  const {width, height} = byId("photoCanvas").getBoundingClientRect();
  const fit = Math.min(width / photoState.width, height / photoState.height);
  photoZoom = fit > 0 ? Math.max(0.5, Math.min(8, 1 / fit)) : 1;
  photoPanX = 0;
  photoPanY = 0;
  syncPhotoUi();
  drawPhotoCanvas();
};

byId("photoRefMm").oninput = applyScaleFromRefLine;
byId("photoPixelScale").oninput = () => {
  byId("photoPixelScale").setAttribute("aria-invalid", false);
  const hadActive = Boolean(photoDetection || photoPending);
  invalidatePhotoDetection(hadActive ? "比例尺已變更，請重新偵測顆粒。" : null);
};
byId("photoThreshold").oninput = () => {
  byId("photoThresholdRange").value = byId("photoThreshold").value;
  const hadActive = Boolean(photoThresholdRes || photoDetection || photoPending);
  invalidatePhotoResults(hadActive ? "閾值已變更，舊預覽與偵測結果已清除。" : null);
};
byId("photoThresholdRange").oninput = () => {
  byId("photoThreshold").value = byId("photoThresholdRange").value;
  const hadActive = Boolean(photoThresholdRes || photoDetection || photoPending);
  invalidatePhotoResults(hadActive ? "閾值已變更，舊預覽與偵測結果已清除。" : null);
};
for (const id of ["photoMinSurface", "photoMaxAxis", "photoMinRoundness", "photoQuick"]) {
  byId(id).oninput = () => invalidatePhotoDetection(photoDetection || photoPending ? "偵測參數已變更，舊偵測結果已清除。" : null);
  byId(id).onchange = () => invalidatePhotoDetection(photoDetection || photoPending ? "偵測參數已變更，舊偵測結果已清除。" : null);
}
byId("photoPreviewBtn").onclick = runPhotoThreshold;
byId("photoDetectBtn").onclick = runPhotoDetect;
byId("photoExportCsv").onclick = exportPhotoCsv;
byId("photoSendToPsd").onclick = sendPhotoToPsd;

const photoCanvas = byId("photoCanvas");
photoCanvas.onwheel = event => {
  if (!photoState) return;
  event.preventDefault();
  zoomPhoto(event.deltaY < 0 ? photoZoom * 1.15 : photoZoom / 1.15);
};
photoCanvas.onpointerdown = event => {
  if (!photoState || event.button !== 0) return;
  const rect = photoCanvas.getBoundingClientRect();
  const cx = event.clientX - rect.left;
  const cy = event.clientY - rect.top;
  const view = photoViewParams(rect.width, rect.height);
  const imgPt = canvasToImageCoord(cx, cy, view);
  const clamped = {
    x: Math.max(0, Math.min(photoState.width, imgPt.x)),
    y: Math.max(0, Math.min(photoState.height, imgPt.y)),
  };
  if (photoTool === "pan") {
    photoDrag = {id: event.pointerId, x: event.clientX, y: event.clientY, panX: photoPanX, panY: photoPanY};
    photoCanvas.setPointerCapture?.(event.pointerId);
  } else if (photoTool === "ref") {
    if (!photoRefDraft) {
      photoRefDraft = clamped;
      reportPhoto("請點擊參考物另一端點完成參考線。", false);
      drawPhotoCanvas();
    } else {
      photoTool = "pan";
      setPhotoRefLine(photoRefDraft, clamped);
      reportPhoto("", false);
    }
  } else if (photoTool === "roi") {
    photoRoiDraft.push([clamped.x, clamped.y]);
    syncPhotoUi();
    drawPhotoCanvas();
  } else if (photoTool === "erase" && photoDetection) {
    const screenRadius = byId("photoEraseRadius").valueAsNumber || 20;
    erasePhotoClustersAt(clamped, screenRadius / imgPt.scale);
  }
};
photoCanvas.onpointermove = event => {
  if (!photoState) return;
  const rect = photoCanvas.getBoundingClientRect();
  const cx = event.clientX - rect.left;
  const cy = event.clientY - rect.top;
  const view = photoViewParams(rect.width, rect.height);
  const imgPt = canvasToImageCoord(cx, cy, view);
  photoCursorImg = {
    x: Math.max(0, Math.min(photoState.width, imgPt.x)),
    y: Math.max(0, Math.min(photoState.height, imgPt.y)),
  };
  byId("photoCursorInfo").textContent = `原圖像素座標 (${Math.round(photoCursorImg.x)}, ${Math.round(photoCursorImg.y)})`;
  if (photoDrag && event.pointerId === photoDrag.id) {
    photoPanX = photoDrag.panX + (event.clientX - photoDrag.x);
    photoPanY = photoDrag.panY + (event.clientY - photoDrag.y);
    drawPhotoCanvas();
  } else if (photoTool === "ref" || photoTool === "roi" || photoTool === "erase") {
    drawPhotoCanvas();
  }
};
photoCanvas.onpointerup = photoCanvas.onpointercancel = event => {
  if (photoDrag && event.pointerId === photoDrag.id) photoDrag = null;
};
photoCanvas.ondblclick = () => {
  if (photoTool === "roi" && photoRoiDraft.length >= 3) {
    photoTool = "pan";
    setPhotoRoi(photoRoiDraft);
  }
};
photoCanvas.onkeydown = event => {
  if (!photoState) return;
  if (event.key === "Escape") {
    photoTool = "pan";
    photoRefDraft = null;
    photoRoiDraft = [];
    syncPhotoUi();
    drawPhotoCanvas();
  } else if (event.key === "Enter" && photoTool === "roi" && photoRoiDraft.length >= 3) {
    event.preventDefault();
    photoTool = "pan";
    setPhotoRoi(photoRoiDraft);
  } else if (event.key === "Backspace" && photoTool === "roi" && photoRoiDraft.length > 0) {
    event.preventDefault();
    photoRoiDraft.pop();
    syncPhotoUi();
    drawPhotoCanvas();
  }
};
syncPhotoUi();
