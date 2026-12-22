"""Secure CSV/XLSX staging import. Original bytes stored; rows preserved as
evidence; nothing becomes a NormalizedTransaction until commit."""
from __future__ import annotations
import csv, hashlib, io, os, uuid, zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from .financial import (CURRENCY_RE, FinancialError, financial_subtract, load_currency_scales,
                        parse_decimal_text, validate_amount_for_currency)
from .models import ImportBatch, ImportProfile, NormalizedTransaction, SourceRecord

MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(10 * 1024 * 1024)))
MAX_ROWS = int(os.environ.get("MAX_ROWS", "100000"))
MAX_COLUMNS = int(os.environ.get("MAX_COLUMNS", "100"))
MAX_CELL_LEN = int(os.environ.get("MAX_CELL_LEN", "10000"))
STORAGE_DIR = Path(os.environ.get("MATCH_STORAGE_DIR", "./storage"))
TXN_TYPES = {"payment", "settlement", "fee", "refund", "reversal", "chargeback",
             "payout", "adjustment", "transfer", "order", "bank_credit", "bank_debit"}
# normalize common aliases to canonical types (explicit, documented).
# Invoice/facture vocabulary maps to the canonical 'payment' (money IN to the
# business) / 'refund' (avoir) types; source direction still comes from the
# profile sign convention, never from the word alone.
TYPE_ALIASES = {"credit": "payment", "debit": "payment", "sale": "payment",
                "purchase": "payment", "order_payment": "payment",
                "invoice": "payment", "facture": "payment", "paiement": "payment",
                "facture_client": "payment", "avoir": "refund", "credit_note": "refund",
                "remboursement": "refund"}


SUPPORTED_ENCODINGS = {"utf-8": "utf-8-sig", "utf8": "utf-8-sig", "cp1252": "cp1252",
                       "windows-1252": "cp1252", "latin-1": "latin-1", "iso-8859-1": "iso-8859-1"}
SUPPORTED_DELIMITERS = {",", ";", "\t", "|"}


class ImportFailure(Exception):
    pass


def _decode_csv(data: bytes, encoding: str | None) -> str:
    key = str(encoding or "utf-8").strip().lower()
    if key not in SUPPORTED_ENCODINGS:
        raise ImportFailure(f"unsupported CSV encoding {encoding!r}; supported: {sorted(set(SUPPORTED_ENCODINGS))}")
    try:
        return data.decode(SUPPORTED_ENCODINGS[key])
    except UnicodeDecodeError as e:
        raise ImportFailure(f"invalid {encoding or 'utf-8'} encoding") from e


def sniff_and_validate_file(filename: str, data: bytes, encoding: str | None = "utf-8") -> str:
    if len(data) == 0:
        raise ImportFailure("empty file")
    if len(data) > MAX_FILE_BYTES:
        raise ImportFailure(f"file too large: {len(data)} > {MAX_FILE_BYTES}")
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in ("csv", "xlsx"):
        raise ImportFailure(f"unsupported file extension: {ext!r}")
    if ext == "csv":
        _decode_csv(data, encoding)  # validates encoding explicitly chosen in the profile
        if data[:4] == b"PK\x03\x04":
            raise ImportFailure("CSV file is actually a ZIP/XLSX archive")
        return "csv"
    # xlsx: validate zip structure + bomb guards, never trust extension
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise ImportFailure("not a valid XLSX (ZIP) archive")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > 200:
                raise ImportFailure("too many entries in XLSX archive")
            total = sum(i.file_size for i in infos)
            if total > 100 * 1024 * 1024:
                raise ImportFailure("XLSX uncompressed size exceeds limit (possible zip bomb)")
            for i in infos:
                if i.file_size > 50 * 1024 * 1024:
                    raise ImportFailure("XLSX entry too large")
                if ".." in i.filename or i.filename.startswith("/"):
                    raise ImportFailure("XLSX entry path traversal")
            names = {i.filename for i in infos}
            if "xl/workbook.xml" not in names:
                raise ImportFailure("not a valid XLSX workbook")
            if any(n.endswith("vbaProject.bin") for n in names):
                raise ImportFailure("macro-enabled workbooks are rejected")
    except ImportFailure:
        raise
    except Exception as e:
        raise ImportFailure(f"malformed XLSX: {e}") from e
    return "xlsx"


def _parse_date(text, fmt):
    if text is None or str(text).strip() == "":
        raise FinancialError("missing date")
    s = str(text).strip()
    try:
        dt = datetime.strptime(s, fmt)
    except ValueError:
        # ISO fallback only when profile format is ISO-ish
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception as e:
            raise FinancialError(f"invalid date {s!r} for format {fmt!r}") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def extract_rows(file_type: str, data: bytes, delimiter: str | None = None,
                 encoding: str | None = None) -> list[dict]:
    rows: list[dict] = []
    if file_type == "csv":
        delim = delimiter or ","
        if delim not in SUPPORTED_DELIMITERS:
            raise ImportFailure(f"unsupported CSV delimiter {delimiter!r}; supported: ',' ';' tab '|'")
        text = _decode_csv(data, encoding)
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        try:
            header = next(reader)
        except StopIteration:
            raise ImportFailure("CSV has no header")
        header = [h.strip() for h in header]
        if len(header) > MAX_COLUMNS:
            raise ImportFailure("too many columns")
        if len(set(header)) != len(header):
            raise ImportFailure("duplicate column names")
        for idx, cells in enumerate(reader, start=2):
            if all(c.strip() == "" for c in cells):
                continue
            if len(rows) >= MAX_ROWS:
                raise ImportFailure("row limit exceeded")
            if len(cells) != len(header):
                rows.append({"_row_number": idx, "_structural_error": f"expected {len(header)} cells, got {len(cells)}",
                             **{header[i]: cells[i] for i in range(min(len(header), len(cells)))}})
                continue
            rows.append({"_row_number": idx, **dict(zip(header, cells))})
        return rows
    # XLSX via openpyxl read-only, data_only (formulas not evaluated; formula cells flagged)
    from openpyxl import load_workbook
    try:
        # data_only=False: formula cells surface as '=...' strings with data_type 'f'
        # and are rejected below; spreadsheet formulas are never evaluated/executed.
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception as e:
        raise ImportFailure(f"malformed XLSX workbook: {e}") from e
    try:
        ws = wb.active
        if ws is None:
            raise ImportFailure("workbook has no active sheet")
        it = ws.iter_rows(values_only=False)
        try:
            header_cells = next(it)
        except StopIteration:
            raise ImportFailure("worksheet empty")
        header = [str(c.value).strip() if c.value is not None else "" for c in header_cells]
        if len(header) > MAX_COLUMNS:
            raise ImportFailure("too many columns")
        if len(set(header)) != len(header):
            raise ImportFailure("duplicate column names")
        for idx, cells in enumerate(it, start=2):
            if all(c.value is None or str(c.value).strip() == "" for c in cells):
                continue
            if len(rows) >= MAX_ROWS:
                raise ImportFailure("row limit exceeded")
            row = {"_row_number": idx}
            formula_cols = []
            for col, cell in zip(header, cells):
                v = cell.value
                if getattr(cell, "data_type", None) == "f":
                    formula_cols.append(col)
                if isinstance(v, float):
                    # Spreadsheet numeric cell: convert via repr string then Decimal parse.
                    # Financial values stored in XLSX legitimately arrive as numbers; we
                    # record the exact repr text as evidence and parse it. Formula cells rejected below.
                    row[col] = repr(v)
                elif isinstance(v, Decimal):
                    row[col] = format(v, "f")
                elif v is None:
                    row[col] = ""
                elif isinstance(v, datetime):
                    row[col] = v.isoformat()
                else:
                    row[col] = str(v)
                if len(str(row[col])) > MAX_CELL_LEN:
                    row["_structural_error"] = f"cell too long in column {col}"
            if formula_cols:
                row["_structural_error"] = f"formula cells present: {formula_cols}"
            rows.append(row)
        return rows
    finally:
        wb.close()


SUPPORTED_SIGN_CONVENTIONS = {
    "SIGNED_AS_PROVIDED", "CREDIT_POSITIVE", "DEBIT_POSITIVE",
    "ABSOLUTE_WITH_DIRECTION", "SOURCE_SPECIFIC_MAPPING",
}
_CREDIT_WORDS = {"credit", "cr", "in", "inflow", "received", "receive", "incoming", "+"}
_DEBIT_WORDS = {"debit", "dr", "out", "outflow", "paid", "pay", "outgoing", "-"}


def canonicalize_sign(source_amount, cfg: dict, txn_type: str, direction_raw, amount_text=None):
    """Apply the profile's explicit sign convention.

    Canonical semantics: positive = money IN to the business (economic credit),
    negative = money OUT (economic debit). Returns (canonical_amount, evidence).
    Raises FinancialError when direction cannot be determined — never guesses.
    """
    from decimal import Decimal as _Dec
    convention = str(cfg.get("sign_convention") or "SIGNED_AS_PROVIDED").upper()
    if convention not in SUPPORTED_SIGN_CONVENTIONS:
        raise FinancialError(f"unsupported sign_convention {convention!r}")
    src = _Dec(source_amount)
    evidence = {
        "sign_convention": convention,
        "perspective": cfg.get("perspective"),
        "source_amount_text": str(amount_text) if amount_text is not None else str(src),
        "source_amount": str(src),
        "source_direction_raw": str(direction_raw) if direction_raw is not None else None,
    }
    if convention in ("SIGNED_AS_PROVIDED", "CREDIT_POSITIVE"):
        canonical = src
    elif convention == "DEBIT_POSITIVE":
        canonical = -src
    elif convention == "ABSOLUTE_WITH_DIRECTION":
        if direction_raw is None or str(direction_raw).strip() == "":
            raise FinancialError("ABSOLUTE_WITH_DIRECTION requires a direction value (direction_field)")
        word = str(direction_raw).strip().lower()
        mapping = cfg.get("direction_mapping") or {}
        credit_words = {str(x).lower() for x in mapping.get("credit", [])} | _CREDIT_WORDS
        debit_words = {str(x).lower() for x in mapping.get("debit", [])} | _DEBIT_WORDS
        if word in credit_words:
            canonical = abs(src)
        elif word in debit_words:
            canonical = -abs(src)
        else:
            raise FinancialError(f"unrecognized direction value {direction_raw!r}")
    else:  # SOURCE_SPECIFIC_MAPPING
        mapping = cfg.get("source_sign_mapping") or {}
        mult = mapping.get(txn_type)
        if mult not in (1, -1, "1", "-1", "+1"):
            raise FinancialError(
                f"SOURCE_SPECIFIC_MAPPING has no ±1 multiplier for transaction_type {txn_type!r}")
        canonical = src * _Dec(int(mult))
    evidence["canonical_amount"] = str(canonical)
    evidence["canonical_direction"] = "credit" if canonical >= 0 else "debit"
    return canonical, evidence


def validate_and_normalize_preview(row: dict, cfg: dict, scales: dict | None = None):
    """Returns (normalized_dict_or_None, errors list). Never mutates `row` evidence."""
    errors = []
    if row.get("_structural_error"):
        errors.append(row["_structural_error"])
    mapping = cfg.get("column_mapping", {})
    def get(logical):
        col = mapping.get(logical)
        if col is None:
            return None
        return row.get(col)
    required = cfg.get("required_columns") or ["external_reference", "amount", "currency", "transaction_date"]
    # A default_currency in the profile removes the need for a per-row currency column.
    if cfg.get("default_currency") and not mapping.get("currency"):
        required = [r for r in required if r != "currency"]
    for logical in required:
        col = mapping.get(logical)
        if col is None:
            errors.append(f"profile missing mapping for required field {logical}")
        elif col not in row or str(row.get(col, "")).strip() == "":
            errors.append(f"missing required field {logical} (column {col!r})")
    dec_sep = cfg.get("decimal_separator", ".")
    thou_sep = cfg.get("thousands_separator", ",")
    date_fmt = cfg.get("date_format", "%Y-%m-%d")
    currency_raw = get("currency")
    currency = str(currency_raw).strip().upper() if currency_raw is not None else ""
    if not currency and cfg.get("default_currency"):
        currency = str(cfg.get("default_currency")).strip().upper()
    if currency and not CURRENCY_RE.match(currency):
        errors.append(f"invalid currency code {currency!r}")
    elif not currency:
        errors.append("missing currency (map a currency column or set default_currency in the profile)")
    # transaction type resolved early: SOURCE_SPECIFIC_MAPPING keys depend on it
    ttype_raw_early = str(get("transaction_type") or "payment").strip().lower()
    ttype_early = TYPE_ALIASES.get(ttype_raw_early, ttype_raw_early)
    direction_field = cfg.get("direction_field")
    direction_raw = row.get(direction_field) if direction_field else get("direction")
    amount = None
    normalization_evidence: dict = {}
    amount_text = get("amount")
    if amount_text is not None and str(amount_text).strip() != "":
        # Exactness enforced against authoritative currency metadata (DB scales
        # when callers pass them; seeded ISO fallback otherwise). No rounding.
        try:
            source_amount = validate_amount_for_currency(
                str(amount_text), currency, decimal_sep=dec_sep, thousands_sep=thou_sep, scales=scales)
            amount, normalization_evidence = canonicalize_sign(
                source_amount, cfg, ttype_early, direction_raw, amount_text=str(amount_text))
            # Sign/type safety (staging): a mapped refund/avoir/credit_note row
            # with a POSITIVE signed amount under SIGNED_AS_PROVIDED is almost
            # certainly a wrong sign. Flag it instead of silently treating it as
            # a positive payment — never coerce the sign.
            convention_early = str(cfg.get("sign_convention") or "SIGNED_AS_PROVIDED").upper()
            if ttype_early == "refund" and convention_early == "SIGNED_AS_PROVIDED" and amount > 0:
                errors.append(
                    f"sign/type safety: type {ttype_raw_early!r} resolves to refund (avoir/credit_note) "
                    f"but signed amount is positive ({amount}); a credit note must be negative under "
                    f"SIGNED_AS_PROVIDED — no silent sign coercion")
        except FinancialError as e:
            errors.append(str(e))
    fee = None
    fee_raw = get("fee_amount")
    if fee_raw is not None and str(fee_raw).strip() != "":
        try:
            # Fees are evidence too: same exact-representability rule (0.005 USD rejected, never 0.01).
            fee = validate_amount_for_currency(
                str(fee_raw), currency, decimal_sep=dec_sep, thousands_sep=thou_sep, scales=scales)
            if fee < 0:
                errors.append("fee_amount must be >= 0")
        except FinancialError as e:
            errors.append(f"fee: {e}")
    txn_at = None
    date_raw = get("transaction_date")
    if date_raw is not None and str(date_raw).strip() != "":
        try:
            txn_at = _parse_date(date_raw, date_fmt)
        except FinancialError as e:
            errors.append(str(e))
    ttype_raw = str(get("transaction_type") or "payment").strip().lower()
    ttype = TYPE_ALIASES.get(ttype_raw, ttype_raw)
    if ttype not in TXN_TYPES:
        errors.append(f"unknown transaction_type {ttype_raw!r}")
    ext_ref = str(get("external_reference") or "").strip()
    if len(ext_ref) > 500:
        errors.append("external_reference too long")
    related = get("related_reference")
    desc_raw = get("description")
    if desc_raw is None or str(desc_raw).strip() == "":
        desc_raw = get("memo")
    memo = str(desc_raw).strip() if desc_raw is not None and str(desc_raw).strip() else None
    if memo and len(memo) > 1000:
        errors.append("description/memo too long (max 1000)")
    cp_raw = get("counterparty")
    counterparty = str(cp_raw).strip() if cp_raw is not None and str(cp_raw).strip() else None
    if counterparty and len(counterparty) > 500:
        errors.append("counterparty too long (max 500)")
    normalized = None
    if not errors and amount is not None and txn_at is not None and currency:
        direction = "credit" if amount >= 0 else "debit"
        normalized = {
            "external_reference": ext_ref,
            "transaction_type": ttype,
            "direction": direction,
            "signed_amount": amount,
            "currency": currency,
            "transaction_at": txn_at,
            "fee_amount": fee,
            "related_reference": str(related).strip() if related and str(related).strip() else None,
            "memo": memo,
            "counterparty": counterparty,
            "original_amount_text": str(amount_text),
            "source_direction_raw": str(direction_raw)[:64] if direction_raw is not None else None,
            "sign_convention": str(cfg.get("sign_convention") or "SIGNED_AS_PROVIDED").upper(),
            "normalization_evidence": normalization_evidence,
        }
    return normalized, errors


def store_original(org_id: str, batch_id: str, filename: str, data: bytes,
                   batch=None) -> str:
    """Persist the original uploaded bytes as audit evidence.

    Local/self-hosted: writes to MATCH_STORAGE_DIR. Production serverless
    (MATCH_STORAGE_BACKEND=db, or Vercel, or unwritable filesystem): stores the
    exact bytes on the ImportBatch row and records a db:// evidence path.
    """
    safe_name = Path(filename or "upload").name.replace("..", "_")
    ext = Path(safe_name).suffix.lower()
    backend = os.environ.get("MATCH_STORAGE_BACKEND", "").strip().lower()
    use_db = backend == "db" or bool(os.environ.get("VERCEL"))
    if use_db and batch is not None:
        batch.original_bytes = data
        return f"db://imports/{batch_id}/original{ext}"
    try:
        dest_dir = STORAGE_DIR / org_id / batch_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"original{ext}"
        dest.write_bytes(data)
        return str(dest)
    except OSError:
        if batch is not None:
            batch.original_bytes = data
            return f"db://imports/{batch_id}/original{ext}"
        raise


def commit_batch(db, batch: ImportBatch, actor_id: str) -> int:
    """Create NormalizedTransactions from valid staged rows only. Idempotent:
    guarded by batch status caller-side + unique source_record_id."""
    profile = db.get(ImportProfile, batch.profile_id)
    cfg = profile.config if profile else {}
    scales = load_currency_scales(db)  # authoritative DB metadata for this commit
    records = db.execute(select(SourceRecord).where(SourceRecord.batch_id == batch.id, SourceRecord.is_valid)).scalars().all()
    created = 0
    for rec in records:
        existing = db.execute(select(NormalizedTransaction).where(
            NormalizedTransaction.source_record_id == rec.id)).scalar_one_or_none()
        if existing:
            continue
        norm, errs = validate_and_normalize_preview({**rec.raw, "_row_number": rec.row_number,
                                                      **({k: v for k, v in rec.raw.items()})}, cfg, scales=scales)
        # rec.raw keys are original headers; validate again (defense in depth)
        if norm is None:
            continue
        fee = norm["fee_amount"]
        net = financial_subtract(norm["signed_amount"], fee) if (fee is not None and norm["signed_amount"] >= 0) else norm["signed_amount"]
        db.add(NormalizedTransaction(
            org_id=batch.org_id, account_id=batch.account_id, source_record_id=rec.id,
            import_batch_id=batch.id, external_reference=norm["external_reference"],
            transaction_type=norm["transaction_type"], direction=norm["direction"],
            signed_amount=norm["signed_amount"], currency=norm["currency"],
            original_amount_text=norm["original_amount_text"], transaction_at=norm["transaction_at"],
            fee_amount=fee, net_settlement_amount=net,
            source_direction_raw=norm.get("source_direction_raw"),
            sign_convention=norm.get("sign_convention"),
            normalization_evidence=norm.get("normalization_evidence") or {},
            related_reference=norm["related_reference"],
            memo=norm.get("memo"),
            counterparty=norm.get("counterparty"),
            refund_reference=norm["related_reference"] if norm["transaction_type"] == "refund" else None,
            reversal_reference=norm["related_reference"] if norm["transaction_type"] == "reversal" else None,
            duplicate_candidate=rec.duplicate_candidate,
        ))
        created += 1
    db.flush()
    return created
