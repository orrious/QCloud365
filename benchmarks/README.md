# Registered layer load test

Run from this directory with Docker Compose and a Git checkout. The setup exports the current commit into a private temporary directory, creates temporary credentials and a one-day certificate, and starts an isolated PostGIS, service and Nginx stack. It does not read the checkout's .env file. Copy the printed directory from the first line.

```bash
bash setup.sh
DIR=/tmp/replace-with-printed-directory
bash run.sh "$DIR" --features 5000 | tee results.jsonl
(cd "$DIR" && docker compose down --volumes --rmi local)
```

Remove the temporary directory after teardown. It contains private keys. To compare another commit, pass the path of its checkout to setup.sh. Use fresh stacks and run them one at a time on an otherwise idle host.

Each user gets a device token, an authenticated WebSocket subscription, a full initial state and an HTTPS connection for incremental pulls. The driver runs inside a container. It does not simulate the native UI, synchronize offline packages or add a batching delay. Each user edits a distinct point spread across the layer, changing its geometry and sequence field. Each operation has a unique UUID retained across retries. WebSocket hints trigger refreshes, with at most one in flight per client. There is no periodic refresh. The default schedule uses 100 users, 10 edits per second for 120 seconds, and three additional bursts of 50 at 30.05, 60.05 and 90.05 seconds.

The load generator and stack share resources. Check dispatch_delay_ms to see actual start spread. The time distributions are in milliseconds. ack_ms includes retries from first dispatch. observed_ms measures time from dispatch until an individual client receives the revision. Intermediate revisions may be superseded before the next pull. all_clients_ms includes only edits individually observed by every client. Compare observed_pairs with expected_pairs for coverage.

The audit matches receipt IDs against history, checks every client's final geometry and sequence map against PostGIS, and verifies all devices remain connected. It allows 30 seconds for catch-up after outstanding writes finish. Check failed attempts separately even on a successful audit. The 5,000-point limit on this fixture keeps numeric key revision maps under the default 64 KiB sync body limit.
