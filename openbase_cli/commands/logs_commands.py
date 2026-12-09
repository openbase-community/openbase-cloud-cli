"""``openbase logs`` — read (and tail) app logs, Heroku-style."""

from __future__ import annotations

import time

import click

from openbase_cli.apps import require_stack_id, resolve_app
from openbase_cli.context import app_option, err, handle_errors, make_client, print_remote_line

# How long to sleep between polls when tailing. The logs endpoint is a
# windowed pull, not a stream, so we re-query and print only unseen lines.
_TAIL_INTERVAL_SECONDS = 3.0


@click.command()
@app_option
@click.option(
    "-n",
    "--num",
    "since_minutes",
    type=int,
    default=15,
    show_default=True,
    metavar="MINUTES",
    help="Show log lines from the last MINUTES minutes.",
)
@click.option("--lines", default=100, show_default=True, type=int, help="Maximum lines to show.")
@click.option("--errors", is_flag=True, help="Only show likely error events.")
@click.option(
    "-t", "--tail", is_flag=True, help="Continuously stream new log lines (Ctrl-C to stop)."
)
@click.option(
    "--build",
    metavar="BUILD",
    default="",
    help="Next.js apps: show one build's log, by build number or 'latest'.",
)
@handle_errors
def logs(
    app_name: str | None,
    since_minutes: int,
    lines: int,
    errors: bool,
    tail: bool,
    build: str,
) -> None:
    """Display recent logs for an app.

    For a Next.js app this is the latest build's log, when that build ran in
    the window, followed by runtime lines; --build shows one build's log
    whatever its age. Without --tail this prints one snapshot and exits.
    """
    build = build.strip()
    if build and tail:
        raise click.UsageError("--build shows one finished log and cannot be combined with --tail.")
    client = make_client()
    app = resolve_app(client, app_name or "")
    stack_id = require_stack_id(app)

    log_lines = client.stack_logs(
        stack_id, since_minutes=since_minutes, lines=lines, errors=errors, build=build
    )
    for line in log_lines:
        print_remote_line(line)

    if not tail:
        if not log_lines:
            err.print(
                _no_lines_message(app.resource_type, since_minutes=since_minutes, build=build)
            )
        return

    err.print("[dim]Tailing logs. Press Ctrl-C to stop.[/dim]")
    # Track the tail of what we have shown so repeated windows don't re-print
    # lines. Log lines are not guaranteed unique, so we de-dupe on a rolling
    # window rather than a set.
    seen = list(log_lines)
    try:
        while True:
            time.sleep(_TAIL_INTERVAL_SECONDS)
            current = client.stack_logs(
                stack_id,
                since_minutes=max(since_minutes, 5),
                lines=lines,
                errors=errors,
            )
            fresh = _new_lines(seen, current)
            for line in fresh:
                print_remote_line(line)
            if fresh:
                seen = current[-500:]
    except KeyboardInterrupt:
        err.print("\n[dim]Stopped tailing.[/dim]")


def _no_lines_message(resource_type: str, *, since_minutes: int, build: str) -> str:
    if build:
        return f"No log found for build {build}."
    message = f"No log lines in the last {since_minutes} minute(s)."
    if resource_type == "nextjs":
        message += " For the last build's log, run `openbase logs --build latest`."
    return message


def _new_lines(previous: list[str], current: list[str]) -> list[str]:
    """Return the suffix of ``current`` that follows the overlap with ``previous``.

    Finds the largest ``k`` such that the last ``k`` previously-seen lines are a
    prefix of ``current``; everything after that is new. Falls back to the whole
    window when there is no overlap (e.g. after a gap).
    """
    if not previous:
        return current
    max_overlap = min(len(previous), len(current))
    for k in range(max_overlap, 0, -1):
        if previous[-k:] == current[:k]:
            return current[k:]
    return current
