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
    manual_steps: List[str] = Field(
        default_factory=list,
        description="Steps that cannot be automated — run_pipeline.py pauses for confirmation before the hop",
    )
    deprecated_configs: List[str] = Field(
        default_factory=list,
        description="gitlab.rb config keys deprecated or removed in this version",
    )
    estimated_downtime: str = Field(
        description="Estimated downtime for this hop (e.g. '15–20 min')"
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
