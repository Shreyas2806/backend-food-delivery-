# Shared quota

The former token digest fragmented one user's quota across refreshed tokens. Valid signed subjects now share an environment and endpoint-group key. Invalid credentials do not select arbitrary subject counters. Anonymous IP identity uses the server's client address. Proxy forwarding must be restricted to trusted ingress. Fixed-window INCR, PEXPIRE and PTTL are atomic Lua operations. The middleware offloads sync Redis work to a thread and rounds Retry-After up. Webhooks have their own configurable bucket.

tests/test_final_features.py runs a real loopback Uvicorn server and an independent Uvicorn child process on the same test Redis. A single customer sends 200 requests across both through 24 concurrent workers. The combined result was 100 successful requests and 100 HTTP 429s with Retry-After. Another identity retained access. Access resumed after the 12-second test window. Full regression uses higher limits for deliberate order/GPS fan-out tests. This quota test explicitly sets its own limit of 100.

The all-flags 300-order simulation reported zero rate-limit rejections. The separate outage probe intentionally sent GPS faster than normal and observed 429s. The availability-first quota policy fails open when Redis is unavailable. JWT and ownership remain mandatory. No claim of exact sliding-window fairness is made.
