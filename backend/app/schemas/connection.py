from pydantic import BaseModel


class CompanyInfo(BaseModel):
    id: int
    name: str
    currency: str


class ConnectionReport(BaseModel):
    """What the assistant can see and do with the configured Odoo connection."""

    server_version: str
    user_id: int
    companies: list[CompanyInfo]
    can_read_accounting: bool
    is_administrator: bool
    has_enterprise_reports: bool
    api_key_days_left: int | None
    warnings: list[str]
