# GitLab Upgrade AI Agent

An AI-powered agent that reads GitLab release notes, resolves required upgrade stops,
and generates a structured upgrade plan — ready to be consumed by Jenkins.

## What it does

1. **Detects** your current GitLab version via API
2. **Resolves** the safe upgrade path (including required stops you cannot skip)
3. **Reads** release notes for each intermediate version
4. **Extracts** breaking changes, manual steps, and deprecated configs using an LLM
5. **Generates** a validated `upgrade_plan.json` for your Jenkins pipeline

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
# Edit .env with your GitLab host, token, and LLM settings
```

### 3. Run the agent

```bash
# Upgrade to latest stable (auto-detected)
python run_agent.py

# Upgrade to a specific version
python run_agent.py --target 17.10.1

# Use Ollama (local LLM — no API key needed)
python run_agent.py --target 17.10.1 --provider ollama --model llama3.1:8b

# Dry-run (preview plan, don't save file)
python run_agent.py --target 17.10.1 --dry-run
```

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

## Jenkins Integration

Add as **Stage 0** in your Jenkinsfile:

```groovy
stage('Stage 0 — AI Upgrade Planner') {
    steps {
        sh """
            python run_agent.py \
                --target ${params.TARGET_VERSION} \
                --output upgrade_plan.json \
                --log-level INFO
        """
        archiveArtifacts artifacts: 'upgrade_plan.json'
    }
}

stage('Stage 1 — Read Plan') {
    steps {
        script {
            def plan = readJSON file: 'upgrade_plan.json'
            env.UPGRADE_PATH   = plan.upgrade_path.collect { it.to_version }.join(',')
            env.OVERALL_RISK   = plan.overall_risk
            env.HAS_MANUAL     = plan.upgrade_path.any { it.manual_steps.size() > 0 }.toString()
            env.EST_DOWNTIME   = plan.total_estimated_downtime

            slackSend channel: '#gitlab-ops',
                message: """
                *GitLab Upgrade Plan Ready*
                • Path: ${env.UPGRADE_PATH}
                • Risk: ${env.OVERALL_RISK}
                • Estimated downtime: ${env.EST_DOWNTIME}
                • Manual steps required: ${env.HAS_MANUAL}
                """
        }
    }
}
```

---

## Project Structure

```
gitlab-upgrade-agent/
├── run_agent.py              # CLI entry point (Jenkins calls this)
├── requirements.txt
├── .env.example
├── agent/
│   ├── core.py               # Main orchestrator pipeline
│   ├── llm_factory.py        # OpenAI / Ollama factory
│   ├── schemas/
│   │   └── upgrade_plan.py   # Pydantic output models
│   └── tools/
│       ├── gitlab_api.py     # Live GitLab instance API calls
│       ├── docs_scraper.py   # GitLab upgrade docs + path resolver
│       └── release_parser.py # Release notes fetcher + LLM extractor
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
| `GITLAB_TOKEN` | Yes | — | GitLab personal access token (read API scope) |
| `OUTPUT_FILE` | No | `upgrade_plan.json` | Default output file name |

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
