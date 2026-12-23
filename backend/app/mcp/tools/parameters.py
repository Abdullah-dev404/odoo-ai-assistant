"""Parameter types shared by the tools, so each is described to the AI in the same words."""

from datetime import date
from typing import Annotated

from pydantic import Field

CompanyId = Annotated[
    int | None,
    Field(gt=0, description="Needed only when the user has access to several companies."),
]
AccountId = Annotated[int | None, Field(gt=0, description="From get_chart_of_accounts.")]
AccountCode = Annotated[str | None, Field(min_length=1, max_length=64)]
JournalId = Annotated[int | None, Field(gt=0, description="Limit to one journal.")]
RecordId = Annotated[int | None, Field(gt=0, description="Give the ID or the number, not both.")]
Number = Annotated[
    str | None, Field(min_length=1, max_length=64, description="Exact number: INV/2026/00001.")
]
PartnerName = Annotated[
    str | None,
    Field(min_length=1, max_length=100, description="Part of the customer or vendor name."),
]
PeriodStart = Annotated[
    date | None, Field(description="First accounting date. Default: start of the fiscal year.")
]
PeriodEnd = Annotated[
    date | None, Field(description="Last accounting date, included. Default: today.")
]
AsOf = Annotated[date | None, Field(description="Balance at the end of this day. Default: today.")]
DateFrom = Annotated[date | None, Field(description="First day. Default: no limit.")]
DateTo = Annotated[date | None, Field(description="Last day, included. Default: no limit.")]
IncludeDraft = Annotated[
    bool, Field(description="Also count draft entries. Only when the user asks for it.")
]
Limit = Annotated[int, Field(ge=1, le=200, description="Most rows to return.")]
