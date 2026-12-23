# Copyright © 2026 Sonomos, Inc.
# SPDX-License-Identifier: Apache-2.0

"""D42: say in Slack that an ordinary PR landed, in the thread that announced it.

A super PR reports its own merge, because `crux super merge` does the merging.
An ordinary PR is mostly merged somewhere Crux is not: the GitHub page, `gh pr
merge`, a teammate. Crux has no webhook and polls nothing (D40), so it looks
back instead: every announcement leaves a marker on this machine
(`slack._announce_lock`), and the next push, branch switch, session start or
`gh pr merge` here checks the ones still open. Late at worst, never invented.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import time
from pathlib import Path

import crux.slack as slack
from crux.models import BundleMember, Config, CruxError

log = logging.getLogger("crux")

_STALE_DAYS = 7      # a merge older than this is not news; settle it silently
_SWEEP_EVERY = 120   # seconds between hook-started sweeps


def _dir() -> Path:
    return Path(os.path.expanduser("~/.cache/crux")) / "slack-announce"


def pending() -> list[tuple[str, int]]:
    """(owner/repo, pr) for every PR announced here and not yet settled.

    Markers written before this feature name no repo and are skipped, which is
    also what keeps the first sweep from reporting months of old merges.
    """
    out = []
    for path in sorted(_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("slug") and data.get("ts") and not data.get("settled"):
                out.append((str(data["slug"]), int(data["pr"])))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def due() -> bool:
    """True when a hook should start a sweep: something is pending, and no
    hook started one moments ago. Reads local files only."""
    if not pending():
        return False
    stamp = _dir() / "last-sweep"
    try:
        if 0 <= time.time() - stamp.stat().st_mtime < _SWEEP_EVERY:
            return False
    except OSError:
        pass
    try:
        stamp.touch()
    except OSError:
        pass
    return True


def _super_has_it(owner: str, repo: str, pr: int) -> str:
    """"" for an ordinary PR, "open" while a super PR still holds it, "landed"
    when it landed as part of one, which already told the channel."""
    import crux.bundle as bundle_store
    ref = bundle_store.key(owner, repo, pr).lower()
    for bundle in bundle_store.load_all():
        for m in bundle.members:
            if bundle_store.key(m.owner, m.repo, m.pr).lower() == ref:
                if not bundle.closed:
                    return "open"
                if m.state == "merged":
                    return "landed"
    return ""


def _read(slug: str, pr: int) -> dict | None:
    """The PR from GitHub, or None when it could not say."""
    import crux.post as post
    try:
        data = json.loads(post._run_gh(["api", f"repos/{slug}/pulls/{pr}"])
                          or "{}")
    except (CruxError, ValueError) as exc:
        log.info("landed: could not read %s#%d (%s)", slug, pr, exc)
        return None
    return data if isinstance(data, dict) and "state" in data else None


def _merger(data: dict) -> str:
    """"Firstname L." of whoever merged it, else their login, else ""."""
    import crux.post as post
    login = str((data.get("merged_by") or {}).get("login") or "")
    if not login:
        return ""
    name = ""
    try:
        name = str(json.loads(post._run_gh(["api", f"users/{login}"])
                              or "{}").get("name") or "")
    except (CruxError, ValueError, AttributeError):
        pass
    return slack.short_name(name, login)


def _is_old(merged_at: str) -> bool:
    try:
        when = datetime.datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
        age = datetime.datetime.now(datetime.timezone.utc) - when
    except (ValueError, TypeError):
        return False
    return age.days >= _STALE_DAYS


def report(cfg: Config, slug: str, pr: int) -> bool:
    """Post that *pr* landed, if it did and nobody has said so. True if posted.

    The PR's lock is held throughout, so a Merge button and a sweep that notice
    the same merge together post once.
    """
    owner, _, repo = slug.partition("/")
    if not slack.enabled(cfg):
        return False
    with slack._announce_lock(
            BundleMember(owner=owner, repo=repo, branch="", pr=pr), pr) as marker:
        saved = marker.read()
        if saved.get("settled"):
            return False
        held = _super_has_it(owner, repo, pr)
        if held == "open":
            return False
        data = _read(slug, pr)
        if data is None or data["state"] == "open":
            return False
        quiet = (held == "landed" or not data.get("merged")
                 or _is_old(str(data.get("merged_at") or "")))
        posted = False
        if not quiet:
            channel, ts, posted = slack.announce_pr_landed(
                cfg, slug, pr, str(data.get("title") or f"#{pr}"),
                f"https://github.com/{slug}/pull/{pr}", merger=_merger(data),
                summary=str(saved.get("summary") or ""),
                channel_id=str(saved.get("channel") or ""),
                root_ts=str(saved.get("ts") or ""))
            if not ts:
                return False  # Slack failed: stay pending, try again later
            saved.update(channel=channel, ts=ts)
        marker.write({**saved, "slug": slug, "pr": pr, "settled": True})
        return posted


def report_quietly(slug: str, pr: int, cfg: Config | None = None) -> None:
    """`report` for a caller that just merged: the merge has happened, so a
    chat failure is logged and never raised."""
    try:
        if cfg is None:
            import crux.config as config
            cfg = config.load(os.getcwd())
        report(cfg, slug, pr)
    except Exception as exc:  # noqa: BLE001 — see the docstring
        log.warning("landed: could not report %s#%d (%s)", slug, pr, exc)


def sweep(cfg: Config) -> list[str]:
    """Report every announced PR that has landed since. Returns those posted."""
    done = []
    for slug, pr in pending():
        try:
            if report(cfg, slug, pr):
                done.append(f"{slug}#{pr}")
        except Exception as exc:  # noqa: BLE001 — one PR never stops the rest
            log.warning("landed: could not check %s#%d (%s)", slug, pr, exc)
    return done
