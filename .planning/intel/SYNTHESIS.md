# Document Synthesis Summary

Generated from `c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/classifications/` in `new` mode with precedence `['ADR', 'SPEC', 'PRD', 'DOC']`.

## Document Counts by Type
- **Total classified:** 3
- **ADR:** 0
- **SPEC:** 1 (`STRATEGY_SPEC.md`)
- **PRD:** 0
- **DOC:** 2 (`docs/BACKTESTING.md`, `docs/DATA_LAYER.md`)
- **UNKNOWN:** 0
- **Cycles detected in `cross_refs`:** 0

## Decisions Locked
- **Count:** 0 (no `ADR` documents present; `STRATEGY_SPEC.md` has `locked: false`)
- **File:** [decisions.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/decisions.md)

## Requirements Extracted
- **Count:** 0 (no `PRD` documents present; specification gates, prerequisites, tests, and milestones from `STRATEGY_SPEC.md` are captured as constraints)
- **IDs:** None
- **File:** [requirements.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/requirements.md)

## Constraints Extracted
- **Count:** 12 entries (from `STRATEGY_SPEC.md`)
  - **nfr:** 2 (Paper-Only Operating Rules and Agent Constraints; Portfolio Risk Controls and Kill Switch)
  - **schema:** 2 (Config Schema and Verified Market Facts; Research Data Layer Schema and Validation)
  - **api-contract:** 1 (Shared Engine, Ledger, Fill, and Ownership Contract)
  - **protocol:** 7 (Gate 0 Prerequisites; Sleeve A; Sleeve B; Sleeve C; Sleeve D; Required Automated Tests [13]; Milestones/Validation/Acceptance Gates/Out-of-Scope/Open Items)
- **File:** [constraints.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/constraints.md)

## Context Topics Extracted
- **Count:** 4 topics (from `docs/BACKTESTING.md` and `docs/DATA_LAYER.md`)
  - V4 Backtesting Rules and Anti-Lookahead Safeguards
  - V4 Data Caveats and Six-Step Validation Workflow
  - V5 NIFTY 500 Universe and Cache Workflow
  - V5 Historical Data, Corporate Actions, and Survivorship Bias Warning
- **File:** [context.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/context.md)

## Conflict Summary
- **BLOCKERS:** 0
- **WARNINGS:** 0
- **INFO (auto-resolved):** 3 (`SPEC > DOC` precedence resolutions covering research universe/data storage, corporate-action price adjustment, and engine/validation protocol)
- **Report:** [INGEST-CONFLICTS.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/INGEST-CONFLICTS.md)

## Downstream Pointers
- Primary entry point for `gsd-roadmapper`: this file (`SYNTHESIS.md`)
- Per-type intel: [decisions.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/decisions.md), [requirements.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/requirements.md), [constraints.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/constraints.md), [context.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/intel/context.md)
- Conflict report: [INGEST-CONFLICTS.md](file:///c:/Users/KIIT/Desktop/projects/Tradng-Ai/.planning/INGEST-CONFLICTS.md)
- Brownfield codebase context also present in `.planning/codebase/` (`ARCHITECTURE.md`, `CONCERNS.md`, `CONVENTIONS.md`, `INTEGRATIONS.md`, `STACK.md`, `STRUCTURE.md`, `TESTING.md`)
