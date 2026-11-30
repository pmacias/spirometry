"""The seal on Major Update 3: builds after v0.107.1 stay unanalysed until the predictions
for them are committed (SPIROMETRY.md, "Blinding: sealed builds"; triage section U).

Sealed = any build_id that sorts after SEALED_AFTER by version order, including -rc builds
and builds that appear later. Open = SEALED_AFTER and earlier. Allowed on sealed builds:
manifest metadata (runs, bytes, sha256, url, data_through), file checksums and builds.csv
metadata. Nothing computed from a sealed record's contents.

Version order: vMAJOR.MINOR.PATCH[-PRE], numbers compared as integers; a pre-release
(-rc.N, -beta) sorts before its release, its dot-separated parts compared numerically where
numeric. A build_id that doesn't parse counts as sealed (fail closed).

The seal is lifted only by editing SEALED_AFTER in a commit made after the predictions are
committed. There is deliberately no environment override.

    from spirometry import blind
    blind.is_sealed("v0.108.0")            # True
    blind.assert_open("v0.103.3 v0.107.1")  # returns the builds; raises SealedBuildError if any is sealed
"""
import re

SEALED_AFTER = "v0.107.1"

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?$")
# a version string inside longer text: "CARD@v0.109.0", "v0.103.3 -> v0.108.0-rc.1"
VERSION_IN_TEXT = re.compile(r"v\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?")


class SealedBuildError(ValueError):
    """A window or set of builds includes a sealed build."""


def version_key(build_id):
    """Sort key for a build id, or None if it doesn't parse. Pre-releases sort before their
    release: v0.107.1-rc.2 < v0.107.1 < v0.107.2-rc.1 < v0.108.0."""
    if not isinstance(build_id, str):
        return None
    m = _VERSION.match(build_id.strip())
    if not m:
        return None
    major, minor, patch, pre = int(m[1]), int(m[2]), int(m[3]), m[4]
    if pre is None:
        tail = (1,)
    else:
        tail = (0,) + tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                            for p in pre.split("."))
    return (major, minor, patch, tail)


_LIMIT = version_key(SEALED_AFTER)


def is_sealed(build_id):
    """True for a build after SEALED_AFTER, and for anything that isn't a version (fail
    closed)."""
    k = version_key(build_id)
    return True if k is None else k > _LIMIT


def is_open(build_id):
    return not is_sealed(build_id)


def _flatten(build_ids):
    """Build ids from a string ("v0.99.1 v0.103.2", space-separated as windows.csv stores
    them), or an iterable of such strings (a list, a pandas Series, a set), nested once."""
    if build_ids is None:
        return []
    if isinstance(build_ids, str):
        return build_ids.split()
    out = []
    for b in build_ids:
        if isinstance(b, str):
            out.extend(b.split())
        elif b is None or (isinstance(b, float) and b != b):      # None / NaN: no build
            continue
        else:
            out.extend(_flatten(b))
    return out


def assert_open(build_ids, what="window or build set"):
    """Raise SealedBuildError if any build in `build_ids` is sealed; return the builds (as a
    list, in the order given) otherwise. Accepts what windows.csv and the fit tables hold:
    a space-separated string, a list, a pandas Series of such strings."""
    builds = _flatten(build_ids)
    sealed = sorted({b for b in builds if is_sealed(b)})
    if sealed:
        shown = ", ".join(sealed[:5]) + (f" and {len(sealed) - 5} more" if len(sealed) > 5 else "")
        raise SealedBuildError(
            f"{what} includes sealed build(s) {shown}: builds after {SEALED_AFTER} are sealed "
            f"until the Major Update 3 predictions are committed (SPIROMETRY.md, 'Blinding: "
            f"sealed builds'). Use open builds only; the seal is lifted by editing "
            f"spirometry.blind.SEALED_AFTER, not by an option.")
    return builds


def open_only(build_ids):
    """The open builds among `build_ids`, order kept."""
    return [b for b in _flatten(build_ids) if not is_sealed(b)]


def sealed_in_text(text):
    """Sealed version strings found inside a text value (empty list when none)."""
    if not isinstance(text, str):
        return []
    return [v for v in VERSION_IN_TEXT.findall(text) if is_sealed(v)]
