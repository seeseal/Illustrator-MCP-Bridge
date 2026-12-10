"""
Configuration management for Illustrator MCP.
"""
import logging as _logging
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Named constants for timeouts (avoids magic numbers)
BRIDGE_STARTUP_TIMEOUT: float = 10.0  # seconds to wait for bridge startup
BRIDGE_EXECUTION_BUFFER: float = 5.0  # extra timeout for thread coordination
RECONNECT_INTERVAL_MS: int = 3000     # CEP panel reconnect interval


class Config(BaseSettings):
    """Configuration with validation and .env support."""
    
    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        case_sensitive=False,
        extra='ignore'
    )
    
    # WebSocket settings
    ws_host: str = Field(default="127.0.0.1", description="IPv4 loopback WebSocket host")
    ws_port: int = Field(default=8081, ge=1024, le=65535, description="WebSocket port for bridge")

    @field_validator('ws_host')
    @classmethod
    def normalize_ws_host(cls, value: str) -> str:
        if value.strip().lower() not in {'localhost', '127.0.0.1'}:
            raise ValueError('WS_HOST must be 127.0.0.1 or localhost (IPv4 loopback only)')
        return '127.0.0.1'
    
    # Origins accepted on the panel WebSocket besides none (Q3, measured: CEP sends "file://").
    panel_origins: str = Field(default="file://", description="Comma-separated Origin values accepted from the CEP panel")

    @property
    def panel_origin_set(self) -> frozenset:
        return frozenset(o.strip() for o in self.panel_origins.split(",") if o.strip())

    # Per-session secret on the panel socket (bridge/panel_token.py). "off" accepts panels
    # built before the token existed; everything else should keep "required".
    panel_token: str = Field(default="required", pattern="^(required|off)$",
                             description="Require the per-session panel token on the WebSocket handshake")

    # Q6 static script check: "off" (default until the Q1 baseline) or "report".
    script_check: str = Field(default="off", pattern="^(off|report)$",
                              description="Static check of raw scripts: off, or report (advisory; refuses non-ES3 syntax)")

    # Q6 effects by snapshot: item budget per snapshot, on mutating raw scripts. 1000 covers
    # the Q1 fixtures (up to 651 items) at about 0.4-0.8 s per call (measured 2026-11-15);
    # a larger document reports coverage "untracked" without being walked. 0 = off.
    effects_snapshot: int = Field(default=1000, ge=0, le=20000,
                                  description="Raw-script effects by snapshot: max items per snapshot; 0 = off")

    # I3a response budgets, in characters of compact JSON, on the default (compact) result
    # only. detail='full' is exempt. 6000 holds about 50 map rows; the recorded 90th
    # percentile observe had 50.
    observe_budget_chars: int = Field(default=6000, ge=500, le=200000,
                                      description="Default illustrator_observe result: max characters of map rows")
    document_budget_chars: int = Field(default=12000, ge=500, le=200000,
                                       description="Default illustrator_get_document result: max characters of data")
    # I3b overview, default since 2026-11-17 (owner's decision after the stage 2 runs): open and
    # the first activate of a document per client session return a bounded overview. Off
    # restores the earlier result without a code change.
    overview_on_open: bool = Field(default=True,
                                   description="Return a bounded document overview with open and first activate")

    # I0 (owner's decision, option 1, 2026-11-17): an MCP reply that carries an image is sent
    # without structuredContent, because Claude Code 2.1.59 drops every content block, the
    # image included, when structuredContent is present. The same object is in the text block.
    # True sends structuredContent beside images again.
    structured_content_with_images: bool = Field(
        default=False, description="Send structuredContent on MCP replies that carry an image")

    # I2: unknown arguments are refused before dispatch on every front (the normal behaviour).
    # "warn" is a transitional compatibility setting for one release, for integrations that relied
    # on silent dropping: it drops an unknown key and warns, except a key that is or resembles a
    # safety-sensitive argument (execution/arguments.SAFETY_SENSITIVE), which is still refused.
    argument_strictness: str = Field(default="refuse", pattern="^(refuse|warn)$",
                                     description="Unknown call arguments: refuse (default); warn is transitional")

    # Q7 verification-policy experiment: safeguards to switch off (comma-separated:
    # evidence, occlusion, grounding). Empty (default) keeps every safeguard on.
    verification_off: str = Field(default="", description="Q7 experiment only: safeguards switched off")

    @property
    def verification_off_set(self) -> frozenset:
        names = frozenset(n.strip().lower() for n in self.verification_off.split(",") if n.strip())
        unknown = names - {"evidence", "occlusion", "grounding"}
        if unknown:
            raise ValueError(f"VERIFICATION_OFF names unknown safeguards: {sorted(unknown)}")
        return names

    # Shared service (Q3): `illustrator-mcp serve` listens on loopback HTTP here.
    service_port: int = Field(default=8091, ge=1024, le=65535, description="Loopback HTTP port of the shared service")

    # One runtime line (docs/plans/SINGLE_RUNTIME_LINE_PLAN_2026-11-19.md).
    # What the stdio command does when no service is running: start the shared service and
    # relay to it (auto-service, the default since L4), or run embedded (opt-out, kept for the
    # benchmark and acceptance tests). `--embedded` always wins.
    start_mode: str = Field(default="auto-service", pattern="^(embedded|auto-service)$",
                            description="stdio command with no service running: embedded, or auto-service")
    # Idle stop of the service, in seconds without an attached client or an open job.
    # Unset: 300 for a service the stdio command started, off for `illustrator-mcp serve`.
    # 0 = off for both.
    service_idle_seconds: Optional[float] = Field(
        default=None, ge=0, le=86400, description="Service idle stop in seconds; 0 = off; unset = by how it started")

    # Timeout settings
    timeout: float = Field(default=30.0, ge=1.0, le=300.0, description="Operation timeout in seconds")
    
    # Watchdog settings (E1)
    watchdog_interval: float = Field(default=10.0, ge=1.0, le=60.0, description="Seconds between panel health checks")
    watchdog_stale_threshold: float = Field(default=30.0, ge=10.0, le=120.0, description="Seconds of silence before panel is declared dead")
    
    # Log rotation settings (E2)
    max_log_sessions: int = Field(default=50, ge=1, le=1000, description="Maximum session log files to keep")
    max_log_age_days: int = Field(default=30, ge=1, le=365, description="Maximum age in days for session logs")
    
    # Logging
    log_level: str = Field(default="INFO", description="Log level: DEBUG, INFO, WARNING, ERROR")
    
    # I6: Configurable message size limit (WebSocket bridge)
    max_message_size_mb: int = Field(default=10, ge=1, le=100, description="Max WebSocket message size in MB")
    
    @property
    def ws_url(self) -> str:
        """WebSocket URL for CEP panel connection."""
        return f"ws://{self.ws_host}:{self.ws_port}"


# Global config instance
config = Config()

# Set log level once at startup (not dynamically updated if config changes later)
_logging.getLogger("illustrator_mcp").setLevel(
    getattr(_logging, config.log_level.upper(), _logging.INFO)
)
