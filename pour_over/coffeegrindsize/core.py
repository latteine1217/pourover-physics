"""源自 coffeegrindsize（c9035edd）的粒子影像分析核心。

MIT License — Copyright (c) 2018 Jonathan Gagné（詳見同目錄 LICENSE 與 NOTICE.md）。
僅將原檔中依賴 pandas DataFrame 的 CSV 讀寫轉為標準 csv 介面；
前處理、門檻化、連通分群、分團、幾何與統計演算法皆與上游 c9035edd 完全一致。
"""

from __future__ import annotations

from collections import deque
import csv
from dataclasses import dataclass
import io
import json
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageFilter
from matplotlib import path


PARTICLE_CSV_FIELDS = (
    "ID",
    "SURFACE",
    "ROUNDNESS",
    "SHORT_AXIS",
    "LONG_AXIS",
    "VOLUME",
    "PIXEL_SCALE",
)
STATS_CSV_FIELDS = (
    "",
    "AVG_DIAM",
    "STD_DIAM",
    "AVG_SURF",
    "STD_SURF",
    "EFF",
    "QUAL",
)


@dataclass
class ThresholdResult:
    image_rgb: np.ndarray
    blue_channel: np.ndarray
    background_median: float
    mask_threshold: tuple[np.ndarray, np.ndarray]
    mask_threshold_edge: Optional[np.ndarray]
    display_image: Image.Image


@dataclass
class Cluster:
    cluster_id: int
    surface: float
    xlist: np.ndarray
    ylist: np.ndarray
    long_axis: float
    roundness: float
    volume: float
    short_axis: float
    xmean: float
    ymean: float
    xstart: int
    ystart: int
    zlist: np.ndarray
    iclust_filtered: np.ndarray
    iclust: np.ndarray
    maxcost_along_path: np.ndarray
    cost: np.ndarray


@dataclass
class AnalysisResult:
    clusters: list[Cluster]
    surfaces: np.ndarray
    long_axes: np.ndarray
    roundnesses: np.ndarray
    short_axes: np.ndarray
    volumes: np.ndarray
    xmeans: np.ndarray
    ymeans: np.ndarray

    @property
    def nclusters(self) -> int:
        return len(self.clusters)


@dataclass
class AnalysisParams:
    threshold: float
    max_cluster_axis: float
    min_surface: float
    min_roundness: float
    reference_threshold: float
    maxcost: float
    quick: bool
    preprocess_mode: str = "none"
    preprocess_strength: float = 1.0
    threshold_mode: str = "global_blue"
    local_background_radius: int = 64
    split_mode: str = "legacy_path"
    component_engine: str = "legacy_quick"
    nsmooth: int = 3


@dataclass
class ParticleData:
    surfaces: np.ndarray
    roundnesses: np.ndarray
    long_axes: np.ndarray
    short_axes: np.ndarray
    volumes: np.ndarray
    pixel_scale: Optional[float] = None
    clusters: Optional[list[Cluster]] = None
    xmeans: Optional[np.ndarray] = None
    ymeans: Optional[np.ndarray] = None
    label: Optional[str] = None

    @property
    def nclusters(self) -> int:
        return int(self.surfaces.size)

    def with_pixel_scale(self, pixel_scale: Optional[float]) -> "ParticleData":
        return ParticleData(
            surfaces=self.surfaces,
            roundnesses=self.roundnesses,
            long_axes=self.long_axes,
            short_axes=self.short_axes,
            volumes=self.volumes,
            pixel_scale=pixel_scale,
            clusters=self.clusters,
            xmeans=self.xmeans,
            ymeans=self.ymeans,
            label=self.label,
        )

    def to_csv_text(self) -> str:
        """輸出與 coffeegrindsize 相同欄位順序的標準 raw particle CSV 文字。"""
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(PARTICLE_CSV_FIELDS)
        scale_val = "" if self.pixel_scale is None else repr(float(self.pixel_scale))
        for idx in range(self.nclusters):
            writer.writerow([
                idx,
                repr(float(self.surfaces[idx])),
                repr(float(self.roundnesses[idx])),
                repr(float(self.short_axes[idx])),
                repr(float(self.long_axes[idx])),
                repr(float(self.volumes[idx])),
                scale_val,
            ])
        return buf.getvalue()

    @classmethod
    def from_analysis_result(
        cls,
        analysis_result: AnalysisResult,
        pixel_scale: Optional[float] = None,
        label: Optional[str] = None,
    ) -> "ParticleData":
        return cls(
            surfaces=analysis_result.surfaces,
            roundnesses=analysis_result.roundnesses,
            long_axes=analysis_result.long_axes,
            short_axes=analysis_result.short_axes,
            volumes=analysis_result.volumes,
            pixel_scale=pixel_scale,
            clusters=analysis_result.clusters,
            xmeans=analysis_result.xmeans,
            ymeans=analysis_result.ymeans,
            label=label,
        )

    @classmethod
    def from_csv_rows(cls, fieldnames: list[str], rows: list[dict[str, str]], label: Optional[str] = None) -> "ParticleData":
        required_columns = ["SURFACE", "ROUNDNESS", "LONG_AXIS", "SHORT_AXIS", "VOLUME", "PIXEL_SCALE"]
        missing_columns = [column for column in required_columns if column not in fieldnames]
        if missing_columns:
            raise ValueError("Missing required columns: " + ", ".join(missing_columns))

        pixel_scale = None
        for row in rows:
            raw_scale = (row.get("PIXEL_SCALE") or "").strip()
            if raw_scale:
                pixel_scale = float(raw_scale)
                break

        return cls(
            surfaces=np.array([float(row["SURFACE"]) for row in rows], dtype=float),
            roundnesses=np.array([float(row["ROUNDNESS"]) for row in rows], dtype=float),
            long_axes=np.array([float(row["LONG_AXIS"]) for row in rows], dtype=float),
            short_axes=np.array([float(row["SHORT_AXIS"]) for row in rows], dtype=float),
            volumes=np.array([float(row["VOLUME"]) for row in rows], dtype=float),
            pixel_scale=pixel_scale,
            clusters=None,
            xmeans=None,
            ymeans=None,
            label=label,
        )


@dataclass
class StatisticsResult:
    diameters_average: float
    diameters_stddev: float
    surfaces_average: float
    surfaces_stddev: float
    eys_average: float
    eys_stddev: float
    effs_average: float
    quality: float


def load_particle_data_csv(csv_path: str | Path, label: Optional[str] = None) -> ParticleData:
    """讀取粒徑 CSV，並在載入時套用一致的欄位驗證。"""
    with Path(csv_path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    return ParticleData.from_csv_rows(fieldnames, rows, label=label)


def build_statistics_csv_text(statistics_result: StatisticsResult) -> str:
    """將統計結果轉成穩定的單列 CSV，與上游格式相容。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(STATS_CSV_FIELDS)
    writer.writerow([
        0,
        repr(float(statistics_result.diameters_average)),
        repr(float(statistics_result.diameters_stddev)),
        repr(float(statistics_result.surfaces_average)),
        repr(float(statistics_result.surfaces_stddev)),
        repr(float(statistics_result.effs_average)),
        repr(float(statistics_result.quality)),
    ])
    return buf.getvalue()


def build_statistics_output_path(data_output_path: str | Path) -> Path:
    """依既有命名規則推導統計 CSV 路徑。"""
    output_path = Path(data_output_path)
    return output_path.with_name(output_path.stem + "_stats.csv")


def save_particle_bundle(
    data_output_path: str | Path,
    particle_data: ParticleData,
    statistics_result: StatisticsResult,
) -> tuple[Path, Path]:
    """輸出粒子資料與對應統計，確保兩個 CSV 由同一份資料模型生成。"""
    data_path = Path(data_output_path)
    stats_path = build_statistics_output_path(data_path)

    data_path.write_text(particle_data.to_csv_text(), encoding="utf-8")
    stats_path.write_text(build_statistics_csv_text(statistics_result), encoding="utf-8")

    return data_path, stats_path


def build_polygon_path(
    polygon_alpha: Optional[np.ndarray],
    polygon_beta: Optional[np.ndarray],
) -> Optional[path.Path]:
    """建立分析多邊形；若未設定則回傳 None。"""
    if polygon_alpha is None or polygon_beta is None:
        return None
    if polygon_alpha.size < 3 or polygon_beta.size < 3:
        return None
    coord_list = [(polygon_alpha[0], polygon_beta[0])]
    for i in range(polygon_alpha.size - 1):
        coord_list.append((polygon_alpha[i + 1], polygon_beta[i + 1]))
    return path.Path(coord_list)


def points_along_polygon(
    x_points: np.ndarray,
    y_points: np.ndarray,
    x_polygon: np.ndarray,
    y_polygon: np.ndarray,
) -> np.ndarray:
    """找出位於多邊形邊界附近的點。"""
    nlines = x_polygon.size - 1
    triggered = np.zeros(x_points.size, dtype=bool)

    for li in range(nlines):
        x1 = x_polygon[li]
        y1 = y_polygon[li]
        x2 = x_polygon[li + 1]
        y2 = y_polygon[li + 1]

        ddline = np.abs((y2 - y1) * x_points - (x2 - x1) * y_points + x2 * y1 - y2 * x1)
        ddline /= np.sqrt((y2 - y1) ** 2 + (x2 - x1) ** 2)

        dd1 = np.sqrt((x1 - x_points) ** 2 + (y1 - y_points) ** 2)
        dd2 = np.sqrt((x2 - x_points) ** 2 + (y2 - y_points) ** 2)
        dd12 = np.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)
        ipath = np.where((ddline <= np.sqrt(2.0) * 1.01) & (dd1 <= dd12) & (dd2 <= dd12))
        triggered[ipath[0]] = True

    ipath_all = np.where(triggered)
    return ipath_all[0]


def threshold_source_image(
    image: Image.Image,
    threshold: float,
    polygon_alpha: Optional[np.ndarray] = None,
    polygon_beta: Optional[np.ndarray] = None,
    preprocess_mode: str = "none",
    preprocess_strength: float = 1.0,
    threshold_mode: str = "global_blue",
    local_background_radius: int = 64,
) -> ThresholdResult:
    """對來源影像做 threshold，並回傳分析需要的中介資料。"""
    image_rgb = np.array(image.convert("RGB"))
    blue_channel = preprocess_blue_channel(
        blue_channel=image_rgb[:, :, 2],
        preprocess_mode=preprocess_mode,
        preprocess_strength=preprocess_strength,
    )

    polygon = build_polygon_path(polygon_alpha, polygon_beta)
    mask_threshold_edge = None

    if polygon is not None:
        image_nx = blue_channel.shape[0]
        image_ny = blue_channel.shape[1]
        image_x = np.tile(np.arange(image_nx), (image_ny, 1)).T
        image_y = np.tile(np.arange(image_ny), (image_nx, 1))
        pts = np.vstack((image_y.flatten(), image_x.flatten())).T
        contained = polygon.contains_points(pts)

        if not np.any(contained):
            raise ValueError("No Image Pixels were Located Inside of the Analysis Region")

        background_median = float(np.median(blue_channel.flatten()[np.where(contained)]))
    else:
        background_median = float(np.median(blue_channel))

    threshold_reference = build_threshold_reference_map(
        blue_channel=blue_channel,
        global_background_median=background_median,
        threshold_mode=threshold_mode,
        local_background_radius=local_background_radius,
    )
    mask_threshold = np.where(blue_channel < threshold_reference * threshold / 100.0)

    if polygon is not None:
        pts = np.vstack((mask_threshold[1], mask_threshold[0])).T
        contained = polygon.contains_points(pts)

        if not np.any(contained):
            raise ValueError("No Thresholded Pixels were Located Inside of the Analysis Region")

        inside_indices = np.where(contained)[0]
        mask_threshold = (
            mask_threshold[0][inside_indices],
            mask_threshold[1][inside_indices],
        )
        mask_threshold_edge = points_along_polygon(
            mask_threshold[1].astype(float),
            mask_threshold[0].astype(float),
            polygon_alpha,
            polygon_beta,
        )

    threshold_display = np.copy(image_rgb)
    threshold_display[:, :, 0][mask_threshold] = 255
    threshold_display[:, :, 1][mask_threshold] = 0
    threshold_display[:, :, 2][mask_threshold] = 0

    return ThresholdResult(
        image_rgb=image_rgb,
        blue_channel=blue_channel,
        background_median=background_median,
        mask_threshold=mask_threshold,
        mask_threshold_edge=mask_threshold_edge,
        display_image=Image.fromarray(threshold_display),
    )


def preprocess_blue_channel(
    blue_channel: np.ndarray,
    preprocess_mode: str,
    preprocess_strength: float,
) -> np.ndarray:
    """在 threshold 前對藍色通道做輕量傳統濾波。"""
    if preprocess_mode == "none":
        return blue_channel.astype(float)

    if preprocess_strength <= 0:
        raise ValueError("Preprocess strength must be positive")

    working_image = Image.fromarray(blue_channel.astype(np.uint8))

    if preprocess_mode == "median":
        median_size = max(3, int(round(preprocess_strength)) * 2 + 1)
        filtered = working_image.filter(ImageFilter.MedianFilter(size=median_size))
        return np.asarray(filtered, dtype=float)

    if preprocess_mode == "gaussian":
        filtered = working_image.filter(ImageFilter.GaussianBlur(radius=float(preprocess_strength)))
        return np.asarray(filtered, dtype=float)

    if preprocess_mode == "median_gaussian":
        median_size = max(3, int(round(preprocess_strength)) * 2 + 1)
        filtered = working_image.filter(ImageFilter.MedianFilter(size=median_size))
        filtered = filtered.filter(ImageFilter.GaussianBlur(radius=float(preprocess_strength)))
        return np.asarray(filtered, dtype=float)

    raise ValueError("Preprocess mode is not recognized.")


def build_threshold_reference_map(
    blue_channel: np.ndarray,
    global_background_median: float,
    threshold_mode: str,
    local_background_radius: int,
) -> np.ndarray:
    """建立 threshold 參考背景圖，支援舊版全域門檻與較穩定的局部模式。"""
    if threshold_mode == "global_blue":
        return np.full(blue_channel.shape, global_background_median, dtype=float)

    if local_background_radius <= 0:
        raise ValueError("Local background radius must be positive")

    blurred_background = np.asarray(
        Image.fromarray(blue_channel.astype(np.uint8)).filter(ImageFilter.BoxBlur(local_background_radius)),
        dtype=float,
    )

    if threshold_mode == "local_blue":
        return np.maximum(blurred_background, 1.0)

    if threshold_mode == "hybrid_blue":
        blended_background = 0.7 * blurred_background + 0.3 * float(global_background_median)
        return np.maximum(blended_background, 1.0)

    raise ValueError("Threshold mode is not recognized.")


def smooth(values: np.ndarray, window_size: int) -> np.ndarray:
    """移動平均平滑。"""
    window = np.ones(int(window_size)) / float(window_size)
    return np.convolve(values, window, "same")


def connected_components_from_points(
    xlist: np.ndarray,
    ylist: np.ndarray,
    connectivity: int = 4,
) -> list[np.ndarray]:
    """將點集依格點連通性拆成 connected components。"""
    if xlist.size != ylist.size:
        raise ValueError("Point coordinate arrays must have the same length.")
    if xlist.size == 0:
        return []
    if connectivity not in (4, 8):
        raise ValueError("Connectivity must be 4 or 8.")

    xcoords = xlist.astype(int)
    ycoords = ylist.astype(int)
    xmin = int(xcoords.min())
    xmax = int(xcoords.max())
    ymin = int(ycoords.min())
    ymax = int(ycoords.max())

    occupancy = np.full((xmax - xmin + 1, ymax - ymin + 1), -1, dtype=int)
    occupancy[xcoords - xmin, ycoords - ymin] = np.arange(xcoords.size)

    if connectivity == 4:
        neighbor_offsets = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    else:
        neighbor_offsets = [
            (-1, 0),
            (1, 0),
            (0, -1),
            (0, 1),
            (-1, -1),
            (-1, 1),
            (1, -1),
            (1, 1),
        ]

    visited = np.zeros(xcoords.size, dtype=bool)
    components: list[np.ndarray] = []

    for start_index in range(xcoords.size):
        if visited[start_index]:
            continue

        queue = deque([start_index])
        visited[start_index] = True
        component_indices: list[int] = []

        while queue:
            index = queue.popleft()
            component_indices.append(index)
            px = xcoords[index] - xmin
            py = ycoords[index] - ymin

            for dx, dy in neighbor_offsets:
                nx = px + dx
                ny = py + dy
                if nx < 0 or ny < 0 or nx >= occupancy.shape[0] or ny >= occupancy.shape[1]:
                    continue
                neighbor_index = occupancy[nx, ny]
                if neighbor_index < 0 or visited[neighbor_index]:
                    continue
                visited[neighbor_index] = True
                queue.append(int(neighbor_index))

        components.append(np.array(component_indices, dtype=int))

    return components


def quick_cluster(
    xlist: np.ndarray,
    ylist: np.ndarray,
    xstart: float,
    ystart: float,
) -> np.ndarray:
    """找出與起點連通的近鄰點。"""
    xcheck = np.array([xstart])
    ycheck = np.array([ystart])

    xlist_decay = np.copy(xlist)
    ylist_decay = np.copy(ylist)
    ilist_decay = np.arange(xlist.size)

    istart = np.where((xlist_decay == xstart) & (ylist_decay == ystart))
    if istart[0].size != 0:
        xlist_decay = np.delete(xlist_decay, istart[0])
        ylist_decay = np.delete(ylist_decay, istart[0])
        ilist_decay = np.delete(ilist_decay, istart[0])

    iout = istart[0]

    for _ in range(xlist.size):
        isel = np.where((np.abs(xlist_decay - xcheck[0]) + np.abs(ylist_decay - ycheck[0])) <= 1.001)

        if isel[0].size == 0:
            if xcheck.size == 1:
                break
            xcheck = np.delete(xcheck, 0)
            ycheck = np.delete(ycheck, 0)
            continue

        iout = np.append(iout, ilist_decay[isel[0]])
        xcheck = np.append(xcheck, xlist_decay[isel[0]])
        ycheck = np.append(ycheck, ylist_decay[isel[0]])

        xcheck = np.delete(xcheck, 0)
        ycheck = np.delete(ycheck, 0)

        if isel[0].size == xlist_decay.size:
            break

        xlist_decay = np.delete(xlist_decay, isel[0])
        ylist_decay = np.delete(ylist_decay, isel[0])
        ilist_decay = np.delete(ilist_decay, isel[0])

    return iout


def quick_cluster_connected_components(
    xlist: np.ndarray,
    ylist: np.ndarray,
    xstart: float,
    ystart: float,
) -> np.ndarray:
    """使用 connected-components 找出與起點連通的近鄰點。"""
    components = connected_components_from_points(xlist, ylist, connectivity=4)
    for component_indices in components:
        if np.any((xlist[component_indices] == xstart) & (ylist[component_indices] == ystart)):
            return component_indices
    return np.array([], dtype=int)


def summarize_clusters(clusters: list[Cluster]) -> AnalysisResult:
    """將 cluster 清單整理成向量化欄位，方便 GUI 與統計使用。"""
    nclusters = len(clusters)
    surfaces = np.full(nclusters, np.nan)
    long_axes = np.full(nclusters, np.nan)
    roundnesses = np.full(nclusters, np.nan)
    short_axes = np.full(nclusters, np.nan)
    volumes = np.full(nclusters, np.nan)
    xmeans = np.full(nclusters, np.nan)
    ymeans = np.full(nclusters, np.nan)

    for i, cluster in enumerate(clusters):
        surfaces[i] = cluster.surface
        long_axes[i] = cluster.long_axis
        roundnesses[i] = cluster.roundness
        short_axes[i] = cluster.short_axis
        volumes[i] = cluster.volume
        xmeans[i] = cluster.xmean
        ymeans[i] = cluster.ymean

    return AnalysisResult(
        clusters=clusters,
        surfaces=surfaces,
        long_axes=long_axes,
        roundnesses=roundnesses,
        short_axes=short_axes,
        volumes=volumes,
        xmeans=xmeans,
        ymeans=ymeans,
    )


def analysis_result_to_particle_data(
    analysis_result: AnalysisResult,
    pixel_scale: Optional[float] = None,
    label: Optional[str] = None,
) -> ParticleData:
    """將分析結果轉為 GUI/CSV 可共享的資料模型。"""
    return ParticleData.from_analysis_result(analysis_result, pixel_scale=pixel_scale, label=label)


def split_cluster_by_dark_cores(
    xlist: np.ndarray,
    ylist: np.ndarray,
    zlist: np.ndarray,
    dark_limit: float,
    min_seed_pixels: int = 2,
    min_seed_separation: float = 2.5,
) -> list[np.ndarray]:
    """用多個暗核 seed 將相連 cluster 拆成多個候選子 cluster。"""
    seed_mask = zlist <= dark_limit
    if np.count_nonzero(seed_mask) == 0:
        return [np.arange(xlist.size, dtype=int)]

    seed_components = connected_components_from_points(xlist[seed_mask], ylist[seed_mask], connectivity=4)
    filtered_seed_components = [component for component in seed_components if component.size >= min_seed_pixels]
    if len(filtered_seed_components) <= 1:
        return [np.arange(xlist.size, dtype=int)]

    seed_x = xlist[seed_mask]
    seed_y = ylist[seed_mask]
    component_centroids = []
    for component in filtered_seed_components:
        component_centroids.append(
            (
                float(np.mean(seed_x[component])),
                float(np.mean(seed_y[component])),
            )
        )

    min_centroid_distance = np.inf
    for ci in range(len(component_centroids)):
        for cj in range(ci + 1, len(component_centroids)):
            dx = component_centroids[ci][0] - component_centroids[cj][0]
            dy = component_centroids[ci][1] - component_centroids[cj][1]
            min_centroid_distance = min(min_centroid_distance, float(np.sqrt(dx ** 2 + dy ** 2)))

    if min_centroid_distance < min_seed_separation:
        return [np.arange(xlist.size, dtype=int)]

    seed_distance_maps = []
    for component in filtered_seed_components:
        seed_points_x = seed_x[component]
        seed_points_y = seed_y[component]
        dist2 = (xlist[:, None] - seed_points_x[None, :]) ** 2 + (ylist[:, None] - seed_points_y[None, :]) ** 2
        seed_distance_maps.append(np.min(dist2, axis=1))

    seed_distance_stack = np.vstack(seed_distance_maps)
    assignments = np.argmin(seed_distance_stack, axis=0)

    subclusters: list[np.ndarray] = []
    for component_index in range(len(filtered_seed_components)):
        assigned = np.flatnonzero(assignments == component_index)
        if assigned.size == 0:
            continue
        subclusters.append(assigned.astype(int))

    if len(subclusters) <= 1:
        return [np.arange(xlist.size, dtype=int)]

    return subclusters


def analyze_clusters(
    blue_channel: np.ndarray,
    background_median: float,
    mask_threshold: tuple[np.ndarray, np.ndarray],
    image_size: tuple[int, int],
    max_cluster_axis: float,
    min_surface: float,
    min_roundness: float,
    reference_threshold: float,
    maxcost: float,
    quick: bool,
    split_mode: str = "legacy_path",
    component_engine: str = "legacy_quick",
    mask_threshold_edge: Optional[np.ndarray] = None,
    nsmooth: int = 3,
    progress_callback=None,
) -> AnalysisResult:
    """執行粒子分群與幾何量測。"""
    sort_indices = np.argsort(blue_channel[mask_threshold].astype(float))
    mask_threshold_sorted = (
        mask_threshold[0][sort_indices],
        mask_threshold[1][sort_indices],
    )

    x_mask = mask_threshold_sorted[0].astype(float)
    y_mask = mask_threshold_sorted[1].astype(float)
    nmask = mask_threshold_sorted[0].size
    imdata_mask = blue_channel[mask_threshold_sorted].astype(float)

    clusters: list[Cluster] = []
    counted = np.zeros(nmask, dtype=bool)
    current_index = 0

    edge_lookup = None
    if mask_threshold_edge is not None:
        edge_lookup = np.zeros((image_size[1], image_size[0]), dtype=bool)
        edge_lookup[
            mask_threshold[0][mask_threshold_edge].astype(int),
            mask_threshold[1][mask_threshold_edge].astype(int),
        ] = True

    for i in range(nmask):
        if progress_callback is not None and i % 10 == 0:
            progress_callback(i, counted, nmask)

        while current_index < nmask and counted[current_index]:
            current_index += 1

        if current_index >= nmask:
            break

        icurrent = current_index
        open_mask = ~counted
        dx_open = x_mask[icurrent] - x_mask
        dy_open = y_mask[icurrent] - y_mask
        ipreclust = np.flatnonzero(open_mask & ((dx_open ** 2 + dy_open ** 2) <= max_cluster_axis ** 2))

        if ipreclust.size == 0:
            counted[icurrent] = True
            continue

        if component_engine == "legacy_quick":
            qc_indices = quick_cluster(
                x_mask[ipreclust],
                y_mask[ipreclust],
                x_mask[icurrent],
                y_mask[icurrent],
            )
        elif component_engine == "grid_components":
            qc_indices = quick_cluster_connected_components(
                x_mask[ipreclust],
                y_mask[ipreclust],
                x_mask[icurrent],
                y_mask[icurrent],
            )
        else:
            raise ValueError("Component engine is not recognized.")
        iclust = ipreclust[qc_indices]

        if iclust.size < min_surface:
            counted[icurrent] = True
            continue

        if quick:
            iclust_filtered = np.arange(iclust.size)
            maxcost_along_path = np.full(iclust.size, np.nan)
            cost = np.full(iclust.size, np.nan)
            dark_limit = imdata_mask[icurrent]
        elif split_mode == "dark_core_seeds":
            dcurrent2 = (x_mask[iclust] - x_mask[icurrent]) ** 2 + (y_mask[iclust] - y_mask[icurrent]) ** 2
            iclust = iclust[np.argsort(dcurrent2)]
            cluster_imdata = imdata_mask[iclust]
            cost = (cluster_imdata - imdata_mask[icurrent]) ** 2 / background_median ** 2
            cost = np.maximum(cost, 0)
            dark_limit = ((background_median - imdata_mask[icurrent]) * reference_threshold + imdata_mask[icurrent])
            iclust_filtered = np.arange(iclust.size)
            maxcost_along_path = np.full(iclust.size, np.nan)
        else:
            dcurrent2 = (x_mask[iclust] - x_mask[icurrent]) ** 2 + (y_mask[iclust] - y_mask[icurrent]) ** 2
            iclust = iclust[np.argsort(dcurrent2)]
            icurrent_in_clust = np.where(iclust == icurrent)

            if icurrent_in_clust[0].size != 1:
                raise ValueError("The starting pixel was not found in a cluster. This should never happen !")

            cluster_imdata = imdata_mask[iclust]
            cluster_x = x_mask[iclust]
            cluster_y = y_mask[iclust]

            cost = (cluster_imdata - imdata_mask[icurrent]) ** 2 / background_median ** 2
            cost = np.maximum(cost, 0)

            dark_limit = ((background_median - imdata_mask[icurrent]) * reference_threshold + imdata_mask[icurrent])
            iclust_filtered_mask = np.zeros(iclust.size, dtype=bool)
            iclust_filtered_mask[icurrent_in_clust[0][0]] = True
            maxcost_along_path = np.full(iclust.size, np.nan)

            for ci in range(iclust.size):
                if iclust[ci] == icurrent:
                    continue

                idark = iclust[iclust_filtered_mask & (cluster_imdata <= dark_limit)]

                if idark.size == 0:
                    raise ValueError("There should be at least one dark pixel in the cluster, this should never happen !")

                if idark.size > 1:
                    dist2 = (x_mask[idark] - cluster_x[ci]) ** 2 + (y_mask[idark] - cluster_y[ci]) ** 2
                    idark = idark[np.argmin(dist2)]

                if iclust[ci] == idark:
                    maxcost_along_path[ci] = 0.0
                else:
                    x1 = cluster_x[ci]
                    y1 = cluster_y[ci]
                    x2 = x_mask[idark]
                    y2 = y_mask[idark]
                    x0 = cluster_x
                    y0 = cluster_y

                    ddline = np.abs((y2 - y1) * x0 - (x2 - x1) * y0 + x2 * y1 - y2 * x1)
                    ddline /= np.sqrt((y2 - y1) ** 2 + (x2 - x1) ** 2)
                    dd1 = np.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2)
                    dd2 = np.sqrt((x2 - x0) ** 2 + (y2 - y0) ** 2)
                    dd12 = np.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)

                    ipath = np.where((ddline <= np.sqrt(2.0)) & (dd1 <= dd12) & (dd2 <= dd12))
                    ddonline = np.sqrt(dd2[ipath[0]] ** 2 - ddline[ipath[0]] ** 2)
                    ipath = ipath[0][np.argsort(ddonline)]
                    ddonline_sorted = np.sqrt(dd2[ipath] ** 2 - ddline[ipath] ** 2)

                    if ddonline_sorted.size > 1 and np.diff(ddonline_sorted).max() > np.sqrt(2.0) * 1.01:
                        maxcost_along_path[ci] = np.nan
                        continue

                    cost_path = cost[ipath]
                    if nsmooth < cost_path.size:
                        cost_path_sm = smooth(cost_path, nsmooth) * nsmooth
                    else:
                        cost_path_sm = np.full(cost_path.size, np.sum(cost_path))

                    maxcost_along_path[ci] = np.max(cost_path_sm)

                if maxcost_along_path[ci] < maxcost:
                    iclust_filtered_mask[ci] = True

            iclust_filtered = np.flatnonzero(iclust_filtered_mask)

        counted[iclust] = True

        if iclust_filtered.size < min_surface:
            continue

        filtered_cluster_indices = iclust[iclust_filtered]
        xlist_filtered = x_mask[filtered_cluster_indices]
        ylist_filtered = y_mask[filtered_cluster_indices]
        zlist_filtered = imdata_mask[filtered_cluster_indices]

        if split_mode == "legacy_path" or quick:
            subcluster_local_indices = [np.arange(filtered_cluster_indices.size, dtype=int)]
        elif split_mode == "dark_core_seeds":
            subcluster_local_indices = split_cluster_by_dark_cores(
                xlist=xlist_filtered,
                ylist=ylist_filtered,
                zlist=zlist_filtered,
                dark_limit=dark_limit,
            )
        else:
            raise ValueError("Cluster split mode is not recognized.")

        for local_indices in subcluster_local_indices:
            if local_indices.size < min_surface:
                continue

            xlist = xlist_filtered[local_indices]
            ylist = ylist_filtered[local_indices]
            zlist = zlist_filtered[local_indices]

            if xlist.min() <= 0:
                continue
            if xlist.max() >= image_size[1] - 1:
                continue
            if ylist.min() <= 0:
                continue
            if ylist.max() >= image_size[0] - 1:
                continue

            if edge_lookup is not None and np.any(edge_lookup[xlist.astype(int), ylist.astype(int)]):
                continue

            surface_multiplier = (background_median - zlist.min()) / background_median
            surface_multiplier = np.maximum(surface_multiplier, 1.0)
            surface = float(local_indices.size) * surface_multiplier

            xmean = np.mean(xlist)
            ymean = np.mean(ylist)
            dlist = np.sqrt((xlist - xmean) ** 2 + (ylist - ymean) ** 2)
            dlist = np.maximum(dlist, 1e-4)
            axis = np.max(dlist)

            if axis > max_cluster_axis:
                continue

            if surface == 1:
                roundness = 1.0
            else:
                roundness = float(surface) / (np.pi * float(axis) ** 2)

            if roundness < min_roundness:
                continue

            short_axis = surface / (np.pi * axis)
            volume = np.pi * short_axis ** 2 * axis

            clusters.append(
                Cluster(
                    cluster_id=len(clusters),
                    surface=surface,
                    xlist=xlist.astype(int),
                    ylist=ylist.astype(int),
                    long_axis=axis,
                    roundness=roundness,
                    volume=volume,
                    short_axis=short_axis,
                    xmean=xmean,
                    ymean=ymean,
                    xstart=x_mask[icurrent].astype(int),
                    ystart=y_mask[icurrent].astype(int),
                    zlist=zlist,
                    iclust_filtered=filtered_cluster_indices[local_indices],
                    iclust=iclust,
                    maxcost_along_path=maxcost_along_path,
                    cost=cost,
                )
            )

    return summarize_clusters(clusters)


def analyze_clusters_with_params(
    blue_channel: np.ndarray,
    background_median: float,
    mask_threshold: tuple[np.ndarray, np.ndarray],
    image_size: tuple[int, int],
    params: AnalysisParams,
    mask_threshold_edge: Optional[np.ndarray] = None,
    progress_callback=None,
) -> AnalysisResult:
    """以參數資料模型執行分群。"""
    return analyze_clusters(
        blue_channel=blue_channel,
        background_median=background_median,
        mask_threshold=mask_threshold,
        image_size=image_size,
        max_cluster_axis=params.max_cluster_axis,
        min_surface=params.min_surface,
        min_roundness=params.min_roundness,
        reference_threshold=params.reference_threshold,
        maxcost=params.maxcost,
        quick=params.quick,
        split_mode=params.split_mode,
        component_engine=params.component_engine,
        mask_threshold_edge=mask_threshold_edge,
        nsmooth=params.nsmooth,
        progress_callback=progress_callback,
    )


def attainable_mass_simulate(volumes: np.ndarray) -> np.ndarray:
    """估計可萃取體積。"""
    depth_limit = 0.1
    radii = (3.0 / 4.0 * volumes / np.pi) ** (1 / 3)
    unreachable_volumes = np.full(volumes.size, 0.0)
    iboulders = np.where(radii > depth_limit)
    unreachable_volumes[iboulders[0]] = 4.0 / 3.0 * np.pi * (radii[iboulders[0]] - depth_limit) ** 3
    return volumes - unreachable_volumes


def ey_simulate(surfaces: np.ndarray) -> np.ndarray:
    """估計萃取率。"""
    k_reference = 0.25014
    extraction_limit = 0.3
    extraction_speed = 1.0 / surfaces
    return extraction_speed / (k_reference + extraction_speed) * extraction_limit


def weighted_stddev(
    data: np.ndarray,
    weights: np.ndarray,
    frequency: bool = False,
    unbiased: bool = True,
) -> float:
    """加權標準差。"""
    working_weights = weights.astype(float).copy()

    if unbiased:
        if frequency:
            bias_estimator = (np.nansum(working_weights) - 1.0) / np.nansum(working_weights)
        else:
            bias_estimator = 1.0 - (np.nansum(working_weights ** 2)) / (np.nansum(working_weights) ** 2)
    else:
        bias_estimator = 1.0

    if bias_estimator <= 0:
        return 0.0

    working_weights /= np.nansum(working_weights)
    wmean = np.nansum(data * working_weights)
    deviations = data - wmean
    wvar = np.nansum(deviations ** 2 * working_weights) / bias_estimator
    return float(np.sqrt(max(wvar, 0.0)))


def compute_statistics(
    particle_data: ParticleData,
    coffee_cell_size: float,
) -> StatisticsResult:
    """根據粒子分佈結果計算統計量。"""
    if particle_data.pixel_scale is None:
        raise ValueError("Particle data is missing pixel_scale")

    pixel_scale = particle_data.pixel_scale
    diameters = 2 * np.sqrt(particle_data.long_axes * particle_data.short_axes) / pixel_scale
    surfaces = particle_data.surfaces / pixel_scale ** 2
    volumes = particle_data.volumes / pixel_scale ** 3
    eys = ey_simulate(surfaces)
    attainable_masses = attainable_mass_simulate(volumes)
    effs = attainable_masses / volumes

    surface_weights = np.maximum(np.ceil(attainable_masses / (coffee_cell_size / 1e3) ** 3), 1)
    diameters_average = float(np.sum(diameters * surface_weights) / np.sum(surface_weights))
    diameters_stddev = weighted_stddev(diameters, surface_weights, frequency=True, unbiased=True)

    surfaces_average = float(np.sum(surfaces * surface_weights) / np.sum(surface_weights))
    surfaces_stddev = weighted_stddev(surfaces, surface_weights, frequency=True, unbiased=True)
    quality = float(surfaces_average / surfaces_stddev)

    ey_weights = eys * attainable_masses
    eys_average = float(np.sum(eys * ey_weights) / np.sum(ey_weights) * 100.0)
    eys_stddev = float(weighted_stddev(eys, ey_weights, frequency=True, unbiased=True) * 100.0)
    effs_average = float(np.mean(effs) * 100.0)

    return StatisticsResult(
        diameters_average=diameters_average,
        diameters_stddev=diameters_stddev,
        surfaces_average=surfaces_average,
        surfaces_stddev=surfaces_stddev,
        eys_average=eys_average,
        eys_stddev=eys_stddev,
        effs_average=effs_average,
        quality=quality,
    )


def build_histogram_bins(
    histrange: np.ndarray,
    xlog: bool,
    default_log_binsize: float,
    default_binsize: float,
    default_bin_inflate: float,
    requested_nbins: Optional[int] = None,
) -> np.ndarray:
    """建立 histogram bins，並修正舊版 log bin 公式。"""
    xmin = float(histrange[0])
    xmax = float(histrange[1])

    if xlog and xmin <= 0:
        raise ValueError("Logarithmic histograms require positive x-axis values")
    if xmax <= xmin:
        raise ValueError("Histogram maximum must be larger than minimum")

    if requested_nbins is None:
        if xlog:
            log_span = np.log10(xmax) - np.log10(xmin)
            nbins = max(2, int(np.ceil(log_span / float(default_log_binsize * default_bin_inflate))) + 1)
        else:
            linear_span = xmax - xmin
            nbins = max(2, int(np.ceil(linear_span / float(default_binsize * default_bin_inflate))) + 1)
    else:
        nbins = max(2, int(requested_nbins))

    if xlog:
        return np.logspace(np.log10(xmin), np.log10(xmax), nbins)
    return np.linspace(xmin, xmax, nbins)


def save_baseline_metrics(output_path: Path, metrics: dict) -> None:
    """將 baseline 指標輸出成穩定的 JSON。"""
    output_path.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")
