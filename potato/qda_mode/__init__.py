"""
QDA Mode — Qualitative Data Analysis workflow for Potato.

QDA Mode is a distinct mode of Potato, parallel to `potato/solo_mode/`. When
enabled, it turns on the codebook (open mode), memos and cases, and tunes
their defaults for qualitative-coding workflows. Search is on for every
project.

Activation:
    yaml
    qda_mode:
      enabled: true

The standard annotation surface is unaffected when `qda_mode.enabled` is false
or the block is absent.

Architecture:
    The role of `qda_mode/` is composition and defaults. The features live
    in their own top-level packages: `potato/codebook/`, `potato/memos/`,
    `potato/cases/` and `potato/search/`.
"""

from .config import QDAModeConfig, parse_qda_mode_config
from .manager import (
    QDAModeManager,
    init_qda_mode_manager,
    get_qda_mode_manager,
    clear_qda_mode_manager,
)
from .routes import qda_mode_bp

__all__ = [
    "QDAModeConfig",
    "parse_qda_mode_config",
    "QDAModeManager",
    "init_qda_mode_manager",
    "get_qda_mode_manager",
    "clear_qda_mode_manager",
    "qda_mode_bp",
]
