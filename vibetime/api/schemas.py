"""Pydantic response/request models (they also drive the OpenAPI docs at /docs)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Duration(BaseModel):
    total_seconds: float = Field(..., examples=[38040.0])
    hours: int = Field(..., examples=[10])
    minutes: int = Field(..., examples=[34])
    digital: str = Field(..., examples=["10:34"])
    text: str = Field(..., examples=["10 hrs 34 mins"])


class BreakdownItem(Duration):
    name: str = Field(..., examples=["Rust"])
    percent: float = Field(..., examples=[42.5])


class AgentItem(BreakdownItem):
    label: str = Field(..., examples=["OpenCode"])


class ModelItem(BreakdownItem):
    """A model family; `variants` are the raw model names reported by the agents."""
    name: str = Field(..., examples=["deepseek-v4.1-flash"])
    label: str = Field(..., examples=["DeepSeek V4.1 Flash"])
    variants: list[BreakdownItem] = []


class RangeInfo(BaseModel):
    range: str
    start: str
    end: str
    timezone: str
    days: int
    start_ms: int
    end_ms: int


class BestDay(Duration):
    date: str


class Summary(RangeInfo, Duration):
    human_readable: str = Field(..., examples=["Vibecoded today: 10 hrs 34 mins: C++, Rust, Go"])
    daily_average: Duration
    daily_average_active_days: Duration
    active_days: int
    best_day: BestDay | None
    languages: list[BreakdownItem]
    projects: list[BreakdownItem]
    agents: list[AgentItem]
    models: list[ModelItem]
    machines: list[BreakdownItem]
    activity: list[BreakdownItem] = Field(..., description="prompting / generating / tools split")
    sessions_count: int
    totals: "Totals | None" = Field(None, description="tokens, prompts and tools of sessions in the range")
    as_of_ms: int | None = Field(None, description="server time (epoch ms) the numbers were computed at")
    live_from_ms: int | None = Field(
        None, description="a pause is open since this moment (epoch ms, the latest event of a session the AI "
                          "is busy in): it is already counted up to as_of_ms, provisionally")
    live_until_ms: int | None = Field(
        None, description="the open pause keeps counting with the clock until this moment (epoch ms); if no "
                          "event arrives by then (or the next one is a prompt) it was not AI work and is "
                          "dropped from the total. Clients may extrapolate up to it and should refetch once "
                          "it has passed")


class StatusBar(BaseModel):
    text: str = Field(..., examples=["10 hrs 34 mins"])
    digital: str
    total_seconds: float
    human_readable: str
    languages: list[str]
    agents: list[str]
    projects: list[str]
    date: str


class DaySummary(Duration):
    date: str
    weekday: str
    languages: list[BreakdownItem]
    projects: list[BreakdownItem]
    agents: list[BreakdownItem]


class Summaries(RangeInfo):
    cumulative_total: Duration
    daily_average: Duration
    data: list[DaySummary]


class Block(Duration):
    start: str
    end: str
    start_ms: int
    end_ms: int
    agents: list[str]
    projects: list[str]
    languages: list[str]
    language: str | None = None
    project: str | None = None
    agent: str | None = None
    model: str | None = None
    session: str | None = None
    machine: str | None = None


class Durations(RangeInfo):
    slice_by: str | None
    total: Duration
    data: list[Block]


class HourItem(Duration):
    hour: int


class WeekdayItem(Duration):
    weekday: str


class Hourly(RangeInfo):
    hours: list[HourItem]
    weekdays: list[WeekdayItem]
    peak_hour: int | None


class CalendarDay(BaseModel):
    date: str
    total_seconds: float
    level: int = Field(..., ge=0, le=4)


class Calendar(RangeInfo):
    data: list[CalendarDay]


class Streaks(BaseModel):
    current: int
    longest: int
    longest_start: str | None
    longest_end: str | None
    today_counts: bool
    min_seconds_per_day: int | None = None


class Tokens(BaseModel):
    input: int
    output: int
    reasoning: int
    cache_read: int
    cache_write: int


class Totals(BaseModel):
    tokens: Tokens
    prompts: int
    tool_calls: int
    lines_added: int
    lines_removed: int


Summary.model_rebuild()


class SessionOut(BaseModel):
    id: str
    agent: str
    agent_label: str
    title: str | None
    project: str | None
    project_root: str | None
    cwd: str | None
    parent_id: str | None
    model: str | None
    languages: list[str]
    started_at: str | None
    ended_at: str | None
    active: Duration = Field(..., description="vibecoding time attributed to this session")
    wall_clock: Duration
    prompts: int
    responses: int
    tool_calls: int
    tokens: Tokens
    lines_added: int
    lines_removed: int
    machine: str | None
    integration: str | None
    agent_version: str | None


class SessionList(BaseModel):
    total: int
    limit: int
    offset: int
    data: list[SessionOut]


class FileItem(BaseModel):
    file: str
    language: str | None
    touches: int
    writes: int


class SessionDetail(SessionOut):
    timeline: list[Block]
    files: list[FileItem]
    tools: dict[str, int]


class AgentStatus(BaseModel):
    name: str = Field(..., examples=["claude-code"])
    label: str = Field(..., examples=["Claude Code"])
    sessions: int
    heartbeats: int
    first_activity: str | None
    last_activity: str | None
    integrations: list[str] = Field(..., description="hook | plugin | mcp | cli | import")
    machines: list[str]


class ClientStatus(BaseModel):
    machine: str
    version: str | None
    os: str | None
    arch: str | None
    first_seen: str | None
    last_seen: str | None
    events: int


class Status(BaseModel):
    version: str
    client_version: str | None = Field(..., description="latest client build served by /download")
    timezone: str
    timeout_minutes: float
    sessions: int
    heartbeats: int
    last_event: str | None
    agents: list[AgentStatus]
    clients: list[ClientStatus]


class Ping(BaseModel):
    ok: bool
    version: str
    client_version: str | None
    event_gzip: bool = Field(description="POST /api/v1/events accepts gzip-compressed JSON")
    time: int
    user: str | None = None   # account login
    auth: str | None = None   # device | api | mcp | oauth | legacy | session


class EventTokens(BaseModel):
    input: int = 0
    output: int = 0
    reasoning: int = 0
    cache_read: int = 0
    cache_write: int = 0


class EventIn(BaseModel):
    """One activity event (documented for /docs; the endpoint itself is lenient)."""
    id: str = Field(..., description="unique id, used to drop retried duplicates")
    ts: int = Field(..., description="epoch milliseconds")
    agent: str = Field(..., examples=["claude-code"])
    session: str
    type: Literal["session_start", "prompt", "tool", "file", "usage", "turn_end", "session_end", "activity"]
    agent_version: str | None = None
    integration: str | None = Field(None, examples=["hook"])
    parent_session: str | None = None
    cwd: str | None = None
    project: str | None = Field(None, description="project root path")
    branch: str | None = None
    files: list[dict] | None = Field(None, description="[{path, project}]")
    is_write: bool = False
    lines_added: int = 0
    lines_removed: int = 0
    tool: str | None = None
    command: str | None = None
    model: str | None = None
    duration_ms: int | None = Field(None, description="turn/response duration, filled with ticks")
    tokens: EventTokens | None = None
    title: str | None = None
    machine: str | None = None


class ClientInfo(BaseModel):
    version: str | None = None
    os: str | None = None
    arch: str | None = None
    machine: str | None = None


class EventsIn(BaseModel):
    client: ClientInfo | None = None
    events: list[EventIn]


class EventsResult(BaseModel):
    accepted: int
    duplicates: int
    skipped: int = Field(..., description="not stored: bad timestamp, ignored agent or too old")
    too_old: int = Field(0, description="of skipped: older than the ingest window (30 days by default)")
    sessions: int
