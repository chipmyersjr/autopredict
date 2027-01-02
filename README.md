# AutoPredict

AutoPredict is a college football and basketball betting simulator with Random, Agent, and locally trained NCAA Basketball Elo strategies, saved simulations and bet history.

## Run locally

Open Docker Desktop, then run Make commands from the repository root:

```sh
make build
```

After changing branches or pulling migrations, run `ENV_FILE="$HOME/.config/autopredict/runtime.env" make build`. This rebuilds services, runs the single initialization container, and starts the API and durable worker against the upgraded schema. Back up retained data before upgrading. The API liveness check is `/api/health`. Readiness and worker startup compare the database revision with the checked-out Alembic head. A schema mismatch requires initialization.

To use a private settings file outside the project, run `export ENV_FILE="$HOME/.config/autopredict/runtime.env"` in your terminal before using Make. All Make commands use that file; without the override they use the local development `.env`.

| Command | What it does |
| --- | --- |
| `make build` / `make up` | Build images, start PostgreSQL, migrate and seed, and start the apps and durable worker. |
| `make dev` | Start the development stack with the same cached build, migrations, and seeds as `make build`. |
| `make down` | Stop all services and preserve database data. |
| `make logs` | Follow service logs; Ctrl+C exits logs without stopping services. |
| `make status` | Show container status and health. |
| `make db` | Start PostgreSQL only. |
| `make migrate` | Apply database migrations after the initial build. |
| `make seed` | Load demo games, the shared strategies, and the local user while preserving existing records. |
| `make help` | List common commands. |
| `make ralph-preview` / `make ralph` | Preview or run the verified task loop; see [Ralph instructions](ralph/README.md). |

Initialization runs `alembic upgrade head` before `python -m app.seed_strategy`
and explicitly seeds Random Strategy, FootballAnalysisExpert and BasketballExpert,
including their V1 configurations. It also seeds the Elo Rating strategy,
whose first version comes from successful training. For an existing database,
use `make build` to stop the running services, migrate and seed before restarting
the API and worker. Repeated seeding preserves existing identity
records, published versions and saved Runs. Both agents share the Brave allowance;
the standard seed retains the football identity used as its quota lock anchor.
Strategy selection remains manual and independent of league selection.

## Open the app

- [Frontend home page](http://127.0.0.1:5173/)
- [Swagger API docs](http://127.0.0.1:8000/docs)

## NCAA Basketball setup and verification

Request a free [CollegeBasketballData key](https://collegebasketballdata.com/key)
for schedules, results and historical enrichment. If you already have a
CollegeFootballData account, use the same email to retrieve the shared key. The
local shared CBBD/CFBD budget defaults to 900 calls per month with 150 protected
for recurring refresh. Reuse your existing [Odds API key](https://the-odds-api.com/)
or use its free plan for current spreads. Public hoopR imports and training
against stored results run without provider keys. Keep your existing football
and Brave Search settings for those workflows.

From the repository root, locate your private settings file and preserve any
existing database and provider settings. Create the file only if it is missing.
If migrating from the repository's local settings, the command below copies
those values into the new private file.

```sh
export ENV_FILE="${ENV_FILE:-$HOME/.config/autopredict/runtime.env}"
printf 'Editing %s\n' "$ENV_FILE"
if [ ! -e "$ENV_FILE" ]; then
  (umask 077
   mkdir -p "$(dirname "$ENV_FILE")"
   if [ -f .env ]; then cp .env "$ENV_FILE"
   else cp .env.example "$ENV_FILE"; fi)
fi
chmod 600 "$ENV_FILE"
nano "$ENV_FILE"
```

Set `CBBD_API_KEY` and `ODDS_API_KEY` once each in that file. Keep keys out of
source control, browser settings, screenshots, and release evidence. Export
`ENV_FILE` again when opening a new terminal. With Docker Desktop running, use
`make build` for an upgrade that includes migrations. For settings changes on
the current schema, recreate the API and worker using the same Compose project
and settings file as the running stack.

```sh
docker compose --env-file "$ENV_FILE" up -d --force-recreate backend worker
make status
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS http://127.0.0.1:8000/api/ready
for service in backend worker; do
  docker compose --env-file "$ENV_FILE" exec -T "$service" python -c 'import os
for key in ("CBBD_API_KEY", "ODDS_API_KEY"):
    print(key, "set" if os.getenv(key, "").strip() else "missing")'
done
```

The Compose API and worker share the `model_artifacts` volume at
`/var/lib/autopredict/models`. Preserve this volume alongside PostgreSQL data
when recreating containers or restoring saved model versions. The backend
image installs the pinned CPU XGBoost stack for Linux amd64 and arm64.

The presence check prints only key names and whether each is set. Verify validity by selecting **NCAA
Basketball** and clicking **Refresh** in Games. Inspect the separate schedule
and odds outcomes and the **Next 7 days** window. Record dates covered, missing
games or spreads, and provider outcome reasons. Missing or rejected keys affect
their own provider stages. Saved reads and public imports remain available.

In **Data Management**, click **Sync Historical Data** to start a sync. The
worker checks recent seasons first. For a small credentialed smoke test, use
a disposable instance and cancel after the first few partitions commit. Record
the job ID, status, row counts and coverage gaps. Provider quota is independent
of the release check and remains in effect.

Once enough results are stored, open **Strategy Manager**, select **Elo Rating**
and choose **Train Model**. Then open **Games → Create simulated run**, select
Elo Rating and the trained version, and select an eligible game with a stored
spread. Confirm the version in Finalize, execute the simulation and reopen its
saved Run details. Record the artifact and saved run IDs.

For the disposable browser route, run the existing browser check with the
production worker enabled. This uses fictional results and stored quotes.

```sh
(
export COMPOSE_PROJECT_NAME=autopredict-elo-check POSTGRES_PORT=55432
ENV_FILE=.env.example make db
ENV_FILE=.env.example docker compose --env-file .env.example \
  -f docker-compose.yml -f ralph/slice4-checks.compose.yml build ralph-browser
ENV_FILE=.env.example docker compose --env-file .env.example \
  -f docker-compose.yml -f ralph/slice4-checks.compose.yml run --rm --no-deps \
  -e CBBD_API_KEY= -e CFBD_API_KEY= -e ODDS_API_KEY= -e BRAVE_SEARCH_API_KEY= \
  -e OLLAMA_API_KEY= -e OLLAMA_HOST=http://127.0.0.1:9 -e OLLAMA_MODEL=ralph-test-model \
  ralph-browser python /checks/browser_check.py --live --backend-arg=--agent-worker
)
```

The Elo browser test migrates its own database, trains two versions, executes
an older pinned version through the real API and worker, verifies the saved
Run, and captures desktop and mobile picker screenshots.

### Personal Monitor panels

Append these entries to the existing AutoPredict dashboard's `panels` list.
The start counters read the corresponding `*_started` event. The status bars
and mean-duration gauges read `*_result`. Restart Monitor after installing the
updated dashboard.

```yaml
  - id: historical_sync_starts
    title: Historical sync attempts started
    type: counter
    query: {event: historical_sync_started}
    aggregation: count
  - id: historical_sync_outcomes
    title: Historical sync outcomes
    type: bar
    query: {event: historical_sync_result}
    aggregation: count
    group_by: attributes.status
  - id: historical_sync_duration
    title: Mean historical sync duration
    type: gauge
    unit: ms
    query: {event: historical_sync_result}
    aggregation: avg
    field: attributes.duration_ms
  - id: elo_training_starts
    title: Elo training attempts started
    type: counter
    query: {event: elo_training_started}
    aggregation: count
  - id: elo_training_outcomes
    title: Elo training outcomes
    type: bar
    query: {event: elo_training_result}
    aggregation: count
    group_by: attributes.status
  - id: elo_training_duration
    title: Mean Elo training duration
    type: gauge
    unit: ms
    query: {event: elo_training_result}
    aggregation: avg
    field: attributes.duration_ms
```

The worker emits a start after verifying ownership and emits a result after
committing the outcome. The string fields `job_id` (durable UUID), `operation_id`
(unique attempt identifier), `league` and `status` are on both events. A
reclaimed job keeps its job ID and starts a new attempt with its own operation
ID. Starts carry `running`. Historical results carry `complete`, `partial`,
`quota_paused` or `failed`. Elo results carry `completed` or `failed`.
Worker interruption, lost ownership or cancellation through the API can
leave a start without a result. The job API holds the durable status.

`duration_ms` is a numeric monotonic elapsed time for a single observed
attempt through the worker's commit. The mean includes all known numeric
results in Monitor's selected time window. An empty sample is unavailable.
Counts describe retained events and can differ from unique jobs or account
usage.

Fictional events for the panel inputs:

```text
MONITOR {"version":1,"timestamp":"2026-12-31T18:00:00.000Z","app":"autopredict","level":"INFO","event":"historical_sync_started","detail":"Historical sync started","attributes":{"job_id":"00000000-0000-0000-0000-000000000001","operation_id":"10000000000000000000000000000001","league":"ncaab","status":"running"}}
MONITOR {"version":1,"timestamp":"2026-12-31T18:00:01.250Z","app":"autopredict","level":"INFO","event":"historical_sync_result","detail":"Historical sync finished","attributes":{"job_id":"00000000-0000-0000-0000-000000000001","operation_id":"10000000000000000000000000000001","league":"ncaab","status":"partial","duration_ms":1250}}
MONITOR {"version":1,"timestamp":"2026-12-31T18:01:00.000Z","app":"autopredict","level":"INFO","event":"elo_training_started","detail":"Elo training started","attributes":{"job_id":"00000000-0000-0000-0000-000000000002","operation_id":"10000000000000000000000000000002","league":"ncaab","status":"running"}}
MONITOR {"version":1,"timestamp":"2026-12-31T18:01:00.075Z","app":"autopredict","level":"INFO","event":"elo_training_result","detail":"Elo training finished","attributes":{"job_id":"00000000-0000-0000-0000-000000000002","operation_id":"10000000000000000000000000000002","league":"ncaab","status":"completed","duration_ms":75}}
```

## Settlement handoff

Run creation accepts durable work: POST returns a queued Run with empty Bets.
Replay the same creation key to recover it; poll `GET /api/runs/{id}/execution`
and reload Run/Bets after terminal execution. All strategies use the worker;
pending/failed execution cannot settle. The old decisions preview returns 410.

Agent inference uses native Ollama at `OLLAMA_HOST` (default
`http://host.docker.internal:11434`) and `OLLAMA_MODEL` (default `gpt-oss:20b`).
Install/start the model separately on the host; the app never pulls models.
Set `BRAVE_SEARCH_API_KEY` in your private runtime settings for Agent research.
In the Brave Search dashboard set paid monthly usage to $0 and turn off auto-reload.
Run `make dev` after changing keys. Every outgoing search counts against both
a Run limit of three requests per selected game and a shared allowance of 1,000 searches per Pacific calendar month.
At midnight Pacific time (America/Los_Angeles), the cumulative allowance increases to `floor(1000 × day of month / days in month)`.
For example, December 30 allows 967 reservations, leaving 67 available if December usage is 900.
For the UTC-to-Pacific upgrade, use `make build` to stop the worker while its
saved search reservations are re-bucketed. The shared cap covers workers using
this database. Brave's account limit also
covers other apps and keys. Random Strategy uses no search credits.

Send `POST /api/runs/{id}/settle` with no body to resolve saved Bets against
stored completed games with final scores; canceled games void Bets. This never
refreshes providers. Missing final scores stay pending. Retry after a lost
response, then reload `GET /api/runs/{id}` and `/api/runs/{id}/bets`: terminal
outcomes, timestamps and evidence are preserved without regrading. Creation-key
replays return the same simulation with current outcomes.

Profit uses saved stake/price/line and Decimal rounding once per Bet to cents.
Current bankroll is starting bankroll plus realized profit; available bankroll
also subtracts open stakes. ROI is a ratio (not a percentage). Four 10.00 Bets
on a 100.00 Run, with a win at 1.9500, loss, push and pending Bet, yield profit
-0.50, current 99.50, available 89.50 and ROI -0.0050. Voiding the pending Bet
finishes at 99.50. Dashboard bankroll totals sum independent simulations.

For disposable acceptance, start `frontend/tests/support/live_backend.py` with
`--metadata /tmp/browser.json --port 8017 --origin http://127.0.0.1:5187`
using the backend Python environment and blank provider keys. It migrates a
generated `autopredict_browser_*` database, seeds fictional current-week future
games with zero lines and 1.9500 prices, and removes the database/metadata on
termination. Create a Run through HTTP first. Then invoke the same helper with
`--metadata /tmp/browser.json --finalize-run RUN_UUID --results /tmp/results.json`.
Results are a JSON object keyed by known Run game UUIDs, each containing
`status` (`completed` or `canceled`), `home_score` and `away_score` (nonnegative
integers or null, permitting missing-score tests). Inspect saved sides to choose
win/loss scores; equal scores push these zero lines. `--mutate-run RUN_UUID`
still changes current labels/quotes and moves games into history for snapshot
checks. Neither helper writes Bet outcomes or exposes a production score API.
Remove caller-created results files afterward; never use development records.

Add `--agent-worker` to start the production durable worker with injected native
Ollama mock transport and controlled Brave Search responses. Readiness is reported
only after API and worker startup; metadata includes `worker_pid`. Terminating
that child exercises restart/recovery against the same disposable database.
Fixture exit stops its worker and API and drops the generated database.

`RUN_POSTGRES_TESTS=1` enables the backend regression suite, including a real
HTTP create/finalize/settle/reload test and fixture cleanup checks. Actual
provider final confirmation and Refresh coverage require the separate
credentialed check.

## NCAA Football ingress handoff

After setup, use `make build` for existing databases. Configure server-side
`CFBD_API_KEY` and `ODDS_API_KEY` in your settings file and recreate the backend
after changes (`docker compose up -d --force-recreate backend`, with `ENV_FILE`
exported if used). Leave both blank for the missing-key check below. Use free
accounts only; unavailable free access is a recorded integration gap, never an
upgrade or a reason to fabricate data.

`GET /api/games?window=current` reads saved data only. Explicitly send
`POST /api/games/refresh` with no body or query to import the current Pacific
Monday–Sunday window, requiring both teams FBS. There is no background refresh,
automatic retry, or prior-week catch-up. The 45-second bounded operation allows
one writer across tabs. Of 20 shared attempts/week, 2 are reserved until Sunday;
accepted provider work consumes an attempt even on failure, with a 60-second
cooldown. Preflight rejection consumes none. Monthly provider accounting is
separate: a 10% reserve targets at most 900 CFBD calls / 450 Odds API credits.
External key use can exhaust these earlier; unknown provider reset times remain
unknown, and Monday does not reset provider allowance. No eligible upcoming games
means no odds request.

Frontend handoff: disable Refresh while pending, show one popup using `message`,
and reload the stored current-week GET whenever `data_changed` is true, including
partial failure. Use a generic failure popup for transport errors without an
envelope. No status polling is needed. HTTP 200 includes finished failures;
429 means preflight weekly/cooldown/provider rejection, 409 an active refresh,
503 unavailable database, and 422 invalid input. Inspect `success` and `reason`.
Representative envelopes (UUIDs/times/counts vary; examples assume Saturday):

```json
{"success":true,"reason":"refreshed","message":"Refresh successful. 19 refreshes remaining this week. 2 are reserved until Sunday.","remaining_refreshes":19,"reserved_for_sunday":2,"retry_at":null,"data_changed":true,"run_id":"00000000-0000-0000-0000-000000000001"}
{"success":false,"reason":"partial_failure","message":"Refresh failed to update all data. Successful updates were saved; failed stages kept saved data. 19 refreshes remaining this week. 2 are reserved until Sunday. Games/results updated. Spreads: Refresh failed: provider request failed or timed out. Saved data remains available.","remaining_refreshes":19,"reserved_for_sunday":2,"retry_at":null,"data_changed":true,"run_id":"00000000-0000-0000-0000-000000000002"}
{"success":false,"reason":"sunday_reserve","message":"Refresh failed: the remaining 2 refreshes are reserved until Sunday. 2 refreshes remaining this week. 2 are reserved until Sunday.","remaining_refreshes":2,"reserved_for_sunday":2,"retry_at":"2026-11-15T08:00:00Z","data_changed":false,"run_id":null}
```

CFBD owns status: explicit final/completed plus both valid scores is required for
completion; elapsed kickoff never implies completion. Unknown/postponed states
are quarantined. Saved scheduled status can remain after kickoff, when new
selections become unavailable. Quotes use one bookmaker's paired opposite lines
(including zero), Decimal `ROUND_HALF_UP` to 2 line / 4 price places, and finite
prices greater than one. Keep the prior valid book or choose the smallest stable
book key. Failed calls preserve quotes; successful scope responses without usable
quotes remove availability. Observations/provenance and existing bets are retained;
settlement is separate.

### Verification and pending manual checks

Automated tests use fake keys/mock transports and disposable PostgreSQL databases,
including concurrent admission/fencing, migration drift, and full/partial/error
responses. Run the runner's configured PostgreSQL-enabled backend suite for
verification; operational results belong in its plan evidence. These tests do
not establish real HTTP deployment or free-account access.

**Pending — CHIP's manual missing-key HTTP smoke test:** with both keys blank,
recreate the backend, confirm `curl -i http://127.0.0.1:8000/api/ready` returns 200,
then run `curl -i -X POST http://127.0.0.1:8000/api/games/refresh` without a body.
With no active refresh or weekly restriction, expect HTTP 200 and exactly:
`success=false`, `reason="configuration_error"`, `retry_at=null`,
`data_changed=false`, a non-null UUID `run_id`, and unchanged
`remaining_refreshes=N` (20 for an unused week). `reserved_for_sunday=R` is
`min(2,N)` before Sunday, otherwise 0. The exact message is
`Refresh failed: provider credentials are missing or were rejected. N refreshes remaining this week.`
plus ` R are reserved until Sunday.` when R is nonzero. No provider calls or
reservations should occur. Repeat the POST: the count stays unchanged, with no
new cooldown. Compare stored GET results before/after; they must be unchanged.
Existing active/weekly restrictions take precedence; do not delete ledgers to
force this check.

**Pending — later credentialed verification:** CHIP configures free keys and
performs one deliberate refresh after restrictions permit. Record actual status,
safe envelope, stored FBS games/results/paired quotes and quota headers/account
metadata; an empty week legitimately skips odds and does not verify odds access.
Record denied features, unmatched items, partial updates or unknown reset timing
accurately, retaining saved data without buying access. Neither manual check has
been performed by this implementation loop; never record keys or raw credentials
in evidence.
