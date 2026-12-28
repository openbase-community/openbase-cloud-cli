# releases

List recent deploy runs (releases) for an app.

Openbase Cloud deploys are push-to-deploy: pushing to an app's connected branch creates a run. Use `releases` to inspect history or `releases wait` to block until one commit finishes.

## Usage

```bash
openbase releases -a my-app
openbase releases -a my-app -n 30
openbase releases -a my-app --json
openbase releases cancel RUN_ID      # cancel a queued run that has not started
openbase releases rollback -a my-app # go back to the last release that ran different code
FULL_COMMIT_SHA="$(git rev-parse HEAD)"
openbase releases wait -a my-app --commit "$FULL_COMMIT_SHA" --operation deploy
openbase releases wait -a my-app --commit "$FULL_COMMIT_SHA" --operation deploy --no-verify-rollout
openbase releases wait -a my-app --commit "$SHA_PUSHED_FIRST" --commit "$SHA_PUSHED_SECOND" --operation deploy
```

`releases wait` matches the full commit SHA and operation. It exits successfully only when that release succeeds; a failed, superseded, overtaken, or timed-out release exits nonzero. Use `--operation frontend_deploy` for an attached frontend-only release.

Repeat `--commit` when one burst of pushes (for example a multi-repo promotion) triggers the same operation several times. The platform coalesces such a burst and may supersede some of the pushes; the wait follows the newest release among the given commits that was not superseded, and still fails if a push outside the set overtakes them.

Server deploys start ECS asynchronously after CodeBuild, so the old containers keep serving for a few minutes after the release itself succeeds. For a deploy to a server pool, `releases wait` therefore also waits until every reported ECS service is running the expected image, has completed its rollout, has its desired task count, and has no pending tasks. Pass `--no-verify-rollout` to return as soon as the release succeeds. If the API repeatedly cannot report live ECS status for the pool, the default wait says the rollout was not verified and still exits successfully; an explicit `--verify-rollout` keeps waiting until the status is available or the timeout passes.

A Next.js app's release is one build, and the release finishes when that build does: it succeeds only once the build has been built and deployed, and fails with it. A failed release names the build ("Build 48 failed"); read its log with [`openbase logs --build 48`](logs.md).

## Canceling a queued run

`openbase releases cancel RUN_ID` cancels a run that is still queued (the `ID`
column of `openbase releases`). The run ends as `superseded`, which is not a
failure: no failure mail is sent and `releases wait` reports it as superseded.
A run that has started can no longer be canceled, and runs that add or remove
an app are never cancelable, since stopping one would leave the app
half-changed. Canceling a config sync keeps the config changes saved; they go
live with the pool's next run.

## Rolling back

`openbase releases rollback` puts a server app back on the last release that ran different code. It first says which release comes back, with the time it was built and its commit, and starts only after you answer yes. In a script, pass `--yes`.

- **Only the code goes back.** Settings, secrets and the database stay as they are now. Releases that only changed settings are passed over; to undo a settings change, change the setting back.
- **It covers the whole server pool:** apps that share a pool go back together.
- **It lasts until the next release.** A push or a settings change puts your newest code live again.
- **If the older code does not start,** the live release stays up and the run fails with the reason.
- **If another release went live between the question and the start,** nothing is changed. Ask again.
- **Older builds are deleted after a while.** If the build is gone, the command says so and changes nothing; release the earlier commit again instead.

## Output

A table, newest first:

| Column | Description |
|---|---|
| ID | Run ID, for `releases cancel` |
| WHEN | Run creation time |
| OPERATION | Deploy, rollback, sync, teardown, etc. |
| STATUS | Run status |
| REF | Git ref and short commit (e.g. `main@a1b2c3d`) |
| AGENT | Who triggered the run — an agent/thread UUID, or `human` |
| SUMMARY | Short run summary, when present |

Attribution comes from the caller's agent/thread ID. Codex is detected automatically, and other callers can set `AGENT_SESSION_ID` explicitly (see [Configuration](../configuration.md)); mutations made without an available ID are recorded as `human`.

## Options

| Option | Description | Default |
|---|---|---|
| `-a`, `--app NAME` | Target app (or set `OPENBASE_APP`) | — |
| `-n`, `--num N` | Maximum number of runs to show | `15` |
| `--json` | Output the raw runs JSON | — |

### `rollback` options

| Option | Description | Default |
|---|---|---|
| `-a`, `--app NAME` | Target app (or set `OPENBASE_APP`) | — |
| `-y`, `--yes` | Answer yes to the question, for scripts | — |

### `wait` options

| Option | Description | Default |
|---|---|---|
| `-a`, `--app NAME` | Target app (or set `OPENBASE_APP`) | — |
| `--commit SHA` | Full commit SHA to wait for; repeatable for a burst of pushes | required |
| `--operation deploy\|frontend_deploy` | Release operation triggered by the commit | required |
| `--verify-rollout/--no-verify-rollout` | Verify the expected image and live ECS rollout after release success | on for `deploy` to a server pool, otherwise off |
| `--timeout SECONDS` | Maximum wait time | `1800` |
| `--poll-interval SECONDS` | Delay between API checks | `10` |

## Related

- [`ps`](ps.md) — current stack and live service status
- [`logs`](logs.md) — application runtime logs
