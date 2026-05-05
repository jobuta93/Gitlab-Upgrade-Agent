# Project Summary — GitLab Upgrade Automation with AI Agent

> **Purpose of this file:** Complete context for continuing this project in a future chat or onboarding a new engineer.
> Last updated: 2026-05-05

---

## 1. Problem Statement

The company runs a **self-hosted GitLab Community Edition** instance.
Every upgrade cycle is painful because:

- GitLab enforces strict upgrade paths (cannot skip certain versions)
- Engineers must manually read release notes for every intermediate version
- Pre-upgrade checks are done manually and inconsistently
- No automated rollback — a failed upgrade means manual recovery
- No formal audit trail for change management

---

## 2. Solution Architecture

We built a **fully automated GitLab upgrade pipeline** with three layers:

```
┌─────────────────────────────────────────────────────────┐
│  Layer 1 — AI Agent                                     │
│  Reads GitLab release notes, resolves upgrade path,     │
│  extracts breaking changes, generates upgrade_plan.json │
├─────────────────────────────────────────────────────────┤
│  Layer 2 — Script orchestrator (run_pipeline.py)       │
│  Preflight → approval → backup → hops → smoke → report │
│  over SSH/API (optional VM snapshot in backup stage)    │
├─────────────────────────────────────────────────────────┤
│  Layer 3 — Evidence & Change Records                    │
│  Every step saves output as JSON/log artifacts,         │
│  a final HTML change_record.html is generated           │
└─────────────────────────────────────────────────────────┘
```

---

## 3. Project Location

```
D:\Developer\gitlab-upgrade-agent\
```

---

## 4. Complete File Structure

```
gitlab-upgrade-agent/
├── run_pipeline.py                    ← End-to-end upgrade orchestrator (CLI)
├── run_agent.py                       ← AI planner CLI (also invoked by run_pipeline)
├── requirements.txt                   ← Python dependencies
├── .env.example                       ← Environment variable template
├── README.md                          ← Project overview + quick start
├── PROJECT_SUMMARY.md                 ← This file
│
├── agent/                             ← AI agent core
│   ├── core.py                        ← Main orchestrator pipeline
│   ├── llm_factory.py                 ← OpenAI / Ollama factory
│   ├── __init__.py
│   │
│   ├── schemas/
│   │   ├── upgrade_plan.py            ← Pydantic output models
│   │   └── __init__.py
│   │
│   ├── tools/
│   │   ├── gitlab_api.py              ← Live GitLab API calls
│   │   ├── docs_scraper.py            ← Upgrade path resolver + required stops
│   │   ├── release_parser.py          ← Release notes fetcher + LLM extractor
│   │   └── __init__.py
│   │
│   └── evidence/
│       ├── collector.py               ← Saves every step as JSON/text artifact
│       ├── reporter.py                ← Generates HTML change record report
│       └── __init__.py
│
└── scripts/                           ← Preflight, backup, upgrade, health, smoke
    ├── ssh_runner.py                  ← Paramiko SSH; `SSHRunner` + `SSHRunnerPool` (multi-app-node)
    ├── 01_preflight.py                ← 9 pre-flight checks via SSH
    ├── 02_backup.py                   ← gitlab-backup + config + VM snapshot
    ├── 03_upgrade_hop.py              ← One version hop: multi-node aware, PG-safe stops, service recovery
    ├── _gitlab_service_recovery.sh    ← Standalone bash loop (same logic as hop `[6c]`); LF line endings for Linux/Docker
    ├── 04_health_check.py             ← API health checks (liveness/readiness not used)
    ├── 05_smoke_tests.py              ← 8 end-to-end smoke tests
    ├── release_monitor.py             ← Poll latest stable vs instance; optional Slack
    └── send_change_record_email.py    ← SMTP attachment for change_record.html
```

---

## 5. Key Design Decisions

### LLM Strategy — Deterministic orchestration, not autonomous agent
We chose a **step-by-step orchestrated pipeline** over a fully autonomous ReAct agent.
Each step is predictable, auditable, and has a clear pass/fail outcome.
The LLM is used only for two tasks where it genuinely helps:
1. Extracting breaking changes and manual steps from unstructured release note text
2. Synthesizing a plain-English upgrade summary and pre/post action list

### LLM Provider — Switchable via one env var
```bash
LLM_PROVIDER=openai   # uses GPT-4o (default)
LLM_PROVIDER=ollama   # uses Ollama on localhost:11434 (fully local, no API cost)
```

### Evidence — Every step saves an artifact
The `EvidenceCollector` class wraps all output saving. It is called at every pipeline step
and produces a timestamped directory per run. The HTML report is regenerated at the end
with all execution evidence embedded.

### Human approval gates
- **After preflight:** operator approves the overall run; name + optional change ticket → `05_approval.json`.
- **Before each hop:** operator must approve that specific version hop (unless `--yes`); recorded under the hop folder as `00_hop_approval.json`.
Manual steps from the plan also pause per hop unless `--yes`.

### Multi-app-node SSH (`SSHRunnerPool`)
When `GITLAB_APP_NODES` lists several application hosts, upgrade steps that touch packages and `gitlab-ctl reconfigure` run on **all** listed nodes. Steps that must run **once** (maintenance mode toggle, `gitlab-rake db:migrate`, most checks) run on the **primary** only (`GITLAB_PRIMARY_NODE`, default: first in the list). Single-node setups are unchanged: omit `GITLAB_APP_NODES` and the pool falls back to `GITLAB_SSH_HOST` / `GITLAB_HOST`.

### External PostgreSQL flag
`GITLAB_PG_EXTERNAL=true` tells the pipeline to treat DB upgrades as **DBA responsibility** (no `gitlab-ctl pg-upgrade` on app nodes) and to annotate PostgreSQL notices accordingly. Optional `GITLAB_PG_HOST` is recorded in plan topology for reporting.

### Evidence not in Git
The `evidence/` directory is listed in `.gitignore` so run output stays local; only the pipeline code and docs are versioned.

### Pre-install service stops (bundled PostgreSQL)
`gitlab-ctl stop` before `apt-get install gitlab-ce` stops **bundled PostgreSQL** on Omnibus and breaks the package **preinstall SQL backup**. For non-external PG, the hop script stops only **puma / sidekiq / nginx** and ensures **postgresql** stays up until after package install.

### Post-hop service recovery
After `gitlab:check`, each node runs `gitlab-ctl status`; a loop re-runs status, parses `down:` lines, then `gitlab-ctl start` (or `restart`) **per service**, up to several passes—then saves `06c_service_recovery.*` evidence.

---

## 6. Upgrade Pipeline — `run_pipeline.py` stages

| Step | Name | What it does |
|---|---|---|
| 0 | AI Upgrade Planner | Runs `run_agent.py` → `upgrade_plan.json` + `evidence_dir.txt` + evidence dir |
| 1 | Pre-flight Checks | 9 SSH checks (disk, DB migrations, backup age, services, memory) |
| 2 | Human Approval | Interactive prompt (or `--yes`): approver + optional change ticket → `05_approval.json` |
| 3 | Backup & Snapshot | `gitlab-backup create`, config file backup, optional VM snapshot |
| 4 | Execute Upgrade | Per-hop approval → `03_upgrade_hop.py`: repo ensure → apt update → **safe** service stop → install → reconfigure → migrate (primary only) → optional Omnibus `pg-upgrade` → verify → check → **status + recovery** → maintenance off |
| 5 | Smoke Tests | 8 API tests (skipped when `--dry-run`) |
| 6 | Finalize Evidence | Final health check, regenerate `change_record.html` |

---

## 7. AI Agent Pipeline — 8 Steps

| Step | Tool | What it does |
|---|---|---|
| 1 | `get_current_version` | GitLab API `/api/v4/version` |
| 2 | `get_latest_stable_version` | GitLab.com releases API |
| 3 | `resolve_upgrade_path` | Scrapes docs.gitlab.com, applies KNOWN_REQUIRED_STOPS |
| 4 | `fetch_release_notes` | GitLab.com releases API + blog fallback |
| 5 | `extract_upgrade_info` | LLM extracts breaking changes, manual steps, risk level |
| 6 | `assess_risk` | Scores each hop: low / medium / high |
| 7 | `generate_upgrade_plan` | LLM synthesizes summary, pre/post actions, window recommendation |
| 8 | Evidence + Report | Saves all artifacts, generates `change_record.html` |

---

## 8. Evidence Directory Structure (per run)

```
evidence/
└── 20260428_153000__16-11-3_to_17-10-1/
    ├── 00_upgrade_plan.json           ← full UpgradePlan object
    ├── 01_version_detection.json
    ├── 02_upgrade_path.json
    ├── 03_preflight_checks.json / .log
    ├── 04_backup.json / .log
    ├── 05_approval.json               ← approver + change ticket
    ├── hops/
    │   └── hop_01__16-11-3_to_17-3-1/
    │       ├── 00_hop_approval.json       ← per-hop approval (from run_pipeline)
    │       ├── release_notes.txt
    │       ├── extracted_info.json
    │       ├── 00_manual_steps.json
    │       ├── 01_maintenance_mode_on.json / .log
    │       ├── 02a_ensure_repo.json / .log   ← apt repo script (if missing)
    │       ├── 02b_apt_update.json / .log
    │       ├── 02d_services_stop.json / .log
    │       ├── 02_package_install.json / .log   ← multi-node: `nodes[]` in JSON
    │       ├── 03_reconfigure.json / .log       ← multi-node: per-node blob
    │       ├── 04_db_migrate.json / .log
    │       ├── 04b_pg_upgrade.json / .log       ← when Omnibus PG major upgrade applies
    │       ├── 05_version_verify.json / .log
    │       ├── 06_gitlab_check.json / .log
    │       ├── 06b_ctl_status.json / .log
    │       ├── 06c_service_recovery.json / .log
    │       ├── 07_maintenance_mode_off.json / .log
    │       ├── pre_health.json / .log
    │       └── post_health.json / .log
    ├── 10_health_check.json
    ├── 11_smoke_tests.json / .log
    ├── 12_final_health.json
    ├── manifest.json                  ← SHA256 fingerprint of every artifact
    └── change_record.html             ← self-contained HTML audit report
```

---

## 9. Output Models (Pydantic)

### `ManualStep`
```python
title: str
details: str              # technician-facing steps / commands
reference_url: Optional[str]
```

### `VersionHop`
```python
from_version: str
to_version: str
required_stop: bool
risk_level: RiskLevel          # low | medium | high
breaking_changes: List[str]
manual_steps: List[ManualStep]   # pause + detail in run_pipeline / change record
deprecated_configs: List[str]
estimated_downtime: str
postgresql_upgrade: Optional[str]   # notice when PG major upgrade applies
release_summary: List[str]            # admin-focused bullets from release notes
notes: str
release_url: Optional[str]
```

### `TopologyNode` / `NodeRole` (plan metadata)
Filled by `run_pipeline.py` from env for the HTML report—not generated by the LLM:
```python
host: str
role: NodeRole    # app | gitaly | postgresql
primary: bool     # primary app node runs migrations
external: bool    # e.g. external PostgreSQL host
```

### `UpgradePlan`
```python
generated_at: str
current_version: str
target_version: str
overall_risk: RiskLevel
total_hops: int
has_required_stops: bool
upgrade_path: List[VersionHop]
topology: List[TopologyNode]     # default empty = single-node Omnibus
pre_upgrade_actions: List[str]
post_upgrade_validation: List[str]
total_estimated_downtime: str
recommended_window: MaintenanceWindow   # urgent | weekday_night | weekend | any
ai_summary: str
```

---

## 10. Environment Variables Reference

| Variable | Used by | Required | Default |
|---|---|---|---|
| `LLM_PROVIDER` | agent | No | `openai` |
| `OPENAI_API_KEY` | agent | If OpenAI | — |
| `OPENAI_MODEL` | agent | No | `gpt-4o` |
| `OLLAMA_BASE_URL` | agent | If Ollama | `http://localhost:11434` |
| `OLLAMA_MODEL` | agent | No | `llama3.1:8b` |
| `GITLAB_HOST` | agent + scripts | Yes | — |
| `GITLAB_TOKEN` | agent + scripts | Yes | — |
| `GITLAB_SSH_HOST` | scripts | No | — (fallback: host from `GITLAB_HOST`) |
| `GITLAB_SSH_USER` | scripts | Yes | `ubuntu` |
| `GITLAB_SSH_KEY_PATH` | scripts | Yes | — |
| `GITLAB_SSH_PORT` | scripts | No | `22` |
| `GITLAB_APP_NODES` | scripts | No | — (comma-separated app hosts; when set, overrides single-host SSH list) |
| `GITLAB_PRIMARY_NODE` | scripts | No | first entry in `GITLAB_APP_NODES` |
| `GITLAB_PG_HOST` | run_pipeline topology | No | — |
| `GITLAB_PG_EXTERNAL` | scripts + pipeline notices | No | `false` |
| `SSH_TIMEOUT` | scripts | No | `300` |
| `SMOKE_TEST_PROJECT` | 05_smoke_tests | Recommended | — |
| `SNAPSHOT_PROVIDER` | 02_backup | No | — (`aws` or `vmware`) |
| `AWS_VOLUME_ID` | 02_backup | If AWS | — |
| `VMWARE_VM_NAME` | 02_backup | If VMware | — |
| `SLACK_WEBHOOK_URL` | release_monitor.py | No | — |

---

## 11. Runner machine prerequisites

The host where you run `run_pipeline.py` needs:

- Python 3.10+
- Network access to `GITLAB_HOST` (HTTPS) and SSH to the GitLab server
- Dependencies from `requirements.txt`
- GitLab PAT (`GITLAB_TOKEN`) and SSH private key path (`GITLAB_SSH_KEY_PATH`) configured (e.g. in `.env`)
- Optional: AWS CLI + credentials on the runner if `SNAPSHOT_PROVIDER=aws`

---

## 12. Python Dependencies (key packages)

```
langchain>=0.3.0
langchain-openai>=0.2.0        # OpenAI provider
langchain-ollama>=0.2.0        # Ollama provider
httpx>=0.27.0                  # HTTP client
beautifulsoup4>=4.12.0         # HTML scraper
pydantic>=2.7.0                # Output validation
paramiko>=3.4.0                # SSH execution
python-gitlab>=4.6.0           # GitLab API client
rich>=13.7.0                   # Terminal output
typer>=0.12.0                  # CLI framework
python-dotenv>=1.0.0           # .env file loading
packaging>=24.0                # semantic version compare in upgrade hop script
```

---

## 13. Known Required GitLab Upgrade Stops

These are embedded in `agent/tools/docs_scraper.py` as `KNOWN_REQUIRED_STOPS`.
Always verify against the official docs: https://docs.gitlab.com/ee/update/

```python
KNOWN_REQUIRED_STOPS = [
    "14.0", "14.3", "14.9",
    "15.0", "15.1", "15.4", "15.11",
    "16.0", "16.1", "16.3", "16.7", "16.11",
    "17.3", "17.5",
]
```

---

## 14. How to Run

```bash
# 1. Clone / navigate to project
cd /path/to/gitlab-upgrade-agent

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# Edit .env: GITLAB_HOST, GITLAB_TOKEN, SSH settings, OPENAI_API_KEY (or Ollama)

# 4. Full upgrade pipeline (planner + scripts)
python run_pipeline.py --target 17.10.1

# 5. AI planner only
python run_agent.py --target 17.10.1

# 6. Run with Ollama (no API cost)
python run_agent.py --target 17.10.1 --provider ollama --model llama3.1:8b

# 7. Planner dry-run (evidence still written; workspace JSON omitted)
python run_agent.py --target 17.10.1 --dry-run

# 8. Individual scripts (same evidence-dir as the run)
python scripts/01_preflight.py  --evidence-dir evidence/my-run
python scripts/04_health_check.py --evidence-dir evidence/my-run
python scripts/05_smoke_tests.py  --evidence-dir evidence/my-run --target-version 17.10.1

# 9. Scheduled release monitor (e.g. cron weekly)
python scripts/release_monitor.py --slack

# 10. Email change record after upgrade (SMTP env vars required)
python scripts/send_change_record_email.py --evidence-dir evidence/my-run
```

---

## 15. Next Steps / Future Improvements

These were discussed but not yet implemented:

- [ ] **Confluence integration** — auto-publish `change_record.html` to a Confluence page after each upgrade
- [ ] **Jira/ServiceNow integration** — auto-update change ticket status at each pipeline stage
- [x] **Scheduled release monitor** — `scripts/release_monitor.py` compares self-hosted `/version` to GitLab.com latest stable; optional `--slack` + `SLACK_WEBHOOK_URL`
- [~] **Multi-instance / topology** — **partial:** multiple **application** nodes + external PG flags via env; full topologies (separate Gitaly, geo, fleet staging→prod orchestration) not implemented
- [ ] **Web UI dashboard** — React/Next.js dashboard to review plans and approve upgrades from a browser
- [ ] **Rollback automation** — auto-trigger VM snapshot revert if smoke tests fail
- [x] **Email report** — `scripts/send_change_record_email.py` attaches `change_record.html` via SMTP (`SMTP_*`, `EMAIL_FROM`, `EMAIL_TO` in `.env.example`)
- [ ] **Hop script `--dry-run` without SSH** — today dry-run still may open SSH for some paths; optional improvement for local simulation

---

## 16. Chat History Reference

This project was designed and built in a single conversation with the following flow:

1. Problem discussion — manual GitLab upgrades are error-prone
2. 5 solution ideas presented — Pipeline-Driven Execution Engine selected as foundation
3. Six-stage upgrade flow designed (plan → preflight → approval → backup → hops → finalize)
4. AI Agent designed — reads release notes, resolves upgrade path, extracts breaking changes
5. Python project created at `D:\Developer\gitlab-upgrade-agent`
6. Evidence & Change Record system added (`EvidenceCollector` + HTML reporter)
7. Execution scripts added (preflight, backup, upgrade hop, health check, smoke tests)
8. Earlier iterations included a Jenkinsfile + `JENKINS.md`; orchestration is now `run_pipeline.py` only
9. This `PROJECT_SUMMARY.md` maintained for future reference
10. Upgrade path + PostgreSQL notices sourced from `docs.gitlab.com` (upgrade paths + per-major change pages); release notes use `docs.gitlab.com/releases/...`
11. Multi-node pool, per-hop approval, PG-safe pre-install stops, and status-driven service recovery added to `ssh_runner.py`, `run_pipeline.py`, and `03_upgrade_hop.py`
