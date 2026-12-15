"""SQLAlchemy ORM models.

The schema itself is owned by the SQL migrations in ``migrations/sql``. Models
mirror those tables for querying and never create or alter them.
"""

from app.models.ads import (
    Ad,
    AdAccount,
    AdCampaign,
    AdInsightDaily,
    AdSet,
    Integration,
    IntegrationPage,
)
from app.models.base import Base
from app.models.business import Alert, BusinessEntity, ComplianceEvent
from app.models.configuration import (
    Label,
    LeadStatus,
    Market,
    Program,
    ProgramRoute,
    StaffLocation,
)
from app.models.identity import (
    AppMenu,
    Role,
    RoleMenuPermission,
    Team,
    TeamMember,
    User,
    UserSession,
)
from app.models.intake import ApiKey, Import, ImportRow, WebhookEvent
from app.models.leads import (
    Activity,
    Campaign,
    CampaignAgent,
    Contact,
    Lead,
    LeadAssignment,
    LeadLabel,
    Task,
)
from app.models.library import LibraryItem
from app.models.logs import AuditLog, AuthEvent
from app.models.organization import Organization
from app.models.partners import (
    AgreementAnnex,
    AgreementCommission,
    AgreementTemplate,
    CommissionRate,
    EmailLog,
    MarketingDownload,
    MarketingMaterial,
    Partner,
    PartnerAgreement,
    PartnerClientRegistration,
    PartnerDocument,
    PartnerDocumentRequest,
    PartnerEngagement,
    PartnerEngagementProgram,
    PartnerSession,
    PartnerToken,
    PartnerUser,
)
from app.models.staff_commission import StaffCommissionRate

__all__ = [
    "Alert",
    "AgreementAnnex",
    "AgreementCommission",
    "AgreementTemplate",
    "CommissionRate",
    "EmailLog",
    "Partner",
    "PartnerAgreement",
    "PartnerClientRegistration",
    "PartnerDocument",
    "PartnerDocumentRequest",
    "MarketingDownload",
    "MarketingMaterial",
    "PartnerEngagement",
    "PartnerEngagementProgram",
    "PartnerSession",
    "PartnerToken",
    "PartnerUser",
    "Activity",
    "Ad",
    "AdAccount",
    "AdCampaign",
    "BusinessEntity",
    "ComplianceEvent",
    "AdInsightDaily",
    "AdSet",
    "Integration",
    "IntegrationPage",
    "ApiKey",
    "AppMenu",
    "AuditLog",
    "AuthEvent",
    "Base",
    "Campaign",
    "CampaignAgent",
    "Contact",
    "Import",
    "ImportRow",
    "Label",
    "Lead",
    "LibraryItem",
    "LeadAssignment",
    "LeadLabel",
    "LeadStatus",
    "Market",
    "Organization",
    "Program",
    "ProgramRoute",
    "Role",
    "RoleMenuPermission",
    "StaffCommissionRate",
    "StaffLocation",
    "Task",
    "Team",
    "TeamMember",
    "User",
    "UserSession",
    "WebhookEvent",
]
