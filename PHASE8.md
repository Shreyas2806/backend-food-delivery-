# Verified order support

The API resolves the first usable LLM_MODEL or NVIDIA_MODEL. Blank values and placeholder text disable inference when neither is usable. Keep only one NVIDIA_API_KEY entry and inject it into the API. Both model values in the audited local environment were placeholders. The exact non-secret setting validated against the catalog and seven isolated support requests was

```dotenv
LLM_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning
```

Apply that setting in deployment configuration and recreate the API process when authorized. No change was made to local .env. A test-only override was used for the bounded verification. See [live results](reports/final/02_NVIDIA_VERIFICATION.md).

Customer JWT → read-only ownership check → scoped fact snapshot → required structured tool call → validated arguments and filtered tool results → JSON response plan → refreshed ownership and facts → server-rendered answer. The provider cannot select an order or supply a numeric ETA. The second response must refer to the exact order state and intent. Free-form content is rejected. Client requests use a shared deadline, bounded retry policy and explicit configuration. Tested Nemotron 3 requests disable extended reasoning for this task.

LLM_TOOLS indicates actual model participation in a constrained layout. DETERMINISTIC_FALLBACK is local. Unsupported intents are refused. The general load harness injects a test-only mock and never uses credentials. Do not interpret the harness's simulated LLM_TOOLS as paid provider use. The real smoke test is opt-in and requires the isolated test database.
