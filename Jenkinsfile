/*
 * GitLab Upgrade Pipeline
 * ───────────────────────
 * Full automated upgrade pipeline with AI planning, evidence collection,
 * and a human approval gate before any changes are made to production.
 *
 * Required Jenkins credentials:
 *   gitlab-token          → Secret text  — GitLab personal access token
 *   gitlab-ssh-key        → SSH private key — access to GitLab server
 *
 * Required Jenkins env vars (configure in Manage Jenkins → Configure System):
 *   GITLAB_HOST           → https://gitlab.yourcompany.com
 *   GITLAB_SSH_USER       → ubuntu  (or whichever user owns the GitLab install)
 *   SMOKE_TEST_PROJECT    → devops/smoke-test-repo  (optional)
 *   SLACK_CHANNEL         → #gitlab-ops
 */

pipeline {

    agent any

    parameters {
        string(
            name: 'TARGET_VERSION',
            defaultValue: '',
            description: 'GitLab version to upgrade to (e.g. 17.10.1). Leave empty to auto-detect latest stable.'
        )
        choice(
            name: 'LLM_PROVIDER',
            choices: ['openai', 'ollama'],
            description: 'LLM provider for the AI upgrade planner'
        )
        string(
            name: 'LLM_MODEL',
            defaultValue: '',
            description: 'LLM model override (e.g. gpt-4o, llama3.1:8b). Leave empty to use default.'
        )
        booleanParam(
            name: 'DRY_RUN',
            defaultValue: false,
            description: 'Simulate all steps without making real changes to GitLab'
        )
        booleanParam(
            name: 'SKIP_SNAPSHOT',
            defaultValue: false,
            description: 'Skip VM snapshot step (useful if snapshot is handled externally)'
        )
    }

    environment {
        GITLAB_HOST       = "${env.GITLAB_HOST ?: 'https://gitlab.yourcompany.com'}"
        GITLAB_SSH_USER   = "${env.GITLAB_SSH_USER ?: 'ubuntu'}"
        SLACK_CHANNEL     = "${env.SLACK_CHANNEL ?: '#gitlab-ops'}"
        SMOKE_TEST_PROJECT = "${env.SMOKE_TEST_PROJECT ?: ''}"
        PYTHON             = 'python3'
        EVIDENCE_BASE      = "evidence"
    }

    options {
        timestamps()
        timeout(time: 4, unit: 'HOURS')
        buildDiscarder(logRotator(numToKeepStr: '20', artifactNumToKeepStr: '10'))
        ansiColor('xterm')
    }

    stages {

        // ══════════════════════════════════════════════════════
        // STAGE 0 — AI Upgrade Planner
        // ══════════════════════════════════════════════════════
        stage('Stage 0 — AI Upgrade Planner') {
            steps {
                withCredentials([string(credentialsId: 'gitlab-token', variable: 'GITLAB_TOKEN')]) {
                    withEnv([
                        "LLM_PROVIDER=${params.LLM_PROVIDER}",
                        "LLM_MODEL=${params.LLM_MODEL}",
                    ]) {
                        script {
                            def targetArg = params.TARGET_VERSION ? "--target ${params.TARGET_VERSION}" : ""
                            def dryArg    = params.DRY_RUN ? "--dry-run" : ""

                            sh """
                                ${PYTHON} run_agent.py ${targetArg} ${dryArg} \
                                    --output upgrade_plan.json \
                                    --log-level INFO
                            """

                            // Read evidence dir path written by the agent
                            env.EVIDENCE_DIR = readFile('evidence_dir.txt').trim()
                            echo "Evidence directory: ${env.EVIDENCE_DIR}"

                            // Parse plan fields for downstream stages
                            def plan = readJSON file: 'upgrade_plan.json'
                            env.CURRENT_VERSION   = plan.current_version
                            env.TARGET_VERSION_R  = plan.target_version
                            env.OVERALL_RISK      = plan.overall_risk
                            env.TOTAL_HOPS        = plan.total_hops.toString()
                            env.EST_DOWNTIME      = plan.total_estimated_downtime
                            env.MAINT_WINDOW      = plan.recommended_window
                            env.AI_SUMMARY        = plan.ai_summary.take(500)

                            // Build hop list: "16.0.8,16.11.5,17.10.1"
                            env.HOP_LIST = plan.upgrade_path.collect { it.to_version }.join(',')
                        }
                    }
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: 'upgrade_plan.json', allowEmptyArchive: true
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 1 — Pre-flight Checks
        // ══════════════════════════════════════════════════════
        stage('Stage 1 — Pre-flight Checks') {
            steps {
                withCredentials([
                    string(credentialsId: 'gitlab-token', variable: 'GITLAB_TOKEN'),
                    sshUserPrivateKey(credentialsId: 'gitlab-ssh-key', keyFileVariable: 'GITLAB_SSH_KEY_PATH')
                ]) {
                    script {
                        sh """
                            ${PYTHON} scripts/01_preflight.py \
                                --evidence-dir "${env.EVIDENCE_DIR}" \
                                --log-level INFO
                        """
                    }
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: "${env.EVIDENCE_DIR}/03_preflight_checks.*", allowEmptyArchive: true
                }
                failure {
                    slackSend(
                        channel: env.SLACK_CHANNEL,
                        color: 'danger',
                        message: """
*GitLab Upgrade BLOCKED — Pre-flight Checks Failed*
• Instance: ${env.GITLAB_HOST}
• Upgrade: ${env.CURRENT_VERSION} → ${env.TARGET_VERSION_R}
• Build: ${BUILD_URL}
Review pre-flight check results before re-running.
                        """.stripIndent().trim()
                    )
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 2 — Human Approval Gate
        // ══════════════════════════════════════════════════════
        stage('Stage 2 — Human Approval') {
            steps {
                script {
                    def riskColor = env.OVERALL_RISK == 'high' ? 'danger' : (env.OVERALL_RISK == 'medium' ? 'warning' : 'good')

                    slackSend(
                        channel: env.SLACK_CHANNEL,
                        color: riskColor,
                        message: """
*GitLab Upgrade — Approval Required*
• *From:* ${env.CURRENT_VERSION}  →  *To:* ${env.TARGET_VERSION_R}
• *Hops:* ${env.TOTAL_HOPS}  |  *Risk:* ${env.OVERALL_RISK.toUpperCase()}
• *Estimated downtime:* ${env.EST_DOWNTIME}
• *Recommended window:* ${env.MAINT_WINDOW}
• *Dry-run:* ${params.DRY_RUN}
${env.AI_SUMMARY}
*Approve or abort:* ${BUILD_URL}input
                        """.stripIndent().trim()
                    )

                    timeout(time: 2, unit: 'HOURS') {
                        def approval = input(
                            message: "Approve upgrade: ${env.CURRENT_VERSION} → ${env.TARGET_VERSION_R}?",
                            ok: 'Approve & Start',
                            submitterParameter: 'APPROVER',
                            parameters: [
                                text(name: 'CHANGE_TICKET',
                                     defaultValue: '',
                                     description: 'Change management ticket number (optional)')
                            ]
                        )
                        env.APPROVER       = approval.APPROVER ?: 'unknown'
                        env.CHANGE_TICKET  = approval.CHANGE_TICKET ?: 'N/A'
                    }

                    echo "Upgrade approved by: ${env.APPROVER} | Ticket: ${env.CHANGE_TICKET}"

                    // Save approval as evidence
                    def approvalData = [
                        approver: env.APPROVER,
                        change_ticket: env.CHANGE_TICKET,
                        approved_at: new Date().toInstant().toString(),
                        build_url: env.BUILD_URL,
                        dry_run: params.DRY_RUN,
                    ]
                    writeJSON file: "${env.EVIDENCE_DIR}/05_approval.json",
                              json: [step: "approval", status: "approved",
                                     recorded_at: new Date().toInstant().toString(),
                                     data: approvalData]
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 3 — Backup & Snapshot
        // ══════════════════════════════════════════════════════
        stage('Stage 3 — Backup & Snapshot') {
            steps {
                withCredentials([
                    sshUserPrivateKey(credentialsId: 'gitlab-ssh-key', keyFileVariable: 'GITLAB_SSH_KEY_PATH')
                ]) {
                    script {
                        def skipSnap = params.SKIP_SNAPSHOT ? "--skip-snapshot" : ""
                        def label    = "pre-upgrade-${env.TARGET_VERSION_R}-build-${BUILD_NUMBER}"

                        sh """
                            ${PYTHON} scripts/02_backup.py \
                                --evidence-dir "${env.EVIDENCE_DIR}" \
                                --label "${label}" \
                                ${skipSnap} \
                                --log-level INFO
                        """
                    }
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: "${env.EVIDENCE_DIR}/04_backup.*", allowEmptyArchive: true
                }
                failure {
                    slackSend(
                        channel: env.SLACK_CHANNEL,
                        color: 'danger',
                        message: "*Upgrade ABORTED — Backup failed.* ${BUILD_URL}"
                    )
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 4 — Execute Upgrade (hop by hop)
        // ══════════════════════════════════════════════════════
        stage('Stage 4 — Execute Upgrade') {
            steps {
                withCredentials([
                    string(credentialsId: 'gitlab-token', variable: 'GITLAB_TOKEN'),
                    sshUserPrivateKey(credentialsId: 'gitlab-ssh-key', keyFileVariable: 'GITLAB_SSH_KEY_PATH')
                ]) {
                    script {
                        def hops        = env.HOP_LIST.split(',')
                        def fromVersion = env.CURRENT_VERSION
                        def dryArg      = params.DRY_RUN ? "--dry-run" : ""

                        slackSend(
                            channel: env.SLACK_CHANNEL,
                            color: 'warning',
                            message: """
*GitLab Upgrade STARTED* — Maintenance window open
• ${env.CURRENT_VERSION} → ${env.TARGET_VERSION_R}
• ${hops.size()} hop(s): ${env.HOP_LIST}
• Approved by: ${env.APPROVER}  |  Ticket: ${env.CHANGE_TICKET}
                            """.stripIndent().trim()
                        )

                        hops.eachWithIndex { toVersion, idx ->
                            def hopNum = idx + 1
                            echo "═══ Hop ${hopNum}/${hops.size()}: ${fromVersion} → ${toVersion} ═══"

                            // Load manual steps for this hop from the plan
                            def plan = readJSON file: 'upgrade_plan.json'
                            def hopData = plan.upgrade_path.find { it.to_version == toVersion }
                            def manualSteps = hopData?.manual_steps ?: []

                            // Pause for manual steps if needed
                            if (manualSteps && !params.DRY_RUN) {
                                def stepsList = manualSteps.collect { "  • ${it}" }.join('\n')
                                slackSend(
                                    channel: env.SLACK_CHANNEL,
                                    color: 'warning',
                                    message: """
*Manual steps required before upgrading to ${toVersion}*
${stepsList}
Confirm in Jenkins when complete: ${BUILD_URL}input
                                    """.stripIndent().trim()
                                )
                                timeout(time: 30, unit: 'MINUTES') {
                                    input(
                                        message: "Confirm manual steps completed for ${toVersion}",
                                        ok: "Done — proceed with upgrade"
                                    )
                                }
                            }

                            // Execute the hop
                            sh """
                                ${PYTHON} scripts/03_upgrade_hop.py \
                                    --from-version "${fromVersion}" \
                                    --to-version   "${toVersion}"   \
                                    --evidence-dir "${env.EVIDENCE_DIR}" \
                                    --hop-index    ${hopNum}         \
                                    ${dryArg}                        \
                                    --log-level INFO
                            """

                            fromVersion = toVersion
                            echo "Hop ${hopNum} completed: now at ${fromVersion}"
                        }
                    }
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: "${env.EVIDENCE_DIR}/hops/**/*", allowEmptyArchive: true
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 5 — Smoke Tests
        // ══════════════════════════════════════════════════════
        stage('Stage 5 — Smoke Tests') {
            steps {
                withCredentials([string(credentialsId: 'gitlab-token', variable: 'GITLAB_TOKEN')]) {
                    sh """
                        ${PYTHON} scripts/05_smoke_tests.py \
                            --evidence-dir  "${env.EVIDENCE_DIR}"   \
                            --target-version "${env.TARGET_VERSION_R}" \
                            --test-project  "${env.SMOKE_TEST_PROJECT}" \
                            --log-level INFO
                    """
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: "${env.EVIDENCE_DIR}/11_smoke_tests.*", allowEmptyArchive: true
                }
                failure {
                    slackSend(
                        channel: env.SLACK_CHANNEL,
                        color: 'danger',
                        message: "*Upgrade WARNING — Smoke tests failed after ${env.TARGET_VERSION_R}* — Manual investigation required. ${BUILD_URL}"
                    )
                }
            }
        }

        // ══════════════════════════════════════════════════════
        // STAGE 6 — Final Health Check & Change Record
        // ══════════════════════════════════════════════════════
        stage('Stage 6 — Finalize Evidence') {
            steps {
                withCredentials([string(credentialsId: 'gitlab-token', variable: 'GITLAB_TOKEN')]) {
                    script {
                        // Final health check
                        sh """
                            ${PYTHON} scripts/04_health_check.py \
                                --evidence-dir "${env.EVIDENCE_DIR}" \
                                --output       "${env.EVIDENCE_DIR}/12_final_health.json" \
                                --log-level INFO
                        """

                        // Regenerate the HTML change record with full execution evidence
                        sh """
                            ${PYTHON} -c "
from pathlib import Path
from agent.evidence.reporter import generate_report
import json

ev_dir = Path('${env.EVIDENCE_DIR}')
plan   = json.loads((ev_dir / '00_upgrade_plan.json').read_text())
plan_data = plan.get('data', plan)
manifest = json.loads((ev_dir / 'manifest.json').read_text()) if (ev_dir / 'manifest.json').exists() else {}
report = generate_report(ev_dir, plan_data, manifest)
print(f'Change record: {report.resolve()}')
"
                        """
                    }
                }
            }
            post {
                always {
                    archiveArtifacts artifacts: "${env.EVIDENCE_DIR}/**/*", allowEmptyArchive: true

                    publishHTML([
                        allowMissing: true,
                        alwaysLinkToLastBuild: false,
                        keepAll: true,
                        reportDir: env.EVIDENCE_DIR,
                        reportFiles: 'change_record.html',
                        reportName: "GitLab Upgrade Change Record — ${env.TARGET_VERSION_R ?: 'unknown'}"
                    ])
                }
            }
        }
    }

    // ══════════════════════════════════════════════════════════
    // Post-pipeline actions
    // ══════════════════════════════════════════════════════════
    post {

        success {
            script {
                slackSend(
                    channel: env.SLACK_CHANNEL,
                    color: 'good',
                    message: """
*GitLab Upgrade COMPLETED SUCCESSFULLY*
• Version: ${env.CURRENT_VERSION} → ${env.TARGET_VERSION_R}
• Approved by: ${env.APPROVER ?: 'N/A'}  |  Ticket: ${env.CHANGE_TICKET ?: 'N/A'}
• Duration: ${currentBuild.durationString}
• Change record: ${BUILD_URL}GitLab_Upgrade_Change_Record/
• Build: ${BUILD_URL}
                    """.stripIndent().trim()
                )
            }
        }

        failure {
            script {
                slackSend(
                    channel: env.SLACK_CHANNEL,
                    color: 'danger',
                    message: """
*GitLab Upgrade FAILED at stage: ${env.STAGE_NAME ?: 'unknown'}*
• Upgrade: ${env.CURRENT_VERSION ?: '?'} → ${env.TARGET_VERSION_R ?: '?'}
• *Action required: Verify instance and consider rollback*
• Evidence: ${BUILD_URL}artifact/${env.EVIDENCE_DIR ?: 'evidence'}/
• Build log: ${BUILD_URL}console
                    """.stripIndent().trim()
                )
            }
        }

        always {
            script {
                // Archive everything in evidence dir
                archiveArtifacts(
                    artifacts: "evidence/**/*,upgrade_plan.json,evidence_dir.txt",
                    allowEmptyArchive: true,
                    fingerprint: true,
                )
            }
        }

        cleanup {
            cleanWs(
                deleteDirs: true,
                patterns: [[pattern: 'evidence/**/*.log', type: 'INCLUDE']],
                notFailBuild: true,
            )
        }
    }
}
