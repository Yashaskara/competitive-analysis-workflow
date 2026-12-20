import ipaddress
from datetime import datetime
from enum import Enum
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models import AnalysisStatus, ConnectionStatus, DeliveryStatus


class Priority(str, Enum):
    pricing = "pricing"
    features = "features"
    positioning = "positioning"
    target_customers = "target_customers"
    go_to_market = "go_to_market"
    strengths_weaknesses = "strengths_weaknesses"


_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home")


def validate_public_website(value: str) -> str:
    """Only public http(s) URLs. n8n fetches these, so block obvious SSRF targets."""
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("website must be an absolute http(s) URL")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES) or "." not in host:
        raise ValueError("website must be a public hostname")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"IP-address websites are not allowed ({ip})")
    if parsed.username or parsed.password:
        raise ValueError("website must not contain credentials")
    return f"{parsed.scheme}://{host}{parsed.path or '/'}"


class CompanyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    website: str = Field(max_length=300)
    description: str | None = Field(default=None, max_length=1000)

    _v_site = field_validator("website")(lambda cls, v: validate_public_website(v))


class CompetitorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    website: str = Field(max_length=300)

    _v_site = field_validator("website")(lambda cls, v: validate_public_website(v))


class AnalysisCreate(BaseModel):
    # extra="forbid": a caller cannot smuggle in `customer_id`, `sender`, etc.
    model_config = ConfigDict(extra="forbid")

    company: CompanyIn
    competitors: list[CompetitorIn] = Field(min_length=2, max_length=2)
    priorities: list[Priority] = Field(default_factory=list, max_length=6)
    recipient_email: EmailStr

    @model_validator(mode="after")
    def _distinct_companies(self) -> "AnalysisCreate":
        names = [self.company.name.strip().lower()] + [c.name.strip().lower() for c in self.competitors]
        if len(set(names)) != 3:
            raise ValueError("company and the two competitors must be three different companies")
        return self


class ErrorInfo(BaseModel):
    code: str
    message: str
    detail: dict | None = None


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: DeliveryStatus
    from_address: str
    to_address: str
    provider_message_id: str | None
    error: dict | None
    created_at: datetime
    finished_at: datetime | None


class AnalysisOut(BaseModel):
    id: str
    status: AnalysisStatus
    request: dict
    recipient_email: str
    error: dict | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    report_available: bool
    links: dict[str, str]
    delivery: DeliveryOut | None = Field(
        description="Latest email delivery attempt (independent of the analysis status)."
    )


class AnalysisCreated(BaseModel):
    id: str
    status: AnalysisStatus
    links: dict[str, str]


class EmailConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    provider: str
    email_address: str
    status: ConnectionStatus
    scopes: str
    last_error: str | None
    connected_at: datetime


class MeOut(BaseModel):
    id: str
    name: str
    email_connection: EmailConnectionOut | None


class ConnectStart(BaseModel):
    authorization_url: str
    expires_in_seconds: int
