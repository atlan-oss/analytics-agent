# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read dashboard numbers and plan and judge total comparisons."""
from .compare import judge
from .reading import translate
from .totals import totals

__all__ = ["judge", "totals", "translate"]
