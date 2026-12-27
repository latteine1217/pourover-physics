"""引入自 coffeegrindsize（c9035edd）的無 Qt 粒子偵測核心。

詳見同目錄 LICENSE（MIT, Copyright (c) 2018 Jonathan Gagné）與 NOTICE.md。
"""

from .core import (
    AnalysisParams,
    AnalysisResult,
    Cluster,
    ParticleData,
    StatisticsResult,
    ThresholdResult,
    analysis_result_to_particle_data,
    analyze_clusters,
    analyze_clusters_with_params,
    compute_statistics,
    load_particle_data_csv,
    save_particle_bundle,
    summarize_clusters,
    threshold_source_image,
)
from .render import (
    COFFEE_CELL_SIZE,
    build_default_analysis_params,
    render_cluster_map_image,
)

__all__ = [
    "AnalysisParams",
    "AnalysisResult",
    "COFFEE_CELL_SIZE",
    "Cluster",
    "ParticleData",
    "StatisticsResult",
    "ThresholdResult",
    "analysis_result_to_particle_data",
    "analyze_clusters",
    "analyze_clusters_with_params",
    "build_default_analysis_params",
    "compute_statistics",
    "load_particle_data_csv",
    "render_cluster_map_image",
    "save_particle_bundle",
    "summarize_clusters",
    "threshold_source_image",
]
