"""Compatibility with existing archives and installed plugins."""

# Installed Market Depth plugins import this name for their default source.
LEGACY_SOURCE = "depth_archive"


def legacy_archive_venue(alias):
    """Recover the venue from native aliases in archives with no exchange metadata."""
    if alias.endswith("@BNF"):
        return "Binance Futures"
    return None


# Cache identity for the unchanged version-1 replay and preparation algorithms.
REPLAY_RECIPE = "d18232edf25d658517846b9c240dfc4e3e54d54ad40204761af9b07f2b5f15bf"
