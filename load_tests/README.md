# Isolated load testing

Use the fresh, credential-free Compose services and explicit internal HTTP host documented in [the reproduction guide](../reports/final/10_FINAL_REGRESSION.md). The test-api default command runs pytest and does not publish a development API port. Each Locust user manages separate JWT identities for an evaluation customer, kitchen and rider, signs payment events, reads owned orders, opens SSE, sends GPS updates and completes eligible offers. The benchmark entry point load_tests.mock_api refuses provider credentials and non-test environments. Production uses app.main:app.

Check that a smoke profile produces delivered orders and no task exceptions before interpreting HTTP statistics. Workloads that stop mid-journey may leave test rows at intermediate stages. Use a new dataset for capacity comparisons.
