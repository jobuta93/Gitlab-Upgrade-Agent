# Jenkins Integration Guide

Complete step-by-step guide to connect this project to Jenkins and run the GitLab upgrade pipeline.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Install Required Jenkins Plugins](#2-install-required-jenkins-plugins)
3. [Configure Jenkins Credentials](#3-configure-jenkins-credentials)
4. [Configure Jenkins Environment Variables](#4-configure-jenkins-environment-variables)
5. [Set Up Python on Jenkins Agent](#5-set-up-python-on-jenkins-agent)
6. [Create the Pipeline Job](#6-create-the-pipeline-job)
7. [First Run Walkthrough](#7-first-run-walkthrough)
8. [Understanding the Evidence Output](#8-understanding-the-evidence-output)
9. [Viewing the Change Record Report](#9-viewing-the-change-record-report)
10. [Rollback Procedure](#10-rollback-procedure)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. Prerequisites

Before starting, make sure you have:

| Item | Requirement |
|---|---|
| Jenkins | Version 2.387 or later (LTS recommended) |
| Jenkins agent OS | Linux (Ubuntu 20.04+ or RHEL 8+) |
| Python | 3.10 or later on the Jenkins agent |
| SSH access | Jenkins agent can SSH to your GitLab server |
| GitLab token | Personal access token with `api` + `read_api` scopes |
| LLM access | OpenAI API key **or** Ollama running on the network |
| Slack (optional) | Slack app with Incoming Webhooks or Jenkins CI app |

---

## 2. Install Required Jenkins Plugins

Go to **Manage Jenkins → Plugins → Available plugins** and install:

| Plugin | Why it is needed |
|---|---|
| **Pipeline** | Core declarative pipeline support |
| **Pipeline: Stage View** | Visualise stage progress in the UI |
| **Credentials Binding** | Inject secrets into pipeline steps |
| **SSH Agent** | Manage SSH private keys as credentials |
| **Slack Notification** | Send upgrade status messages to Slack |
| **HTML Publisher** | Publish the `change_record.html` as a build artifact |
| **AnsiColor** | Coloured terminal output in the console log |
| **Timestamper** | Add timestamps to every log line |
| **Workspace Cleanup** | Clean workspace after builds |

Restart Jenkins after installing all plugins.

---

## 3. Configure Jenkins Credentials

Go to **Manage Jenkins → Credentials → System → Global credentials → Add Credential**.

### 3.1 GitLab API Token

| Field | Value |
|---|---|
| Kind | **Secret text** |
| ID | `gitlab-token` |
| Secret | Your GitLab personal access token (`glpat-xxxx`) |
| Description | GitLab API token for upgrade agent |

**How to create a GitLab token:**
1. Log in to your GitLab instance
2. Go to **User Settings → Access Tokens**
3. Create a token with scopes: `api`, `read_api`, `read_repository`
4. Copy the token value immediately (shown only once)

---

### 3.2 SSH Private Key (Jenkins → GitLab server)

| Field | Value |
|---|---|
| Kind | **SSH Username with private key** |
| ID | `gitlab-ssh-key` |
| Username | `ubuntu` (or your GitLab server's SSH user) |
| Private Key | Enter directly → paste the private key content |
| Description | SSH key for GitLab server access |

**How to set up SSH key pair:**

Run this on your Jenkins agent:

```bash
# Generate a key pair (if you don't have one)
ssh-keygen -t ed25519 -C "jenkins-gitlab-upgrade" -f ~/.ssh/jenkins_gitlab

# Copy the public key to your GitLab server
ssh-copy-id -i ~/.ssh/jenkins_gitlab.pub ubuntu@gitlab.yourcompany.com

# Test the connection
ssh -i ~/.ssh/jenkins_gitlab ubuntu@gitlab.yourcompany.com "gitlab-ctl status"
```

Paste the **private key** content (`~/.ssh/jenkins_gitlab`) into the Jenkins credential.

---

### 3.3 OpenAI API Key (if using OpenAI)

| Field | Value |
|---|---|
| Kind | **Secret text** |
| ID | `openai-api-key` |
| Secret | `sk-...` |
| Description | OpenAI API key for upgrade planner |

---

## 4. Configure Jenkins Environment Variables

Go to **Manage Jenkins → Configure System → Global properties → Environment variables**.

Add these variables:

| Name | Example Value | Description |
|---|---|---|
| `GITLAB_HOST` | `https://gitlab.yourcompany.com` | URL of your GitLab instance |
| `GITLAB_SSH_USER` | `ubuntu` | Linux user on the GitLab server |
| `GITLAB_SSH_PORT` | `22` | SSH port (default 22) |
| `SMOKE_TEST_PROJECT` | `devops/smoke-test` | Project path used for smoke tests |
| `SLACK_CHANNEL` | `#gitlab-ops` | Slack channel for notifications |
| `LLM_PROVIDER` | `openai` | Default LLM: `openai` or `ollama` |
| `OLLAMA_BASE_URL` | `http://ollama.internal:11434` | Ollama server URL (if using Ollama) |

> **Tip:** If using Ollama, make sure the Ollama server is reachable from the Jenkins agent network.

---

## 5. Set Up Python on Jenkins Agent

SSH into your Jenkins agent and run:

```bash
# Install Python 3.10+
sudo apt-get update && sudo apt-get install -y python3 python3-pip python3-venv

# Verify version
python3 --version   # Should print 3.10 or higher
```

The pipeline installs dependencies automatically at workspace setup. To pre-install globally on the agent:

```bash
pip3 install -r /path/to/gitlab-upgrade-agent/requirements.txt
```

Or let Jenkins install them per-build by adding this as the first `sh` step in Stage 0:

```groovy
sh 'pip3 install -r requirements.txt --quiet'
```

---

## 6. Create the Pipeline Job

### 6.1 Put the project in a Git repository

```bash
cd D:\Developer\gitlab-upgrade-agent   # or wherever you saved it

git init
git add .
git commit -m "Initial commit — GitLab upgrade agent"

# Push to your GitLab (or GitHub/Bitbucket)
git remote add origin https://gitlab.yourcompany.com/devops/gitlab-upgrade-agent.git
git push -u origin main
```

### 6.2 Create a new Jenkins Pipeline job

1. Go to Jenkins dashboard → **New Item**
2. Name: `gitlab-upgrade-pipeline`
3. Type: **Pipeline**
4. Click **OK**

### 6.3 Configure the job

In the job configuration page:

**General tab:**
- [x] Do not allow concurrent builds
- [x] This project is parameterized ← the Jenkinsfile handles this automatically

**Build Triggers tab:**
- Leave empty (this is a manually triggered pipeline)
- Optionally: add a build trigger on a schedule to check for updates

**Pipeline tab:**
- Definition: **Pipeline script from SCM**
- SCM: **Git**
- Repository URL: `https://gitlab.yourcompany.com/devops/gitlab-upgrade-agent.git`
- Credentials: add your GitLab repo access credentials
- Branch: `*/main`
- Script Path: `Jenkinsfile`

Click **Save**.

---

## 7. First Run Walkthrough

### Step 1 — Trigger the pipeline

1. Open the job `gitlab-upgrade-pipeline`
2. Click **Build with Parameters**
3. Fill in the parameters:

| Parameter | Value for first run |
|---|---|
| `TARGET_VERSION` | Leave empty (auto-detects latest stable) |
| `LLM_PROVIDER` | `openai` (or `ollama` if you have it) |
| `LLM_MODEL` | Leave empty (uses default) |
| `DRY_RUN` | ✅ **Check this for your first run** |
| `SKIP_SNAPSHOT` | Check if no VM snapshot is configured |

4. Click **Build**

### Step 2 — Watch Stage 0 (AI Planner)

The AI agent runs first. In the console log you will see:

```
[INFO] GitLab Upgrade Agent — starting
[INFO] [Step 1] Detecting current GitLab version...
[INFO]          Current version: 16.11.3
[INFO] [Step 2] Fetching latest stable...
[INFO]          Target version: 17.10.1
[INFO] [Step 3] Resolving upgrade path...
[INFO]          Path: 16.11.3 → 17.3.1 → 17.10.1
[INFO] [Step 4] Analysing 2 hop(s)...
[INFO] [Step 5] Synthesizing upgrade plan with LLM...
[INFO] Plan ready — 2 hops, risk: medium, downtime: 35–50 min
```

### Step 3 — Review the plan

After Stage 0 completes:
1. Click **upgrade_plan.json** in the build artifacts to review the plan
2. Check the AI summary, risk level, and manual steps

### Step 4 — Approval gate

When Stage 2 runs, Jenkins pauses and sends a Slack message.  
You will also see an **Input** button in Jenkins:

1. A Slack message arrives in `#gitlab-ops` with the upgrade summary
2. Click the link in Slack, or find the pending **Input** in the Jenkins build page
3. Enter your change ticket number (optional)
4. Click **Approve & Start** to proceed, or **Abort** to cancel

### Step 5 — Monitor execution

Each stage shows its progress in the Stage View. The console shows real-time output for every SSH command on the GitLab server.

### Step 6 — Review results

After the pipeline finishes:
1. Go to the build page
2. Click **GitLab Upgrade Change Record** (published HTML report)
3. Review the full audit trail with all evidence

---

## 8. Understanding the Evidence Output

After every run, all artifacts are archived in Jenkins under **Build Artifacts**:

```
evidence/
└── 20260428_153000__16-11-3_to_17-10-1/
    ├── 00_upgrade_plan.json       ← AI-generated plan
    ├── 01_version_detection.json  ← current + target version
    ├── 02_upgrade_path.json       ← resolved hop list
    ├── 03_preflight_checks.json   ← 9 pre-flight check results
    ├── 03_preflight_checks.log    ← human-readable check log
    ├── 04_backup.json             ← backup file info + checksum
    ├── 04_backup.log
    ├── 05_approval.json           ← approver name + change ticket
    ├── hops/
    │   └── hop_01__16-11-3_to_17-3-1/
    │       ├── 02_package_install.log  ← full apt-get output
    │       ├── 03_reconfigure.log      ← full gitlab-ctl reconfigure output
    │       ├── 04_db_migrate.log       ← full rake db:migrate output
    │       ├── pre_health.json
    │       └── post_health.json
    ├── 11_smoke_tests.json        ← 8 end-to-end test results
    ├── 12_final_health.json       ← final health check
    ├── manifest.json              ← SHA256 fingerprint of every file
    └── change_record.html         ← full HTML audit report
```

Every file in `manifest.json` has a SHA256 fingerprint, making the evidence tamper-evident.

---

## 9. Viewing the Change Record Report

The HTML change record is published automatically by the **HTML Publisher** plugin.

**To view it:**
1. Open the Jenkins build
2. Click **GitLab Upgrade Change Record** in the left sidebar
3. The report opens in a new tab

**To share it:**
- Download `change_record.html` from build artifacts — it is fully self-contained (no external CSS/JS)
- Attach it directly to your Jira/ServiceNow change ticket
- Upload it to Confluence as a page attachment

**The report contains:**
- Upgrade summary and AI analysis
- Per-hop evidence with expandable log sections
- Complete pre-flight check results
- Smoke test results with pass/fail status
- Evidence manifest with checksums
- Sign-off section for Executed by / Reviewed by / Approved by

---

## 10. Rollback Procedure

If the upgrade fails, the pipeline stops automatically. To roll back:

### Option A — Restore from backup (application-level)

```bash
# SSH to the GitLab server
ssh ubuntu@gitlab.yourcompany.com

# List available backups
ls -lh /var/opt/gitlab/backups/

# Stop GitLab
sudo gitlab-ctl stop

# Restore backup (replace timestamp with your backup filename)
sudo gitlab-backup restore BACKUP=1714320000_2026_04_28_17.3.1_gitlab_backup

# Restore config files
sudo cp /var/opt/gitlab/backups/config_20260428_153000/gitlab.rb /etc/gitlab/gitlab.rb
sudo cp /var/opt/gitlab/backups/config_20260428_153000/gitlab-secrets.json /etc/gitlab/gitlab-secrets.json

# Reconfigure and start
sudo gitlab-ctl reconfigure
sudo gitlab-ctl start
```

### Option B — Restore VM snapshot (faster)

If you configured `SNAPSHOT_PROVIDER`, revert the VM to the pre-upgrade snapshot using your cloud console or VMware vSphere.

### After rollback

1. Run a health check to confirm the instance is working
2. Update the change ticket with the rollback details
3. Archive the failed build's evidence for post-mortem analysis

---

## 11. Troubleshooting

### Stage 0 fails — "GITLAB_HOST is not set"

**Cause:** The environment variable is not set in Jenkins.  
**Fix:** Go to **Manage Jenkins → Configure System → Global properties → Environment variables** and add `GITLAB_HOST`.

---

### Stage 0 fails — "OPENAI_API_KEY is not set"

**Cause:** OpenAI credentials not configured.  
**Fix 1:** Add `openai-api-key` credential and inject it in the Jenkinsfile:
```groovy
withCredentials([string(credentialsId: 'openai-api-key', variable: 'OPENAI_API_KEY')]) {
    sh 'python run_agent.py ...'
}
```
**Fix 2:** Switch to Ollama — set `LLM_PROVIDER=ollama` in parameters.

---

### Stage 0 fails — "Could not reach GitLab"

**Cause:** Network issue between Jenkins agent and GitLab instance.  
**Fix:**
```bash
# Test from Jenkins agent
curl -sk https://gitlab.yourcompany.com/api/v4/version
# Should return JSON with version field
```

---

### Stage 1 fails — "Pre-flight blocked: Pending DB migrations"

**Cause:** There are unfinished database migrations from a previous incomplete upgrade.  
**Fix:** SSH to the GitLab server and run:
```bash
sudo gitlab-rake db:migrate
sudo gitlab-ctl reconfigure
```
Then re-run the pipeline.

---

### Stage 1 fails — "No backup in last 24 hours"

**Cause:** The automated backup cron has not run recently.  
**Fix:** Manually trigger a backup, then re-run:
```bash
sudo gitlab-backup create STRATEGY=copy
```

---

### SSH connection refused in Stage 1, 3, or 4

**Cause:** Jenkins agent cannot reach the GitLab server on port 22.  
**Fix:**
```bash
# Test SSH from Jenkins agent
ssh -i /path/to/key ubuntu@gitlab.yourcompany.com echo "OK"
```
Check firewall rules between Jenkins agent and GitLab server.

---

### Stage 4 fails — "Package not found"

**Cause:** The target GitLab version package is not available in the apt repository.  
**Fix:** Ensure the GitLab apt repository is configured on the server:
```bash
curl -sS https://packages.gitlab.com/install/repositories/gitlab/gitlab-ce/script.deb.sh | sudo bash
sudo apt-get update
sudo apt-cache policy gitlab-ce | head -20   # Check available versions
```

---

### Approval timeout — build failed after 2 hours

**Cause:** No one approved within the timeout window.  
**Fix:** Re-run the pipeline. The timeout is configurable in the Jenkinsfile:
```groovy
timeout(time: 2, unit: 'HOURS') {   // Change to 4 or 8 hours as needed
    input(...)
}
```

---

### HTML report shows blank page

**Cause:** Jenkins Content Security Policy blocks inline HTML.  
**Fix:** Run this in **Manage Jenkins → Script Console**:
```groovy
System.setProperty("hudson.model.DirectoryBrowserSupport.CSP",
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';")
```

---

## Appendix — Recommended Jenkins Job Settings

| Setting | Recommended Value |
|---|---|
| Max concurrent builds | 1 (do not allow concurrent) |
| Build retention | Keep last 20 builds, last 10 with artifacts |
| Build timeout | 4 hours |
| Approval timeout | 2 hours |
| Log rotation | Keep 6 months of build history |
| Artifact fingerprinting | Enabled |

---

## Appendix — Required Environment Variables Summary

| Variable | Where to set | Required |
|---|---|---|
| `GITLAB_HOST` | Jenkins Global Env Vars | Yes |
| `GITLAB_SSH_USER` | Jenkins Global Env Vars | Yes |
| `GITLAB_TOKEN` | Jenkins Credential (`gitlab-token`) | Yes |
| `GITLAB_SSH_KEY_PATH` | Jenkins Credential (`gitlab-ssh-key`) | Yes |
| `OPENAI_API_KEY` | Jenkins Credential (`openai-api-key`) | If using OpenAI |
| `OLLAMA_BASE_URL` | Jenkins Global Env Vars | If using Ollama |
| `SMOKE_TEST_PROJECT` | Jenkins Global Env Vars | Recommended |
| `SLACK_CHANNEL` | Jenkins Global Env Vars | Recommended |
| `SNAPSHOT_PROVIDER` | Jenkins Global Env Vars | Optional (`aws`/`vmware`) |
| `AWS_VOLUME_ID` | Jenkins Global Env Vars | If `SNAPSHOT_PROVIDER=aws` |
| `VMWARE_VM_NAME` | Jenkins Global Env Vars | If `SNAPSHOT_PROVIDER=vmware` |
