---
title: PLMATCHLINE Interval & Multi-Centerline Audit
date: 2026-12-08
tags: [parcellarydb, plmatchline, stationing, audit]
---

# PLMATCHLINE Audit Note

## Observed Behavior
- **Run:** `PLMATCHLINE` on a single alignment chain (`L=5266.716 m`) with segment length `6200`.
- **Result:** Inserted `0` `MATCHLINE` blocks on layer `MATCHLINE`.

## Root Cause (`StationingCommands.cs`)
- `PlaceMatchLinesAlongChains` skips any chain where `chain.TotalLength < interval` (`5266.716 < 6200`) and steps at `d = interval, 2 * interval, ...` while `d < chain.TotalLength - 1e-4`.
- When `interval > chain.TotalLength`, there are zero interior split stations along that chain.

## Workflow Decision: Multi-Centerline vs. Manual Per-Centerline
- Running `PLMATCHLINE` manually per centerline is safer when centerlines have different lengths, segment intervals, directions (`Continue`/`Reverse`), or matchline numbering sequences.
- Unlike `PLSTA` (which manages multi-alignment `AlignmentStationSet` records across multiple chains), per-centerline execution avoids cross-chain interval/direction mismatches.