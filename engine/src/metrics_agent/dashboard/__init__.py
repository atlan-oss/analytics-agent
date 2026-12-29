# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Atlan Pte. Ltd.
"""Read dashboard numbers and plan and judge total comparisons."""
from .compare import judge
from .totals import totals

__all__ = ["judge", "totals", "translate"]


def translate(request):
    """Read one dashboard into its numbers, tiles and lists."""
    from .reading import translate as read_dashboard

    return read_dashboard(request)
