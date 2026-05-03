"""
Shared SSH runner — executes commands on the GitLab server via Paramiko.

All pipeline scripts import this module to run remote commands and capture
their output for evidence saving.
"""
from __future__ import annotations

import logging
import os
import socket
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import paramiko

logger = logging.getLogger(__name__)


@dataclass
class CommandResult:
    command: str
    stdout: str
    stderr: str
    exit_code: int
    duration_seconds: float
    host: str
    timestamp: str = ""

    @property
    def success(self) -> bool:
        return self.exit_code == 0

    def to_dict(self) -> dict:
        from datetime import datetime, timezone
        return {
            "host": self.host,
            "command": self.command,
            "exit_code": self.exit_code,
            "success": self.success,
            "duration_seconds": round(self.duration_seconds, 2),
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timestamp": self.timestamp or datetime.now(timezone.utc).isoformat(),
        }

    def full_output(self) -> str:
        """Combined stdout + stderr as a single log string."""
        parts = [f"$ {self.command}"]
        if self.stdout.strip():
            parts.append(self.stdout)
        if self.stderr.strip():
            parts.append(f"[stderr]\n{self.stderr}")
        parts.append(f"[exit {self.exit_code}] ({self.duration_seconds:.1f}s)")
        return "\n".join(parts)


class SSHRunner:
    """
    Manages a persistent SSH connection to the GitLab server.

    Usage:
        with SSHRunner.from_env() as ssh:
            result = ssh.run("gitlab-ctl status")
            print(result.stdout)
    """

    def __init__(
        self,
        host: str,
        username: str,
        key_path: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 300,
    ):
        self.host = host
        self.username = username
        self.key_path = key_path
        self.password = password
        self.port = port
        self.timeout = timeout
        self._client: Optional[paramiko.SSHClient] = None

    @classmethod
    def from_env(cls) -> "SSHRunner":
        """Build an SSHRunner from environment variables.

        ``GITLAB_SSH_HOST`` is used when set (hostname or IP for SSH). Otherwise the
        host is taken from ``GITLAB_HOST`` (scheme/path stripped).
        """
        ssh_override = os.environ.get("GITLAB_SSH_HOST", "").strip()
        if ssh_override:
            raw_host = (
                ssh_override.replace("https://", "")
                .replace("http://", "")
                .split("/")[0]
                .rstrip("/")
            )
        else:
            raw_host = (
                os.environ.get("GITLAB_HOST", "")
                .replace("https://", "")
                .replace("http://", "")
                .rstrip("/")
            )
        if not raw_host:
            raise EnvironmentError(
                "Set GITLAB_SSH_HOST or GITLAB_HOST so SSH knows which host to connect to."
            )

        return cls(
            host=raw_host,
            username=os.environ.get("GITLAB_SSH_USER", "ubuntu"),
            key_path=os.environ.get("GITLAB_SSH_KEY_PATH"),
            password=os.environ.get("GITLAB_SSH_PASSWORD"),
            port=int(os.environ.get("GITLAB_SSH_PORT", "22")),
            timeout=int(os.environ.get("SSH_TIMEOUT", "300")),
        )

    def connect(self) -> None:
        logger.info(f"[ssh] Connecting to {self.username}@{self.host}:{self.port}")
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        kwargs: dict = dict(
            hostname=self.host,
            port=self.port,
            username=self.username,
            timeout=30,
            banner_timeout=30,
        )
        if self.key_path:
            kwargs["key_filename"] = os.path.expanduser(self.key_path)
        elif self.password:
            kwargs["password"] = self.password

        client.connect(**kwargs)
        self._client = client
        logger.info("[ssh] Connected.")

    def disconnect(self) -> None:
        if self._client:
            self._client.close()
            self._client = None
            logger.info("[ssh] Disconnected.")

    def run(
        self,
        command: str,
        timeout: Optional[int] = None,
        raise_on_error: bool = False,
    ) -> CommandResult:
        """
        Run a single command on the remote host.

        Args:
            command:        Shell command to execute.
            timeout:        Per-command timeout in seconds. Defaults to self.timeout.
            raise_on_error: Raise RuntimeError if exit code != 0.
        """
        if not self._client:
            self.connect()

        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).isoformat()
        logger.info(f"[ssh] $ {command[:120]}{'...' if len(command) > 120 else ''}")

        t0 = time.monotonic()
        _, stdout_f, stderr_f = self._client.exec_command(
            command, timeout=timeout or self.timeout
        )
        stdout = stdout_f.read().decode("utf-8", errors="replace")
        stderr = stderr_f.read().decode("utf-8", errors="replace")
        exit_code = stdout_f.channel.recv_exit_status()
        duration = time.monotonic() - t0

        result = CommandResult(
            command=command,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            duration_seconds=duration,
            host=self.host,
            timestamp=ts,
        )

        if result.success:
            logger.info(f"[ssh] Exit 0 ({duration:.1f}s)")
        else:
            logger.warning(f"[ssh] Exit {exit_code} ({duration:.1f}s)\n{stderr[:300]}")

        if raise_on_error and not result.success:
            raise RuntimeError(
                f"Command failed (exit {exit_code}) on {self.host}:\n"
                f"$ {command}\n{stderr}"
            )

        return result

    def run_many(
        self,
        commands: List[str],
        raise_on_error: bool = True,
    ) -> List[CommandResult]:
        """Run a list of commands sequentially. Stops on first failure if raise_on_error."""
        results = []
        for cmd in commands:
            result = self.run(cmd, raise_on_error=raise_on_error)
            results.append(result)
            if raise_on_error and not result.success:
                break
        return results

    def upload_file(self, local_path: str, remote_path: str) -> None:
        """Upload a local file to the remote host via SFTP."""
        if not self._client:
            self.connect()
        sftp = self._client.open_sftp()
        sftp.put(local_path, remote_path)
        sftp.close()

    def __enter__(self) -> "SSHRunner":
        self.connect()
        return self

    def __exit__(self, *_) -> None:
        self.disconnect()


class SSHRunnerPool:
    """
    Manages SSH connections to one or more GitLab application nodes.

    Single-node backward compat: when ``GITLAB_APP_NODES`` is not set the pool
    contains exactly one runner built from the standard ``GITLAB_SSH_HOST`` env
    vars, so all existing callers continue to work without changes.

    Multi-node usage (set these in .env):
        GITLAB_APP_NODES=192.168.1.10,192.168.1.11
        GITLAB_PRIMARY_NODE=192.168.1.10   # runs db:migrate; defaults to first
        GITLAB_PG_EXTERNAL=true            # skip gitlab-ctl pg-upgrade guidance

    Usage:
        with SSHRunnerPool.from_env() as pool:
            pool.run_on_all("apt-get update -qq 2>&1")
            pool.primary.run("gitlab-rake db:migrate 2>&1")
    """

    def __init__(
        self,
        runners: List["SSHRunner"],
        primary_host: str = "",
        is_external_pg: bool = False,
    ) -> None:
        if not runners:
            raise ValueError("SSHRunnerPool requires at least one runner.")
        self._runners = runners
        self._primary_host = primary_host or runners[0].host
        self.is_external_pg = is_external_pg

    @classmethod
    def from_env(cls) -> "SSHRunnerPool":
        """Build a pool from environment variables.

        Falls back to a single-runner pool using ``SSHRunner.from_env()`` when
        ``GITLAB_APP_NODES`` is not set, preserving full backward compatibility.
        """
        is_external_pg = os.environ.get("GITLAB_PG_EXTERNAL", "false").strip().lower() in (
            "true", "1", "yes"
        )
        app_nodes_raw = os.environ.get("GITLAB_APP_NODES", "").strip()

        if app_nodes_raw:
            hosts = [h.strip() for h in app_nodes_raw.split(",") if h.strip()]
            primary_host = os.environ.get("GITLAB_PRIMARY_NODE", hosts[0]).strip()
            username = os.environ.get("GITLAB_SSH_USER", "ubuntu")
            key_path = os.environ.get("GITLAB_SSH_KEY_PATH")
            password = os.environ.get("GITLAB_SSH_PASSWORD")
            port = int(os.environ.get("GITLAB_SSH_PORT", "22"))
            timeout = int(os.environ.get("SSH_TIMEOUT", "300"))
            runners = [
                SSHRunner(
                    host=h,
                    username=username,
                    key_path=key_path,
                    password=password,
                    port=port,
                    timeout=timeout,
                )
                for h in hosts
            ]
            return cls(runners, primary_host=primary_host, is_external_pg=is_external_pg)

        # Single-node fallback — identical behaviour to the old SSHRunner.from_env()
        runner = SSHRunner.from_env()
        return cls([runner], primary_host=runner.host, is_external_pg=is_external_pg)

    # ── Node accessors ─────────────────────────────────────────

    @property
    def primary(self) -> "SSHRunner":
        """Return the primary application node (runs db:migrate)."""
        for r in self._runners:
            if r.host == self._primary_host:
                return r
        return self._runners[0]

    @property
    def all_nodes(self) -> List["SSHRunner"]:
        """Return all application nodes ordered primary-first."""
        primary = self.primary
        others = [r for r in self._runners if r.host != primary.host]
        return [primary] + others

    @property
    def is_multi_node(self) -> bool:
        return len(self._runners) > 1

    # ── Bulk operations ────────────────────────────────────────

    def run_on_all(
        self,
        command: str,
        timeout: Optional[int] = None,
        raise_on_error: bool = False,
    ) -> List["CommandResult"]:
        """Run *command* on every node sequentially; return all results."""
        return [
            node.run(command, timeout=timeout, raise_on_error=raise_on_error)
            for node in self.all_nodes
        ]

    # ── Lifecycle ──────────────────────────────────────────────

    def connect_all(self) -> None:
        for runner in self._runners:
            runner.connect()

    def disconnect_all(self) -> None:
        for runner in self._runners:
            runner.disconnect()

    def __enter__(self) -> "SSHRunnerPool":
        self.connect_all()
        return self

    def __exit__(self, *_) -> None:
        self.disconnect_all()
