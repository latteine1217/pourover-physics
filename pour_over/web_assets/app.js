const byId = id => document.getElementById(id);
const temp = byId("temperature");
const slider = byId("slider");
const points = byId("points");
const cursor = byId("cursor");
const track = byId("timeline");
const selectors = byId("pours");
const fields = ["start", "amount", "duration"];
const horizon = 180;
const percent = seconds => `${100 * seconds / horizon}%`;
let baseline;
let current;
let pours = [];
let selected = 0;
let timer;
let pending;
let revision = 0;
let drag;

function validate({temperature, pours}) {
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
}

function boundedStart(pours, index, value) {
  const previous = pours[index - 1];
  const low = previous ? previous[0] + previous[2] : 0;
  const high = (pours[index + 1]?.[0] ?? horizon) - pours[index][2];
  return Math.max(low, Math.min(high, value));
}

function nearest(times, time) {
  let index = 0;
  while (index < times.length - 1 && times[index + 1] <= time) index++;
  if (index < times.length - 1 && time - times[index] > times[index + 1] - time) index++;
  return index;
}

function recipe() {
  return {temperature: temp.valueAsNumber, pours};
}

function report(message, error = true) {
  const status = byId("status");
  status.textContent = message;
  status.classList.toggle("error", error);
}

function cancelRequest() {
  revision++;
  clearTimeout(timer);
  timer = null;
  pending?.abort();
  pending = null;
}

function cancel() {
  cancelRequest();
  drag = null;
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

function makeButtons() {
  selectors.replaceChildren();
  track.replaceChildren();
  pours.forEach((_, index) => {
    for (const group of [selectors, track]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = index + 1;
      button.onclick = () => select(index);
      if (group === track) {
        button.onpointerdown = event => startDrag(event, index);
      } else {
        button.append(document.createElement("span"));
      }
      group.append(button);
    }
  });
}

function renderEditor() {
  const error = validate(recipe());
  const total = pours.reduce((sum, row) => sum + row[1], 0);
  const [, amount, duration] = pours[selected];
  byId("total").textContent = Number.isFinite(total) ? `總量 ${+total.toFixed(2)} mL` : "請填入水量";
  byId("selection").textContent = `第 ${selected + 1} 段`;
  byId("rate").textContent = amount > 0 && duration > 0 ? `平均 ${(amount / duration).toFixed(2)} mL/s` : "—";
  byId("remove").disabled = pours.length === 1;
  byId("add").disabled = Boolean(error) || pours.length === 10;
  byId("simulate").disabled = Boolean(error);
  for (const id of ["temperature", ...fields]) {
    const invalid = error?.field === id && (id === "temperature" || error.index === selected);
    byId(id).setAttribute("aria-invalid", invalid);
  }
  pours.forEach(([begin, volume, length], index) => {
    const button = selectors.children[index];
    const bar = track.children[index];
    button.children[0].textContent = Number.isFinite(volume) ? String(+volume.toFixed(2)) : "—";
    const description = [begin, length, volume].every(Number.isFinite)
      ? `第 ${index + 1} 段，${begin} s 開始，持續 ${length} s，${volume} mL`
      : `第 ${index + 1} 段，請補齊注水設定`;
    for (const item of [button, bar]) {
      item.setAttribute("aria-pressed", index === selected);
      item.setAttribute("aria-label", description);
      item.title = description;
    }
    button.classList.toggle("invalid", error?.index === index);
    bar.hidden = !(begin >= 0 && begin < horizon && length > 0);
    if (!bar.hidden) {
      bar.style.left = percent(begin);
      bar.style.width = percent(Math.min(length, horizon - begin));
    }
  });
  return error;
}

function prepare() {
  cancel();
  byId("switch").hidden = true;
  byId("simulate").textContent = "重新模擬";
  const error = renderEditor();
  byId("resultState").textContent = error ? "上次結果 · 輸入錯誤" : "上次結果 · 計算中";
  if (error) report(error.message);
  else report("準備分段等速模擬…", false);
  return !error;
}

function edited() {
  if (prepare()) timer = setTimeout(() => simulate(recipe()), 350);
}

function addPour() {
  if (validate(recipe())) return;
  const [start, , duration] = pours.at(-1);
  const end = start + duration;
  const remaining = Math.floor(horizon - end);
  const available = Math.floor(500 - pours.reduce((sum, row) => sum + row[1], 0));
  if (remaining < 1 || available < 1) {
    report("新增一段至少需要 1 秒與 1 mL，請先調整既有段落。");
    return;
  }
  const length = Math.min(8, remaining);
  const next = Math.min(horizon - length, end + Math.min(10, remaining - length));
  pours.push([next, Math.min(50, available, 20 * length), length]);
  makeButtons();
  select(pours.length - 1);
  edited();
}

function startDrag(event, index) {
  if (event.button !== 0 || !event.isPrimary) return;
  select(index);
  if (event.pointerType !== "mouse" || !matchMedia("(min-width: 841px)").matches || validate(recipe())) return;
  event.currentTarget.setPointerCapture(event.pointerId);
  drag = {id: event.pointerId, x: event.clientX, start: pours[index][0], index};
}

function moveDrag(event) {
  if (event.pointerId !== drag?.id) return;
  const offset = event.clientX - drag.x;
  if (Math.abs(offset) < 3 && !drag.moved) return;
  const seconds = Math.round(offset * horizon / track.getBoundingClientRect().width);
  const start = boundedStart(pours, drag.index, drag.start + seconds);
  if (start === pours[drag.index][0]) return;
  if (!drag.moved) {
    // 拖曳期間只預覽段首，保留原本提示，避免取消時重送失敗的配方。
    drag.resume = Boolean(timer || pending);
    cancelRequest();
    drag.moved = true;
  }
  pours[drag.index][0] = start;
  byId("start").value = start;
  renderEditor();
  readTime(start);
}

function finishDrag(event) {
  if (event.pointerId !== drag?.id) return;
  const {moved, index, start, resume} = drag;
  drag = null;
  if (!moved) return;
  if (event.type !== "pointerup" || pours[index][0] === start) {
    pours[index][0] = start;
    select(index);
    if (!resume) return;
  }
  edited();
}

function reset() {
  cancel();
  if (!baseline) return simulate();
  temp.value = slider.value = baseline.temperature;
  pours = baseline.pours.map(row => [...row]);
  makeButtons();
  select(0);
  points.checked = true;
  cursor.value = 0;
  show(baseline);
}

async function simulate(data) {
  cancel();
  const id = revision;
  const request = new AbortController();
  pending = request;
  const options = {signal: request.signal};
  if (data) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
    report("正在模擬分段等速注水…", false);
  } else {
    report("載入影片基準中…", false);
  }
  try {
    const response = await fetch(data ? "/simulate" : "/baseline", options);
    const result = await response.json();
    if (id !== revision) return;
    if (!response.ok) {
      if (data) byId("resultState").textContent = "上次結果 · 模擬失敗";
      report(result.error);
    } else if (data) {
      show(result);
    } else {
      baseline = result;
      byId("inputs").disabled = false;
      reset();
    }
  } catch {
    if (id === revision) {
      if (data) byId("resultState").textContent = "上次結果 · 連線失敗";
      report("連線失敗，請確認本機服務後重試。");
    }
  } finally {
    if (id === revision) pending = null;
  }
}

function show(data) {
  current = data;
  const {measured, volume_time, temp_time} = data;
  byId("results").hidden = false;
  byId("plots").hidden = false;
  byId("resultState").textContent = "";
  byId("mode").textContent = measured ? "影片基準 · 逐秒重播" : "自訂情境 · 分段等速注水";
  byId("overlay").hidden = !measured;
  byId("switch").hidden = !measured;
  byId("simulate").textContent = measured ? "模擬分段注水" : "重新模擬";
  report(measured ? "重播完整逐秒注水曲線。" : "已套用分段注水與水溫。", false);
  const metrics = [
    ["停流", "stop", "s", 1], ["杯量", "volume", "mL", 2],
    ["杯溫", "cup_temp", "°C", 1], ["TDS", "tds", "g/L", 2], ["萃取率", "ey", "%", 2],
  ];
  const values = metrics.map(([title, key, unit, digits]) => {
    const metric = document.createElement("div");
    metric.className = "metric";
    metric.textContent = `${title} (${unit})`;
    const value = document.createElement("strong");
    value.textContent = data[key]?.toFixed(digits) ?? "—";
    metric.append(value);
    if (measured && key !== "ey") {
      const observed = document.createElement("small");
      observed.textContent = "實測 ";
      const reading = document.createElement("span");
      reading.textContent = measured[key].toFixed(digits);
      observed.append(reading);
      metric.append(observed);
    }
    return metric;
  });
  byId("metrics").replaceChildren(...values);
  const timing = measured
    ? `杯量、TDS 與萃取率取 ${volume_time} s，杯溫取 ${temp_time} s。`
    : `杯量、杯溫、TDS 與萃取率取 ${volume_time} s。`;
  let notice = "";
  if (!data.valid_cup) {
    notice = "杯量或峰值流率不足，無法判定停流、杯溫與 TDS。";
  } else if (data.stop === null) {
    notice = "180 秒內未停流，暫不顯示 TDS。";
  }
  byId("notice").textContent = notice;
  byId("readings").textContent = timing + (data.tds === null ? ""
    : `模擬 TDS 以出口累積溶質除以延遲後的模擬杯量 ${data.volume.toFixed(2)} mL 估算。`);
  byId("calibration").textContent = measured
    ? `校準 TDS ${data.calibrated_tds.toFixed(2)} g/L，分母為實測杯量 ${measured.volume.toFixed(1)} mL。`
    : "有效杯量須大於 2 mL，峰值出流須高於 0.05 mL/s。";
  byId("notes").textContent = measured
    ? "時間帶以分段等速近似注水。虛線標示注水起點，圓點為有效量測，壺溫僅顯示通過篩選的讀值。曲線延伸至 180 秒。"
    : "虛線標示注水起點。以液位趨穩判定停流。";
  draw();
  readTime(cursor.valueAsNumber);
}

function readTime(seconds) {
  if (!current || !Number.isFinite(seconds)) return;
  const {curve} = current;
  const index = nearest(curve.time, seconds);
  const time = curve.time[index];
  cursor.value = Math.round(time);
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
  const ratio = window.devicePixelRatio;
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
  ctx.fillStyle = "#556963";
  ctx.textAlign = "right";
  ctx.strokeStyle = "#e1e8e4";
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
  ctx.strokeStyle = "#bca991";
  for (const start of starts) {
    ctx.beginPath();
    ctx.moveTo(x(start), top);
    ctx.lineTo(x(start), bottom);
    ctx.stroke();
  }
  ctx.setLineDash([]);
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

byId("recipe").onsubmit = event => {
  event.preventDefault();
  if (prepare()) simulate(recipe());
};
temp.oninput = () => {
  slider.value = temp.value;
  edited();
};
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
byId("reset").onclick = reset;
byId("add").onclick = addPour;
byId("remove").onclick = () => {
  pours.splice(selected, 1);
  makeButtons();
  select(Math.min(selected, pours.length - 1));
  edited();
};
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
new ResizeObserver(draw).observe(byId("volume"));
simulate();
