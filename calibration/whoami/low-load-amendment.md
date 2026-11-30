# Low-load validity amendment, before any saturation ramp

The first 40-rps window completed 801 requests with no errors or drops, but used 1.132615 CPU seconds in 20 s (56.63% of a 0.10-vCPU quota). The protocol rejects it. Its receipt stays in evidence/low-load/low-load.json. No later prediction uses it.

To obtain the same requested measurement below the validity ceiling, retry once at 10 rps, one quarter the original rate. Use the same warm-up, three windows, validity checks and interval calculation. If this attempt is invalid, retain an inconclusive second forecast. All first-forecast inputs and ramp and scoring rules remain frozen. This retry was specified after inspecting the rejected low-load window and before seeing any ramp results.
