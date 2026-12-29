from __future__ import annotations

import json

import httpx
import respx
from click.testing import CliRunner

from openbase_cli.cli import main
from tests.conftest import TEST_HOST

API = f"{TEST_HOST}/api/openbase/deployment"

DASHBOARD = {
    "projects": [
        {
            "title": "Acme",
            "resources": [
                {
                    "id": "res-1",
                    "display_name": "api",
                    "resource_type": "server",
                    "deployment_status": "deployed",
                    "stack": {"id": "stack-1", "status": "healthy", "aws_region": "us-east-1"},
                    "hostnames": [{"hostname": "api.acme.com"}],
                },
            ],
        }
    ],
    "stacks": [],
}


def _mock_dashboard():
    respx.get(f"{API}/dashboard/").mock(return_value=httpx.Response(200, json=DASHBOARD))


@respx.mock
def test_apps_lists(logged_in):
    _mock_dashboard()
    result = CliRunner().invoke(main, ["apps"])
    assert result.exit_code == 0, result.output
    assert "api" in result.output
    assert "Acme" in result.output


@respx.mock
def test_apps_json(logged_in):
    _mock_dashboard()
    result = CliRunner().invoke(main, ["apps", "--json"])
    assert result.exit_code == 0, result.output
    assert '"stack_id": "stack-1"' in result.output


@respx.mock
def test_logs_snapshot(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/logs/").mock(
        return_value=httpx.Response(200, json={"lines": ["boom 1", "boom 2"]})
    )
    result = CliRunner().invoke(main, ["logs", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "boom 1" in result.output
    assert "boom 2" in result.output


NEXTJS_DASHBOARD = {
    "projects": [
        {
            "title": "Acme",
            "resources": [
                {
                    "id": "res-web",
                    "display_name": "web",
                    "resource_type": "nextjs",
                    "deployment_status": "deployed",
                    "stack": {"id": "stack-web", "stack_type": "amplify-nextjs"},
                    "hostnames": [{"hostname": "acme.com"}],
                },
            ],
        }
    ],
    "stacks": [],
}


def _mock_nextjs_logs(lines):
    respx.get(f"{API}/dashboard/").mock(return_value=httpx.Response(200, json=NEXTJS_DASHBOARD))
    return respx.get(f"{API}/stacks/stack-web/logs/").mock(
        return_value=httpx.Response(200, json={"lines": lines})
    )


@respx.mock
def test_logs_build_asks_for_one_builds_log(logged_in):
    route = _mock_nextjs_logs(["build: Build 48 SUCCEED", "build: done"])

    result = CliRunner().invoke(main, ["logs", "-a", "web", "--build", "48"])

    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["build"] == "48"
    assert "build: done" in result.output


@respx.mock
def test_logs_without_build_sends_no_build_parameter(logged_in):
    route = _mock_nextjs_logs(["web: ready"])

    result = CliRunner().invoke(main, ["logs", "-a", "web"])

    assert result.exit_code == 0, result.output
    assert "build" not in route.calls.last.request.url.params


@respx.mock
def test_logs_points_a_quiet_nextjs_app_at_its_last_build(logged_in):
    _mock_nextjs_logs([])

    result = CliRunner().invoke(main, ["logs", "-a", "web"])

    assert result.exit_code == 0, result.output
    # The hint is printed through the console, which wraps long lines.
    assert "openbase logs --build latest" in " ".join(result.output.split())


@respx.mock
def test_logs_reports_a_build_with_no_log(logged_in):
    _mock_nextjs_logs([])

    result = CliRunner().invoke(main, ["logs", "-a", "web", "--build", "999"])

    assert result.exit_code == 0, result.output
    assert "No log found for build 999" in result.output


@respx.mock
def test_logs_build_cannot_be_tailed(logged_in):
    route = _mock_nextjs_logs([])

    result = CliRunner().invoke(main, ["logs", "-a", "web", "--build", "latest", "--tail"])

    assert result.exit_code != 0
    assert "--tail" in result.output
    assert not route.called


@respx.mock
def test_logs_uses_since_minutes(logged_in):
    _mock_dashboard()
    route = respx.get(f"{API}/stacks/stack-1/logs/").mock(
        return_value=httpx.Response(200, json={"lines": []})
    )
    result = CliRunner().invoke(main, ["logs", "-a", "api", "-n", "42"])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["since_minutes"] == "42"


@respx.mock
def test_run_command_posts_oneoff_command(logged_in):
    _mock_dashboard()
    route = respx.post(f"{API}/stacks/stack-1/run/").mock(
        return_value=httpx.Response(
            200,
            json={
                "task_arn": "arn:aws:ecs:us-east-1:123:task/projects/run",
                "exit_code": 0,
                "stopped_reason": "",
                "lines": ["System check identified no issues."],
            },
        )
    )

    result = CliRunner().invoke(
        main,
        ["run", "-a", "api", "python", "manage.py", "check"],
    )

    assert result.exit_code == 0, result.output
    assert "System check identified no issues." in result.output
    assert json.loads(route.calls.last.request.content) == {
        "command": ["python", "manage.py", "check"],
        "shell_bin": "/bin/sh",
        "memory": 256,
        # The app it was asked for, for the pool's record.
        "resource_id": "res-1",
    }


@respx.mock
def test_run_command_options_after_command_pass_through(logged_in):
    # Flags that appear after COMMAND starts belong to the remote command, not
    # the CLI: --memory here must reach the app, not resize the task.
    _mock_dashboard()
    route = respx.post(f"{API}/stacks/stack-1/run/").mock(
        return_value=httpx.Response(
            200,
            json={"task_arn": "arn", "exit_code": 0, "stopped_reason": "", "lines": []},
        )
    )

    result = CliRunner().invoke(
        main,
        ["run", "-a", "api", "./script.sh", "--memory", "512", "--shell-bin", "x"],
    )

    assert result.exit_code == 0, result.output
    body = json.loads(route.calls.last.request.content)
    assert body["command"] == ["./script.sh", "--memory", "512", "--shell-bin", "x"]
    assert body["memory"] == 256
    assert body["shell_bin"] == "/bin/sh"


@respx.mock
def test_run_command_missing_exit_code_is_failure(logged_in):
    # A task that never ran to completion reports no exit code; that must not
    # look like success.
    _mock_dashboard()
    respx.post(f"{API}/stacks/stack-1/run/").mock(
        return_value=httpx.Response(
            200,
            json={
                "task_arn": "arn",
                "exit_code": None,
                "stopped_reason": "RESOURCE:MEMORY",
                "lines": [],
            },
        )
    )

    result = CliRunner().invoke(main, ["run", "-a", "api", "true"])

    assert result.exit_code != 0
    assert "did not run to completion" in result.output
    assert "RESOURCE:MEMORY" in result.output


@respx.mock
def test_logs_strips_terminal_escape_sequences(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/logs/").mock(
        return_value=httpx.Response(
            200,
            json={"lines": ["web: \x1b]0;pwned\x07\x1b[2Jhello\tworld"]},
        )
    )

    result = CliRunner().invoke(main, ["logs", "-a", "api"])

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "\x07" not in result.output
    # Tabs survive (Rich renders them as spaces); the text is intact.
    assert "hello" in result.output
    assert "world" in result.output


@respx.mock
def test_status(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/status/").mock(
        return_value=httpx.Response(
            200, json={"status": "healthy", "aws_region": "us-east-1", "latest_run": {}}
        )
    )
    result = CliRunner().invoke(main, ["ps", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "healthy" in result.output


@respx.mock
def test_config_hides_secrets(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"key": "DEBUG", "is_secret": False, "value": "false"},
                {"key": "SECRET_KEY", "is_secret": True, "value": None},
            ],
        )
    )
    result = CliRunner().invoke(main, ["config", "-a", "api", "--confirm"])
    assert result.exit_code == 0, result.output
    assert "DEBUG" in result.output and "false" in result.output
    assert "secret" in result.output.lower()


@respx.mock
def test_config_full_listing_warns_but_proceeds_when_non_interactive(logged_in):
    _mock_dashboard()
    route = respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "DEBUG", "is_secret": False, "value": "false"}]
        )
    )
    result = CliRunner().invoke(main, ["config", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "Deprecated" in result.output and "config get" in result.output
    assert "DEBUG" in result.output and "false" in result.output
    assert route.called


@respx.mock
def test_config_full_listing_with_confirm_does_not_warn(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "DEBUG", "is_secret": False, "value": "false"}]
        )
    )
    result = CliRunner().invoke(main, ["config", "-a", "api", "--confirm"])
    assert result.exit_code == 0, result.output
    assert "Deprecated" not in result.output


@respx.mock
def test_config_full_listing_prompts_on_tty_and_aborts_on_no(logged_in, monkeypatch):
    _mock_dashboard()
    route = respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(200, json=[])
    )
    monkeypatch.setattr("openbase_cli.commands.config_commands._stdin_is_interactive", lambda: True)
    result = CliRunner().invoke(main, ["config", "-a", "api"], input="n\n")
    assert result.exit_code != 0
    assert "SURE" in result.output
    assert not route.called


@respx.mock
def test_config_get_prints_bare_value_for_single_key(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"key": "DEBUG", "is_secret": False, "value": "false"},
                {"key": "SECRET_KEY", "is_secret": True, "value": None},
            ],
        )
    )
    result = CliRunner().invoke(main, ["config", "get", "-a", "api", "DEBUG"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "false"


@respx.mock
def test_config_get_masks_secrets_and_labels_multiple_keys(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"key": "DEBUG", "is_secret": False, "value": "false"},
                {"key": "SECRET_KEY", "is_secret": True, "value": None},
            ],
        )
    )
    result = CliRunner().invoke(main, ["config", "get", "-a", "api", "DEBUG", "SECRET_KEY"])
    assert result.exit_code == 0, result.output
    assert "DEBUG=false" in result.output
    assert "SECRET_KEY=(secret" in result.output


@respx.mock
def test_config_get_missing_key_exits_nonzero(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "DEBUG", "is_secret": False, "value": "false"}]
        )
    )
    result = CliRunner().invoke(main, ["config", "get", "-a", "api", "NOPE"])
    assert result.exit_code == 1
    assert "NOPE is not set" in result.output


@respx.mock
def test_config_get_json_outputs_requested_keys_with_null_secrets(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"key": "DEBUG", "is_secret": False, "value": "false"},
                {"key": "SECRET_KEY", "is_secret": True, "value": None},
                {"key": "OTHER", "is_secret": False, "value": "x"},
            ],
        )
    )
    result = CliRunner().invoke(
        main, ["config", "get", "-a", "api", "--json", "DEBUG", "SECRET_KEY"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"DEBUG": "false", "SECRET_KEY": None}


@respx.mock
def test_config_set_falls_back_to_per_key_calls_on_older_servers(logged_in):
    _mock_dashboard()
    respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(return_value=httpx.Response(404))
    respx.get(f"{API}/resources/res-1/config-vars/").mock(return_value=httpx.Response(200, json=[]))
    route = respx.post(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(200, json={"key": "FOO", "value": "bar"})
    )

    result = CliRunner().invoke(main, ["config", "set", "-a", "api", "FOO=bar"])

    assert result.exit_code == 0, result.output
    body = json.loads(route.calls.last.request.content)
    assert body == {"key": "FOO", "value": "bar", "is_secret": False}


@respx.mock
def test_config_set_legacy_fallback_overwrites_existing_var(logged_in):
    _mock_dashboard()
    respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(return_value=httpx.Response(404))
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "FOO", "id": "cv-1", "is_secret": False, "value": "old"}]
        )
    )
    delete = respx.delete(f"{API}/config-vars/cv-1/").mock(return_value=httpx.Response(204))
    post = respx.post(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(200, json={"key": "FOO", "value": "new"})
    )

    result = CliRunner().invoke(main, ["config", "set", "-a", "api", "FOO=new"])

    assert result.exit_code == 0, result.output
    assert delete.called  # old var removed before recreate
    assert json.loads(post.calls.last.request.content)["value"] == "new"


_BATCH_NOTICE = {
    "run_id": "run-1",
    "run_status": "pending",
    "coalesced": False,
    "folded_changes": 0,
    "starts_after": "2026-12-24T12:01:00+00:00",
    "pool_runs_ahead": 0,
    "restarts_pool": True,
    "message": "Queued one config sync, which rebuilds and restarts every app on this server pool.",
}


@respx.mock
def test_config_set_sends_every_pair_in_one_batch(logged_in):
    _mock_dashboard()
    route = respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(
        return_value=httpx.Response(200, json={"message": "ok", "deployment": _BATCH_NOTICE})
    )

    result = CliRunner().invoke(main, ["config", "set", "-a", "api", "FOO=bar", "BAZ=qux"])

    assert result.exit_code == 0, result.output
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == {
        "set": [
            {"key": "FOO", "value": "bar", "is_secret": False},
            {"key": "BAZ", "value": "qux", "is_secret": False},
        ],
        "unset": [],
        "start_now": False,
    }
    assert "restarts every app" in result.output
    assert "openbase releases cancel run-1" in result.output


@respx.mock
def test_config_set_now_starts_the_run_at_once(logged_in):
    _mock_dashboard()
    route = respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(
        return_value=httpx.Response(
            200, json={"deployment": {**_BATCH_NOTICE, "starts_after": None}}
        )
    )

    result = CliRunner().invoke(
        main,
        ["config", "set", "-a", "api", "--secret-stdin", "TOKEN", "--now"],
        input="stdin-only-secret\n",
    )

    assert result.exit_code == 0, result.output
    assert "stdin-only-secret" not in result.output
    body = json.loads(route.calls.last.request.content)
    assert body["start_now"] is True
    assert body["set"] == [{"key": "TOKEN", "value": "stdin-only-secret", "is_secret": True}]


@respx.mock
def test_config_unset_sends_one_batch(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "FOO", "id": "cv-1"}, {"key": "BAR", "id": "cv-2"}]
        )
    )
    route = respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(
        return_value=httpx.Response(200, json={"deployment": _BATCH_NOTICE})
    )

    result = CliRunner().invoke(main, ["config", "unset", "-a", "api", "FOO", "BAR", "NOPE"])

    assert result.exit_code == 0, result.output
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content)["unset"] == ["FOO", "BAR"]
    assert "NOPE is not set" in result.output


@respx.mock
def test_releases_cancel_cancels_a_queued_run(logged_in):
    route = respx.post(f"{API}/runs/run-1/cancel/").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": "Run canceled.",
                "run": {"id": "run-1", "operation": "config_sync", "status": "superseded"},
            },
        )
    )

    result = CliRunner().invoke(main, ["releases", "cancel", "run-1"])

    assert result.exit_code == 0, result.output
    assert route.called
    assert "Canceled config_sync run-1" in result.output


@respx.mock
def test_releases_cancel_reports_a_run_that_already_started(logged_in):
    respx.post(f"{API}/runs/run-1/cancel/").mock(
        return_value=httpx.Response(400, json=["This run has already started or finished."])
    )

    result = CliRunner().invoke(main, ["releases", "cancel", "run-1"])

    assert result.exit_code != 0
    assert "already started" in result.output


@respx.mock
def test_config_set_rejects_bad_pair(logged_in):
    _mock_dashboard()
    result = CliRunner().invoke(main, ["config", "set", "-a", "api", "NOEQUALS"])
    assert result.exit_code != 0
    assert "Invalid KEY=VALUE" in result.output


@respx.mock
def test_config_set_legacy_fallback_reads_secret_from_stdin(logged_in):
    _mock_dashboard()
    respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(return_value=httpx.Response(404))
    respx.get(f"{API}/resources/res-1/config-vars/").mock(return_value=httpx.Response(200, json=[]))
    route = respx.post(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(200, json={"key": "TOKEN", "value": None})
    )

    result = CliRunner().invoke(
        main,
        ["config", "set", "-a", "api", "--secret-stdin", "TOKEN"],
        input="stdin-only-secret\n",
    )

    assert result.exit_code == 0, result.output
    assert "stdin-only-secret" not in result.output
    assert json.loads(route.calls.last.request.content) == {
        "key": "TOKEN",
        "value": "stdin-only-secret",
        "is_secret": True,
    }


@respx.mock
def test_config_set_rejects_ambiguous_secret_stdin(logged_in):
    _mock_dashboard()

    result = CliRunner().invoke(
        main,
        ["config", "set", "-a", "api", "--secret-stdin", "TOKEN", "OTHER=value"],
        input="stdin-only-secret\n",
    )

    assert result.exit_code != 0
    assert "cannot be combined" in result.output


@respx.mock
def test_webhook_set(logged_in):
    _mock_dashboard()
    route = respx.put(f"{API}/stacks/stack-1/webhook/").mock(
        return_value=httpx.Response(200, json={"url": "https://h.example/x", "secret": "abc123"})
    )
    result = CliRunner().invoke(main, ["webhook", "set", "-a", "api", "https://h.example/x"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {"url": "https://h.example/x"}
    assert "abc123" in result.output  # secret shown so the user can verify signatures


@respx.mock
def test_webhook_set_with_explicit_secret(logged_in):
    _mock_dashboard()
    route = respx.put(f"{API}/stacks/stack-1/webhook/").mock(
        return_value=httpx.Response(200, json={"url": "https://h.example/x", "secret": "mine"})
    )
    result = CliRunner().invoke(
        main, ["webhook", "set", "-a", "api", "https://h.example/x", "--secret", "mine"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls.last.request.content) == {
        "url": "https://h.example/x",
        "secret": "mine",
    }


@respx.mock
def test_webhook_show(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/webhook/").mock(
        return_value=httpx.Response(200, json={"url": "https://h.example/x", "secret": "abc123"})
    )
    result = CliRunner().invoke(main, ["webhook", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "https://h.example/x" in result.output


@respx.mock
def test_webhook_unset(logged_in):
    _mock_dashboard()
    route = respx.delete(f"{API}/stacks/stack-1/webhook/").mock(
        return_value=httpx.Response(200, json={"detail": "Release webhook removed."})
    )
    result = CliRunner().invoke(main, ["webhook", "unset", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert route.called


@respx.mock
def test_config_unset_legacy_fallback_removes_var(logged_in):
    _mock_dashboard()
    respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(return_value=httpx.Response(405))
    respx.get(f"{API}/resources/res-1/config-vars/").mock(
        return_value=httpx.Response(
            200, json=[{"key": "FOO", "id": "cv-1", "is_secret": False, "value": "bar"}]
        )
    )
    delete = respx.delete(f"{API}/config-vars/cv-1/").mock(return_value=httpx.Response(204))

    result = CliRunner().invoke(main, ["config", "unset", "-a", "api", "FOO"])

    assert result.exit_code == 0, result.output
    assert delete.called


ROLLBACK_PREVIEW = {
    "available": True,
    "image_tag": "20261228105720",
    "built_at": "2026-12-28T10:57:20Z",
    "commits": [{"app": "api", "commit_sha": "b" * 40}],
    "message": "This brings back the code of the release built on December 28, 2026.",
}


def _mock_rollback(preview: dict) -> respx.Route:
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/rollback/").mock(
        return_value=httpx.Response(200, json=preview)
    )
    return respx.post(f"{API}/stacks/stack-1/rollback/").mock(
        return_value=httpx.Response(200, json={"id": "run-9", "operation": "rollback"})
    )


@respx.mock
def test_rollback_says_what_comes_back_and_starts_only_after_a_yes(logged_in):
    route = _mock_rollback(ROLLBACK_PREVIEW)

    refused = CliRunner().invoke(main, ["releases", "rollback", "-a", "api"], input="n\n")
    unanswered = CliRunner().invoke(main, ["releases", "rollback", "-a", "api"], input="")

    assert (refused.exit_code, unanswered.exit_code) == (1, 1)
    assert "the release built on December 28, 2026" in refused.output
    assert not route.called

    agreed = CliRunner().invoke(main, ["releases", "rollback", "-a", "api"], input="y\n")

    assert agreed.exit_code == 0, agreed.output
    assert "run-9" in agreed.output
    # Held to the release that was named.
    assert json.loads(route.calls.last.request.content) == {"image_tag": "20261228105720"}


@respx.mock
def test_rollback_answers_yes_for_a_script_and_still_says_what_it_does(logged_in):
    route = _mock_rollback(ROLLBACK_PREVIEW)

    result = CliRunner().invoke(main, ["releases", "rollback", "-a", "api", "--yes"])

    assert result.exit_code == 0, result.output
    assert "the release built on December 28, 2026" in result.output
    assert "Roll back?" not in result.output
    assert route.called


@respx.mock
def test_rollback_with_nothing_to_go_back_to_starts_nothing(logged_in):
    route = _mock_rollback(
        {"available": False, "image_tag": "", "message": "Its image has been deleted."}
    )

    result = CliRunner().invoke(main, ["releases", "rollback", "-a", "api", "--yes"])

    assert result.exit_code == 1
    assert "Its image has been deleted." in result.output
    assert not route.called


@respx.mock
def test_releases(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/resources/res-1/runs/").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "created_at": "2026-08-12T10:00:00Z",
                    "operation": "deploy",
                    "status": "succeeded",
                    "commit_sha": "abcdef1234",
                    "git_ref": "main",
                    "summary": "ok",
                }
            ],
        )
    )
    result = CliRunner().invoke(main, ["releases", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "deploy" in result.output
    assert "main@abcdef1" in result.output


def test_whoami_requires_login(auth_path):
    # auth_path exists but no credentials file written -> not logged in.
    result = CliRunner().invoke(main, ["whoami"])
    assert result.exit_code == 1
    assert "Not logged in" in result.output


@respx.mock
def test_unknown_app_errors(logged_in):
    _mock_dashboard()
    result = CliRunner().invoke(main, ["logs", "-a", "ghost"])
    assert result.exit_code == 1
    assert "No app named 'ghost'" in result.output


@respx.mock
def test_health_check_shows_platform_default(logged_in):
    _mock_dashboard()
    respx.get(f"{API}/stacks/stack-1/status/").mock(
        return_value=httpx.Response(200, json={"web_health_check_path": ""})
    )
    result = CliRunner().invoke(main, ["health-check", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "/api/csrf/ (platform default)" in result.output


@respx.mock
def test_health_check_sets_path(logged_in):
    _mock_dashboard()
    route = respx.patch(f"{API}/stacks/stack-1/").mock(
        return_value=httpx.Response(200, json={"web_health_check_path": "/healthz"})
    )
    result = CliRunner().invoke(main, ["health-check", "/healthz", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert route.called
    assert "set to /healthz" in result.output
    assert "next infrastructure apply" in result.output


@respx.mock
def test_health_check_unset(logged_in):
    _mock_dashboard()
    respx.patch(f"{API}/stacks/stack-1/").mock(
        return_value=httpx.Response(200, json={"web_health_check_path": ""})
    )
    result = CliRunner().invoke(main, ["health-check", "--unset", "-a", "api"])
    assert result.exit_code == 0, result.output
    assert "platform" in result.output


@respx.mock
def test_validation_error_lists_reach_the_user(logged_in):
    _mock_dashboard()
    respx.post(f"{API}/resources/res-1/config-vars/batch/").mock(
        return_value=httpx.Response(
            400, json={"non_field_errors": ["Each key may appear only once in a batch."]}
        )
    )

    result = CliRunner().invoke(main, ["config", "set", "-a", "api", "A=1", "A=2"])

    assert result.exit_code != 0
    assert "only once" in result.output
