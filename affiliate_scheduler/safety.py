"""Affiliate LIVE GMV Max safety gate. No campaign writes are performed here.

Fail closed: the client cannot add eligible IDs. Server-side approval is required.
The approved list lives in the portal database (sched_campaigns): the scheduler run finds
new LIVE GMV Max campaigns and the portal stores them as "pending"; only a tap on Approve
in the app makes one schedulable. PROTECTED_IDS can never be approved, scheduled or
switched, whatever the database says.
This module is intentionally separate from the existing licensing endpoints.
"""
from dataclasses import dataclass

ADVERTISER_ID = "7657848009081946119"
PROTECTED_IDS = frozenset({
    "1869666392557778",  # ViVid HAIR Malaysia
    "1869665454413026",  # ViVid HAIR MY
    "1869665286717649",  # ViVid HAIR
})
# Built-in approvals: seeded into sched_campaigns by migration 014, and the fallback the
# runner uses if the portal does not send its own list.
APPROVED_AFFILIATES = {
    "1881634554090609": "tashafrh",
    "1882182698757202": "nazifaiskandar",
    "1882889601684577": "faidisini",
    "1883874878837938": "AISYAH",
}


def clean_approved(approved):
    """Validated {campaign_id: name} map; protected and malformed entries are dropped."""
    if approved is None:
        return dict(APPROVED_AFFILIATES)
    out = {}
    if isinstance(approved, dict):
        for cid, name in approved.items():
            cid, name = str(cid), str(name or "")
            if cid.isdigit() and 6 <= len(cid) <= 25 and name and cid not in PROTECTED_IDS:
                out[cid] = name
    return out

@dataclass(frozen=True)
class Campaign:
    advertiser_id: str
    campaign_id: str
    name: str
    promotion_type: str

def authorize_campaign(campaign: Campaign, operation: str, approved=None) -> None:
    """Raises ValueError unless exact server-approved campaign and type match."""
    if operation not in ("ENABLE", "DISABLE"):
        raise ValueError("Unsupported operation")
    if campaign.campaign_id in PROTECTED_IDS:
        raise ValueError("Protected ViVid campaign")
    if campaign.advertiser_id != ADVERTISER_ID:
        raise ValueError("Wrong advertiser")
    if campaign.promotion_type != "LIVE_GMV_MAX":
        raise ValueError("Not a LIVE GMV Max campaign")
    expected = clean_approved(approved).get(campaign.campaign_id)
    if expected is None or campaign.name != expected:
        raise ValueError("Campaign is not explicitly approved")

def verify_live_campaign(fetch_campaign, campaign_id: str, operation: str, approved=None) -> Campaign:
    """Fetch fresh authoritative campaign details before every write."""
    approved = clean_approved(approved)
    if campaign_id in PROTECTED_IDS or campaign_id not in approved:
        raise ValueError("Campaign ID is blocked")
    campaign = fetch_campaign(ADVERTISER_ID, campaign_id)
    if not isinstance(campaign, Campaign):
        raise ValueError("Campaign lookup failed")
    authorize_campaign(campaign, operation, approved)
    return campaign
