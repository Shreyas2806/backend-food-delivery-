# Real NVIDIA verification

Both effective model variables were placeholders, despite the nonempty secondary value. The first initialization check correctly declined them. The NVIDIA catalog returned HTTP 200 and listed the model named in the original Phase 8 notes. The isolated process used the following temporary setting. The local .env was left unchanged. For normal operation set one valid identifier, remove duplicate key declarations when authorized, and recreate the API with the intended configuration.

```dotenv
LLM_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning
```

The first seven-question provider run had two accepted plans and five fallbacks. The model spent too much time generating reasoning and sometimes returned unusable layouts. The revised program requires an initial function call, supplies sanitized missing facts, requests a JSON-only layout in a separate turn and validates the returned model identifier. For Nemotron 3 the request uses the [NVIDIA reasoning control](https://build.nvidia.com/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning/modelcard). Invalid responses remain subject to deterministic fallback.

The repeat used the same model, a 25 s deadline, 300 output tokens and zero SDK retries. One opt-in test passed in 19.77 s. A separate customer's request returned 403 before inference. Each row used a synthetic paid READY order with an accepted offer. Times include HTTP client overhead.

Question | Provider attempted / success | Successful backend tools | Grounded | Source | ms | Fallback
---|---|---|---|---|---:|---
Where is my order? | yes / yes | status, presence, ETA | yes | LLM_TOOLS | 2991 | no
Has my payment succeeded? | yes / yes | status, payment | yes | LLM_TOOLS | 2208 | no
Has the restaurant prepared my food? | yes / yes | status | yes | LLM_TOOLS | 2652 | no
Has a delivery rider been assigned? | yes / yes | status, presence, ETA, dispatch | yes | LLM_TOOLS | 1864 | no
Who is delivering my order? | yes / yes | status, presence, ETA, dispatch | yes | LLM_TOOLS | 1790 | no
What is the estimated delivery time? | yes / yes | status, presence, ETA | yes | LLM_TOOLS | 1943 | no
Why is my order delayed? | yes / yes | all seven, including history and delay | yes | LLM_TOOLS | 2352 | no

The model chooses a constrained layout. Typed backend tools supply the facts. The renderer deliberately withholds the rider's private identity. The live test checks source, status and grounding. It does not independently grade all wording. Separate mock tests cover malformed output, connection failure and timeout. The Locust mock cannot establish real provider performance. No provider calls were made by the load tests.
