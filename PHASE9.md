# Verification workflow

Use a fresh Compose project name for each dataset. The test fixture intentionally recreates its disposable tables and clears test Redis. It validates the dedicated test host names. Never point a workload at a developer server. The test image receives selected read-only source directories and blank provider credentials. test-api defaults to pytest. For HTTP benchmarks start the explicit Uvicorn, worker, scheduler and outbox commands in the reproduction guide.

- [Regression results and PowerShell reproduction](reports/final/10_FINAL_REGRESSION.md)
- [Workload measurements](reports/final/05_PERFORMANCE_RESULTS.md)
- [Recovery evidence](reports/final/09_FAILURE_RECOVERY.md)

scripts/simulate_dispatch.py uses monotonic scheduled arrivals unless --burst is passed. --duration specifies the generation window, --drain adds a separate completion allowance, and --arrivals writes scheduled and actual offsets inside a writable location. Nonzero errors, incomplete delivery, duplicate or inconsistent assignments and capacity violations fail the command. Route estimates are reconstructed from accepted overlap, not measured road travel.

scripts/tracking_load_test.py keeps the original inclusive GPS timer and separately reports movement after assignment. The inclusive timer also measures how long a pre-assignment GPS sample waits for rider selection. A terminal event and clean stream shutdown are required. Performance depends on host contention and must be revalidated in staging.
