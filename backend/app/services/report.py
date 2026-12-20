"""Validate the structured report returned by n8n and render it to HTML and Markdown.

Rendering is deterministic (Jinja2 templates), so the HTML returned by the API and the
HTML emailed to the recipient are the same document.
"""

from pathlib import Path
from typing import Literal

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
_html_env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
_md_env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=False)


class _Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class Sourced(_Loose):
    text: str
    sources: list[str] = Field(default_factory=list)
    type: Literal["fact", "interpretation"] = "interpretation"


class Claim(_Loose):
    text: str
    sources: list[str] = Field(min_length=1)  # a fact without a source is not allowed


class DimensionValue(_Loose):
    status: Literal["available", "unavailable"]
    claims: list[Claim] = Field(default_factory=list)


class Profile(_Loose):
    name: str
    role: Literal["subject", "competitor"]
    website: str
    summary: Sourced
    dimensions: dict[str, DimensionValue]


class Cell(_Loose):
    company: str
    status: Literal["available", "unavailable"]
    summary: str
    sources: list[str] = Field(default_factory=list)


class TableRow(_Loose):
    dimension: str
    label: str
    cells: list[Cell]


class CompanyNote(Sourced):
    company: str


class StrengthsWeaknesses(_Loose):
    company: str
    strengths: list[Sourced]
    weaknesses: list[Sourced]


class Recommendation(_Loose):
    priority: int
    title: str
    rationale: str
    expected_impact: str
    sources: list[str] = Field(default_factory=list)


class Source(_Loose):
    id: str
    company: str
    url: str
    title: str | None = None
    fetched_at: str | None = None


class Report(_Loose):
    schema_version: str
    analysis_id: str
    generated_at: str
    model: str
    subject: dict
    competitors: list[dict] = Field(min_length=2, max_length=2)
    executive_summary: Sourced
    profiles: list[Profile] = Field(min_length=3, max_length=3)
    comparison_table: list[TableRow]
    similarities: list[Sourced] = Field(default_factory=list)
    differences: list[Sourced] = Field(default_factory=list)
    key_differentiators: list[CompanyNote]
    strengths_weaknesses: list[StrengthsWeaknesses]
    market_gaps: list[Sourced] = Field(default_factory=list)
    opportunities: list[Sourced]
    threats: list[Sourced]
    recommendations: list[Recommendation] = Field(min_length=1)
    sources: list[Source] = Field(min_length=1)
    research_log: list[dict] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    validation: dict = Field(default_factory=dict)


class ReportInvalid(Exception):
    def __init__(self, errors: list[dict]):
        super().__init__("report failed validation")
        self.errors = errors


def validate_report(data: dict, expected_analysis_id: str) -> dict:
    try:
        report = Report.model_validate(data)
    except ValidationError as exc:
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:20]]
        raise ReportInvalid(errors) from exc
    if report.analysis_id != expected_analysis_id:
        raise ReportInvalid([{"loc": ["analysis_id"], "msg": "does not match the analysis this callback is for"}])
    report.recommendations.sort(key=lambda r: r.priority)
    return report.model_dump(mode="json")


def _source_index(report: dict) -> dict[str, int]:
    """URL -> footnote number, in the order sources were collected."""
    return {s["url"]: i + 1 for i, s in enumerate(report["sources"])}


def render(report: dict) -> tuple[str, str]:
    ctx = {"r": report, "src": _source_index(report)}
    html = _html_env.get_template("report.html.j2").render(**ctx)
    md = _md_env.get_template("report.md.j2").render(**ctx)
    return html, md
