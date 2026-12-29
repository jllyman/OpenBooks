"""The OpenBooks version. release.ps1 updates this; keep the format X.Y.Z."""

__version__ = "1.2.0"

# Where installed copies look for new versions (GitHub Releases).
GITHUB_REPO = "jllyman/OpenBooks"


def version_tuple(value: str | None) -> tuple[int, ...]:
    """"1.10.2" -> (1, 10, 2). Anything unreadable counts as 0.0.0."""
    parts = []
    for piece in (value or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])
