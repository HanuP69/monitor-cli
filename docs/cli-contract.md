# NEXUS CLI contract

Run `nexus --help` or `nexus <command> --help` for all options.

## Local stack and access

| Command | Purpose |
| --- | --- |
| `nexus up` | Start Compose, apply migrations, seed the registry and index local documents. |
| `nexus down` | Stop the local stack. |
| `nexus auth register` and `nexus auth login` | Create an operator session. |
| `nexus auth whoami` and `nexus auth logout` | Inspect or end the session. |
| `nexus status` | Show stack health and service topology. |
| `nexus onboard` | Inspect a registry, YAML, configuration or trace-derived topology. |
| `nexus monitor start` and `nexus monitor status` | Run or inspect monitoring. |
| `nexus relay start` | Publish durable outbox events to Redis Streams. |
| `nexus worker start` and `nexus worker status` | Run an investigator or inspect the queue. |

## Investigation and remediation

```bash
nexus stress --url http://localhost:8080/orders --requests 20 --concurrency 4
nexus traces <trace-id>
nexus replay <file.json>
nexus incidents list --json
nexus incidents show <incident-id> --json
nexus triage <incident-id>
nexus knowledge search "database connection pool exhaustion" --top-k 3
nexus actions list
nexus actions show <action-id>
nexus actions verify <action-id>
nexus incidents verify <incident-id>
```

`nexus triage` and `nexus incidents triage` display the incident dossier.
Review the proposed action and choose `nexus actions approve` or
`nexus actions reject`. The `nexus actions execute` command enforces
sandbox policy. Verification checks recovery independently.

## Reliability scenarios

Run only on a disposable, idle Compose stack. Some scenarios stop services.

```bash
nexus chaos list --json
nexus chaos test --scenario worker-crash-after-read --json
nexus chaos test --suite reliability --json
```

Choose exactly one scenario or the reliability suite. Invalid selections
fail before injection. A single run emits one object and a suite emits an
array. Each completed check includes `name`, `observed`, `expected` and
`passed`. Any unsuccessful scenario returns a nonzero CLI exit code.
Worker crash and duplicate delivery runs refuse to discard existing jobs.

## Evaluation

```bash
nexus evaluate --dataset datasets/benchmark_real_traces.json
nexus evaluate --dataset synthetic --count 600 --seed 11 --json
nexus evaluate --dataset rcaeval --json
```

Synthetic scoring uses half of `--count` with seed offset 1000. It compares
four engines, checks leakage and component renaming, varies metric z-scores
and repeats scoring without logs. The external RCAEval adapter reports
coverage, Top-1, Top-3, abstention and calibration separately.
