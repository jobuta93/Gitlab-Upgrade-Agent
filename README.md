# GitLab Upgrade AI Agent

An AI-powered agent that reads GitLab release notes, resolves required upgrade stops,
and generates a structured upgrade plan — then runs **preflight → backup → upgrades → smoke tests**
via `run_pipeline.py` (no CI server required).

## What it does

1. **Detects** your current GitLab version via API
2. **Resolves** the safe upgrade path (including required stops you cannot skip)
3. **Reads** release notes for each intermediate version
4. **Extracts** breaking changes, manual steps, and deprecated configs using an LLM
5. **Generates** a validated plan (`upgrade_plan.json` + evidence under `evidence/`)
6. **Orchestrates** SSH/API scripts for backup, hop-by-hop upgrades, and verification

## Supported LLMs

| Provider | Models |
|---|---|
| OpenAI | `gpt-4o` (default), `gpt-4-turbo`, `gpt-3.5-turbo` |
| Ollama (local) | `llama3.1:8b`, `llama3.1:70b`, `mistral`, `qwen2.5` |

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env: GitLab URL/token, LLM keys, SSH settings for scripts (GITLAB_SSH_*)
```

### 3. Run the AI planner only

```bash
# Upgrade path to latest stable (auto-detected)
python run_agent.py

# Upgrade to a specific version
python run_agent.py --target 17.10.1

# Use Ollama (local LLM — no API key needed)
python run_agent.py --target 17.10.1 --provider ollama --model llama3.1:8b

# Dry-run (preview plan; workspace JSON not written — evidence dir still populated)
python run_agent.py --target 17.10.1 --dry-run
```

### 4. Run the full upgrade pipeline (scripts only)

Runs planner (unless `--skip-plan`), preflight, interactive approval, backup, each hop,
smoke tests, and regenerates `change_record.html`.

```bash
python run_pipeline.py --target 17.10.1

# Simulate SSH/package steps without changing the server
python run_pipeline.py --target 17.10.1 --dry-run --yes

# Re-run execution using an existing evidence directory (skip AI planner)
python run_pipeline.py --skip-plan --evidence-dir evidence/20260428_153000__16-11-3_to_17-10-1

# Non-interactive approval (use only when appropriate)
python run_pipeline.py --target 17.10.1 --yes

# Always regenerate the AI plan (otherwise reused when target unchanged)
python run_pipeline.py --target 17.10.1 --force-plan
```

Re-running `run_pipeline.py` with the same `--target` skips `run_agent.py` when `upgrade_plan.json`, `evidence_dir.txt`, and evidence `00_upgrade_plan.json` already agree. Without `--target`, reuse happens only if the plan’s target matches **latest stable** from GitLab.com (requires network).

Individual stages remain runnable on their own — see docstrings under `scripts/`.

---

## Output — upgrade_plan.json

```json
{
  "generated_at": "2026-04-28T15:00:00+00:00",
  "current_version": "15.11.8",
  "target_version": "17.10.1",
  "overall_risk": "high",
  "total_hops": 4,
  "has_required_stops": true,
  "upgrade_path": [
    {
      "from_version": "15.11.8",
      "to_version": "16.0.8",
      "required_stop": true,
      "risk_level": "high",
      "breaking_changes": [
        "Legacy Sidekiq queue migration must complete before upgrading"
      ],
      "manual_steps": [
        "Run: gitlab-rake gitlab:background_migrations:finalize before upgrading"
      ],
      "deprecated_configs": [
        "gitlab_rails['sidekiq_log_format'] removed"
      ],
      "estimated_downtime": "25–35 min",
      "notes": "Major version boundary — all background migrations must be complete",
      "release_url": "https://about.gitlab.com/releases/16.0/"
    }
  ],
  "pre_upgrade_actions": [
    "Verify last backup completed successfully within 24 hours",
    "Check disk space: minimum 10GB free on /var/opt/gitlab",
    "Notify stakeholders of maintenance window"
  ],
  "post_upgrade_validation": [
    "Confirm GitLab web UI responds at https://gitlab.yourcompany.com",
    "Run: gitlab-rake gitlab:check SANITIZE=true",
    "Test: clone a repository and push a commit",
    "Trigger a test CI pipeline"
  ],
  "total_estimated_downtime": "60–80 min including buffer",
  "recommended_window": "weekend",
  "ai_summary": "This upgrade spans 4 required hops across two major versions..."
}
```

---

## Project Structure

```
gitlab-upgrade-agent/
├── run_pipeline.py           # End-to-end upgrade orchestrator (CLI)
├── run_agent.py              # AI planner CLI
├── requirements.txt
├── .env.example
├── agent/
│   ├── core.py               # Agent orchestrator pipeline
│   ├── llm_factory.py        # OpenAI / Ollama factory
│   ├── schemas/
│   │   └── upgrade_plan.py   # Pydantic output models
│   └── tools/
│       ├── gitlab_api.py     # Live GitLab instance API calls
│       ├── docs_scraper.py   # GitLab upgrade docs + path resolver
│       └── release_parser.py # Release notes fetcher + LLM extractor
└── scripts/
    ├── ssh_runner.py         # Shared SSH client
    ├── 01_preflight.py …     # Preflight, backup, hop, health, smoke
    └── ...
```

---

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `LLM_PROVIDER` | No | `openai` | `openai` or `ollama` |
| `OPENAI_API_KEY` | If OpenAI | — | Your OpenAI API key |
| `OPENAI_MODEL` | No | `gpt-4o` | OpenAI model name |
| `OLLAMA_BASE_URL` | If Ollama | `http://localhost:11434` | Ollama server URL |
| `OLLAMA_MODEL` | No | `llama3.1:8b` | Ollama model name |
| `GITLAB_HOST` | Yes | — | Your GitLab URL, e.g. `https://gitlab.company.com` |
| `GITLAB_TOKEN` | Yes | — | GitLab personal access token (API scope) |
| `GITLAB_SSH_HOST` | No | — | SSH hostname/IP when it differs from `GITLAB_HOST` |
| `GITLAB_SSH_USER` | For scripts | — | SSH user on the GitLab server |
| `GITLAB_SSH_KEY_PATH` | For scripts | — | Private key path for SSH |
| `GITLAB_SSH_PORT` | No | `22` | SSH port |
| `SMOKE_TEST_PROJECT` | Recommended | — | `group/project` for smoke tests |
| `OUTPUT_FILE` | No | `upgrade_plan.json` | Default planner output filename |

See `.env.example` for snapshot, Slack webhook, and email options.

---

## Using Ollama (fully local, no API costs)

```bash
# Pull a model
ollama pull llama3.1:8b

# Run the agent with Ollama
python run_agent.py --provider ollama --model llama3.1:8b --target 17.10.1
```

Recommended Ollama models for this task:

- `llama3.1:8b` — fast, good for extraction
- `llama3.1:70b` — better reasoning, slower
- `qwen2.5:14b` — strong instruction following
- `mistral:7b` — lightweight option
