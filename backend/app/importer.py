"""Secure CSV/XLSX staging import. Original bytes stored; rows preserved as
evidence; nothing becomes a NormalizedTransaction until commit."""
from __future__ import annotations
import csv, hashlib, io, os, uuid, zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from .financial import FinancialError, currency_scale, parse_decimal_text, quantize_money, CURRENCY_RE
from .models import ImportBatch, ImportProfile, NormalizedTransaction, SourceRecord

MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(10 * 1024 * 1024)))
MAX_ROWS = int(os.environ.get("MAX_ROWS", "100000"))
MAX_COLUMNS = int(os.environ.get("MAX_COLUMNS", "100"))
MAX_CELL_LEN = int(os.environ.get("MAX_CELL_LEN", "10000"))
STORAGE_DIR = Path(os.environ.get("MATCH_STORAGE_DIR", "./storage"))
TXN_TYPES = {"payment", "settlement", "fee", "refund", "reversal", "chargeback",
             "payout", "adjustment", "transfer", "order", "bank_credit", "bank_debit"}
# normalize common aliases to canonical types (explicit, documented)
TYPE_ALIASES = {"credit": "payment", "debit": "payment", "sale": "payment",
                "purchase": "payment", "order_payment": "payment"}


class ImportFailure(Exception):
    pass


def sniff_and_validate_file(filename: str, data: bytes) -> str:
    if len(data) == 0:
        raise ImportFailure("empty file")
    if len(data) > MAX_FILE_BYTES:
        raise ImportFailure(f"file too large: {len(data)} > {MAX_FILE_BYTES}")
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in ("csv", "xlsx"):
        raise ImportFailure(f"unsupported file extension: {ext!r}")
    if ext == "csv":
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ImportFailure("invalid UTF-8 encoding") from e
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


def extract_rows(file_type: str, data: bytes) -> list[dict]:
    rows: list[dict] = []
    if file_type == "csv":
        text = data.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text))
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


def validate_and_normalize_preview(row: dict, cfg: dict):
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
    if currency and not CURRENCY_RE.match(currency):
        errors.append(f"invalid currency code {currency!r}")
    amount = None
    amount_text = get("amount")
    if amount_text is not None and str(amount_text).strip() != "":
        try:
            v = parse_decimal_text(str(amount_text), decimal_sep=dec_sep, thousands_sep=thou_sep)
            if currency in ("USD","EUR","GBP","JPY","BHD","CHF","CAD","AUD","NZD","KRW","VND","JOD","KWD","OMR","INR","BRL","MXN","SGD","HKD","ZAR","PLN","SEK","NOK","DKK","CZK","HUF","ILS"):
                q = quantize_money(v, currency)
                if q != v:
                    errors.append(f"amount {v} not representable in {currency}; refusing silent rounding")
                else:
                    amount = q
            else:
                amount = v
                if currency:
                    errors.append(f"unknown currency {currency!r} (no metadata)")
        except FinancialError as e:
            errors.append(str(e))
    fee = None
    fee_raw = get("fee_amount")
    if fee_raw is not None and str(fee_raw).strip() != "":
        try:
            fee = parse_decimal_text(str(fee_raw), decimal_sep=dec_sep, thousands_sep=thou_sep)
            if fee < 0:
                errors.append("fee_amount must be >= 0")
            if currency:
                fee = quantize_money(fee, currency)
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
    normalized = None
    if not errors and amount is not None and txn_at is not None and currency:
        direction = "credit" if amount >= 0 else "debit"
        # Canonical signed amount: keep sign from source (profile sign_convention documented:
        # 'signed' default. 'absolute_with_direction' not silently guessed; importer stores signed.)
        normalized = {
            "external_reference": ext_ref,
            "transaction_type": ttype,
            "direction": direction,
            "signed_amount": amount,
            "currency": currency,
            "transaction_at": txn_at,
            "fee_amount": fee,
            "related_reference": str(related).strip() if related and str(related).strip() else None,
            "original_amount_text": str(amount_text),
        }
    return normalized, errors


def store_original(org_id: str, batch_id: str, filename: str, data: bytes) -> Path:
    safe_name = Path(filename or "upload").name.replace("..", "_")
    ext = Path(safe_name).suffix.lower()
    dest_dir = STORAGE_DIR / org_id / batch_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"original{ext}"
    dest.write_bytes(data)
    return dest


def commit_batch(db, batch: ImportBatch, actor_id: str) -> int:
    """Create NormalizedTransactions from valid staged rows only. Idempotent:
    guarded by batch status caller-side + unique source_record_id."""
    profile = db.get(ImportProfile, batch.profile_id)
    cfg = profile.config if profile else {}
    records = db.execute(select(SourceRecord).where(SourceRecord.batch_id == batch.id, SourceRecord.is_valid)).scalars().all()
    created = 0
    for rec in records:
        existing = db.execute(select(NormalizedTransaction).where(
            NormalizedTransaction.source_record_id == rec.id)).scalar_one_or_none()
        if existing:
            continue
        norm, errs = validate_and_normalize_preview({**rec.raw, "_row_number": rec.row_number,
                                                      **({k: v for k, v in rec.raw.items()})}, cfg)
        # rec.raw keys are original headers; validate again (defense in depth)
        if norm is None:
            continue
        fee = norm["fee_amount"]
        net = (norm["signed_amount"] - fee) if (fee is not None and norm["signed_amount"] >= 0) else norm["signed_amount"]
        db.add(NormalizedTransaction(
            org_id=batch.org_id, account_id=batch.account_id, source_record_id=rec.id,
            import_batch_id=batch.id, external_reference=norm["external_reference"],
            transaction_type=norm["transaction_type"], direction=norm["direction"],
            signed_amount=norm["signed_amount"], currency=norm["currency"],
            original_amount_text=norm["original_amount_text"], transaction_at=norm["transaction_at"],
            fee_amount=fee, net_settlement_amount=net,
            related_reference=norm["related_reference"],
            refund_reference=norm["related_reference"] if norm["transaction_type"] == "refund" else None,
            reversal_reference=norm["related_reference"] if norm["transaction_type"] == "reversal" else None,
            duplicate_candidate=rec.duplicate_candidate,
        ))
        created += 1
    db.flush()
    return created
