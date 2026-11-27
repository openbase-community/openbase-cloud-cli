from __future__ import annotations

import copy

import httpx
import respx
from click.testing import CliRunner

from openbase_cli.cli import main
from openbase_cli.commands.releases_commands import _rollout_verification
from tests.test_commands import API, DASHBOARD, _mock_dashboard

COMMIT_SHA = "a" * 40


def _run(status: str, **overrides) -> dict:
    return {
        "id": "run-1",
        "commit_sha": COMMIT_SHA,
        "git_ref": "refs/heads/main",
        "operation": "deploy",
        "status": status,
        "summary": "Deployment finished successfully." if status == "succeeded" else "",
        **overrides,
    }


def _invoke(*extra: str):
    return CliRunner().invoke(
        main,
        [
            "releases",
            "wait",
            "-a",
            "api",
            "--commit",
            COMMIT_SHA,
            "--operation",
            "deploy",
            "--poll-interval",
            "0.1",
            *extra,
        ],
    )


@respx.mock
def test_wait_tracks_run_until_success(logged_in, monkeypatch):
    _mock_dashboard()
    monkeypatch.setattr("openbase_cli.commands.releases_commands.time.sleep", lambda _delay: None)
    respx.get(f"{API}/resources/res-1/runs/").mock(
        side_effect=[
            httpx.Response(200, json=[]),
            httpx.Response(200, json=[_run("pending")]),
            httpx.Response(200, json=[_run("started")]),
            httpx.Response(200, json=[_run("succeeded")]),
        ]
    )

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert "waiting for the webhook-created run" in result.output
    assert "is pending" in result.output
    assert "is started" in result.output
    assert "succeeded (deploy)" in result.output


@respx.mock
def test_wait_fails_with_release_summary(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(
            200,
            json=[_run("failed", summary="\x1b]0;spoofed\x07CodeBuild failed during BUILD")],
        )
    )

    result = _invoke()

    assert result.exit_code == 1
    assert "CodeBuild failed during BUILD" in result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output


@respx.mock
def test_wait_fails_when_target_was_overtaken(logged_in):
    _mock_dashboard()
    newer_sha = "b" * 40
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(
            200,
            json=[
                _run("started", id="run-2", commit_sha=newer_sha),
                _run("succeeded"),
            ],
        )
    )

    result = _invoke()

    assert result.exit_code == 1
    assert "overtaken" in result.output
    assert newer_sha[:12] in result.output


@respx.mock
def test_wait_ignores_superseded_newer_run(logged_in):
    _mock_dashboard()
    superseded_sha = "c" * 40
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(
            200,
            json=[
                _run(
                    "superseded",
                    id="run-2",
                    commit_sha=superseded_sha,
                    summary="Superseded by a newer push before deployment started.",
                ),
                _run("succeeded"),
            ],
        )
    )

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert "succeeded" in result.output


@respx.mock
def test_wait_follows_the_release_the_platform_keeps(logged_in, monkeypatch):
    _mock_dashboard()
    monkeypatch.setattr("openbase_cli.commands.releases_commands.time.sleep", lambda _delay: None)
    later_sha = "d" * 40
    respx.get(f"{API}/resources/res-1/runs/").mock(
        side_effect=[
            httpx.Response(
                200,
                json=[
                    _run("pending", id="run-2", commit_sha=later_sha),
                    _run("succeeded"),
                ],
            ),
            httpx.Response(
                200,
                json=[
                    _run("succeeded", id="run-2", commit_sha=later_sha),
                    _run("succeeded"),
                ],
            ),
        ]
    )

    result = _invoke("--commit", later_sha)

    assert result.exit_code == 0, result.output
    assert "release run-2 is pending" in result.output
    assert f"Release {later_sha[:12]} succeeded" in result.output


@respx.mock
def test_wait_burst_still_fails_when_a_foreign_push_overtakes(logged_in):
    _mock_dashboard()
    later_sha = "d" * 40
    foreign_sha = "e" * 40
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(
            200,
            json=[
                _run("started", id="run-3", commit_sha=foreign_sha),
                _run("succeeded", id="run-2", commit_sha=later_sha),
                _run("succeeded"),
            ],
        )
    )

    result = _invoke("--commit", later_sha)

    assert result.exit_code == 1
    assert "overtaken" in result.output
    assert foreign_sha[:12] in result.output


@respx.mock
def test_wait_verifies_live_ecs_rollout(logged_in):
    _mock_dashboard()
    runs = respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    status = respx.get(f"{API}/stacks/stack-1/status/").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "succeeded",
                "expected_image_tag": "new-tag",
                "last_status_payload": {
                    "services": [
                        {
                            "component": "web",
                            "rollout_state": "COMPLETED",
                            "running": 1,
                            "desired": 1,
                            "pending": 0,
                            "image_tag": "new-tag",
                        },
                        {
                            "component": "worker",
                            "rollout_state": "COMPLETED",
                            "running": 1,
                            "desired": 1,
                            "pending": 0,
                            "image_tag": "new-tag",
                        },
                    ]
                },
            },
        )
    )

    result = _invoke("--verify-rollout")

    assert result.exit_code == 0, result.output
    assert "ECS rollout is stable" in result.output
    assert runs.call_count == 2
    assert status.called


@respx.mock
def test_wait_fails_on_ecs_rollout_failure(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    respx.get(f"{API}/stacks/stack-1/status/").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "failed",
                "expected_image_tag": "new-tag",
                "last_status_payload": {
                    "services": [
                        {
                            "component": "web",
                            "rollout_state": "FAILED",
                            "running": 1,
                            "desired": 1,
                            "pending": 0,
                            "image_tag": "old-tag",
                        }
                    ]
                },
            },
        )
    )

    result = _invoke("--verify-rollout")

    assert result.exit_code == 1
    assert "ECS web rollout failed" in result.output


def test_rollout_waits_until_live_image_matches_expected_tag():
    state, detail = _rollout_verification(
        {
            "expected_image_tag": "new-tag",
            "last_status_payload": {
                "services": [
                    {
                        "component": "web",
                        "rollout_state": "COMPLETED",
                        "running": 1,
                        "desired": 1,
                        "pending": 0,
                        "image_tag": "old-tag",
                    }
                ]
            },
        }
    )

    assert state == "waiting"
    assert "waiting for new-tag" in detail


def test_wait_requires_full_commit_sha():
    result = CliRunner().invoke(
        main,
        [
            "releases",
            "wait",
            "-a",
            "api",
            "--commit",
            "abc123",
            "--operation",
            "deploy",
        ],
    )

    assert result.exit_code == 2
    assert "full 40-character" in result.output


def test_rollout_verification_rejects_frontend_operation():
    result = CliRunner().invoke(
        main,
        [
            "releases",
            "wait",
            "-a",
            "api",
            "--commit",
            COMMIT_SHA,
            "--operation",
            "frontend_deploy",
            "--verify-rollout",
        ],
    )

    assert result.exit_code == 2
    assert "only valid with --operation deploy" in result.output


def _mock_server_pool_dashboard():
    dashboard = copy.deepcopy(DASHBOARD)
    dashboard["projects"][0]["resources"][0]["stack"]["stack_type"] = "server"
    respx.get(f"{API}/dashboard/").mock(return_value=httpx.Response(200, json=dashboard))


def _stack_status(web_image_tag: str, rollout_state: str = "COMPLETED") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": "succeeded",
            "expected_image_tag": "new-tag",
            "last_status_payload": {
                "services": [
                    {
                        "component": "web",
                        "rollout_state": rollout_state,
                        "running": 1,
                        "desired": 1,
                        "pending": 0 if rollout_state == "COMPLETED" else 1,
                        "image_tag": web_image_tag,
                    }
                ]
            },
        },
    )


@respx.mock
def test_server_pool_deploy_waits_for_the_new_image_by_default(logged_in, monkeypatch):
    # CodeBuild reports success while ECS is still starting the new web task:
    # the old task keeps serving, so the wait must not return yet.
    _mock_server_pool_dashboard()
    monkeypatch.setattr("openbase_cli.commands.releases_commands.time.sleep", lambda _delay: None)
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    status = respx.get(f"{API}/stacks/stack-1/status/").mock(
        side_effect=[
            _stack_status("old-tag", rollout_state="IN_PROGRESS"),
            _stack_status("new-tag"),
        ]
    )

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert "rollout is in_progress" in result.output
    assert "ECS rollout is stable" in result.output
    assert status.call_count == 2


@respx.mock
def test_no_verify_rollout_returns_at_release_success(logged_in):
    _mock_server_pool_dashboard()
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    status = respx.get(f"{API}/stacks/stack-1/status/")

    result = _invoke("--no-verify-rollout")

    assert result.exit_code == 0, result.output
    assert "succeeded (deploy)." in result.output
    assert not status.called


def _unavailable_status() -> httpx.Response:
    # What the API returns when its live status reader is not configured.
    return httpx.Response(
        200,
        json={
            "status": "succeeded",
            "expected_image_tag": "new-tag",
            "last_status_payload": {"detail": "status reader not configured"},
        },
    )


@respx.mock
def test_default_wait_gives_up_verifying_after_repeated_unavailable_status(logged_in, monkeypatch):
    _mock_server_pool_dashboard()
    monkeypatch.setattr("openbase_cli.commands.releases_commands.time.sleep", lambda _delay: None)
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    status = respx.get(f"{API}/stacks/stack-1/status/").mock(return_value=_unavailable_status())

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert "ECS rollout not verified" in result.output
    assert status.call_count == 3


@respx.mock
def test_default_wait_survives_a_transient_status_failure(logged_in, monkeypatch):
    # One status read without live ECS data (a throttled AWS call on the API
    # side) must not end the wait while the old containers are still serving.
    _mock_server_pool_dashboard()
    monkeypatch.setattr("openbase_cli.commands.releases_commands.time.sleep", lambda _delay: None)
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    respx.get(f"{API}/stacks/stack-1/status/").mock(
        side_effect=[
            _unavailable_status(),
            _stack_status("old-tag", rollout_state="IN_PROGRESS"),
            _unavailable_status(),
            _unavailable_status(),
            _stack_status("new-tag"),
        ]
    )

    result = _invoke()

    assert result.exit_code == 0, result.output
    assert "ECS rollout is stable" in result.output
    assert "not verified" not in result.output


@respx.mock
def test_explicit_verify_rollout_keeps_waiting_when_status_is_unavailable(logged_in, monkeypatch):
    _mock_server_pool_dashboard()
    sleeps: list[float] = []
    monkeypatch.setattr(
        "openbase_cli.commands.releases_commands.time.sleep", lambda delay: sleeps.append(delay)
    )
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(200, json=[_run("succeeded")])
    )
    respx.get(f"{API}/stacks/stack-1/status/").mock(
        side_effect=[_unavailable_status(), _stack_status("new-tag")]
    )

    result = _invoke("--verify-rollout", "--timeout", "120")

    assert result.exit_code == 0, result.output
    assert "ECS rollout is stable" in result.output
    # Rollout checks refresh live AWS status server-side, so they are polled
    # at no more than one per 30 seconds even with a 0.1 s --poll-interval.
    assert sleeps == [30.0]
