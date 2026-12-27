# Demand-aware dispatch

Dispatch previously ignored the surge helpers. Each candidate page now uses eligible waiting paid demand grouped by kitchen and remaining capacity of online eligible riders in that page. Position-derived zones affect borrowing cost and local priority. The adjustment is bounded, configurable and ages out as the order approaches the assignment threshold. Existing GEO radius limits, distance ordering, reservation constraints and retry policy still apply. Fresh queries avoid stale cached counts. A failed optional position lookup cannot replace the mandatory presence check.

Observed result | Baseline | All flags
---|---:|---:
Assignment mean | 4.061 s | 4.489 s
Assignment P95 | 7.260 s | 9.921 s
30-order zone mean / max | 4.851 / 37.251 s | 3.123 / 6.231 s
270-order zone mean / max | 3.973 / 38.221 s | 4.641 / 65.328 s
Orders waiting at end, both zones | 0 | 0
Riders with at least one delivery | 23% | 21%
Assigned | 300/300 | 300/300

The smaller zone improved, but the larger zone and overall P95 regressed. The flags were changed together and the host ran competing tests. These results do not isolate the causal effect of surge. Keep the feature off by default until tuned with repeated controlled trials. No historical GPS-at-offer record exists to reconstruct exact cross-zone assignment counts. Candidate-page supply is local, not a complete city census.
