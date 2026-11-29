# FlagSpec + Placebo

**Static AST Experimentation Wiring Linter & Jepsen-Style Chaos Proof Engine for Self-Hosted Flagsmith**

> *"Every lint rule comes with a receipt."*

Feature-flag experiments silently break in production without raising exceptions: an exposure call uses `hasFeature` instead of `get_experiment_flag`, a conversion `track_event` uses a session ID instead of the user ID, an event name differs in case from the Flagsmith metric, or a short-lived worker exits before the SDK flushes its buffer. Flagsmith keeps serving traffic—while your Bayesian results quietly become garbage.

**FlagSpec + Placebo** solves both halves of the problem around **unmodified Self-Hosted Flagsmith**:
1. **`FlagSpec` (`flagspec lint`)** — A Tree-sitter AST + dataflow linter for **Python & TypeScript** that catches experimentation wiring bugs at PR time in <5 seconds (CLI + reusable GitHub Action).
2. **`Placebo` (`flagspec prove` & `flagspec canary`)** — A Jepsen-style fault-injection and statistical verification harness that replays wiring bugs and pipeline faults through real Flagsmith SDKs against your self-hosted Flagsmith stack, comparing stored results against **planted mathematical ground truth** (`0%` A/A or `+20%` planted lift).
3. **Control Room UI (`flagspec ui`)** — A zero-build FastAPI dashboard (`localhost:8501`) visualizing AST findings, before/after event-conservation receipts, and independent $\chi^2$ SRM oracles side-by-side with Flagsmith (`localhost:8000`).

---

## Why This Is Different From Basic Preflight Scripts

Simple regex/API preflight tools only check *"is a string present?"* and explicitly admit they cannot prove pipeline integrity. **FlagSpec + Placebo** goes two layers deeper:
* **AST + Scope Dataflow Analysis (Tree-sitter):** Tracks identifier expressions across exposure (`get_experiment_flag`) and conversion (`track_event`) calls inside the same function/route, detects non-experiment flag reads (`hasFeature`/`is_feature_enabled`), checks case-sensitive metric names, and flags missing SDK flushes before `sys.exit` / `process.exit`.
* **Empirical Ground-Truth Oracles (`Placebo`):** Measures **Event Conservation (`sent vs stored`)**, runs an **independent $\chi^2$ Sample Ratio Mismatch (SRM)** check (catching split skew even when Flagsmith's `srm_p_value` returns `None`), and verifies whether faults distort the Bayesian verdict.

---

## Architecture

```text
Application Repo (Python / TypeScript)
   │
   ├──▶ [ flagspec lint ] (Tree-sitter AST + Flagsmith Manifest)
   │         └─ Catches FS001–FS005 in CLI / GitHub PR Annotations
   │
   └──▶ [ flagspec prove / canary ] (Placebo Traffic & Nemesis Faults)
             │  Real Flagsmith SDK (get_experiment_flag + track_event)
             ▼
        [ Unmodified Self-Hosted Flagsmith ]
          • Management + Experimentation REST API
          • Built-in Postgres / ClickHouse Warehouse
          • Task Processor & Bayesian Results Engine
             │
             ▼
        [ Placebo Oracles + Control Room UI (:8501) ]
          • Event Conservation % (Sent vs Stored)
          • Independent χ² SRM vs Flagsmith srm_p_value
          • Proof Receipt (Broken vs Fixed) & Chaos Scorecard
```

---

## Static AST Rules (`FS001`–`FS005`)

| Rule | Failure Mode | What Tree-sitter / Manifest Checks | Reproducible via `prove`? |
| :--- | :--- | :--- | :--- |
| **`FS001`** | Unkeyed active variant | Multivariate flag has `weight > 0` with null/empty `key` (0 exposures recorded) | Manifest check |
| **`FS002`** | Missing / mismatched identifier | Exposure has no `identifier`, or `track_event` uses a different identifier variable than `get_experiment_flag` in the same scope | `flagspec prove --rule FS002` |
| **`FS003`** | Non-experiment flag read | Calls `is_feature_enabled` / `hasFeature` / `getValue` on a flag with an active Flagsmith Experiment | `flagspec prove --rule FS003` |
| **`FS004`** | Metric event name / case mismatch | `track_event("...")` doesn't exactly match any registered Flagsmith Metric `event_name` | `flagspec prove --rule FS004` |
| **`FS005`** | Unflushed process exit | Emits exposure/conversion events then exits (`sys.exit`/`process.exit`/script end) without `close()` / `flushEvents()` | `flagspec prove --rule FS005` |

---

## Jepsen Chaos Suite & Oracles (`Placebo`)

| Scenario | Fault Injected ("Nemesis") | What Oracles Verify |
| :--- | :--- | :--- |
| `aa_baseline` | None (`0%` true lift) | 100% exposure/conversion conservation, no false winner, passing $\chi^2$ SRM |
| `crash_on_b` | Drops 45% of Variant B conversions (`+20%` true lift) | Conversion conservation drops; flags distorted treatment telemetry |
| `identity_churn_bot_skew` | Flips 25% of IDs mid-session + injects 40% skewed bots on B | Conversion loss + $\chi^2$ SRM skew detection |
| `unflushed_exit` | Skips SDK flush before exit | 0% / 0% conservation detected immediately |

---

## Quickstart (3 Commands)

### Prerequisites
* Python **3.10+**
* **Podman** (recommended on 8 GB RAM Windows) or **Docker**

### Option A — Windows PowerShell (Podman, 8 GB RAM Optimized)

```powershell
# 1. Install FlagSpec + podman-compose
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[podman]"

# 2. Boot unmodified Self-Hosted Flagsmith + auto-bootstrap org, project, env & Postgres warehouse
.\scripts\up-podman.ps1

# 3. Lint, Prove, Chaos-Test & Open Control Room UI
flagspec lint examples/checkout-demo --manifest examples/checkout-demo/flagsmith-manifest.json
flagspec prove --rule FS002 --users 200 --markdown-out receipt.md
flagspec prove --suite chaos --users 200
flagspec canary --users 200
flagspec ui
```

### Option B — Linux / macOS / Windows with Docker

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
chmod +x scripts/up.sh && ./scripts/up.sh

flagspec lint examples/checkout-demo
flagspec prove --rule FS002 --users 200
flagspec prove --suite chaos --users 200
flagspec ui
```

Default bootstrapped Flagsmith UI credentials (`http://localhost:8000`):
* **Email:** `admin@flagspec.local`
* **Password:** `FlagSpec!2026Secure`

Control Room UI: `http://localhost:8501`

---

## 60-Second GitHub Action Integration

Drop this into `.github/workflows/flagspec.yml` in any Python or TypeScript repo:

```yaml
name: FlagSpec Experimentation Guard
on: [pull_request]

jobs:
  flagspec:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: <your-github-username>/flagspec@main
        with:
          paths: src
          manifest: flagsmith-manifest.json
```

---

## Sample Output

### `flagspec prove --suite chaos --users 200`

```text
                                          Placebo Jepsen Chaos Scorecard
┏━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━┓
┃ Scenario                ┃ Planted Lift ┃ Exp / Conv Cons % ┃ Indep. SRM p-val ┃ Flagsmith SRM ┃ Oracle         ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━┩
│ aa_baseline             │ 0.0%         │ 100.0% / 100.0%   │ 0.7773 ✅        │ None          │ HEALTHY        │
│ crash_on_b              │ 20.0%        │ 100.0% / 76.92%   │ 0.4795 ✅        │ None          │ FAULT DETECTED │
│ identity_churn_bot_skew │ 0.0%         │ 100.0% / 78.57%   │ 0.0002 🚨        │ None          │ FAULT DETECTED │
│ unflushed_exit          │ 20.0%        │ 0.0% / 0.0%       │ 1 ✅             │ None          │ FAULT DETECTED │
└─────────────────────────┴──────────────┴───────────────────┴──────────────────┴───────────────┴────────────────┘
```

---

## Repository Layout

```text
flagspec/
├── action.yml                      # Reusable GitHub Composite Action
├── scripts/
│   ├── up-podman.ps1               # Windows Podman deterministic Flagsmith startup
│   ├── up.sh                       # Docker Flagsmith startup + bootstrap
├── flagspec/
│   ├── cli.py                      # `bootstrap`, `lint`, `prove`, `canary`, `ui`
│   ├── client/flagsmith_api.py     # Self-Hosted Flagsmith REST + Experimentation client
│   ├── linter/ast_rules.py         # Tree-sitter Python & TypeScript AST rules (FS001–FS005)
│   ├── placebo/runner.py           # Synthetic SDK traffic, fault injectors & canary
│   ├── placebo/oracles.py          # Event conservation + pure-stdlib χ² SRM oracle
│   └── ui/server.py                # FastAPI Control Room UI (http://localhost:8501)
├── examples/checkout-demo/         # Vulnerable Python + TS app & offline manifest
└── .github/workflows/flagspec.yml  # CI workflow running FlagSpec on PRs
```