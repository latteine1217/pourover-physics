const byId = id => document.getElementById(id);
const rows = byId("pours");
const statusText = byId("status");
const temp = byId("temperature");
const points = byId("points");
let baseline;
let current;
let pending;

function addRow(values) {
  const row = rows.insertRow();
  row.insertCell();
  const fields = ["開始時間", "水量", "持續時間"];
  for (const index of [0, 2, 1]) {
    const input = document.createElement("input");
    input.type = "number";
    input.required = true;
    input.step = "any";
    input.min = index === 0 ? 0 : 1;
    input.max = index === 1 ? 500 : 180;
    input.value = values[index];
    input.setAttribute("aria-label", fields[index]);
    row.insertCell().append(input);
  }
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "×";
  remove.setAttribute("aria-label", "刪除這段注水");
  remove.onclick = () => {
    row.remove();
    edited();
  };
  row.insertCell().append(remove);
}

function recipe() {
  const pours = Array.from(rows.rows, row => {
    const [start, duration, amount] = row.querySelectorAll("input");
    return [start.valueAsNumber, amount.valueAsNumber, duration.valueAsNumber];
  });
  return {temperature: temp.valueAsNumber, pours};
}

function updateTotal() {
  const {pours} = recipe();
  const total = pours.reduce((sum, row) => sum + row[1], 0);
  byId("total").textContent = Number.isFinite(total) ? `總量 ${+total.toFixed(2)} mL` : "請填入水量";
  byId("add").disabled = pours.length >= 10;
  Array.from(rows.rows).forEach((row, index) => {
    row.cells[0].textContent = index + 1;
    row.querySelector("button").disabled = pours.length === 1;
  });
}

function edited() {
  pending?.abort();
  updateTotal();
  statusText.textContent = "設定已變更，保留上次結果。";
}

function addPour() {
  if (!byId("recipe").reportValidity()) return;
  const {pours} = recipe();
  const total = pours.reduce((sum, row) => sum + row[1], 0);
  const [start, , duration] = pours.at(-1);
  const end = start + duration;
  // 整秒、整毫升的預設值保留小數輸入的餘裕，避免超過上限。
  const remaining = Math.floor(180 - end);
  const amount = Math.min(50, Math.floor(500 - total));
  if (remaining < 1 || amount < 1) {
    statusText.textContent = "新增一段至少需要 1 秒與 1 mL，請先調整既有段落。";
    return;
  }
  const length = Math.min(8, remaining);
  const pause = Math.min(10, remaining - length);
  const next = Math.max(end, Math.min(180 - length, +(end + pause).toFixed(6)));
  addRow([next, Math.min(amount, 20 * length), length]);
  edited();
}

function reset() {
  pending?.abort();
  if (!baseline) {
    load();
    return;
  }
  rows.replaceChildren();
  temp.value = baseline.temperature;
  baseline.pours.forEach(addRow);
  updateTotal();
  points.checked = true;
  show(baseline);
}

async function load() {
  const request = new AbortController();
  pending?.abort();
  pending = request;
  const custom = Boolean(baseline);
  statusText.textContent = custom ? "正在模擬…" : "載入影片基準中…";
  try {
    const options = {signal: request.signal};
    if (custom) {
      options.method = "POST";
      options.headers = {"Content-Type": "application/json"};
      options.body = JSON.stringify(recipe());
    }
    const response = await fetch(custom ? "/simulate" : "/baseline", options);
    const data = await response.json();
    if (request.signal.aborted) return;
    if (!response.ok) {
      statusText.textContent = data.error;
      return;
    }
    if (custom) {
      show(data);
    } else {
      baseline = data;
      byId("inputs").disabled = false;
      reset();
    }
  } catch {
    if (!request.signal.aborted) statusText.textContent = "連線失敗，請確認本機服務後重試。";
  }
}

function show(data) {
  current = data;
  const measured = data.measured;
  byId("results").hidden = false;
  byId("mode").textContent = measured ? "影片基準 · 模型重播" : "自訂情境 · 模型結果";
  byId("overlay").hidden = !measured;
  statusText.textContent = measured ? "使用完整逐秒注水曲線" : "已套用分段注水與水溫";
  const metrics = [
    ["停流", "stop", "s", 1], ["杯量", "volume", "mL", 2],
    ["杯溫", "cup_temp", "°C", 1], ["TDS", "tds", "g/L", 2], ["萃取率", "ey", "%", 2],
  ];
  const cards = metrics.map(([title, key, unit, digits]) => {
    const card = document.createElement("div");
    card.className = "metric";
    card.textContent = `${title} · ${unit}`;
    const value = document.createElement("strong");
    value.textContent = data[key]?.toFixed(digits) ?? "—";
    card.append(value);
    if (measured && key !== "ey") {
      const observed = document.createElement("small");
      observed.textContent = `實測 ${measured[key].toFixed(digits)}`;
      card.append(observed);
    }
    return card;
  });
  byId("metrics").replaceChildren(...cards);
  const timing = measured ? `杯量與萃取率取 ${data.volume_time} s，杯溫取 ${data.temp_time} s。` : "讀值取自 180 s。";
  let note = "無有效杯量，無法判定停流、杯溫與 TDS。";
  if (data.valid_cup) {
    note = data.tds === null
      ? "仍在出液，未達停流。出口仍有溶質暫存，暫不顯示杯中 TDS。"
      : `模擬 TDS 以出口累積溶質除以模擬杯量 ${data.volume.toFixed(2)} mL 估算。`;
  }
  byId("readings").textContent = timing + " " + note;
  byId("calibration").textContent = measured
    ? `校準 TDS ${data.calibrated_tds.toFixed(2)} g/L，分母為實測杯量 ${measured.volume.toFixed(1)} mL。`
    : "";
  byId("notes").textContent = measured
    ? "虛線為注水起點。圓點為有效量測，壺溫僅顯示通過篩選的讀值。曲線延伸至 180 秒。"
    : "虛線為注水起點。以液位趨穩判定停流。";
  draw();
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
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  ctx.scale(ratio, ratio);
  const {curve, measured, starts} = current;
  const left = 35, right = width - 16, top = 12, bottom = height - 46;
  const observed = points.checked ? keys.flatMap(key => measured?.[key] ?? []) : [];
  const max = Math.max(...keys.flatMap(key => curve[key]), ...observed);
  const step = Math.max(10, Math.ceil(max / 50) * 10);
  const x = t => left + t / 180 * (right - left);
  const y = value => bottom - value / (step * 5) * (bottom - top);
  ctx.font = "12px system-ui";
  ctx.fillStyle = "#735f50";
  ctx.textAlign = "right";
  ctx.strokeStyle = "#e9dfd2";
  for (let i = 0; i <= 5; i++) {
    const level = y(i * step);
    ctx.fillText(i * step, left - 8, level + 4);
    ctx.beginPath();
    ctx.moveTo(left, level);
    ctx.lineTo(right, level);
    ctx.stroke();
  }
  ctx.textAlign = "center";
  for (let t = 0; t <= 180; t += 30) ctx.fillText(t, x(t), bottom + 18);
  ctx.fillText("Time (s)", (left + right) / 2, bottom + 38);
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = "#b5a08d";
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
      ctx.arc(x(times[index]), y(value), key === "server" ? 4 : 2.2, 0, 2 * Math.PI);
      ctx.fill();
    });
  }
}

byId("recipe").onsubmit = event => {
  event.preventDefault();
  load();
};
byId("inputs").oninput = edited;
byId("reset").onclick = reset;
byId("add").onclick = addPour;
points.onchange = draw;
new ResizeObserver(draw).observe(byId("volume"));
load();
