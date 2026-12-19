"""Approval workflow for proposed changes, with an append-only audit log and element version history.

Nothing in this module publishes anything. ``applied`` means a person confirmed they published the change, or that the WordPress
integration published it and read the saved value back (``wordpress.publish``, a system transition). ``successful`` / ``not_improved`` are set only
by the measurement code from Search Console data, never by a user.
"""
from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from ..models import OptAuditLog, OptChange, OptOpportunity, OptPageVersion, utcnow

STATUSES = ("suggested", "under_review", "approved", "rejected", "applied", "monitoring", "successful", "not_improved", "reverted")
# who may move a change from one state to another: "user" transitions are offered in the UI; "system" ones are not
USER_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "suggested": ("under_review", "approved", "rejected"),
    "under_review": ("approved", "rejected", "suggested"),
    "approved": ("applied", "under_review", "rejected"),
    "rejected": ("suggested",),
    "applied": ("monitoring", "reverted"),
    "monitoring": ("reverted",),
    "successful": ("reverted",),
    "not_improved": ("reverted",),
    "reverted": ("suggested",),
}
SYSTEM_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "monitoring": ("successful", "not_improved", "reverted"), "applied": ("monitoring", "reverted"), "approved": ("applied", "under_review"),
    "successful": ("reverted",), "not_improved": ("reverted",),
}
# details that change what would be written; part of the approval hash
WRITE_DETAILS = ("level", "image_src", "media_id", "location", "anchor", "target_url", "paragraph", "wp_field")
EDITABLE = ("suggested", "under_review")  # the proposed text can only change before approval
# elements whose change can de-index a page, move it or split its signals: never auto-applied, approval needs confirmation
HIGH_IMPACT_ELEMENTS = frozenset({"url", "canonical", "robots", "noindex", "redirect", "hreflang"})


class WorkflowError(ValueError):
    pass


def log(db: Session, site_id: int, entity: str, entity_id: int, action: str, user_id: int | None,
        from_status: str | None = None, to_status: str | None = None, note: str = "") -> None:
    db.add(OptAuditLog(site_id=site_id, entity=entity, entity_id=entity_id, action=action, from_status=from_status,
                       to_status=to_status, note=(note or "")[:2000], user_id=user_id))


def record_version(db: Session, change: OptChange, kind: str, value: str | None, user_id: int | None, note: str = "") -> None:
    db.add(OptPageVersion(site_id=change.site_id, change_id=change.id, url=change.url, element=change.element, value=value,
                          kind=kind, note=note[:500], user_id=user_id))


def approval_hash(change: OptChange) -> str:
    """Hash of exactly what an approval covers: the change, its version, the element, the URL, the text and the write details."""
    d = change.details or {}
    payload = json.dumps([change.id, change.version or 1, change.element, change.url, change.proposed_value or "",
                          {k: d.get(k) for k in WRITE_DETAILS if d.get(k) is not None}], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def approval_valid(change: OptChange) -> bool:
    return (change.status == "approved" and change.approved_version is not None and change.approved_version == (change.version or 1)
            and change.approved_hash == approval_hash(change))


def _clear_approval(change: OptChange) -> None:
    change.approved_version = change.approved_hash = change.approved_by = change.approved_at = None


def bump_version(db: Session, change: OptChange, user_id: int | None, note: str) -> None:
    """The proposed text (or what it would write) changed: a new version, and any approval is withdrawn."""
    change.version = (change.version or 1) + 1
    if change.status == "approved":
        log(db, change.site_id, "change", change.id, "status", user_id, "approved", "under_review", f"Approval withdrawn: {note}")
        change.status = "under_review"
    _clear_approval(change)


def transition(db: Session, change: OptChange, to: str, user_id: int | None, *, note: str = "", applied_via: str = "manual",
               confirm_high_impact: bool = False, system: bool = False) -> OptChange:
    if to not in STATUSES:
        raise WorkflowError(f"Unknown status '{to}'.")
    frm = change.status
    allowed = (SYSTEM_TRANSITIONS if system else USER_TRANSITIONS).get(frm, ())
    if to not in allowed:
        raise WorkflowError(f"A change cannot move from '{frm}' to '{to}'" + ("" if system else " by hand") + ".")
    if to == "approved" and change.high_impact and not confirm_high_impact:
        raise WorkflowError("This change affects indexing, URLs or canonicals. Approving it needs explicit confirmation (confirm_high_impact).")
    if to in ("approved", "applied") and not (change.proposed_value or "").strip():
        raise WorkflowError("There is no proposed text to approve.")
    if to == "applied":
        if applied_via != "manual" and not system:
            raise WorkflowError("Only the WordPress publisher can mark a change published automatically; mark it applied only after "
                                "publishing it yourself.")
        if system and not approval_valid(change):
            raise WorkflowError("The approval does not match the current version of this change.")
        change.applied_via, change.applied_at = applied_via, utcnow()
        record_version(db, change, "applied", change.proposed_value, user_id,
                       note or ("Marked as published by a user" if applied_via == "manual" else f"Published via {applied_via} and verified"))
    if to == "reverted":
        record_version(db, change, "reverted", change.original_value, user_id,
                       note or "Reverted: the original value should be restored on the website (not done automatically)")
    if to == "suggested" and frm in ("rejected", "reverted"):
        change.applied_at, change.applied_via = None, None
    if to == "approved":
        change.status = to  # the hash covers the state the approval applies to
        change.approved_version, change.approved_by, change.approved_at = change.version or 1, user_id, utcnow()
        change.approved_hash = approval_hash(change)
        change.rejection_reason = None
    elif frm == "approved" and to in ("under_review", "rejected", "suggested"):
        _clear_approval(change)
    if to == "rejected":
        change.rejection_reason = (note or "").strip()[:2000] or None
    change.status = to
    log(db, change.site_id, "change", change.id, "status", user_id, frm, to, note)
    return change


def edit_proposed(db: Session, change: OptChange, value: str, user_id: int | None) -> OptChange:
    if change.status not in EDITABLE:
        raise WorkflowError(f"The proposed text can only be edited while the change is suggested or under review (it is '{change.status}').")
    value = (value or "").strip()
    if not value:
        raise WorkflowError("The proposed text cannot be empty.")
    if value != change.proposed_value:
        change.proposed_value = value
        change.details = {**(change.details or {}), "edited_by_user": True}
        bump_version(db, change, user_id, "the suggestion was edited")
        record_version(db, change, "proposed", value, user_id, "Edited by a user")
        log(db, change.site_id, "change", change.id, "edit", user_id, note="Proposed text edited")
    return change


def set_opportunity_status(db: Session, opp: OptOpportunity, to: str, user_id: int | None, note: str = "") -> OptOpportunity:
    if to not in ("open", "dismissed"):
        raise WorkflowError("An opportunity can only be dismissed or re-opened; 'resolved' is set when a later analysis no longer finds it.")
    if opp.status != to:
        log(db, opp.site_id, "opportunity", opp.id, "status", user_id, opp.status, to, note)
        opp.status = to
    return opp
