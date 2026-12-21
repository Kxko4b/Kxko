"""Pure domain logic extracted from the legacy ``kxko`` host module.

Each module is side-effect free and only exposes functions; the host module
re-imports them so ``kxko.<name>`` remains a stable public surface.
"""
