"""量測評估與校準共用的固定設定。

What: 集中量測 σ、solver preset、prior 與既有 stage 搜尋設定。
Why: 評估、繪圖與 identifiability 不應為讀取設定而匯入 optimizer。
"""

from .params import EXTRACTION_FIT_SPEC
from .measured_io import READING_TIME_SIGMA_S

# ─────────────────────────────────────────────────────────────────────────────
#  量測不確定度、solver preset 與 loss 常數
# ─────────────────────────────────────────────────────────────────────────────
# What: 各觀測量的 1σ 量測不確定度；χ² 的唯一權重來源。
# Why:  舊 loss 是 `1.0·V_RMSE + 0.8·q_RMSE + 0.5·|Δt| + 0.35·|ΔT| + 0.6·|ΔTDS|`，
#       五項單位互不相同（mL / mL·s⁻¹ / s / °C / g·L⁻¹），權重只能靠「量級看起來
#       差不多」設定。以量測 σ 正規化後審計（AUD-4）顯示 drain / temp / TDS 三項
#       實際只佔 χ² 的 0%，等於這三個觀測根本沒有進入擬合。
#       改用 σ 正規化後每一項都是無因次，相對權重由**量測精度**決定，不再是調參。
#
# σ 的來源（2026-09-24 推導，見 docs/audit_2026-09-24.md）：
#   v_out_ml    3.0  = 量筒整數讀值 (±0.5) ⊕ 刻度精度 (±2–5)（讀值本身的 σ_V）
#   reading_time_s 1.0 = 讀取時刻的 1σ（F9，Class B，定義見
#                      `measured_io.READING_TIME_SIGMA_S`）。F9 前它被併在 σ_V 的
#                      「讀數時刻偏移」裡、當成與流率無關的常數；實際上時刻誤差造成的
#                      體積誤差 ∝ 當下出流率，因此 F9 起顯式傳播成逐點 σ：
#                        σ_V,i = sqrt(σ_V² + (q_obs,i · σ_t)²)
#                      （`preprocess.volume_sigma_ml`；q_obs 取自量測中央差分，與參數無關）。
#                      這是量測誤差的正確傳播，**不是調參**；它讓高出流段的 χ² 權重下降，
#                      χ² 因此下降是誤差模型的改變，不代表模型改善。
#                      注意：σ_V = 3.0 沿用舊值未扣除原本併入的時刻項，低出流段 σ 略偏保守。
#   stop_time_s 2.5  = 目視判定「最後一滴」的人為散布（5 s 取樣間隔的一半量級）
#   cup_temp_C  0.5  = 探針精度 (±0.2) ⊕ 插入位置/時刻造成的散布
#   tds_gl      0.72 = Brix 讀值 ±0.02 °Bx ⊕ 轉換係數 0.85 的區間 [0.79, 0.89]
#                      （係數主導：11.56 g/L × (0.89−0.79)/2/0.85 ≈ 0.68）
#   retention_ml 3.0 = poured − drained 的差值誤差（兩個秤 / 量筒讀值相減）
#
# **`retention_ml` 自 F6b（2026-09-24）起不再進 loss，只用於診斷。**
# Why：實測四個 case 的 `retained_mass_g` 欄在每一列都精確等於
#      `poured_weight_g − drained_volume_ml`（max |差| = 2e-14，浮點往返等級）。
#      `poured` 在 drawdown 段幾乎是常數，因此保水殘差就是 V_out 殘差的**線性
#      重排**（差一個負號），不是第二條獨立觀測。把它一起丟進 χ² 有兩個後果：
#        1. 同一條殘差被計兩次 → 等效於把 σ_V 砍到 3.0/√2 ≈ 2.12 mL，
#           χ² 的權重結構因此不再由量測精度決定，而是由「同一個量寫了幾欄」決定。
#        2. `n_obs` 把保水列當成新觀測 → dof 虛增 → reduced χ² 被系統性低估。
#      F6 §4.3 四個 case 的 retention RMSE 與 V_RMSE 一致到 0.4% 以內，
#      就是這個代數關係的指紋。
#      保水要成為真正的獨立觀測，需要濾杯下方的獨立秤重（dripper 淨重時序）。
#      σ 值保留在表上：診斷圖（`viz.plot_retention_comparison`）仍用它畫 ±1σ 帶。
#   server_temp_series_C 1.0（F11）= 影片 LCD 上行（分享壺溫）逐格讀值的 1σ。
#                      V1 盲測（`V1_REPORT.md` §3）：無旗標格的讀值差 ≤ 0.1 °C，但約 6% 的格
#                      有 ≥ 1 °C 誤差；再加上壺內液溫的空間不均（探頭定點 vs 瞬混節點，
#                      影片中注後 1 s 內出現 ±2–3 °C 的跳動）→ 取 1.0 °C。
#                      **有鬼影旗標的上行格一律排除**（不是放大 σ）：盲測中鬼影造成的誤差
#                      是位數混淆（個位 1|7、十位 3|4），量級 1–6 °C、非高斯重尾，無法用
#                      σ = 2 °C 的常態分布描述；排除只少 2–4 點/案（stride 5 s 格點上）。
#   outflow_temp_series_C 1.5（F11）= LCD 下行（出水口）讀值 1σ。比上行寬：探頭在出水口的
#                      滴流/水柱中，讀值同時受水柱是否連續包覆探頭影響（V1：下行 4/24 盲測
#                      差 0.4–1.0 °C，且紀錄表對照 RMS 0.8 °C 已含 −2 s 時間錯位）。
#                      是否進 χ² 由 `OUTFLOW_TEMP_SERIES_IN_CHI2` 決定（見該常數的 Why）。
MEASUREMENT_SIGMA: dict[str, float] = {
    "v_out_ml": 3.0,
    "reading_time_s": READING_TIME_SIGMA_S,   # F9：V_out σ 的時刻誤差傳播（見上方 Why）
    "stop_time_s": 2.5,
    "cup_temp_C": 0.5,
    "tds_gl": 0.72,
    "retention_ml": 3.0,   # 診斷用（±1σ 帶）；不進 χ²，見上方 Why
    "server_temp_series_C": 1.0,    # F11：分享壺溫時序（影片 LCD 上行）
    "outflow_temp_series_C": 1.5,   # F11：出水口溫時序（影片 LCD 下行）
}

# ── 影片版觀測抽樣（F10，2026-09-27）──────────────────────────────────────────
# What: 影片版 profile 為 1 s 格點；χ² 的 V_out 觀測只取每 `VIDEO_FIT_STRIDE_S` 秒一列
#       （Class B），完整 1 s 序列保留於診斷與作圖。
# Why:  (a) χ² 把各列殘差當獨立觀測。液位偵測誤差在 3–5 s 內相關（同一片泡沫、反光、
#           熱電偶線跨數格；V2 的突波剔除窗為 ±5 格），1 s 取樣會把同一個誤差重複計 3–5 次，
#           等效把 σ 除以 √3–√5、dof 灌水。
#       (b) 紀錄表是 5 s 取樣；同頻率抽樣讓 DW / lag-1 / reduced χ² 與紀錄表擬合、
#           benchmark gate 在同一個尺度上可比（DW 對取樣間隔敏感）。
VIDEO_FIT_STRIDE_S = 5.0

# ── 殘差白噪音檢定的對象（F12a，2026-09-27）───────────────────────────────────
# What: `residual_diagnostics` 吃**標準化殘差** r_i/σ_i（σ_i = 進 χ² 的逐點 σ），不是 mL 殘差。
#       另附報只取 σ_i ≤ `WHITENESS_SUBSET_SIGMA_MAX_ML` 的子序列（附報，不 gate）。
# Why:  χ² 假設 r_i/σ_i ~ i.i.d. N(0,1)，白噪音檢定必須檢定同一個量；mL 殘差讓 σ = 15 mL 的
#       外插點（悶蒸、第二注 low_extrap）以 15 倍權重主導自相關，等於用另一套權重檢定同一
#       個模型（R12 Q2 E6）。反面代價：標準化後 σ = 15 段的結構在 gate 上幾乎隱形——而第二注
#       起點的串聯潤濕缺口（R12 Q1）正落在這段，所以另報「只取 σ-class ≤ 6 mL」的 lag1/DW。
#       門檻 7.5 mL：σ 等級 4 / 6 / 15 mL 經讀取時刻傳播後（σ_t = 0.1 s、q ≤ 12 mL/s）
#       最大為 √(6² + 1.2²) = 6.1 mL，7.5 位於 6.1 與 15 之間，只切掉 15 mL 等級。
WHITENESS_SUBSET_SIGMA_MAX_ML = 7.5

# ── 出水口熱電偶「斷流」時刻（F12a 診斷，不進 χ²）─────────────────────────────
# What: 最後一注之後，下行讀值首次比前 `THERMO_BREAK_WINDOW_S` 秒中位數低 ≥ `THERMO_BREAK_DROP_C`
#       的格；往回找最後一個仍在中位數 −1 °C 以內的平台格 j，時刻取 (t_j + t_{j+1})/2。
# Why:  R12 Q3 以它當獨立的停流判據。F12a 影格複核：三支影片的這個時刻都與「濾杯被移離壺口」
#       同步（≤ 1 s，見 `<VID>_annotations.json`），所以它量到的是「使用者判定可以移開濾杯」
#       的時刻，不是液柱自行斷流。只作診斷並與移開時刻並列回報。
THERMO_BREAK_WINDOW_S = 5.0
THERMO_BREAK_DROP_C = 5.0
# summary / benchmark 共用的白噪音附報欄（F12a）。
WHITENESS_REPORT_KEYS: tuple[str, ...] = (
    "residual_diagnostics_basis",
    "residual_lag1_lowsigma", "durbin_watson_lowsigma", "n_resid_lowsigma",
    "residual_lag1_unweighted", "durbin_watson_unweighted",
)

# ── 影片熱時序進 χ² 的觀測窗（F11，2026-09-27）────────────────────────────────
# 所有遮罩只由**量測**決定（液位可見、量測 V_out、量測出流率、LCD 旗標），與參數無關，
# 否則 χ² 會隨參數跳點、optimizer 看到的是不連續函數。取樣與 V_out 同一個 stride 格點。
#
# `SERVER_SERIES_MIN_V_ML`：分享壺溫時序只取 `V_out_obs ≥` 此值的時刻（在探頭浸沒條件之外）。
#   What: 模型的 server 節點把容器等效熱容 `vessel_equivalent_ml` 從第一滴起就**全額、瞬時**
#         耦合到液體上；此門檻以下該假設被量測否定，時序點不進 χ²（仍畫在診斷圖上）。
#   Why:  與模型無關的量測能量平衡（只用影片 V_out、出水口溫、壺溫）反推壺的有效熱容
#         C_eff = V·(T_in − T_s)/(T_s − T_amb)：kinu29 4:12 與 kinu28 4:20 在 V < 100 mL 時
#         C_eff ≈ 18–30 mL，V ≥ 150 mL 後才收斂到 42–46 mL（≈ 常數 42.4）。亦即前段液體
#         只接觸壺底、壺壁尚未參與吸熱，瞬混 + 全額熱容的節點會系統性低估壺溫 5–9 °C
#         （canonical t ≈ 28–65 s）。把這段放進 χ² 會讓 U / λ_server 去補償一個熱容結構
#         誤差（AGENTS.md §3.3、§6 明文禁止「用熱容吸收」）。F11 不為此加機制；
#         目標狀態見下方 TODO。門檻取 150 mL = C_eff 首次落回 42.4 ± 10% 的液量
#         （兩案一致），是量測推得的適用域邊界（Class B），不是 fit 參數。
# F12a（2026-09-27）已檢驗並**否定**「只有潤濕壁與液體耦合」這個候選：以三支影片自洽量得的
#       壺幾何（直筒內徑 7.0 ± 0.15 cm）做零參數的濕潤面積分率 f_wet(V)，乾壁停在室溫、被潤濕時
#       以室溫焓併入（能量精確守恆），量測 C_eff 在 V = 30–100 mL 為 22–37 mL，幾何只給 7–13 mL
#       （正規化到終液位的非物理上界也只有 13–22 mL），V ≥ 125 mL 量測已平在 ≈ 42–45 mL、幾何仍線性
#       上升。套進 server 節點後 V < 150 mL 段偏差由 −3.8 / −0.8 °C 變 +10.8 / +14.1 °C（kinu29 /
#       kinu28），V ≥ 150 mL 段 +4.8 / +4.9 °C，U 掃到上界 550 仍 +3.2 / +4.2 °C（scratchpad F12a
#       `wetcouple*.json`）。亦即乾壁在前段就已大幅參與吸熱（最可能是濾杯下方半封閉頂空的蒸汽
#       冷凝），這條路徑的速率需要一個新的傳熱係數，不是零參數幾何能給的。門檻因此保留。
# TODO: 目標狀態 = 以頂空蒸汽冷凝加熱乾壁的物理閉合（傳熱係數需有獨立量測或可引用估計）取代此門檻，
#       之後改收全部浸沒後時刻。
SERVER_SERIES_MIN_V_ML = 150.0
# `OUTFLOW_PROBE_WETTING_S = 10.0`：出水口探頭在第一次出流後需數秒潤濕，悶蒸首 10 s 的
#   下行讀值是由室溫爬升的暫態（三支影片 t = 5–10 s 讀值 42–62 °C，模型 76–80 °C）。
# `OUTFLOW_SERIES_MIN_Q_MLPS = 0.5`：出水口讀值只有在**連續出流**包覆探頭時才代表流出液溫；
#   量測出流率（V_out_obs 的 ±2 s 中央差分）低於 0.5 mL/s 時為間歇滴流，探頭部分在空氣中。
OUTFLOW_PROBE_WETTING_S = 10.0
OUTFLOW_SERIES_MIN_Q_MLPS = 0.5
# `SERVER_ENERGY_CLOSURE_TOL_ML = 16.0`：分享壺探頭是否讀到「瞬混均溫」的逐案 QC。
#   What: 在時序納入點上，以**量測**能量平衡反推壺的有效熱容
#           C_eff,i = (Σ_{t≤t_i} ΔV_obs·(T_out,obs − T_amb) − V_obs,i·θ_i) / θ_i，θ_i = T_srv,obs − T_amb
#         （不含任何模型參數；壺散熱忽略，會讓 C_eff 偏高 ≤ 4 mL）。若中位數與容器常數
#         `MEASURED_VESSEL_EQUIV_ML` 相差超過此容差，判定探頭讀的不是 lumped server 節點代表的
#         瞬混均溫（壺內分層 / 探頭貼底讀到冷層），該案**整條**分享壺溫時序不進 χ²、退回單點
#         杯溫（量測在停流、壺內混合後讀取），並加旗標 `server_probe_not_mixed_mean`。
#   Why:  單一節點無法表達分層；分層殘差若進 χ²，λ_server / U 會被推到非物理值去吸收它
#         （kinu27 4:12 實測：納入時 2D 擬合給 λ_server = 3.1e-3 /s、U = 526，前者為物理估計
#         1–5e-4 的 6–30 倍，後者貼上界）。AGENTS.md §3.3：不得為補償探頭位置加機制。
#         容差 = 2σ_C：σ_C 由 σ_Ts = 1 °C 與出水口讀值系統誤差 1.5 °C 在 V ≈ 200 mL 傳播得
#         ≈ 8 mL，與 kinu29 / kinu28 在 V ≥ 150 mL 各點的實測散布（±8 mL）一致。
SERVER_ENERGY_CLOSURE_TOL_ML = 16.0
# `OUTFLOW_TEMP_SERIES_IN_CHI2 = False`：出水口溫時序**只當診斷**（F11 兩版本比較後的裁決）。
#   比較（水力固定、(U, λ_server) 2D 擬合；server 時序同一窗）：
#     (a) 只用 server 時序：U = 250（kinu29 4:12）/ 242（kinu28 4:20），兩案一致；
#     (b) 再加 outflow（σ 1.5 °C、q_obs ≥ 0.5 mL/s、無旗標、t ≥ 10 s）：U = 255 / **468**。
#   增益是真的（U 的 ±30% Δχ² span 7.4 → 22.4、7.2 → 40.7），但出水口殘差有兩案同型的結構：
#   第二注起點模型偏熱 +3…+5 °C（床內悶蒸期冷卻的舊液先被推出，單一瞬混漿體節點表達不了），
#   中後段偏冷 −2…−3 °C。這個結構把 kinu28 的 U 推高 93%、kinu29 幾乎不動——U 變成
#   「出水口殘差形狀」的函數，不再是兩案一致的界面熱導。kinu27 4:12 的下行探頭在悶蒸與
#   第二注讀 42–75 °C（其餘兩案 75–84 °C），擺位本身不可靠。改為樣本外檢查：以 server
#   時序擬出的 U 預測出水口溫，RMSE 記在 `thermal_video_outflow_*`。
OUTFLOW_TEMP_SERIES_IN_CHI2 = False

# ── Solver preset（具名，全專案共用）──────────────────────────────────────────
# What: fitting / benchmark / identifiability / __main__ 只准引用這兩組 preset。
#       兩組的**誤差控制相同**（rtol 1e-7 / atol 1e-9 / max_step 0.5，F6e 起），
#       唯一差別是觀測層的輸出網格密度 `n_eval`（720 vs 1800）。
# Why（F6c，2026-09-24）：舊 coarse 的 rtol 3e-5 / max_step 1.0 讓 RK45 的
#       **自適應步長選擇**成為目標函數的一部分，χ² 表面因此帶 ±20–30 的噪音，
#       量級與 multi-start 的 basin 間距（75）同級。實測證據（canonical
#       kinu29 4:11、F6b 發佈參數、tau_lag 0.5 s）：
#
#         k 倍率      0.99     0.995    1.00     1.005    1.01     |二階差分|max
#         舊 coarse   388.45   365.46   357.43   368.08   364.68   18.7
#         本 preset   378.23   377.60   376.09   377.29   378.36   2.7
#         fine        377.87   377.39   375.90   377.29   378.38   2.9
#
#       更直接的判別是 `tau_tort`（顆粒內曲折度）掃描：它對水力**沒有任何
#       物理回饋**，因此 χ² 的 volume 項必須是常數。舊 coarse 下該項在
#       τ_tort ∈ {5, 6.5, 8, 10} 上跳了 39.4（343.8 → 382.0 → 343.9），
#       本 preset 只有 0.73。這證明跳動來自誤差控制把萃取狀態的步長選擇
#       耦合進水力解，不是物理。
#
#       代價：每次 evaluate 0.49 s → 0.90 s（fine 1.04 s）。這個代價是必要的：
#       **所有 stage 的搜尋與接受判定都走 coarse**，而 stage 的門檻是
#       Δχ² ≤ −1.0——在噪音 ±20 的表面上，「調參」與「擲骰子」無法區分。
#       F6/F6b 的 stage 7 誤拒、bounded Powell 回傳高於起點、
#       `hydraulic_converged=False`（stage1/2 差 > 0.05）都是這個表面的症狀。
#       範圍界定：`profile_ci` 與 `identifiability` 本來就走 fine，它們的
#       Δχ² 交點與 span 分級**不曾**受此噪音污染；受污染的是它們所環繞的
#       那個 fit 解本身。
#
#       歷史（F6c）：rtol 1e-6 把噪音從 ±20 降到 ±3–6，但沒有消除。
#       在 F6c 以本 preset 擬合出的 canonical 解上，k ±1% 掃描出現 −6 的凹陷
#       （二階差分 8.3），而 rtol 1e-8 參考解顯示真實表面沿 k 單調（0.34）：
#       optimizer 停在噪音凹陷上。rtol 1e-7 / atol 1e-9 在新舊兩點都平滑
#       （0.47 / 0.40，~1.3 s/eval）。目標狀態：兩組 preset 改 rtol 1e-7 /
#       atol 1e-9 並重擬四 case（只改 preset 不重擬 = 發佈 artifact 不可重現）；
#       （F6e 已升級 preset 並移除 `tests/test_chi2_smoothness.py` 的 expectedFailure；重擬待下一輪。）
#       F6d 補充：上表「本 preset 0.73」與 F6c 的 0.99 都是在惰性 ξ_pref 仍演化時
#       量的——它的暫態等於一個隱形的步長上限。F6d 讓惰性狀態停止演化後，
#       canonical 的 volume-vs-τ_tort span 在 rtol 1e-6 為 13.17、rtol 1e-7 為 0.97；
#       同一點上 U 171.9 → 194 讓 1e-6 的 χ² +12.8，而 rtol 1e-8 參考值只差 −0.31。
#       rtol 1e-6 的殘留噪音比 F6c 估的 ±3–6 大，升級 1e-7 的理由因此更強。
#
#       `n_eval` 維持 720：AUD-6 實測 720 → 1800 只改變觀測層插值 0.03 mL，
#       而 fine 之所以保留 1800，是為了讓發佈的 final / CI 數字不受插值影響。
# F6e（2026-09-24，主控者裁決）：兩組 preset 升級為 rtol 1e-7 / atol 1e-9。
#       發佈的四 case 參數值是在 rtol 1e-6 的表面上擬出的（殘留噪音 ±7–13），
#       本次**未重擬**，只以新容差重新評估並改寫 summary 的指標欄
#       （summary 記 `fit_solver_rtol=1e-6`、`solver_rtol_eval=1e-7`）。
#       目標狀態：下一輪 multi-start 以本 preset 重擬四 case。
# F13-C（2026-09-28）：rtol 1e-7 下殘留的 0.07–0.17 路徑噪音來自單段積分跨過注水率斷點，
#       不是容差不足；`core._solve_piecewise` 分段積分後噪音 ~1e-8，rtol 1e-7 的 χ² 截斷誤差
#       4e-5（單段需 rtol 1e-10 才達到）。preset 不變。
SOLVER_COARSE: dict = {"n_eval": 720, "rtol": 1e-7, "atol": 1e-9, "max_step": 0.5}
SOLVER_FINE: dict = {"n_eval": 1800, "rtol": 1e-7, "atol": 1e-9, "max_step": 0.5}

# ── prior 中心與區間 ─────────────────────────────────────────────────────────
# U_liquid_dripper：濕濾紙 + 陶瓷串聯的自然對流/接觸熱導（F2 §4）。
U_LIQUID_DRIPPER_PRIOR_W_M2K = 194.0
U_LIQUID_DRIPPER_PRIOR_SIGMA_DEX = 0.20      # ≈ 因子 1.6，涵蓋 [120, 550] 的大部分
U_LIQUID_DRIPPER_BOUNDS_W_M2K = (120.0, 550.0)
# What: `U_liquid_dripper_W_m2K` 自 F6d 起**凍結**在 prior 中心，不再是 fit 自由度。
# Why:  AGENTS.md §6「CI 兩端皆 None → 在 ±2× 內不可辨識，應凍結」。F6c 實測
#       canonical（唯一有杯溫的 case）的 profile CI 為 None / None，thermal
#       identifiability ±20% / ±40% 的 Δχ² 只有 2.86 / 4.83（weak，且落在 rtol 1e-6
#       的殘留噪音 ±3–6 內）。F6c stage 5/6 的 Δχ² −11.8 幾乎全來自 λ_server 由 0
#       打開（server 散熱開/關），不是 U 被資料識別。只有一個終點杯溫觀測時，
#       U 與 λ_server 共用同一個自由度；凍結 U、只擬 λ_server 才與資訊量一致。
#       prior 項仍保留在 χ² 裡：凍結在中心上恆為 0，作用同 `k_beta` 的 tripwire。
#       要重新開放 U 需要杯溫**時序**（F6b §9-6），不是更寬的 bounds。
# F11（2026-09-27）：影片 case 有分享壺溫時序後，U 在時序 loss 下為 hard → 對這些 case
#       解凍（`THERMAL_SERIES_FIT_PARAMS`）；本常數只剩兩個角色：stage 5 的起點，與
#       只有單點杯溫的 case（kinu29 4:11）的凍結值。
U_LIQUID_DRIPPER_FIXED_W_M2K = U_LIQUID_DRIPPER_PRIOR_W_M2K

# tau_lag：濾杯出口 → 壺內液面的暫存體積時間常數。
# 決策（A 段要求二擇一）：**加弱 log-space prior 並與 stage 1/2 聯合擬合**，
# 不改為幾何固定。理由：
#   (a) 幾何固定需要「濾杯頸 + 濾紙尖端滯留體積」的獨立量測，目前沒有；
#       用圓錐幾何硬推等於再造一個沒有觀測支持的常數。
#   (b) AUD-3-3 顯示 tau 幾乎只由 stop time 識別，而 σ_stop = 2.5 s 之後該項
#       在 χ² 中很弱 → 無約束的 tau 會漂到邊界（舊版正是漂到 2.0 s 的網格上界）。
#   (c) 0.3 dex ≈ 因子 2 的 prior 把 tau 綁在 0.5–2 s 的物理量級內，同時仍允許
#       停流時間把它推開——這是「弱先驗 + 資料主導」而不是固定值。
TAU_LAG_PRIOR_S = 1.0
TAU_LAG_PRIOR_SIGMA_DEX = 0.30
TAU_LAG_BOUNDS_S = (0.2, 6.0)

# ── F6b（2026-09-24）自由度重配：tau_lag 退出 fit，降為 Class B 固定值 ─────────
# What: `tau_lag` 不再是 live 參數，一律固定為 `TAU_LAG_FIXED_S`。
# Why:  F6 §6.1 的 identifiability 判定 `tau_lag_s` 為 **weak**
#       （local span 1.32、wide span 3.06，皆 < 1σ_corrected = 12.85），
#       而四個 case 中有兩個把它推到下界 0.2 s。「資料分辨不出 + 撞界」的組合
#       只有一種讀法：它在吸收別的誤差（F6 §8-1）。
#       固定值 0.5 s 的依據是**幾何**而非擬合：V60 出口至量筒液面的滴落與
#       壺底鋪展時間，對 ~1.5 mm 孔口與 ~10 cm 落差是 O(0.1–1 s)。
#       它是 Class B（可由量測計算後固定），不是 Class C（可標定 closure）。
#       **同時移除 χ² 中的 tau_lag prior 項**：prior 描述的是「自由參數的外部
#       資訊」；對一個凍結值加 prior 只是往 χ² 加一個常數，而且中心 1.0 s 與
#       凍結值 0.5 s 不同，那個常數（+1.01）還會懲罰我們自己選定的物理錨點。
TAU_LAG_FIXED_S = 0.5

# tau_wet_s：F2b 的潤濕狀態 w 的建立時間常數（Class C）。
# Why 仍進 fit：F13-B profile（2026-09-28）顯示 kinu27 / kinu28 兩側可辨識，canonical 只有上側可辨識。
#     識別資訊來自 V_out 曲線，以第三注之後的注水期與排水段為主，悶蒸窗幾乎不約束；
#     不是 F2b 原寫的 `retained_mass_g` 時序（該項自 F6b 起已不在 χ² 內）。
#     三案值差一個數量級，與「悶蒸潤濕時間」的名義不符，屬結構問題（experiment log F13-B）。
# bounds：下界 10 s 無獨立物理依據，但放寬只換到 canonical Δχ² 0.44，且拉力來自第二注重啟窗
#     （已知結構缺陷，F13 診斷），故不放寬。起點 25 s 取自 F2b 的參考點。
TAU_WET_BOUNDS_S = (10.0, 60.0)
TAU_WET_INIT_S = 25.0

# ── sat_rel_perm_exp：Corey 相對滲透率指數（F6b 起進 fit）────────────────────
# What: `kr = smoothstep(S_e)^n` 的指數 n，stage 1/2 的 live 參數之一。
# Why 它必須進 fit：F6 §6.1 判定它為 **hard**（local span 17.84、wide span 62.36，
#     後者已超過 hard 門檻 49.34）——資料能以 95% 信心分辨它——**但它被凍結在
#     3.0**，同時兩個資料分不出來的參數（`k_beta`、`tau_lag`）卻在被擬合。
#     這是自由度與資訊量的直接錯配（F6 §8-1），F6b 予以對調。
# bounds [1.5, 6.0]：Corey/Brooks-Corey 指數的物理區間。下界 1.5 而非 1.0 是因為
#     n → 1 代表 kr 與飽和度線性，失去非飽和導水的衰減語意（且 `params.py` 的
#     `kr` 實作本身對 n 取 max(n, 1.0) 硬底，掃到 1.0 以下不會有任何響應）。
#     上界 6.0 涵蓋文獻對細顆粒床的上限。
# prior 中心 3.0、σ 0.20 dex：3.0 是 Corey 對均勻球堆的經典值，也是本專案先前的
#     凍結值；0.20 dex ≈ 因子 1.6，足以讓資料把它推到 [1.9, 4.7] 而不必付 1σ，
#     同時擋住漂到 bounds 端點。
SAT_REL_PERM_EXP_BOUNDS = (1.5, 6.0)
SAT_REL_PERM_EXP_INIT = 3.0
SAT_REL_PERM_EXP_PRIOR = 3.0
SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX = 0.20

# ── 水力參數搜尋區間 ─────────────────────────────────────────────────────────
# What: stage 1/2 的 log-space bounds。**bounds 是搜尋範圍，不再同時是 penalty**。
# Why:  舊版 `phys_penalty` 的區間與 optimizer bounds 完全相同，因此該 penalty
#       恆為 0（AUD-6）——它是一段永遠不執行的程式碼，卻讓人以為 loss 裡有
#       物理約束。移除 penalty、保留 bounds，並把真正的軟約束交給 PSD prior。
#       k 上界放寬到 1e-9：F2 的驅動頭結構變更使 k 需上調 ~4.5×（~3.6e-10），
#       F2b 若引入 `tau_wet_s` 還可能再移動一個量級。
K_BOUNDS_M2 = (2.0e-11, 1.0e-9)
K_BETA_BOUNDS = (5.0e2, 6.0e3)
LAMBDA_SERVER_BOUNDS = (1.0e-5, 1.0e-2)

# ── 熱端自由度（stage 5；F11 依觀測類型分流）─────────────────────────────────
# 只有單點杯溫（紀錄表 case，如 kinu29 4:11）：F6d 配置不變，只擬 λ_server。
THERMAL_SINGLE_POINT_FIT_PARAMS: tuple[str, ...] = ("lambda_server_ambient",)
# 有分享壺溫時序（影片 case）：U 解凍；λ_server 凍結在物理估計；λ_cool / λ_dripper_ambient 仍凍結。
# Why（F11 thermal identifiability，時序 loss、水力 / 萃取固定）：
#   1. 在 F10 參數點的 ±15/±30% conditional slice（canonical）：U wide span 7.39 → hard、
#      λ_server 1.90 → medium、λ_cool 0.48 / λ_dripper_ambient 0.35 → weak（kinu28 同分級）。
#   2. 但 (U, λ_server) 2D 聯擬後，canonical 的 λ_server conditional CI 為 **None / None**
#      （±2× 內不可辨識，AGENTS.md §6 → 應凍結），U 的 CI 為 [220, 432]。
#   3. 嚴格 profile（每點重擬另一參數）揭露兩者是一條 ridge：U↑ 與 λ_server↓ 互換
#      （出水口較冷 ⇔ 壺散熱較少），λ_server 在 [5e-5, 8e-4] 內 profile Δχ² ≤ 1.2（兩案）。
#      壺溫時序在 t ≥ 90 s 的資訊只撐得起一個熱端自由度——與 F6d 單點杯溫同一結論，
#      差別在於時序讓「保留哪一個」有了依據：conditional slice 下 U 可辨識、λ_server 不可。
#   → U 進 fit（log，prior 194 / 0.20 dex，bounds [120, 550]）；λ_server 凍結為
#     `LAMBDA_SERVER_SERIES_FIXED_PER_S`（見其 Why）。
THERMAL_SERIES_FIT_PARAMS: tuple[str, ...] = ("U_liquid_dripper_W_m2K",)
# `LAMBDA_SERVER_SERIES_FIXED_PER_S = 3.7e-4`：影片 case 的分享壺散熱係數（凍結值，Class D 物理估計）。
#   What: 250 mL 液體 + 42.4 mL 容器當量（C ≈ 1.22 kJ/K）的 HARIO SCI 500 mL 壺、上方壓著濾杯。
#   Why:  由熱阻估算：濕壁外側自然對流 ~8 + 輻射 ~7 W/(m²K) × 濕壁 0.012 m² ≈ 0.19 W/K；
#         液面蒸發與未濕壁面凝結（影片可見起霧）在濾杯半封閉下 ≈ 0.15–0.3 W/K
#         → λ ≈ 0.35–0.5 W/K ÷ 1.22 kJ/K ≈ 2.9–4.1e-4 /s。取 3.7e-4 = 專案既有的 Newton 冷卻估算
#         （`params.lambda_cool`：熱咖啡 ~1.5 °C/min、ΔT 68 K），落在上式區間中段。
#         三案擬合值不能當依據：F10 的 λ_server 5.0e-4 / 1.5e-3 / 1.0e-3 差 3 倍，是它在吸收
#         U 與（kinu27）壺內分層；本值位於 canonical profile 的平谷內（Δχ² ≤ 0.2），
#         kinu28 的 profile 代價 ≈ +1.0。
LAMBDA_SERVER_SERIES_FIXED_PER_S = 3.7e-4
THERMAL_FIT_BOUNDS: dict[str, tuple[float, float]] = {
    "U_liquid_dripper_W_m2K": U_LIQUID_DRIPPER_BOUNDS_W_M2K,
    "lambda_server_ambient": LAMBDA_SERVER_BOUNDS,
}
# seed 網格：λ_server 沿用 F6 的六點（單點 case 因此逐位元重現舊行為）；
# U 取 bounds 內 log 均勻的四點（含 prior 中心 194）。
THERMAL_FIT_SEEDS: dict[str, tuple[float, ...]] = {
    "lambda_server_ambient": (1.0e-5, 2.0e-4, 5.0e-4, 1.0e-3, 2.0e-3, 4.0e-3),
    "U_liquid_dripper_W_m2K": (130.0, 194.0, 300.0, 450.0),
}

# ── 合法性 gate ──────────────────────────────────────────────────────────────
# 熱模型溫度 clip 若在 > 1% 的輸出點作用，該參數組的解已不是原方程的解。
CLIP_ACTIVE_FRACTION_MAX = 0.01
CLIP_PENALTY_CHI2 = 1.0e4

# stage 接受條件：Δχ² ≤ −1.0（1σ 等級的實質改善），取代舊的三種尺度 guard
# （+0.15 mL / +0.20 mL / +0.5 pt）與零餘裕的嚴格 `<`。
STAGE_ACCEPT_DELTA_CHI2 = -1.0

# 水力 stage（1/2）的 least_squares 設定（見 `fit_k_kbeta_from_flow_profile._hyd_lsq`）。
# HYD_LSQ_DIFF_STEP_DEX：前向差分的絕對步長 [dex]。下限由 χ² 路徑噪音決定（~1e-8，
#   步長 1e-3 dex 造成的 Δχ² 在 canonical 為 1e-3–1e-1 量級，訊噪比 > 1e4）；
#   上限由曲率決定（CI 寬度 0.01–0.3 dex，截斷誤差 ∝ 步長）。
# 容差：ftol 1e-6 對 cost ~ 2–120 等於 Δχ² ~ 1e-6–1e-4，遠小於 stage 接受門檻 1.0。
HYD_LSQ_DIFF_STEP_DEX = 1e-3
HYD_LSQ_FTOL = 1e-6
HYD_LSQ_XTOL = 1e-6
HYD_LSQ_GTOL = 1e-8
HYD_LSQ_MAX_NFEV = 100


# stage 7（萃取）啟動前的水力自洽條件：模型末端 V_out 與量測差 ≤ 5%。
# Why: V_out 本身的誤差不得由萃取參數吸收（AGENTS.md §6）。
STAGE7_V_OUT_TOLERANCE = 0.05

# ── stage 7 可擬參數表（F3 介面）─────────────────────────────────────────────
# What: `(參數名, 變換, 下界, 上界)`；stage 7 完全由這張表驅動。
# Why:  萃取端正由 F3 重寫，可擬參數名稱尚未定案。把 stage 7 做成表驅動後，
#       F3 落地時只需改這一行，不必再動 optimizer 流程。
#       `max_EY` 已**移出** fit：它是 roast-driven prior（AGENTS.md §4.D），
#       舊流程讓它一路撞上 0.35 / 0.40 clip，實際上是在用 roast 參數吸收
#       萃取 closure 的結構誤差。
#       變換目前只支援 "log10"（正定參數）與 "linear"。
#       F3（2026-09-24）落地：萃取閉合重寫後唯一的 live 參數是 `tau_tort`
#       （顆粒內有效曲折度）。規格由 `params.EXTRACTION_FIT_SPEC` 單一來源提供，
#       其中另含 prior 中心與 σ[dex]（見該常數的 Why）。
EXTRACTION_FIT_PARAMS: list[tuple[str, str, float, float]] = [
    (name, transform, lo, hi) for name, transform, lo, hi, *_ in EXTRACTION_FIT_SPEC
]
# {參數名: (prior 中心, prior σ [dex])}——`EXTRACTION_FIT_SPEC` 的第 5/6 欄。
# What: 萃取 closure 參數的 log-space prior，直接進 χ²。
# Why:  spec 宣告 prior 中心與 σ 的用意就是讓 χ² 有一個物理錨點
#       （例如 `tau_tort` 的文獻曲折度 2–10 → 中心 5、σ 0.35 dex）。
#       若只讀 bounds 不讀 prior，stage 7 就會在整個 [1, 100] 上自由漂移，
#       等於把「刻意放寬到不合理區以便觀察失敗」的上界當成可用範圍。
EXTRACTION_FIT_PRIORS: dict[str, tuple[float, float]] = {
    spec[0]: (float(spec[4]), float(spec[5]))
    for spec in EXTRACTION_FIT_SPEC
    if len(spec) >= 6 and spec[1] == "log10" and float(spec[5]) > 0.0
}

# 預設 live 參數個數，用於 reduced χ² 的 dof。
# F6b 自由度重配後的 live 集合：
#   stage 1/2  k, sat_rel_perm_exp, tau_wet_s
#   stage 5    lambda_server_ambient（F6d：U_liquid_dripper 凍結，見 U_LIQUID_DRIPPER_FIXED_W_M2K）
#   stage 7    EXTRACTION_FIT_PARAMS（目前 tau_tort）
# `k_beta`（凍結為 PSD prior）、`tau_lag`（凍結為 TAU_LAG_FIXED_S）與
# `U_liquid_dripper_W_m2K`（凍結為 prior 中心）**不計入**：
# 凍結參數不消耗自由度，繼續把它們算進 dof 會系統性低估 reduced χ²。
DEFAULT_LIVE_PARAM_COUNT = 4 + len(EXTRACTION_FIT_PARAMS)
