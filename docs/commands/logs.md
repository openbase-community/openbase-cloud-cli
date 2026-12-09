# logs

Display recent logs for an app, Heroku-style, with optional tailing.

For a Django app, Openbase Cloud reads the server stack's caddy, web, worker,
and scheduler log groups. For a Next.js app, it shows the latest build's log
(lines marked `build:` and `deploy:`) when that build ran inside the window,
followed by the app's server-side runtime lines (`web:`). Without `--tail`,
this prints one snapshot and exits.

## Usage

```bash
openbase logs -a my-app                 # last 15 minutes, one snapshot
openbase logs -a my-app -n 60           # last 60 minutes
openbase logs -a my-app --lines 200     # show up to 200 lines
openbase logs -a my-app --errors        # only likely error events
openbase logs -a my-app --tail          # stream new lines (Ctrl-C to stop)
openbase logs -a my-site --build latest # Next.js: the last build's log, whatever its age
openbase logs -a my-site --build 48     # Next.js: one build's log, by build number
```

## Options

| Option | Description | Default |
|---|---|---|
| `-a`, `--app NAME` | Target app (or set `OPENBASE_APP`) | — |
| `-n`, `--num MINUTES` | Show lines from the last `MINUTES` minutes | `15` |
| `--lines N` | Maximum lines to show | `100` |
| `--errors` | Only show likely error events | off |
| `-t`, `--tail` | Continuously stream new lines until Ctrl-C | off |
| `--build BUILD` | Next.js apps: show one build's log, by build number or `latest` (not with `--tail`) | — |

## Next.js Build Logs

Each release of a Next.js app is one build. A release that fails names its
build number ("Build 48 failed"), and `openbase logs --build 48` prints
that build's log. `--build latest` prints the most recent build's log however
long ago it ran, which is the quickest way to see why the last deploy failed.
Only the end of a very long build log is returned (the last megabyte), since
that is where a failure is reported.

## How Tailing Works

The logs endpoint is a windowed pull, not a live stream. With `--tail`, the CLI
re-queries every few seconds and prints only lines it has not shown yet,
de-duplicating on a rolling window so repeated windows do not reprint. Press
Ctrl-C to stop.

## Related

- [`ps`](ps.md) — current stack status
- [`releases`](releases.md) — recent deploy runs
