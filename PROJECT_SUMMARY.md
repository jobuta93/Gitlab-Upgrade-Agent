# Project Summary — GitLab Upgrade Automation with AI Agent

> **Purpose of this file:** Complete context for continuing this project in a future chat or onboarding a new engineer.
> Last updated: 2026-05-02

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
│  Layer 2 — Jenkins Pipeline (6 stages)                  │
│  Executes the upgrade hop-by-hop via SSH with           │
│  pre-flight gates, human approval, and auto-rollback    │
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
├── Jenkinsfile                        ← Complete 6-stage Jenkins pipeline
├── run_agent.py                       ← CLI entry point (called by Jenkins Stage 0)
├── requirements.txt                   ← Python dependencies
├── .env.example                       ← Environment variable template
├── README.md                          ← Project overview + quick start
├── JENKINS.md                         ← Jenkins integration guide (11 sections)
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
└── scripts/                           ← Jenkins pipeline execution scripts
    ├── ssh_runner.py                  ← Shared Paramiko SSH client
    ├── 01_preflight.py                ← 9 pre-flight checks via SSH
    ├── 02_backup.py                   ← gitlab-backup + config + VM snapshot
    ├── 03_upgrade_hop.py              ← Single version hop execution
    ├── 04_health_check.py             ← 6 API health checks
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

### Human approval gate
The pipeline always pauses at Stage 2 for a human to review the AI plan and approve.
Manual steps identified by the LLM also cause per-hop pauses during execution.

---

## 6. Jenkins Pipeline — 6 Stages

| Stage | Name | What it does |
|---|---|---|
| 0 | AI Upgrade Planner | Runs Python agent → produces `upgrade_plan.json` + `evidence_dir.txt` |
| 1 | Pre-flight Checks | 9 SSH checks (disk, DB migrations, backup age, services, memory) |
| 2 | Human Approval | Sends Slack notification, waits for Jenkins input (approver + ticket number) |
| 3 | Backup & Snapshot | `gitlab-backup create`, config file backup, optional VM snapshot |
| 4 | Execute Upgrade | Hop-by-hop: maintenance mode → apt install → reconfigure → db migrate → verify |
| 5 | Smoke Tests | 8 API tests: version check, auth, list projects, commit, CI trigger, runners |
| 6 | Finalize Evidence | Final health check, regenerate `change_record.html`, archive all artifacts |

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
    │       ├── release_notes.txt
    │       ├── extracted_info.json
    │       ├── 00_manual_steps.json
    │       ├── 01_maintenance_mode_on.json / .log
    │       ├── 02_package_install.json / .log
    │       ├── 03_reconfigure.json / .log
    │       ├── 04_db_migrate.json / .log
    │       ├── 05_version_verify.json / .log
    │       ├── 06_gitlab_check.json / .log
    │       ├── 07_maintenance_mode_off.json / .log
    │       ├── pre_health.json
    │       └── post_health.json
    ├── 10_health_check.json
    ├── 11_smoke_tests.json / .log
    ├── 12_final_health.json
    ├── manifest.json                  ← SHA256 fingerprint of every artifact
    └── change_record.html             ← self-contained HTML audit report
```

---

## 9. Output Models (Pydantic)

### `VersionHop`
```python
from_version: str
to_version: str
required_stop: bool
risk_level: RiskLevel          # low | medium | high
breaking_changes: List[str]
manual_steps: List[str]        # Jenkins pauses here for human confirmation
deprecated_configs: List[str]
estimated_downtime: str
notes: str
release_url: str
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
| `GITLAB_SSH_USER` | scripts | Yes | `ubuntu` |
| `GITLAB_SSH_KEY_PATH` | scripts | Yes | — |
| `GITLAB_SSH_PORT` | scripts | No | `22` |
| `SSH_TIMEOUT` | scripts | No | `300` |
| `SMOKE_TEST_PROJECT` | 05_smoke_tests | Recommended | — |
| `SNAPSHOT_PROVIDER` | 02_backup | No | — (`aws` or `vmware`) |
| `AWS_VOLUME_ID` | 02_backup | If AWS | — |
| `VMWARE_VM_NAME` | 02_backup | If VMware | — |
| `SLACK_CHANNEL` | Jenkinsfile | Recommended | `#gitlab-ops` |

---

## 11. Jenkins Credentials Required

| Credential ID | Type | Value |
|---|---|---|
| `gitlab-token` | Secret text | GitLab personal access token (`glpat-xxxx`) |
| `gitlab-ssh-key` | SSH Username + Private Key | SSH key for GitLab server |
| `openai-api-key` | Secret text | OpenAI API key (if using OpenAI) |

---

## 12. Jenkins Plugins Required

```
Pipeline, Pipeline Stage View, Credentials Binding,
SSH Agent, Slack Notification, HTML Publisher,
AnsiColor, Timestamper, Workspace Cleanup
```

---

## 13. Python Dependencies (key packages)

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
```

---

## 14. Known Required GitLab Upgrade Stops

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

## 15. How to Run Locally (without Jenkins)

```bash
# 1. Clone / navigate to project
cd D:\Developer\gitlab-upgrade-agent

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# Edit .env: set GITLAB_HOST, GITLAB_TOKEN, OPENAI_API_KEY (or OLLAMA settings)

# 4. Run AI planner only
python run_agent.py --target 17.10.1

# 5. Run with Ollama (no API cost)
python run_agent.py --target 17.10.1 --provider ollama --model llama3.1:8b

# 6. Dry-run (no changes made)
python run_agent.py --target 17.10.1 --dry-run

# 7. Run individual pipeline scripts
python scripts/01_preflight.py  --evidence-dir evidence/my-run
python scripts/04_health_check.py --evidence-dir evidence/my-run
python scripts/05_smoke_tests.py  --evidence-dir evidence/my-run --target-version 17.10.1

# 8. Scheduled release monitor (cron / Jenkins weekly)
python scripts/release_monitor.py --slack

# 9. Email change record after upgrade (SMTP env vars required)
python scripts/send_change_record_email.py --evidence-dir evidence/my-run
```

---

## 16. Next Steps / Future Improvements

These were discussed but not yet implemented:

- [ ] **Confluence integration** — auto-publish `change_record.html` to a Confluence page after each upgrade
- [ ] **Jira/ServiceNow integration** — auto-update change ticket status at each pipeline stage
- [x] **Scheduled release monitor** — `scripts/release_monitor.py` compares self-hosted `/version` to GitLab.com latest stable; optional `--slack` + `SLACK_WEBHOOK_URL`
- [ ] **Multi-instance support** — upgrade a fleet of GitLab instances (staging → production sequence)
- [ ] **Web UI dashboard** — React/Next.js dashboard to review plans and approve upgrades from a browser
- [ ] **Rollback automation** — auto-trigger VM snapshot revert if smoke tests fail
- [x] **Email report** — `scripts/send_change_record_email.py` attaches `change_record.html` via SMTP (`SMTP_*`, `EMAIL_FROM`, `EMAIL_TO` in `.env.example`)

---

## 17. Chat History Reference

This project was designed and built in a single conversation with the following flow:

1. Problem discussion — manual GitLab upgrades are error-prone
2. 5 solution ideas presented — Pipeline-Driven Execution Engine selected as foundation
3. Jenkins pipeline architecture designed with 6 stages
4. AI Agent designed — reads release notes, resolves upgrade path, extracts breaking changes
5. Python project created at `D:\Developer\gitlab-upgrade-agent`
6. Evidence & Change Record system added (`EvidenceCollector` + HTML reporter)
7. Jenkins execution scripts added (preflight, backup, upgrade hop, health check, smoke tests)
8. `Jenkinsfile` written with full 6-stage declarative pipeline
9. `JENKINS.md` written with 11-section integration guide
10. This `PROJECT_SUMMARY.md` written for future reference
