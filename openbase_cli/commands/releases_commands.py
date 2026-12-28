"""``openbase releases`` — inspect and wait for app deploy runs."""

from __future__ import annotations

import json as jsonlib
import re
import time
from typing import Any

import click
from rich.table import Table

from openbase_cli.apps import require_stack_id, resolve_app
from openbase_cli.context import (
    app_option,
    err,
    handle_errors,
    make_client,
    out,
    sanitize_remote_text,
)

_TERMINAL_STATUSES = {"succeeded", "failed", "superseded"}
_WAITABLE_OPERATIONS = ["deploy", "frontend_deploy"]
_ROLLOUT_POLL_INTERVAL = 30.0
# Consecutive status reads without live ECS data before a default (non-strict)
# wait gives up on verifying. One such read can be a transient AWS error on
# the API side, so a single one must not end the wait early.
_ROLLOUT_UNAVAILABLE_CHECKS = 3
_FULL_COMMIT_SHA = re.compile(r"[0-9a-fA-F]{40}")


def _validate_commit_shas(
    _ctx: click.Context,
    _param: click.Parameter,
    values: tuple[str, ...],
) -> tuple[str, ...]:
    cleaned = []
    for value in values:
        value = value.strip().lower()
        if not _FULL_COMMIT_SHA.fullmatch(value):
            raise click.BadParameter("must be a full 40-character hexadecimal Git commit SHA")
        if value not in cleaned:
            cleaned.append(value)
    return tuple(cleaned)


def _commit_label(commit_shas: tuple[str, ...], run: dict[str, Any] | None) -> str:
    """Name the release being waited on: the live run's commit when known."""
    if run and run.get("commit_sha"):
        return str(run["commit_sha"])[:12]
    if len(commit_shas) == 1:
        return commit_shas[0][:12]
    return f"one of {len(commit_shas)} commits"


@click.group(invoke_without_command=True)
@click.pass_context
@app_option
@click.option(
    "-n",
    "--num",
    "limit",
    type=int,
    default=15,
    show_default=True,
    help="Maximum number of runs to show.",
)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON.")
@handle_errors
def releases(ctx: click.Context, app_name: str | None, limit: int, as_json: bool) -> None:
    """List recent deploy runs for an app, or wait for a specific release."""
    if ctx.invoked_subcommand is not None:
        return
    client = make_client()
    app = resolve_app(client, app_name or "")
    runs = client.resource_runs(app.resource_id)[:limit]

    if as_json:
        out.print_json(jsonlib.dumps(runs))
        return
    if not runs:
        err.print(f"No deploy runs recorded for '{app.name}' yet.")
        return
    table = Table(box=None, pad_edge=False)
    table.add_column("ID")
    table.add_column("WHEN")
    table.add_column("OPERATION", style="bold")
    table.add_column("STATUS")
    table.add_column("REF")
    table.add_column("AGENT")
    table.add_column("SUMMARY")
    for run in runs:
        table.add_row(
            str(run.get("id", "") or "—"),
            str(run.get("created_at", "") or "—"),
            str(run.get("operation", "") or "—"),
            str(run.get("status", "") or "—"),
            _ref(run),
            str(run.get("agent_id", "") or "—"),
            str(run.get("summary", "") or ""),
        )
    out.print(table)


@releases.command("cancel")
@click.argument("run_id")
@handle_errors
def releases_cancel(run_id: str) -> None:
    """Cancel a queued run (by the ID `openbase releases` shows) that has not
    started yet.

    The run ends as superseded, which is not a failure and sends no failure
    mail. Runs that add or remove an app cannot be canceled. Canceling a
    config sync leaves its config changes saved but not yet live: they go out
    with the pool's next run.
    """
    client = make_client()
    response = client.cancel_run(run_id)
    run = (response or {}).get("run") or {}
    err.print(
        f"Canceled {sanitize_remote_text(str(run.get('operation') or 'run'))} "
        f"{sanitize_remote_text(str(run.get('id') or run_id))}.",
        markup=False,
    )


@releases.command("rollback")
@app_option
@click.option("-y", "--yes", is_flag=True, help="Answer yes to the question, for scripts.")
@handle_errors
def releases_rollback(app_name: str | None, yes: bool) -> None:
    """Go back to the last release that ran different code.

    Says first which release comes back, and starts only after a yes. Only
    the code goes back: settings, secrets and the database stay as they are.
    Releases that only changed settings are passed over.
    """
    client = make_client()
    app = resolve_app(client, app_name or "")
    stack_id = require_stack_id(app)
    preview = client.rollback_preview(stack_id)
    message = sanitize_remote_text(str(preview.get("message") or ""))
    if not preview.get("available"):
        raise click.ClickException(message or "There is no release to go back to.")
    click.echo(message)
    if not yes:
        click.confirm("Roll back?", abort=True)
    run = client.rollback(stack_id, image_tag=str(preview["image_tag"])) or {}
    err.print(
        f"Rollback {sanitize_remote_text(str(run.get('id') or ''))} is queued. "
        f"See how it goes with: openbase releases -a {app.name}",
        markup=False,
    )


@releases.command("wait")
@app_option
@click.option(
    "--commit",
    "commit_shas",
    required=True,
    multiple=True,
    callback=_validate_commit_shas,
    help=(
        "Full commit SHA to wait for. Repeat it for a burst of pushes that each "
        "trigger this operation; the wait then follows whichever of those "
        "releases the platform keeps."
    ),
)
@click.option(
    "--operation",
    type=click.Choice(_WAITABLE_OPERATIONS),
    required=True,
    help="Release operation triggered by the commit.",
)
@click.option(
    "--verify-rollout/--no-verify-rollout",
    default=None,
    help=(
        "After release success, wait for every live ECS service to run the new image. "
        "On by default for deploys to a server pool."
    ),
)
@click.option(
    "--timeout",
    type=click.FloatRange(min=1),
    default=1800.0,
    show_default=True,
    metavar="SECONDS",
    help="Maximum time to wait.",
)
@click.option(
    "--poll-interval",
    type=click.FloatRange(min=0.1),
    default=10.0,
    show_default=True,
    metavar="SECONDS",
    help="Delay between API checks.",
)
@handle_errors
def wait_for_release(
    app_name: str | None,
    commit_shas: tuple[str, ...],
    operation: str,
    verify_rollout: bool | None,
    timeout: float,
    poll_interval: float,
) -> None:
    """Wait until one commit's release succeeds or fails.

    Server deploys start ECS asynchronously after CodeBuild, so for a deploy to
    a server pool the wait also refreshes live stack status after CodeBuild
    succeeds and waits until every reported ECS service runs the new image and
    is stable. Without that, the old containers keep serving for minutes after
    "succeeded", and an asynchronous circuit-breaker rollback would look like a
    successful release. Pass --no-verify-rollout to skip it.

    Several --commit values describe one burst of pushes (a multi-repo
    promotion) that each trigger the same release. The platform coalesces
    such a burst and may supersede some of them; the wait follows the newest
    release among them that was not superseded.
    """
    if verify_rollout and operation != "deploy":
        raise click.UsageError("--verify-rollout is only valid with --operation deploy.")
    client = make_client()
    app = resolve_app(client, app_name or "")
    # An explicit --verify-rollout waits for live ECS status however long it
    # takes; the default for server pools gives up on verification when the
    # API keeps reporting no live status, so a successful deploy never times out.
    strict_rollout = verify_rollout is True
    unavailable_checks = 0
    if verify_rollout is None:
        verify_rollout = operation == "deploy" and app.stack_type == "server"
    stack_id = require_stack_id(app) if verify_rollout else None
    deadline = time.monotonic() + timeout
    last_progress = ""

    while True:
        runs = client.resource_runs(app.resource_id)
        run, newer_run = _target_release(runs, commit_shas=commit_shas, operation=operation)
        label = _commit_label(commit_shas, run)
        if newer_run:
            newer_sha = str(newer_run.get("commit_sha") or "")[:12] or "unknown"
            raise click.ClickException(
                f"Release {label} was overtaken by newer {operation} release {newer_sha}."
            )

        progress = "waiting for the webhook-created run"
        in_rollout_phase = False
        if run:
            status = str(run.get("status") or "unknown")
            progress = f"release {run.get('id') or label!s} is {status}"
            if status in {"failed", "superseded"}:
                summary = _release_summary(run)
                raise click.ClickException(f"Release {label} {status}: {summary}")
            if status == "succeeded":
                if not verify_rollout:
                    out.print(f"Release {label} succeeded ({operation}).")
                    return
                stack = client.stack_status(stack_id or "")
                rollout_state, rollout_detail = _rollout_verification(stack)
                progress = rollout_detail
                in_rollout_phase = True
                if rollout_state == "failed":
                    raise click.ClickException(rollout_detail)
                unavailable_checks = unavailable_checks + 1 if rollout_state == "unavailable" else 0
                if unavailable_checks >= _ROLLOUT_UNAVAILABLE_CHECKS and not strict_rollout:
                    out.print(
                        f"Release {label} succeeded ({operation}); "
                        f"ECS rollout not verified ({rollout_detail})."
                    )
                    return
                if rollout_state == "succeeded":
                    # Re-read the run after the live AWS check. The rollout
                    # verifier may have changed a previously successful run to
                    # failed while stack status was being refreshed.
                    confirmed_runs = client.resource_runs(app.resource_id)
                    confirmed, newer_confirmed = _target_release(
                        confirmed_runs,
                        commit_shas=commit_shas,
                        operation=operation,
                    )
                    if newer_confirmed:
                        newer_sha = str(newer_confirmed.get("commit_sha") or "")[:12]
                        raise click.ClickException(
                            f"Release {label} was overtaken by newer "
                            f"{operation} release {newer_sha or 'unknown'}."
                        )
                    if confirmed is not None and confirmed.get("commit_sha") != run.get(
                        "commit_sha"
                    ):
                        # A later push of the same burst took over; keep waiting on it.
                        progress = (
                            f"release {confirmed.get('id') or label!s} is "
                            f"{confirmed.get('status') or 'unknown'}"
                        )
                    else:
                        confirmed_status = str((confirmed or {}).get("status") or "missing")
                        if confirmed_status == "succeeded":
                            out.print(
                                f"Release {label} succeeded ({operation}); ECS rollout is stable."
                            )
                            return
                        if confirmed_status in _TERMINAL_STATUSES:
                            summary = _release_summary(confirmed or {})
                            raise click.ClickException(
                                f"Release {label} became {confirmed_status}: {summary}"
                            )

        if progress != last_progress:
            click.echo(f"Waiting: {progress}.", err=True)
            last_progress = progress
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise click.ClickException(
                f"Timed out after {timeout:g}s waiting for {operation} release {label}."
            )
        # Each rollout check refreshes live AWS status server-side, so poll it less often.
        interval = max(poll_interval, _ROLLOUT_POLL_INTERVAL) if in_rollout_phase else poll_interval
        time.sleep(min(interval, remaining))


def _target_release(
    runs: list[dict[str, Any]],
    *,
    commit_shas: tuple[str, ...],
    operation: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the release to follow and any newer run that overtook it.

    The API returns newest first. Among the runs for the given commits, the
    target is the newest one that was not superseded (superseded runs never
    started; the PaaS coalesces a burst of pushes by head commit timestamp and
    can supersede a later push in favor of an earlier one). A newer run for the
    same operation and ref outside the given commits means live state no
    longer belongs to any of them, even if the target once succeeded.
    """
    wanted = set(commit_shas)
    candidates = [
        (index, run)
        for index, run in enumerate(runs)
        if run.get("commit_sha") in wanted and run.get("operation") == operation
    ]
    if not candidates:
        return None, None
    target_index, target = next(
        ((index, run) for index, run in candidates if run.get("status") != "superseded"),
        candidates[0],
    )
    target_ref = str(target.get("git_ref") or "")
    newer = next(
        (
            run
            for run in runs[:target_index]
            if run.get("operation") == operation
            and str(run.get("git_ref") or "") == target_ref
            and run.get("commit_sha") not in wanted
            and run.get("status") != "superseded"
        ),
        None,
    )
    return target, newer


def _rollout_verification(stack: dict[str, Any]) -> tuple[str, str]:
    """Return ("succeeded" | "failed" | "waiting" | "unavailable", detail).

    "unavailable" means the API reports no live ECS status for the stack (for
    example its status reader is not configured), so waiting cannot help.
    """
    expected_image_tag = str(stack.get("expected_image_tag") or "")
    if not expected_image_tag:
        return "unavailable", "the API reports no expected image tag"
    payload = stack.get("last_status_payload") or {}
    services = payload.get("services") if isinstance(payload, dict) else None
    if not isinstance(services, list) or not services:
        return "unavailable", "the API reports no live ECS status"
    if not any(service.get("component") == "web" for service in services):
        return "waiting", "waiting for the web service rollout"

    for service in services:
        component = str(service.get("component") or service.get("service") or "service")
        rollout_state = str(service.get("rollout_state") or "UNKNOWN")
        if rollout_state == "FAILED":
            return "failed", (
                f"ECS {component} rollout failed. The pool's latest rollout may belong to "
                "another app on the same pool; its logs show which"
            )
        if rollout_state != "COMPLETED":
            return "waiting", f"ECS {component} rollout is {rollout_state.lower()}"
        if service.get("running") != service.get("desired") or service.get("pending") != 0:
            return "waiting", f"ECS {component} tasks have not stabilized"
        live_image_tag = str(service.get("image_tag") or "")
        if live_image_tag != expected_image_tag:
            return (
                "waiting",
                f"ECS {component} is running image {live_image_tag or 'unknown'}, "
                f"waiting for {expected_image_tag}",
            )
    return "succeeded", "ECS rollout is stable"


def _release_summary(run: dict[str, Any]) -> str:
    summary = run.get("summary") or "Release did not succeed."
    return sanitize_remote_text(summary)[:1000]


def _ref(run: dict) -> str:
    sha = str(run.get("commit_sha", "") or "")
    ref = str(run.get("git_ref", "") or "")
    short = sha[:7] if sha else ""
    if ref and short:
        return f"{ref}@{short}"
    return ref or short or "—"
