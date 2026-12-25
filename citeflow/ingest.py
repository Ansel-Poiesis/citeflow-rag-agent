"""Document ingestion (Markdown heading trees + PyMuPDF coordinate tables) & live policy rule extraction."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from citeflow.parsers import (
    SUPPORTED_EXTENSIONS,
    decode_text_bytes,
    parse_csv_document,
    parse_docx_document,
    parse_xlsx_document,
    sanitize_filename,
    write_bytes_to_temp_file,
)


@dataclass
class ChunkRecord:
    chunk_id: str
    doc_name: str
    doc_code: str
    section_path: str
    page: int | None
    content: str
    parent_id: str
    parent_content: str
    strategy: str  # "fixed_naive" | "hierarchical_parent_child"
    is_table: bool = False
    tenant_id: str = "default"
    acl_roles: tuple[str, ...] = ("employee",)
    security_level: str = "L2"  # L1 public | L2 internal | L3 confidential | L4 restricted
    source_type: str = "official_policy"  # official_policy | user_upload | external_ticket
    trust_level: str = "verified"  # verified | unverified
    content_hash: str = ""
    char_len: int = field(init=False)

    def __post_init__(self) -> None:
        self.char_len = len(self.content)
        if not self.content_hash:
            self.content_hash = hashlib.blake2b(self.content.encode("utf-8"), digest_size=6).hexdigest()

    def to_citation_meta(self) -> dict[str, Any]:
        loc = f"第 {self.page} 页" if self.page else self.section_path
        return {
            "chunk_id": self.chunk_id,
            "doc_name": self.doc_name,
            "doc_code": self.doc_code,
            "section_path": self.section_path,
            "page": self.page,
            "location_label": f"{self.doc_name} · {loc}",
            "is_table": self.is_table,
            "tenant_id": self.tenant_id,
            "security_level": self.security_level,
            "source_type": self.source_type,
            "trust_level": self.trust_level,
            "content_hash": self.content_hash,
        }


def _stable_hash(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=5).hexdigest()


def _extract_doc_code(text: str, fallback_name: str) -> str:
    m = re.search(r"文档编号[:：]\s*([A-Z0-9-]+)", text)
    if m:
        return m.group(1).strip()
    return f"DOC-{_stable_hash(fallback_name)[:6].upper()}"


def _infer_security_meta(doc_name: str) -> tuple[str, str, str, tuple[str, ...]]:
    """Assign realistic enterprise security level & source metadata per document type."""
    if any(k in doc_name for k in ("产品手册", "报价表", "API接入")):
        return "L1", "official_policy", "verified", ("public", "employee", "admin")
    if any(k in doc_name for k in ("机密", "合同")):
        return "L3", "official_policy", "verified", ("legal", "admin")
    return "L2", "official_policy", "verified", ("employee", "admin")


def _format_pdf_table_to_markdown(rows: list[list[Any]]) -> str:
    cleaned_rows: list[list[str]] = []
    for row in rows:
        cells = [re.sub(r"\s+", " ", str(c or "")).strip().replace("|", "\\|") for c in row]
        if any(cells):
            cleaned_rows.append(cells)
    if not cleaned_rows:
        return ""
    col_count = max(len(r) for r in cleaned_rows)
    padded = [r + [""] * (col_count - len(r)) for r in cleaned_rows]
    header = "| " + " | ".join(padded[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, sep, *body])


def parse_pdf_document(pdf_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract structured page sections & Markdown tables matched to nearest heading above by y-coordinate."""
    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:
        raise ValueError(f"PDF 文件损坏或无法解析：{type(exc).__name__}") from exc
    try:
        if getattr(doc, "needs_pass", False):
            raise ValueError("PDF 文件受密码保护，请先解密后再上传")
        doc_name = pdf_path.name
        full_first = doc[0].get_text("text") if len(doc) > 0 else ""
        doc_code = _extract_doc_code(full_first, doc_name)
        sec_level, src_type, trust, roles = _infer_security_meta(doc_name)

        sections: list[dict[str, Any]] = []
        warnings: list[str] = []

        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_num = page_idx + 1
            table_records: list[tuple[tuple[float, float, float, float], str]] = []
            try:
                tf = page.find_tables()
                for tbl in tf.tables:
                    md_tbl = _format_pdf_table_to_markdown(tbl.extract())
                    if md_tbl:
                        table_records.append((tuple(tbl.bbox), md_tbl))
            except Exception as exc:
                warnings.append(f"{doc_name} 第 {page_num} 页表格解析降级：{type(exc).__name__}: {exc}")

            table_bboxes = [b for b, _ in table_records]
            narrative_blocks: list[tuple[float, str]] = []
            heading_candidates: list[tuple[float, str]] = []

            for blk in page.get_text("blocks"):
                bx0, by0, bx1, by1, btext, *_ = blk
                btext = str(btext or "").strip()
                if not btext:
                    continue
                in_table = any(
                    (bx0 >= tx0 - 4 and by0 >= ty0 - 4 and bx1 <= tx1 + 4 and by1 <= ty1 + 4)
                    for tx0, ty0, tx1, ty1 in table_bboxes
                )
                if not in_table:
                    clean_b = re.sub(r"\n+", "\n", btext)
                    narrative_blocks.append((float(by0), clean_b))
                    for ln in clean_b.splitlines():
                        ln_s = ln.strip()
                        if re.match(r"^\d+\.\s*\S+", ln_s):
                            heading_candidates.append((float(by1), ln_s))

            if narrative_blocks:
                narrative_blocks.sort(key=lambda x: x[0])
                sections.append({
                    "doc_name": doc_name,
                    "doc_code": doc_code,
                    "section_path": f"{doc_name.removesuffix('.pdf')} > 第 {page_num} 页 > 概要与条款",
                    "page": page_num,
                    "content": "\n\n".join(txt for _, txt in narrative_blocks),
                    "is_table": False,
                    "security_level": sec_level,
                    "source_type": src_type,
                    "trust_level": trust,
                    "acl_roles": roles,
                })

            for t_idx, ((_tx0, ty0, _tx1, _ty1), md_tbl) in enumerate(table_records):
                above = [h for h in heading_candidates if h[0] <= ty0 + 8.0]
                if above:
                    above.sort(key=lambda h: ty0 - h[0])
                    t_title = above[0][1]
                else:
                    t_title = f"第 {page_num} 页表格 {t_idx + 1}"
                sections.append({
                    "doc_name": doc_name,
                    "doc_code": doc_code,
                    "section_path": f"{doc_name.removesuffix('.pdf')} > 第 {page_num} 页 > {t_title}",
                    "page": page_num,
                    "content": md_tbl,
                    "is_table": True,
                    "security_level": sec_level,
                    "source_type": src_type,
                    "trust_level": trust,
                    "acl_roles": roles,
                })
        return sections, warnings
    finally:
        doc.close()


def parse_markdown_document(md_path: Path) -> list[dict[str, Any]]:
    """Parse Markdown into a heading hierarchy tree preserving short clauses and atomic tables."""
    text = md_path.read_text(encoding="utf-8")
    doc_name = md_path.name
    doc_code = _extract_doc_code(text, doc_name)
    sec_level, src_type, trust, roles = _infer_security_meta(doc_name)

    h1 = doc_name.removesuffix(".md")
    h2 = ""
    h3 = ""
    sections: list[dict[str, Any]] = []
    buf: list[str] = []

    def _flush() -> None:
        nonlocal buf
        joined = "\n".join(buf).strip()
        buf = []
        if not joined:
            return
        crumbs = [c for c in (h1, h2, h3) if c]
        sec_path = " > ".join(crumbs)
        sections.append({
            "doc_name": doc_name,
            "doc_code": doc_code,
            "section_path": sec_path,
            "page": None,
            "content": joined,
            "is_table": False,  # determined accurately per child block, not whole section
            "security_level": sec_level,
            "source_type": src_type,
            "trust_level": trust,
            "acl_roles": roles,
        })

    for line in text.splitlines():
        m1 = re.match(r"^#\s+(.+)$", line)
        m2 = re.match(r"^##\s+(.+)$", line)
        m3 = re.match(r"^###\s+(.+)$", line)
        if m1:
            _flush()
            h1 = m1.group(1).strip()
            h2 = ""
            h3 = ""
        elif m2:
            _flush()
            h2 = m2.group(1).strip()
            h3 = ""
        elif m3:
            _flush()
            h3 = m3.group(1).strip()
        else:
            buf.append(line)
    _flush()
    return sections


def _is_markdown_table_block(block: str) -> bool:
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if len(lines) < 3:
        return False
    return lines[0].startswith("|") and bool(re.match(r"^\|[\s:| -]+\|$", lines[1]))


def _split_markdown_table_preserving_header(table_block: str, max_rows: int = 8) -> list[str]:
    """Never split a table without repeating its header + separator row in every child chunk."""
    lines = [ln.strip() for ln in table_block.splitlines() if ln.strip()]
    # Separate optional non-table title prefix lines from table lines
    tbl_start = 0
    for idx, ln in enumerate(lines):
        if ln.startswith("|"):
            tbl_start = idx
            break
    prefix = lines[:tbl_start]
    tbl_lines = lines[tbl_start:]
    if len(tbl_lines) <= 3:
        return [table_block]
    header = tbl_lines[:2]
    data_rows = tbl_lines[2:]
    if len(data_rows) <= max_rows:
        return [table_block]
    parts: list[str] = []
    for i in range(0, len(data_rows), max_rows):
        chunk_lines = prefix + header + data_rows[i : i + max_rows]
        parts.append("\n".join(chunk_lines))
    return parts


def _split_child_blocks(section_text: str, section_path: str, child_target: int = 280) -> list[tuple[str, bool]]:
    """Split a parent section into high-precision child chunks; mark is_table accurately per child."""
    blocks = re.split(r"\n{2,}", section_text.strip())
    children: list[tuple[str, bool]] = []
    acc = ""
    for blk in blocks:
        blk = blk.strip()
        if not blk:
            continue
        if _is_markdown_table_block(blk):
            if acc:
                children.append((f"[{section_path}]\n{acc}", False))
                acc = ""
            for tpart in _split_markdown_table_preserving_header(blk, max_rows=6):
                children.append((f"[{section_path}]\n{tpart}", True))
            continue

        if len(acc) + len(blk) + 2 <= child_target:
            acc = f"{acc}\n{blk}".strip()
        else:
            if acc:
                children.append((f"[{section_path}]\n{acc}", False))
            if len(blk) <= int(child_target * 1.4):
                acc = blk
            else:
                sents = re.split(r"(?<=[。！？；\n])", blk)
                cur = ""
                for s in sents:
                    if not s:
                        continue
                    if len(cur) + len(s) <= child_target:
                        cur += s
                    else:
                        if cur.strip():
                            children.append((f"[{section_path}]\n{cur.strip()}", False))
                        cur = s
                acc = cur.strip()
    if acc:
        children.append((f"[{section_path}]\n{acc}", False))
    return children


def _parent_window_around_child(parent_text: str, section_path: str, child_body: str, max_len: int = 1400) -> str:
    """Keep parent context centered on the matched child instead of blindly truncating tail content."""
    full = f"[{section_path}]\n{parent_text}"
    if len(full) <= max_len:
        return full
    needle = child_body.splitlines()[-1][:36] if child_body else ""
    pos = full.find(needle) if needle else -1
    if pos == -1:
        return full[:max_len]
    start = max(0, pos - max_len // 2)
    end = min(len(full), start + max_len)
    if start > 0:
        return f"[{section_path}]\n..." + full[start:end]
    return full[:end]


def _sections_to_hierarchical_chunks(
    sections: list[dict[str, Any]],
    *,
    tenant_id_override: str | None = None,
    acl_roles_override: tuple[str, ...] | None = None,
    security_level_override: str | None = None,
    source_type_override: str | None = None,
    trust_level_override: str | None = None,
) -> list[ChunkRecord]:
    chunks: list[ChunkRecord] = []
    for s_idx, sec in enumerate(sections):
        parent_text = sec["content"].strip()
        if not parent_text:
            continue
        parent_id = f"par-{_stable_hash(sec['doc_name'] + sec['section_path'])}-{s_idx:03d}"
        child_pairs = _split_child_blocks(parent_text, sec["section_path"], child_target=280)
        for c_idx, (c_text, child_is_tbl) in enumerate(child_pairs):
            chash = _stable_hash(c_text)
            cid = f"ch-{_stable_hash(parent_id)}-{c_idx:02d}-{chash[:4]}"
            parent_win = _parent_window_around_child(parent_text, sec["section_path"], c_text)
            chunks.append(
                ChunkRecord(
                    chunk_id=cid,
                    doc_name=sec["doc_name"],
                    doc_code=sec["doc_code"],
                    section_path=sec["section_path"],
                    page=sec["page"],
                    content=c_text,
                    parent_id=parent_id,
                    parent_content=parent_win,
                    strategy="hierarchical_parent_child",
                    is_table=bool(child_is_tbl or sec.get("is_table")),
                    tenant_id=tenant_id_override or str(sec.get("tenant_id") or "default"),
                    security_level=security_level_override or str(sec.get("security_level") or "L2"),
                    source_type=source_type_override or str(sec.get("source_type") or "official_policy"),
                    trust_level=trust_level_override or str(sec.get("trust_level") or "verified"),
                    acl_roles=acl_roles_override or tuple(sec.get("acl_roles") or ("employee", "admin")),
                    content_hash=chash,
                )
            )
    return chunks


def parse_document_file(
    fpath: Path,
    *,
    doc_name: str | None = None,
    tenant_id: str = "default",
    acl_roles: tuple[str, ...] | list[str] | None = None,
    security_level: str | None = None,
    source_type: str | None = None,
    trust_level: str | None = None,
    doc_code: str | None = None,
) -> tuple[list[ChunkRecord], list[str]]:
    """Parse a single supported enterprise file (.md/.txt/.pdf/.docx/.xlsx/.csv) into hierarchical ChunkRecords."""
    ext = fpath.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"不支持的文件类型：{ext}")

    display_name = doc_name or fpath.name
    inferred_lvl, inferred_src, inferred_trust, inferred_roles = _infer_security_meta(display_name)
    eff_lvl = security_level or inferred_lvl
    eff_src = source_type or inferred_src
    eff_trust = trust_level or inferred_trust
    eff_roles = tuple(acl_roles) if acl_roles else inferred_roles

    meta = {
        "tenant_id": tenant_id,
        "security_level": eff_lvl,
        "source_type": eff_src,
        "trust_level": eff_trust,
        "acl_roles": eff_roles,
        "doc_code": doc_code,
    }
    warnings: list[str] = []
    if ext == ".pdf":
        sections, warnings = parse_pdf_document(fpath)
        if display_name != fpath.name:
            for s in sections:
                s["doc_name"] = display_name
    elif ext in (".md", ".txt"):
        sections = parse_markdown_document(fpath)
        if display_name != fpath.name:
            for s in sections:
                s["doc_name"] = display_name
    elif ext == ".docx":
        sections, warnings = parse_docx_document(fpath, doc_name=display_name, meta=meta, stable_hash_fn=_stable_hash)
    elif ext == ".xlsx":
        sections, warnings = parse_xlsx_document(fpath, doc_name=display_name, meta=meta, stable_hash_fn=_stable_hash)
    elif ext == ".csv":
        sections, warnings = parse_csv_document(fpath, doc_name=display_name, meta=meta, stable_hash_fn=_stable_hash)
    else:
        raise ValueError(f"不支持的文件类型：{ext}")

    if doc_code:
        for s in sections:
            s["doc_code"] = doc_code

    chunks = _sections_to_hierarchical_chunks(
        sections,
        tenant_id_override=tenant_id,
        acl_roles_override=eff_roles,
        security_level_override=eff_lvl,
        source_type_override=eff_src,
        trust_level_override=eff_trust,
    )
    return chunks, warnings


def parse_document_bytes(
    filename: str,
    raw_bytes: bytes,
    *,
    tenant_id: str = "default",
    acl_roles: tuple[str, ...] | list[str] | None = None,
    security_level: str | None = None,
    source_type: str | None = None,
    trust_level: str | None = None,
    doc_code: str | None = None,
) -> tuple[str, list[ChunkRecord], list[str]]:
    """Sanitize filename and parse raw uploaded bytes into hierarchical ChunkRecords."""
    safe_name = sanitize_filename(filename)
    tmp_file = write_bytes_to_temp_file(safe_name, raw_bytes)
    try:
        chunks, warnings = parse_document_file(
            tmp_file,
            doc_name=safe_name,
            tenant_id=tenant_id,
            acl_roles=acl_roles,
            security_level=security_level,
            source_type=source_type,
            trust_level=trust_level,
            doc_code=doc_code,
        )
        return safe_name, chunks, warnings
    finally:
        try:
            tmp_file.unlink(missing_ok=True)
        except OSError:
            pass


def build_corpus_chunks(
    corpus_dir: Path,
    strategy: str = "hierarchical_parent_child",
) -> list[ChunkRecord]:
    """Build chunks under fixed_naive (v1) or hierarchical_parent_child (v2/v3) across MD/TXT/PDF/DOCX/XLSX/CSV."""
    if strategy not in ("fixed_naive", "hierarchical_parent_child"):
        raise ValueError(f"Unsupported chunking strategy: {strategy}")

    files = sorted(
        p for p in corpus_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS and not p.name.startswith("_")
    )
    chunks: list[ChunkRecord] = []

    if strategy == "fixed_naive":
        win = 340
        stride = 290
        for fpath in files:
            sec_level, src_type, trust, roles = _infer_security_meta(fpath.name)
            ext = fpath.suffix.lower()
            if ext == ".pdf":
                doc = pymupdf.open(str(fpath))
                raw_text = "\n".join(doc[i].get_text("text") for i in range(len(doc)))
                doc.close()
            elif ext in (".md", ".txt"):
                raw_text = decode_text_bytes(fpath.read_bytes())
            else:
                parsed_chunks, _ = parse_document_file(fpath)
                raw_text = "\n\n".join(c.content for c in parsed_chunks)
            doc_code = _extract_doc_code(raw_text, fpath.name)
            flat = re.sub(r"\n{3,}", "\n\n", raw_text).strip()
            idx = 0
            pos = 0
            while pos < len(flat):
                piece = flat[pos : pos + win].strip()
                if len(piece) >= 20:
                    chash = _stable_hash(piece)
                    cid = f"naive-{_stable_hash(fpath.name)}-{idx:03d}-{chash[:4]}"
                    chunks.append(
                        ChunkRecord(
                            chunk_id=cid,
                            doc_name=fpath.name,
                            doc_code=doc_code,
                            section_path=f"{fpath.name} (window #{idx + 1})",
                            page=None,
                            content=piece,
                            parent_id=cid,
                            parent_content=piece,
                            strategy="fixed_naive",
                            is_table=_is_markdown_table_block(piece),
                            security_level=sec_level,
                            source_type=src_type,
                            trust_level=trust,
                            acl_roles=roles,
                            content_hash=chash,
                        )
                    )
                    idx += 1
                if pos + win >= len(flat):
                    break
                pos += stride
        return chunks

    for fpath in files:
        file_chunks, _warns = parse_document_file(fpath)
        chunks.extend(file_chunks)
    return chunks


def extract_live_policy_params(
    chunks: list[ChunkRecord],
    strict: bool = False,
) -> dict[str, Any]:
    """
    Dynamically parse current pricing & reimbursement figures directly from ingested corpus tables.
    Applies NFKC normalization so full-width digits/punctuation (e.g. '１２８ 元／天', '１５％') parse identically.
    Records any fallback miss into result['parse_warnings'], and raises ValueError when strict=True.
    """
    raw_text = "\n".join(c.content for c in chunks if c.trust_level == "verified")
    full_text = unicodedata.normalize("NFKC", raw_text).replace("\u2212", "-")
    parse_warnings: list[dict[str, Any]] = []

    def _find_int(field_name: str, pattern: str, default: int) -> int:
        m = re.search(pattern, full_text)
        if not m:
            parse_warnings.append({
                "field": field_name,
                "reason": "pattern_not_matched",
                "fallback_value": default,
            })
            return default
        digits = re.sub(r"[^\d]", "", m.group(1))
        if not digits:
            parse_warnings.append({
                "field": field_name,
                "reason": "empty_numeric_capture",
                "fallback_value": default,
            })
            return default
        return int(digits)

    def _find_float(
        field_name: str,
        pattern: str,
        default: float,
        *,
        scale: float = 1.0,
    ) -> float:
        normalized_default = round(default * scale, 4)
        m = re.search(pattern, full_text)
        if not m:
            parse_warnings.append({
                "field": field_name,
                "reason": "pattern_not_matched",
                "fallback_value": normalized_default,
            })
            return normalized_default
        try:
            return round(float(m.group(1).replace(",", "")) * scale, 4)
        except ValueError:
            parse_warnings.append({
                "field": field_name,
                "reason": "invalid_float_capture",
                "fallback_value": normalized_default,
            })
            return normalized_default

    # Parse hotel tiers from DOC-FIN-002 table rows
    hotel_std_t1 = _find_int("travel.tiers.一类城市.standard", r"一类城市\s*\|[^|]+\|\s*([\d,]+)\s*\|", 650)
    hotel_dir_t1 = _find_int("travel.tiers.一类城市.director", r"一类城市\s*\|[^|]+\|\s*[\d,]+\s*\|\s*([\d,]+)\s*\|", 950)
    hotel_std_t2 = _find_int("travel.tiers.二类城市.standard", r"二类城市\s*\|[^|]+\|\s*([\d,]+)\s*\|", 480)
    hotel_dir_t2 = _find_int("travel.tiers.二类城市.director", r"二类城市\s*\|[^|]+\|\s*[\d,]+\s*\|\s*([\d,]+)\s*\|", 720)
    hotel_std_t3 = _find_int("travel.tiers.三类城市.standard", r"三类城市\s*\|[^|]+\|\s*([\d,]+)\s*\|", 350)
    hotel_dir_t3 = _find_int("travel.tiers.三类城市.director", r"三类城市\s*\|[^|]+\|\s*[\d,]+\s*\|\s*([\d,]+)\s*\|", 520)

    meal_t1 = _find_int("travel.tiers.一类城市.meal", r"一类城市\s*[:：]\s*\*{0,2}([\d,]+)\s*元\s*/\s*天", 120)
    meal_t2 = _find_int("travel.tiers.二类城市.meal", r"二类城市\s*[:：]\s*\*{0,2}([\d,]+)\s*元\s*/\s*天", 100)
    meal_t3 = _find_int("travel.tiers.三类城市.meal", r"三类城市\s*[:：]\s*\*{0,2}([\d,]+)\s*元\s*/\s*天", 80)
    peak_uplift_ratio = _find_float("travel.peak_uplift_ratio", r"允许上浮\s*\*{0,2}(\d+(?:\.\d+)?)\s*%", 15.0, scale=0.01)
    taxi_cap = _find_int("travel.taxi_daily_cap", r"单日无特殊客户陪同上限\s*\*{0,2}([\d,]+)\s*元", 200)

    # Parse software & add-on pricing from PDF DOC-PRICE-006 tables
    saas_annual = _find_int("pricing.标准 SaaS 版.annual", r"标准\s*SaaS\s*版\s*\|\s*([\d,]+)\s*元\s*/\s*年", 24000)
    saas_qps = _find_int("pricing.标准 SaaS 版.qps", r"标准\s*SaaS\s*版\s*\|\s*[\d,]+\s*元\s*/\s*年\s*\|\s*(\d+)\s*QPS", 10)
    ent_annual = _find_int("pricing.企业专享版.annual", r"企业专享版\s*\|\s*([\d,]+)\s*元\s*/\s*年", 120000)
    ent_qps = _find_int("pricing.企业专享版.qps", r"企业专享版\s*\|\s*[\d,]+\s*元\s*/\s*年\s*\|\s*(\d+)\s*QPS", 50)
    ent_impl = _find_int("pricing.企业专享版.impl", r"企业专享版\s*\|[^|]+\|[^|]+\|\s*([\d,]+)\s*元\s*/\s*次", 30000)
    priv_annual = _find_int("pricing.私有化旗舰版.annual", r"私有化旗舰版\s*\|\s*([\d,]+)\s*元\s*/\s*年", 380000)
    priv_qps = _find_int("pricing.私有化旗舰版.qps", r"私有化旗舰版\s*\|\s*[\d,]+\s*元\s*/\s*年\s*\|\s*(\d+)\s*QPS", 200)
    priv_impl = _find_int("pricing.私有化旗舰版.impl", r"私有化旗舰版\s*\|[^|]+\|[^|]+\|\s*([\d,]+)\s*元\s*/\s*次", 80000)

    qps_pack_unit = _find_int("pricing.qps_pack_unit", r"专属\s*QPS\s*弹性扩容\s*\|\s*每增\s*(\d+)\s*QPS", 10)
    qps_pack_price = _find_int("pricing.qps_pack_price", r"专属\s*QPS\s*弹性扩容\s*\|\s*每增\s*\d+\s*QPS\s*\|\s*([\d,]+)\s*元\s*/\s*年", 15000)
    mcp_conn_price = _find_int("pricing.mcp_connector_price", r"定制\s*MCP\s*业务连接器开发\s*\|\s*每个接口\s*\|\s*([\d,]+)\s*元\s*/\s*次", 12000)
    discount_2y = _find_float("pricing.discount_2y", r"连续签约\s*2\s*年可享软件费\s*\*{0,2}(\d+(?:\.\d+)?)\s*折", 9.0, scale=0.1)
    discount_3y = _find_float("pricing.discount_3y", r"连续签约\s*3\s*年及以上可享软件费\s*\*{0,2}(\d+(?:\.\d+)?)\s*折", 8.5, scale=0.1)
    free_mcp_on_3y = _find_int("pricing.free_mcp_on_3y", r"免费赠送\s*\*{0,2}(\d+)\s*\*{0,2}\s*个定制\s*MCP", 1)

    if strict and parse_warnings:
        missing_fields = ", ".join(w["field"] for w in parse_warnings)
        raise ValueError(
            f"Strict policy parameter extraction failed for {len(parse_warnings)} field(s): {missing_fields}"
        )

    return {
        "travel": {
            "tiers": {
                "一类城市": {"cities": ["北京", "上海", "深圳", "广州", "杭州"], "standard": hotel_std_t1, "director": hotel_dir_t1, "meal": meal_t1},
                "二类城市": {"cities": ["成都", "重庆", "武汉", "南京", "苏州", "西安", "厦门"], "standard": hotel_std_t2, "director": hotel_dir_t2, "meal": meal_t2},
                "三类城市": {"cities": ["贵阳", "昆明", "绵阳", "德阳", "南宁", "太原", "三类"], "standard": hotel_std_t3, "director": hotel_dir_t3, "meal": meal_t3},
            },
            "peak_uplift_ratio": peak_uplift_ratio,
            "taxi_daily_cap": taxi_cap,
            "source_doc": "DOC-FIN-002",
        },
        "pricing": {
            "标准 SaaS 版": {"annual": saas_annual, "qps": saas_qps, "impl": 0, "supports_qps_pack": False},
            "企业专享版": {"annual": ent_annual, "qps": ent_qps, "impl": ent_impl, "supports_qps_pack": True},
            "私有化旗舰版": {"annual": priv_annual, "qps": priv_qps, "impl": priv_impl, "supports_qps_pack": False},
            "qps_pack_unit": qps_pack_unit,
            "qps_pack_price": qps_pack_price,
            "mcp_connector_price": mcp_conn_price,
            "discount_2y": discount_2y,
            "discount_3y": discount_3y,
            "free_mcp_on_3y": free_mcp_on_3y,
            "source_doc": "DOC-PRICE-006",
        },
        "parse_warnings": parse_warnings,
    }
