# Intelligent pairing

The prior feasibility and score functions had no production caller. dispatch_ranking.rank now evaluates already offered or assigned READY work alongside a new READY order. It scores a two-pickup, two-drop route and caps the gain relative to distance. Waiting ages the bonus out. The database rechecks the actual reservation and capacity before committing. Each rider accepts a separate offered order under the same transaction and lock protocol. One refusal or expiry cannot accept another order. No multi-order accept or cancellation endpoint was added. Existing READY cancellation rules remain binding.

Active route stops are derived from accepted offers. The ETA layer computes distance only to the requesting customer's drop, and no private waypoint list is serialized. Intermediate ranking is advisory. Another worker can change the partner before acceptance, so actual route feasibility is recalculated from committed assignments. The system does not enforce a physical itinerary.

Measure | Flags off | All flags on
---|---:|---:
Overlapping offer opportunities on the selected rider | 50 | 77
Positive compatible plans reconstructed | 37 | 62
Both offers accepted in a compatible pair | 19 | 37
Riders used of 100 | 23 | 21
Independent pickup-to-drop km | 198.03 | 198.03
Estimated saving on compatible accepted overlaps in km | 12.98 | 23.73
Modeled extra minutes | 0 | 0
Capacity violations | 0 | 0

scripts/route_report.py reconstructed opportunities from offers on selected riders and excludes already picked-up partners. These are pair occurrences, potentially sharing an order over time. They are not unique batch IDs or total ranking candidates. Groups are size two. The baseline includes coincidental overlaps. All simulated orders share a drop coordinate, making the modeled delay unrealistically favorable. Savings are potential straight-line savings, not observed travel. The focused test proves that a compatible second order changes the chosen rider while an incompatible one remains separate. Exact ranking event counts were not retained in the WARNING-level simulation worker logs.
