"""Core domain models. Original evidence (SourceRecord) is never mutated by
normalization or matching; NormalizedTransaction is a derived, validatable layer."""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import (Boolean, DateTime, ForeignKey, Integer, JSON, LargeBinary, Numeric,
                        String, Text, UniqueConstraint, CheckConstraint, Index)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .database import Base


def uid() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


MONEY = Numeric(38, 10)


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    require_separation_of_duties: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    require_import_approval: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    require_mfa: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("org_id", "email", name="uq_user_org_email"),
                      UniqueConstraint("auth_provider", "sso_subject", name="uq_sso_provider_subject"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False,
        default="read_only")  # owner|admin|import_operator|reconciliation_operator|reviewer|approver|auditor|read_only
    token_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    auth_provider: Mapped[str] = mapped_column(String(16), default="local", server_default="local", nullable=False)
    sso_subject: Mapped[str | None] = mapped_column(String(255))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text)
    recovery_code_hashes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Currency(Base):
    __tablename__ = "currencies"
    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    metadata_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class FinancialAccount(Base):
    __tablename__ = "financial_accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    account_type: Mapped[str] = mapped_column(String(32), default="bank")  # bank|payment_provider|internal|erp
    currency: Mapped[str] = mapped_column(String(3), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class DataSource(Base):
    __tablename__ = "data_sources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("financial_accounts.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="file_import")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ImportProfile(Base):
    __tablename__ = "import_profiles"
    __table_args__ = (UniqueConstraint("org_id", "name", "version", name="uq_profile_org_name_ver"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("financial_accounts.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # {column_mapping:{external_reference,amount,currency,transaction_type,transaction_date,fee_amount,related_reference},
    #  date_format, decimal_separator, thousands_separator, sign_convention, required_columns:[...]}
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ImportBatch(Base):
    __tablename__ = "import_batches"
    __table_args__ = (
        UniqueConstraint("org_id", "checksum", name="uq_batch_org_checksum"),
        CheckConstraint("status IN ('STAGED','COMMITTED','REJECTED_DUPLICATE','FAILED')", name="ck_batch_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("import_profiles.id"), nullable=False)
    account_id: Mapped[str] = mapped_column(ForeignKey("financial_accounts.id"), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    committed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    stored_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    # Original uploaded bytes stored in the database when no writable local
    # filesystem is available (e.g. serverless deployment). Deferred so normal
    # batch queries never load file content.
    original_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)  # csv|xlsx
    status: Mapped[str] = mapped_column(String(24), default="STAGED", nullable=False, index=True)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, default=0)
    invalid_rows: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_rows: Mapped[int] = mapped_column(Integer, default=0)
    control_total_by_currency: Mapped[dict] = mapped_column(JSON, default=dict)
    error_summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SourceRecord(Base):
    """Original imported evidence. Immutable after ingest."""
    __tablename__ = "source_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("import_batches.id"), nullable=False, index=True)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw: Mapped[dict] = mapped_column(JSON, nullable=False)
    validation_errors: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_valid: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    duplicate_candidate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class NormalizedTransaction(Base):
    __tablename__ = "normalized_transactions"
    __table_args__ = (
        CheckConstraint("direction IN ('credit','debit')", name="ck_txn_direction"),
        CheckConstraint("fee_amount IS NULL OR fee_amount >= 0", name="ck_txn_fee_nonneg"),
        Index("ix_txn_org_cur_ref", "org_id", "currency", "external_reference"),
        Index("ix_txn_org_batch", "org_id", "import_batch_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("financial_accounts.id"), nullable=False, index=True)
    source_record_id: Mapped[str] = mapped_column(ForeignKey("source_records.id"), nullable=False, unique=True)
    import_batch_id: Mapped[str] = mapped_column(ForeignKey("import_batches.id"), nullable=False, index=True)
    external_reference: Mapped[str] = mapped_column(String(500), nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(32), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    signed_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    original_amount_text: Mapped[str] = mapped_column(String(200), nullable=False)
    transaction_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    settlement_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="posted")
    fee_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    net_settlement_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    related_reference: Mapped[str | None] = mapped_column(String(500))
    memo: Mapped[str | None] = mapped_column(String(1000))
    counterparty: Mapped[str | None] = mapped_column(String(500))
    source_direction_raw: Mapped[str | None] = mapped_column(String(64))
    sign_convention: Mapped[str | None] = mapped_column(String(32))
    normalization_evidence: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    refund_reference: Mapped[str | None] = mapped_column(String(500))
    reversal_reference: Mapped[str | None] = mapped_column(String(500))
    duplicate_candidate: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReconciliationRule(Base):
    __tablename__ = "reconciliation_rules"
    __table_args__ = (UniqueConstraint("org_id", "name", "version", name="uq_rule_org_name_ver"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (CheckConstraint("status IN ('RUNNING','COMPLETED','FINALIZED','FAILED')", name="ck_run_status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    rule_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_rules.id"), nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    finalized_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    left_batch_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    right_batch_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    left_txn_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    right_txn_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING", nullable=False)
    control_totals: Mapped[dict] = mapped_column(JSON, default=dict)
    candidate_search_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    currency_metadata_version: Mapped[int] = mapped_column(Integer, default=1)
    engine_version: Mapped[str] = mapped_column(String(32), default="1", server_default="1", nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MatchGroup(Base):
    __tablename__ = "match_groups"
    __table_args__ = (CheckConstraint("status IN ('CONFIRMED','SUGGESTED','AMBIGUOUS','REJECTED')", name="ck_match_status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False, index=True)
    classification: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    left_total: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    right_total: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    fee_total: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    rule_id: Mapped[str | None] = mapped_column(ForeignKey("reconciliation_rules.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MatchGroupMember(Base):
    __tablename__ = "match_group_members"
    __table_args__ = (
        UniqueConstraint("run_id", "transaction_id", name="uq_member_run_txn"),
        CheckConstraint("side IN ('left','right')", name="ck_member_side"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False, index=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("match_groups.id"), nullable=False, index=True)
    transaction_id: Mapped[str] = mapped_column(ForeignKey("normalized_transactions.id"), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)


class MatchAllocation(Base):
    """A CONFIRMED allocation of one transaction to exactly one group in a run.
    Distinct from MatchGroupMember (candidate membership, incl. alternatives).
    DB UNIQUE(run_id, transaction_id) makes double allocation impossible."""
    __tablename__ = "match_allocations"
    __table_args__ = (UniqueConstraint("run_id", "transaction_id", name="uq_allocation_run_txn"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False, index=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("match_groups.id"), nullable=False, index=True)
    transaction_id: Mapped[str] = mapped_column(ForeignKey("normalized_transactions.id"), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MatchCandidate(Base):
    __tablename__ = "match_candidates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False, index=True)
    left_txn_id: Mapped[str] = mapped_column(ForeignKey("normalized_transactions.id"), nullable=False)
    right_txn_id: Mapped[str] = mapped_column(ForeignKey("normalized_transactions.id"), nullable=False)
    classification: Mapped[str] = mapped_column(String(40), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    score_basis: Mapped[str] = mapped_column(String(500), default="")


class MatchDecision(Base):
    __tablename__ = "match_decisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("match_groups.id"), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # confirm|reject|auto_confirm
    reason: Mapped[str] = mapped_column(Text, default="")
    previous_status: Mapped[str] = mapped_column(String(16), nullable=False)
    new_status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExceptionCase(Base):
    __tablename__ = "exception_cases"
    __table_args__ = (CheckConstraint(
        "status IN ('OPEN','ASSIGNED','UNDER_REVIEW','WAITING_FOR_INFORMATION','RESOLVED','REJECTED','REOPENED')",
        name="ck_exception_status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("reconciliation_runs.id"), index=True)
    group_id: Mapped[str | None] = mapped_column(ForeignKey("match_groups.id"))
    ex_type: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    status: Mapped[str] = mapped_column(String(24), default="OPEN", nullable=False, index=True)
    currency: Mapped[str | None] = mapped_column(String(3))
    amount: Mapped[Decimal | None] = mapped_column(MONEY)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    exception_id: Mapped[str | None] = mapped_column(ForeignKey("exception_cases.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Adjustment(Base):
    __tablename__ = "adjustments"
    __table_args__ = (CheckConstraint("status IN ('DRAFT','PENDING_APPROVAL','APPROVED','REJECTED')", name="ck_adj_status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("reconciliation_runs.id"))
    exception_id: Mapped[str | None] = mapped_column(ForeignKey("exception_cases.id"))
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PENDING_APPROVAL", nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # approve|reject|finalize|commit_import
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditEvent(Base):
    """Append-only (application level), hash-chained per organization."""
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_org_seq", "org_id", "seq"),
                      UniqueConstraint("org_id", "seq", name="uq_audit_org_seq"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    actor_label: Mapped[str] = mapped_column(String(200), default="system")
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    correlation_id: Mapped[str] = mapped_column(String(64), default="")
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditAnchor(Base):
    """Tamper-evident anchor records (chain persisted in the database so they
    work on serverless deployments without a writable filesystem)."""
    __tablename__ = "audit_anchors"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    head_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_anchor_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    anchor_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    anchored_at: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Job(Base):
    """Durable PostgreSQL-backed background job (reconciliation runs).
    Claimed atomically by workers with leases; see app/worker.py."""
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('QUEUED','CLAIMED','COMPLETED','FAILED','DEAD','CANCELLED')", name="ck_job_status"),
        Index("ix_job_org_status", "org_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(40), default="reconciliation_run", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED", nullable=False, index=True)
    fencing_generation: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(120))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LegacyMigrationOutcome(Base):
    """Deterministic outcome record for legacy CONFIRMED-group migration (idempotent)."""
    __tablename__ = "legacy_migration_outcomes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    group_id: Mapped[str] = mapped_column(ForeignKey("match_groups.id"), nullable=False, unique=True, index=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="")
    member_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RateLimitEvent(Base):
    """DB-backed login throttling (works across app instances, unlike in-process dicts)."""
    __tablename__ = "rate_limit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExportRecord(Base):
    __tablename__ = "exports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("reconciliation_runs.id"), nullable=False)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="run_csv")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
