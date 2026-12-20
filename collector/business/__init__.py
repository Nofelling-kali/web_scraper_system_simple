"""Business layer: target-specific request construction.

In the full platform each site has its own adapter (URL shape, paging rules,
response envelope). The public MVP keeps the same seam with one synthetic
``ProfileTarget``; production site adapters stay private.
"""

from .profile import ProfileTarget

__all__ = ["ProfileTarget"]
