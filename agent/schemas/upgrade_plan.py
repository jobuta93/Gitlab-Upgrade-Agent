from __future__ import annotations

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field


class RiskLevel(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class MaintenanceWindow(str, Enum):
    urgent = "urgent"          # security patch — schedule within days
    weekday_night = "weekday_night"
    weekend = "weekend"
    any = "any"


class NodeRole(str, Enum):
    app = "app"                # GitLab Rails / Puma / Sidekiq
    gitaly = "gitaly"          # Gitaly (Git storage)
    postgresql = "postgresql"  # PostgreSQL database


class TopologyNode(BaseModel):
    host: str = Field(description="IP address or hostname of the node")
    role: NodeRole = Field(description="Role this node plays in the GitLab installation")
    primary: bool = Field(
        default=False,
        description=(
            "True for the primary application node. "
            "Only one app node runs db:migrate and background migration checks."
        ),
    )
    external: bool = Field(
        default=False,
        description=(
            "True when this node is NOT managed by Omnibus GitLab "
            "(e.g. an external PostgreSQL server or a dedicated Gitaly cluster). "
            "External nodes are excluded from `gitlab-ctl` commands."
        ),
    )


class ManualStep(BaseModel):
    title: str = Field(
        description="One-line description of what needs to be done"
    )
    details: str = Field(
        default="",
        description=(
            "Step-by-step instructions a technician can follow, including exact commands "
            "where applicable (e.g. gitlab-rake tasks, gitlab.rb changes, API calls). "
            "Use newlines to separate sub-steps."
        ),
    )
    reference_url: Optional[str] = Field(
        default=None,
        description="Link to the official GitLab documentation page for this step",
    )


class VersionHop(BaseModel):
    from_version: str = Field(description="Source version for this hop")
    to_version: str = Field(description="Target version for this hop")
    required_stop: bool = Field(
        description="True if GitLab docs require stopping at this version (cannot be skipped)"
    )
    risk_level: RiskLevel = Field(description="Risk level for this specific hop")
    breaking_changes: List[str] = Field(
        default_factory=list,
        description="Removed features, APIs, or config keys that may affect your instance",
    )
    manual_steps: List[ManualStep] = Field(
        default_factory=list,
        description=(
            "Steps that cannot be automated — each with title, detailed instructions, "
            "and a reference URL. run_pipeline.py pauses for confirmation before the hop."
        ),
    )
    deprecated_configs: List[str] = Field(
        default_factory=list,
        description="gitlab.rb config keys deprecated or removed in this version",
    )
    estimated_downtime: str = Field(
        description="Estimated downtime for this hop (e.g. '15–20 min')"
    )
    postgresql_upgrade: Optional[str] = Field(
        default=None,
        description=(
            "Set to a human-readable notice string when this hop requires a PostgreSQL "
            "major-version upgrade on Omnibus installations "
            "(e.g. 'PostgreSQL will be upgraded from 13 to 14. Run `gitlab-ctl pg-upgrade` "
            "after reconfigure completes, then restart services.'). "
            "Known upgrade checkpoints: GitLab 14.0 (PG 11→12), 15.0 (PG 12→13), "
            "16.1 (PG 13→14). Leave null when no PostgreSQL upgrade is required."
        ),
    )
    release_summary: List[str] = Field(
        default_factory=list,
        description=(
            "3–7 bullet points summarising the most important changes in this release "
            "that a system administrator should be aware of when upgrading. "
            "Focus on: security fixes, performance improvements, new admin/config options, "
            "database migrations with significant impact, and notable feature changes. "
            "Do NOT repeat items already in breaking_changes or manual_steps."
        ),
    )
    notes: str = Field(
        default="",
        description="Additional context the agent found in release notes",
    )
    release_url: Optional[str] = Field(
        default=None,
        description="URL to the official release post for this version",
    )


class UpgradePlan(BaseModel):
    generated_at: str = Field(description="ISO timestamp when this plan was generated")
    current_version: str = Field(description="Currently installed GitLab version")
    target_version: str = Field(description="Target GitLab version to upgrade to")
    overall_risk: RiskLevel = Field(description="Highest risk level across all hops")
    total_hops: int = Field(description="Number of version hops in the upgrade path")
    has_required_stops: bool = Field(
        description="True if any hop is a required stop (cannot be skipped)"
    )
    upgrade_path: List[VersionHop] = Field(description="Ordered list of version hops")
    topology: List[TopologyNode] = Field(
        default_factory=list,
        description=(
            "Infrastructure topology: list of nodes participating in this upgrade. "
            "Populated by run_pipeline.py from GITLAB_APP_NODES / GITLAB_PG_HOST env vars, "
            "not by the AI agent. Empty list means single-node Omnibus (default)."
        ),
    )
    pre_upgrade_actions: List[str] = Field(
        description="Actions to take before starting the upgrade sequence"
    )
    post_upgrade_validation: List[str] = Field(
        description="Checks and smoke tests to run after the full upgrade completes"
    )
    total_estimated_downtime: str = Field(
        description="Total estimated downtime across all hops plus buffer"
    )
    recommended_window: MaintenanceWindow = Field(
        description="AI recommendation for when to schedule the maintenance window"
    )
    ai_summary: str = Field(
        description="Plain English summary of the upgrade plan, key risks, and what to watch for"
    )
