# infra

Deployment infrastructure for the phone upload receiver and the S3 event
trigger Lambda. Kept free and all-in-repo: no servers, no paid hosting, no
extra accounts.

## Phone upload receiver (Lambda Function URL)

Health Auto Export POSTs each export to the `apple-health-ingest` Lambda's
Function URL (`infra/lambda/ingest_health_data.py`), which writes it to
`s3://<bucket>/landing/health/<utc-timestamp>.json` — the S3 event then fires
the refresh trigger below, so an upload refreshes the dashboard end to end.

- **`deploy-ingest-lambda.sh`** — idempotent deploy: IAM role (PutObject on
  `landing/health/*` only), function, and public Function URL. Requests must
  carry a shared token (`?token=…` or `x-api-key` header); the script prints
  the full URL to paste into the app and reuses the existing token on
  re-runs (`ROTATE_TOKEN=1` to mint a new one, then update the app).

## S3 event trigger (Lambda)

When a new Apple Health export JSON lands in
`s3://<bucket>/landing/health/`, the `apple-health-refresh-trigger` Lambda
(`lambda/trigger_refresh.py`) dispatches the `refresh-data.yml` workflow so
the dashboard refreshes immediately instead of waiting for the daily cron.

- **`deploy-trigger-lambda.sh`** — idempotent deploy: stores the GitHub PAT
  in SSM Parameter Store (`/apple-health-data/github-pat`), creates/updates
  the IAM role and Lambda, and wires the bucket notification
  (prefix `landing/health/`, suffix `.json`). Bucket and region are read
  from `pyproject.toml [tool.dashboard]`.

Prerequisites:

- Personal-account AWS credentials in the repo's `.env` (the script sources
  it and ignores any ambient `AWS_PROFILE`, then refuses to run unless the
  active account owns the bucket).
- A fine-grained GitHub PAT scoped to this repo with **Actions: read and
  write** permission.

Run (from repo root):

```bash
./infra/deploy-trigger-lambda.sh   # prompts for the PAT (hidden input)
```

Do **not** put the PAT inline on the command line (`GITHUB_PAT=... ./infra/...`)
— zsh writes the whole line, token included, to `~/.zsh_history`. For
non-interactive runs, read it into the environment without echoing it first:

```bash
read -rs GITHUB_PAT && export GITHUB_PAT
./infra/deploy-trigger-lambda.sh
```

Smoke test: upload any `.json` to `landing/health/`, then check
`gh run list --workflow refresh-data.yml` for a new run.
