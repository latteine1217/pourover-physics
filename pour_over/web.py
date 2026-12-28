"""單杯 V60 本機介面。基準重播與自訂情境共用校準狀態。"""

import json
import logging
import tempfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore

import numpy as np

from .calibrated_state import (
    CANONICAL_FLOW_CSV_NAME, canonical_case_dir, load_calibrated_state, summary_path_for,
)
from .core import simulate_brew
from .evaluation import evaluate_case, prepare_measured_case
from .fit_config import SOLVER_FINE
from .measured_io import MEASURED_PAPER_HOLDUP_ML, MEASURED_VESSEL_EQUIV_ML, STOP_TOL_ML
from .observation import (
    OBSERVED_STOP_THRESHOLD_MLPS, apply_outflow_lag, mixed_cup_temperature_C,
    model_level_stop_time, observed_stop_time_from_layer,
)
from .params import PourProtocol
from .web_photo import MAX_PHOTO_BODY, run_photo_detect, run_photo_threshold
from .web_psd import (
    BASELINE_PSD_SOURCE, MAX_PSD_BODY, analyze_psd_csv_file, analyze_psd_csv_text,
    build_params_from_psd_csv, validate_psd_csv_text,
)

HOST = "127.0.0.1"
PORT = 8765
HORIZON = 180
MAX_BODY = 4096
# 移開濾杯與注水結束的比較容差（s）：段落結束時間為 start + duration 的浮點和，
# 例如 0.1 + 1.1 = 1.2000000000000002，不加容差會把「同時」誤判為早於注水結束。
# 前端 app.js 的 REMOVE_TOL_S 須與此一致。
REMOVE_TOL_S = 1e-9
POST_LIMITS = {
    "/simulate": MAX_BODY,
    "/psd": MAX_PSD_BODY,
    "/simulate-psd": MAX_PSD_BODY,
    "/photo/threshold": MAX_PHOTO_BODY,
    "/photo/detect": MAX_PHOTO_BODY,
}
PHOTO_ROUTES = frozenset({"/photo/threshold", "/photo/detect"})
ASSETS = {
    "/": ("app.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}


def _template(protocol):
    """只在編輯器合併連續注水，重播保留逐秒變化。"""
    points = protocol.cumulative_profile
    starts = protocol.pour_start_times()
    pours = []
    for start, end in zip(starts, [*starts[1:], protocol.last_pour_end()]):
        segment = [(t, v) for t, v in points if start <= t <= end]
        # 與 pour_start_times 共用 0.5 mL 門檻，只將微小秤重漂移併入水量。
        finish = max(t for (_, prev), (t, v) in zip(segment, segment[1:]) if v - prev >= 0.5)
        pours.append([start, round(segment[-1][1] - segment[0][1], 2), finish - start])
    return pours


def _metrics(sim, layer, volume_time, temp_time, stop, *, valid_cup=True):
    t = sim["t"]
    volume = float(np.interp(volume_time, t, layer["v_cup_ml"]))
    cup_temp = None
    tds = None
    if valid_cup:
        cup_temp = mixed_cup_temperature_C({**layer, "t": t}, 0, t_read_s=temp_time)
        # 出口溶質未經延遲，仍在出液時不能用它估算杯中濃度。
        if stop is not None:
            mass = float(np.interp(volume_time, t, sim["M_extracted_g"]))
            tds = mass / (volume * 1e-3)
    # 滯水與正式評估一致，包含出口暫存及濾紙潤濕。
    retained = sim["retained_ml"] + layer["v_hold_ml"] + MEASURED_PAPER_HOLDUP_ML * np.clip(sim["w_wet"], 0, 1)
    return {
        "stop": stop, "volume": volume, "volume_time": volume_time, "temp_time": temp_time,
        "valid_cup": valid_cup, "cup_temp": cup_temp, "tds": tds,
        "ey": float(np.interp(volume_time, t, sim["EY_pct"])),
        "curve": {
            "time": t.tolist(), "inlet": sim["v_in_ml"].tolist(),
            "outlet": layer["v_cup_ml"].tolist(), "retention": retained.tolist(),
            "slurry": sim["T_C"].tolist(), "server": layer["T_server_C"].tolist(),
        },
    }


def _baseline(state, case):
    if case["profile_source"] != "video" or state.summary["profile_source"] != "video":
        raise ValueError("需要 Kinu 29 4:12 影片量測與校準資料")
    fit = evaluate_case(
        case, state.params, state.tau_lag_s, solver=SOLVER_FINE,
        vessel_equivalent_ml=MEASURED_VESSEL_EQUIV_ML, k_beta_prior_psd=state.k_beta_prior_psd,
        n_fit_params=state.n_fit_params,
    )
    mask = case["fit_mask_full"]
    protocol = case["protocol"]
    result = _metrics(fit["sim"], fit["obs_layer"], case["t_final_obs_s"],
                      case["final_temp_read_time_s"], fit["stop_model_s"])
    result.update(
        starts=protocol.pour_start_times(), pours=_template(protocol),
        temperature=state.params.T_brew - 273.15, calibrated_tds=fit["final_tds_gl_pred"],
        measured={
            "stop": case["stop_flow_time_s"], "volume": case["v_out_final_obs_ml"],
            "cup_temp": case["final_cup_temp_C"], "tds": case["final_tds_gl"],
            "time": case["t_obs_full"][mask].tolist(),
            "inlet": case["v_in_obs_full"][mask].tolist(),
            "outlet": case["v_out_obs_full"][mask].tolist(),
            "retention": case["retained_obs_full"][mask].tolist(),
            "thermal_time": case["server_series_t"].tolist(),
            "server": case["server_series_obs_C"].tolist(),
        },
    )
    return result


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _validate(data):
    """回傳 (注水協定, 移開濾杯時間)；`remove_at` 缺省或 null 代表不移開。"""
    if not isinstance(data, dict) or not {"temperature", "pours"} <= data.keys() <= {
            "temperature", "pours", "remove_at"}:
        raise ValueError("請提供水溫與注水段落")
    if not _number(data["temperature"], 60, 100):
        raise ValueError("水溫須為 60–100 °C")
    pours = data["pours"]
    if not isinstance(pours, list) or not 1 <= len(pours) <= 10:
        raise ValueError("請設定 1–10 段注水")
    end = 0
    for row in pours:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("每段須包含開始時間、水量與持續時間")
        start, volume, duration = row
        if not (_number(start, 0, HORIZON) and _number(duration, 1, HORIZON)
                and _number(volume, 1, 500)):
            raise ValueError("請確認每段的開始時間、持續時間與水量")
        if start < end or start + duration > HORIZON:
            raise ValueError("請依時間順序安排注水，避免重疊並於 180 秒內結束")
        if volume / duration > 20:
            raise ValueError("每秒注水量上限為 20 mL")
        end = start + duration
    if sum(row[1] for row in pours) > 500:
        raise ValueError("總注水量上限為 500 mL")
    remove_at = data.get("remove_at")
    if remove_at is not None:
        if not _number(remove_at, 1, HORIZON):
            raise ValueError("移開濾杯時間須為 1–180 秒")
        # 移開後倒入的水不會經過粉床，接受它只會讓結果失去意義。
        if remove_at < end - REMOVE_TOL_S:
            raise ValueError("移開濾杯時間不得早於最後一段注水結束")
    return PourProtocol(pours=pours), remove_at


def _simulate_custom_params(state, case, protocol, params, remove_at=None):
    # 移開濾杯即終止模擬：之後濾杯不在杯上，不外插移開後的狀態。
    end = HORIZON if remove_at is None else remove_at
    sim = simulate_brew(params, protocol, t_end=end, **SOLVER_FINE)
    layer = apply_outflow_lag(
        sim, state.tau_lag_s, ambient_temp_C=case["ambient_temp_C"],
        vessel_equivalent_ml=MEASURED_VESSEL_EQUIV_ML,
        lambda_server_ambient=params.lambda_server_ambient,
    )
    # 液位算子會以窗口末端為終值，仍在出液時可能提前判定停流。
    # 先用現有出流門檻檢查截斷，再以影片液位規則報告時間。
    stop = None
    t = sim["t"]
    q_cup = layer["q_cup_mlps"]
    valid_cup = bool(layer["v_cup_ml"][-1] > STOP_TOL_ML and q_cup.max() > OBSERVED_STOP_THRESHOLD_MLPS)
    if (valid_cup and q_cup[-1] <= OBSERVED_STOP_THRESHOLD_MLPS
            and observed_stop_time_from_layer(layer, t, protocol) < end):
        # 1 s 液位格點不得超出模擬終點，否則端點外插的平台會混入終值窗。
        grid = np.arange(int(end) + 1)
        crossing = model_level_stop_time(layer, t, grid, np.ones_like(grid, dtype=bool),
                                         protocol.last_pour_end())
        if crossing < end:
            stop = crossing
    result = _metrics(sim, layer, end, end, stop, valid_cup=valid_cup)
    left_in_dripper = None
    if remove_at is not None:
        # 杯中溶質依體積對應：杯量 v_cup 等於床層在較早時刻的累積出液 v_out，
        # 取該時刻的累積溶出質量。Why：出口暫存（lag τ）中的溶液隨濾杯移走，
        # 直接取 M_extracted_g(remove_at) 會把暫存中的溶質算進杯裡；杯量已定案，
        # 所以即使移開時仍在出液也能報告 TDS。
        mass = float(np.interp(result["volume"], sim["v_out_ml"], sim["M_extracted_g"]))
        result["ey"] = mass * 100 / params.dose_g
        result["tds"] = mass / (result["volume"] * 1e-3) if valid_cup else None
        left_in_dripper = result["curve"]["retention"][-1]
    return dict(result, starts=protocol.pour_start_times(), remove_at=remove_at,
                left_in_dripper=left_in_dripper)


def _custom(state, case, data):
    protocol, remove_at = _validate(data)
    params = replace(state.params, T_brew=data["temperature"] + 273.15)
    return _simulate_custom_params(state, case, protocol, params, remove_at)


def _analyze_psd_request(data):
    allowed = {"csv", "filename", "min_surface"}
    if not isinstance(data, dict) or "csv" not in data or not set(data.keys()) <= allowed:
        raise ValueError("請提供原始顆粒 CSV 內容")
    return analyze_psd_csv_text(
        data["csv"],
        filename=data.get("filename"),
        min_surface=data.get("min_surface"),
    )


def _custom_psd(state, case, data):
    required = {"temperature", "pours", "csv"}
    allowed = {"temperature", "pours", "csv", "min_surface", "remove_at"}
    if not isinstance(data, dict) or not required <= set(data.keys()) <= allowed:
        raise ValueError("請提供水溫、注水段落與原始顆粒 CSV")
    protocol, remove_at = _validate({key: data[key] for key in ("temperature", "pours", "remove_at")
                                     if key in data})
    clean_csv = validate_psd_csv_text(data["csv"])
    min_surface = data.get("min_surface")
    with tempfile.TemporaryDirectory(prefix="v60_sim_psd_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        raw_path = tmp_path / "PSD_export_data.csv"
        bins_path = tmp_path / "psd_bins.csv"
        raw_path.write_text(clean_csv, encoding="utf-8")
        params, psd_payload = build_params_from_psd_csv(
            state.params, raw_path, bins_path,
            temperature_C=data["temperature"],
            min_surface=min_surface,
        )
        result = _simulate_custom_params(state, case, protocol, params, remove_at)
    # 同一水溫、注水與讀值時間（180 s 或移開濾杯時）下以基準粒徑重算對照值，避免與逐秒重播差異混淆。
    base_params = replace(state.params, T_brew=data["temperature"] + 273.15)
    base_result = _simulate_custom_params(state, case, protocol, base_params, remove_at)
    baseline_comparison = {
        "stop": base_result["stop"],
        "volume": base_result["volume"],
        "volume_time": base_result["volume_time"],
        "temp_time": base_result["temp_time"],
        "valid_cup": base_result["valid_cup"],
        "cup_temp": base_result["cup_temp"],
        "tds": base_result["tds"],
        "ey": base_result["ey"],
    }
    return dict(result, psd=psd_payload, baseline_comparison=baseline_comparison)


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def _send(self, status, body, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._send(status, _json({"error": message}))

    def _local(self):
        host = f"{HOST}:{self.server.server_port}"
        origins = self.headers.get_all("Origin", [])
        if self.headers.get_all("Host") != [host] or origins not in ([], [f"http://{host}"]):
            self._error(403, "僅接受本機連線")
            return False
        return True

    def do_GET(self):
        if not self._local():
            return
        if self.path == "/baseline":
            self._send(200, self.server.baseline)
        elif self.path == "/psd":
            self._send(200, self.server.baseline_psd)
        elif self.path in self.server.assets:
            self._send(200, *self.server.assets[self.path])
        else:
            self._error(404, "找不到資源")

    def do_POST(self):
        if not self._local():
            return
        max_body = POST_LIMITS.get(self.path)
        if max_body is None:
            return self._error(404, "找不到資源")
        if self.headers.get_content_type() != "application/json":
            return self._error(415, "請使用 JSON")
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or self.headers.get_all("Transfer-Encoding")
                or not lengths[0].isascii() or not lengths[0].isdecimal()):
            return self._error(400, "請確認請求長度")
        if len(lengths[0]) > 10 or int(lengths[0]) > max_body:
            return self._error(413, "請求過大")
        try:
            data = json.loads(self.rfile.read(int(lengths[0])).decode())
            # 照片分析採獨立併發名額，避免重度影像計算阻塞沖煮模擬。
            slots = self.server.photo_slots if self.path in PHOTO_ROUTES else self.server.slots
            # 完整讀取請求後才判斷過載，讓客戶端能收到 HTTP 回應。
            if not slots.acquire(blocking=False):
                msg = "照片分析忙碌中，請稍後再試" if self.path in PHOTO_ROUTES else "模擬忙碌中，請稍後再試"
                return self._error(503, msg)
            try:
                if self.path == "/simulate":
                    payload = _custom(self.server.state, self.server.case, data)
                elif self.path == "/psd":
                    payload = _analyze_psd_request(data)
                elif self.path == "/simulate-psd":
                    payload = _custom_psd(self.server.state, self.server.case, data)
                elif self.path == "/photo/threshold":
                    payload = run_photo_threshold(data)
                else:
                    payload = run_photo_detect(data)
                result = _json(payload)
            finally:
                slots.release()
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            return self._error(400, "JSON 格式錯誤")
        except ValueError as exc:
            return self._error(400, str(exc))
        except (RuntimeError, ArithmeticError):
            logging.exception("模擬失敗")
            return self._error(422, "無法完成模擬，請調整注水設定")
        self._send(200, result)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.slots = BoundedSemaphore(4)
        self.photo_slots = BoundedSemaphore(2)


def make_server(port=PORT):
    case_dir = canonical_case_dir()
    path = case_dir / CANONICAL_FLOW_CSV_NAME
    state = load_calibrated_state(path, summary_path_for(path))
    case = prepare_measured_case(path, preprocess=True)
    baseline = _json(_baseline(state, case))
    baseline_psd = _json(analyze_psd_csv_file(
        case_dir / "PSD_export_data.csv", source=BASELINE_PSD_SOURCE, is_baseline=True,
    ))
    directory = Path(__file__).with_name("web_assets")
    assets = {url: ((directory / name).read_bytes(), mime) for url, (name, mime) in ASSETS.items()}
    server = LocalServer((HOST, port), Handler)
    server.state, server.case, server.baseline, server.assets = state, case, baseline, assets
    server.baseline_psd = baseline_psd
    return server


if __name__ == "__main__":
    with make_server() as server:
        print(f"V60  http://{HOST}:{PORT}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
