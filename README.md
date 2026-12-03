# Iconic Art Inventory Alerts Engine

Engine runs daily to find recently sold artworks that sold substantially above their high estimates and compare them with artworks in the inventory, the goal is to identify a similar artwork that the team may offer to the loser bidder

## Project structure

- `inventory_engine.py`: cli engine that finds and reports matching sales
- `build_inventory.py`: builds the inventory mapping from the Excel file
- `inventory/db.py`: database connection and queries shared by both scripts
- `inventory/similarity.py`: image, medium and size matching
- `inventory/teams.py`: Teams message formatting and delivery
- `inventory/state.py`: alert history stored locally or in S3.
- `data/`: inventory spreadsheet, mapping, alert history and reports
- `tests/`: automated tests

Run the tests with `python -m unittest discover -s tests`.

## Before use: database connection

The database is in a private AWS network , tunnel and an authentication token are required

**Terminal 1: starting the tunnel**

Keepthe terminal open and wait for `Waiting for connections...`.

```bash
export AWS_PROFILE=company && aws ssm start-session --target i-0d2f5a69f1ed028fa --document-name AWS-StartPortForwardingSessionToRemoteHost --parameters '{"host":["art-base-staging.cluster-c6hcccgey034.us-east-1.rds.amazonaws.com"],"portNumber":["5432"],"localPortNumber":["5433"]}' --region us-east-1
```

**Terminal 2: set the token, database and Teams**

```bash
source .venv/bin/activate
export AWS_PROFILE=company
export PGPASSWORD=$(aws rds generate-db-auth-token --hostname art-base-staging.cluster-c6hcccgey034.us-east-1.rds.amazonaws.com --port 5432 --username celina --region us-east-1)
export DATABASE_URL="postgresql://celina@localhost:5433/art_base_staging?sslmode=require"
export TEAMS_WEBHOOK_URL="WEBHOOK_URL"
```

/!\ The token lasts 15 minutes When it expires, rerun:

```bash
export PGPASSWORD=$(aws rds generate-db-auth-token --hostname art-base-staging.cluster-c6hcccgey034.us-east-1.rds.amazonaws.com --port 5432 --username celina --region us-east-1)
```

Find the Teams webhook under Workflows, workflow `Inventory alerts`, then `Copy webhook link`

## Cmds

### 1 Refresh the inventory mapping

When an artwork is added, sold or removed:

```bash
python build_inventory.py
```

This reads `data/IA_Inventory.xlsx` and writes `data/inventory_map.csv`, pen the mapping file and (Nora's job here for sure) for rows marked `manual_review_required` or `selection_required`:

1. Set the correct `artwork_id`.
2. Set `confidence` to `team_validated`.



### 2 Run the daily alert engine

```bash
python inventory_engine.py --days 30 --state data/alerts_state.json
```

`--days 30` allows time for recent prices to arrive in the database. `--state` prevents the same sale from being alerted twice.

### 3 Preview matches without sending alerts

```bash
python inventory_engine.py --days 30 --dry-run
```

### 4 Test thresholds against past sales

```bash
python inventory_engine.py --since 2026-01-01 --dry-run --report data/matches.csv
```

Open `data/matches.csv` and sort by `score`. The `image`, `medium` and `size` columns show the detailed score

### 5 Report every sale, regardless of the uplift threshold

```bash
python inventory_engine.py --since 2020-01-01 --threshold 0 --dry-run --report data/matches.csv
```

## Engine options

| Option | Default | Purpose |
|---|---|---|
| `--days N` | 3 | Look at sales from the last N days |
| `--since YYYY-MM-DD` | — | Look from this date; overrides `--days` |
| `--until YYYY-MM-DD` | today | Look up to this date |
| `--threshold` | 0.5 | Hammer at least 50% above the high estimate |
| `--min-price` | 10000 | Minimum hammer price in USD |
| `--min-score` | 75 | Minimum similarity score out of 100 |
| `--buyer-premium` | 0.25 | Estimate the hammer from the premium-inclusive price |
| `--dry-run` | — | Display matches without sending them |
| `--report FILE` | — | Write every scored pair to a CSV |
| `--state FILE` | — | Store alerts already sent locally or in `s3://...` |
| `--inventory FILE` | `data/inventory_map.csv` | Inventory mapping file |

## Confidence statuses

| Status | Meaning |
|---|---|
| `confirmed_match` | A clear single match |
| `duplicate_record` | The artwork is recorded more than once |
| `manual_review_required` | A candidate exists, but the title differs |
| `selection_required` | Several close candidates exist |
| `match_not_found` | No reliable match was found |
| `team_validated` | The team manually validated the mapping |

## Similarity score

| Criterion | Weight | Measurement |
|---|---|---|
| Image | 60% | Visual similarity of image embeddings |
| Medium | 20% | Exact medium, medium family or different medium |
| Size | 20% | Similarity of artwork surface area |

Example: *Image 82, Medium 100, Size 66*

```text
82 x 0.60 + 100 x 0.20 + 66 x 0.20 = 82/100
```

For Sotheby's, Christie's, Phillips, Opera Gallery and Dorotheum, the database may contain only the premium-inclusive price. The engine estimates the hammer price as:

```text
hammer estimate = premium-inclusive price / 1.25
```

The Teams alert identifies this as `Hammer (estimated)`.

## Troubleshooting

| Message | Cause | Solution |
|---|---|---|
| `Connection refused` on port 5433 | The tunnel is closed | Restart the tunnel |
| Authentication or PAM password error | The IAM token expired | Export `PGPASSWORD` again |
| `No such file or directory: data/IA_Inventory.xlsx` | The file is missing | Copy it into the `data` directory |
| `0 lot(s)` for recent sales | Recent prices have not arrived in the database | This is normal; try `--days 30` |
| `set TEAMS_WEBHOOK_URL (or use --dry-run)` | The Teams webhook is missing | Export `TEAMS_WEBHOOK_URL` |

