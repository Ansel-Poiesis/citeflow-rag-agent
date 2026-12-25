"""Multi-format enterprise document parsers (.md, .txt, .pdf, .docx, .xlsx, .csv) -> structured sections."""

from __future__ import annotations

import csv
import io
import re
import tempfile
from pathlib import Path
from typing import Any

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".pdf", ".docx", ".xlsx", ".csv"})
MAX_UPLOAD_BYTES: int = 15 * 1024 * 1024  # 15 MB safeguard
MAX_XLSX_ROWS_PER_SHEET: int = 5000
MAX_XLSX_COLS_PER_SHEET: int = 100


def sanitize_filename(raw_name: str) -> str:
    """Prevent path traversal and control-character tricks on uploaded filenames."""
    base = Path(str(raw_name or "").replace("\\", "/")).name
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]+", "_", base).strip(" .")
    if not cleaned:
        raise ValueError("文件名不能为空")
    ext = Path(cleaned).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"不支持的文件格式 {ext or '(无后缀)'}，当前支持：{allowed}")
    return cleaned


def decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def rows_to_markdown_table(rows: list[list[Any]]) -> str:
    """Format a 2D table matrix into a clean pipe-escaped Markdown table."""
    cleaned_rows: list[list[str]] = []
    for row in rows:
        cells = [re.sub(r"\s+", " ", str(c if c is not None else "")).strip().replace("|", "\\|") for c in row]
        if any(cells):
            cleaned_rows.append(cells)
    if not cleaned_rows:
        return ""
    col_count = max(len(r) for r in cleaned_rows)
    # Trim trailing columns that are empty across every row
    while col_count > 1 and all((len(r) < col_count or not r[col_count - 1]) for r in cleaned_rows):
        col_count -= 1
    padded = [r[:col_count] + [""] * max(0, col_count - len(r)) for r in cleaned_rows]
    if len(padded) == 1:
        padded.append([""] * col_count)
    header = "| " + " | ".join(padded[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, sep, *body])


def _extract_doc_code_text(text: str, fallback_name: str, stable_hash_fn) -> str:
    m = re.search(r"文档编号[:：]\s*([A-Z0-9-]+)", text)
    if m:
        return m.group(1).strip()
    return f"DOC-{stable_hash_fn(fallback_name)[:6].upper()}"


def parse_docx_document(
    docx_path: Path,
    *,
    doc_name: str | None = None,
    meta: dict[str, Any] | None = None,
    stable_hash_fn=None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse .docx preserving original interleaved heading, paragraph, and table order."""
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise RuntimeError("缺少 python-docx 依赖，请运行 pip install python-docx") from exc

    try:
        doc = Document(str(docx_path))
    except Exception as exc:
        raise ValueError(f"DOCX 文件损坏或无法解析：{type(exc).__name__}") from exc
    name = doc_name or docx_path.name
    meta = meta or {}
    h1 = Path(name).stem
    h2 = ""
    h3 = ""

    # Preview initial text for doc_code extraction
    preview_txt = "\n".join(p.text for p in doc.paragraphs[:15] if p.text.strip())
    doc_code = meta.get("doc_code") or (
        _extract_doc_code_text(preview_txt, name, stable_hash_fn)
        if stable_hash_fn
        else f"DOC-{Path(name).stem[:8].upper()}"
    )

    sec_level = str(meta.get("security_level") or "L2")
    src_type = str(meta.get("source_type") or "official_policy")
    trust = str(meta.get("trust_level") or "verified")
    roles = tuple(meta.get("acl_roles") or ("employee", "admin"))
    tenant_id = str(meta.get("tenant_id") or "default")

    sections: list[dict[str, Any]] = []
    warnings: list[str] = []
    para_buf: list[str] = []
    tbl_counter = 0

    def _crumb() -> str:
        return " > ".join(c for c in (h1, h2, h3) if c)

    def _flush_paras() -> None:
        nonlocal para_buf
        joined = "\n\n".join(x for x in para_buf if x.strip()).strip()
        para_buf = []
        if not joined:
            return
        sections.append({
            "doc_name": name,
            "doc_code": doc_code,
            "section_path": _crumb(),
            "page": None,
            "content": joined,
            "is_table": False,
            "tenant_id": tenant_id,
            "security_level": sec_level,
            "source_type": src_type,
            "trust_level": trust,
            "acl_roles": roles,
        })

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            txt = p.text.strip()
            if not txt:
                continue
            style_name = (p.style.name or "").lower() if p.style else ""
            if "heading 1" in style_name or "标题 1" in style_name or style_name == "title":
                _flush_paras()
                h1, h2, h3 = txt, "", ""
            elif "heading 2" in style_name or "标题 2" in style_name:
                _flush_paras()
                h2, h3 = txt, ""
            elif "heading 3" in style_name or "标题 3" in style_name:
                _flush_paras()
                h3 = txt
            else:
                para_buf.append(txt)
        elif isinstance(child, CT_Tbl):
            _flush_paras()
            tbl_counter += 1
            tbl = Table(child, doc)
            matrix: list[list[str]] = []
            for row in tbl.rows:
                # Deduplicate horizontally merged cells referencing identical underlying _tc XML element
                seen_tc: set[int] = set()
                row_vals: list[str] = []
                for cell in row.cells:
                    tc_id = id(cell._tc)
                    if tc_id in seen_tc:
                        continue
                    seen_tc.add(tc_id)
                    row_vals.append(cell.text.strip())
                matrix.append(row_vals)
            md_tbl = rows_to_markdown_table(matrix)
            if md_tbl:
                sections.append({
                    "doc_name": name,
                    "doc_code": doc_code,
                    "section_path": f"{_crumb()} > 表格 {tbl_counter}",
                    "page": None,
                    "content": md_tbl,
                    "is_table": True,
                    "tenant_id": tenant_id,
                    "security_level": sec_level,
                    "source_type": src_type,
                    "trust_level": trust,
                    "acl_roles": roles,
                })

    _flush_paras()
    if not sections:
        warnings.append(f"{name}: 未在 DOCX 中提取到有效正文或表格")
    return sections, warnings


def parse_xlsx_document(
    xlsx_path: Path,
    *,
    doc_name: str | None = None,
    meta: dict[str, Any] | None = None,
    stable_hash_fn=None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse every non-empty sheet of an .xlsx workbook into atomic Markdown tables."""
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl 依赖，请运行 pip install openpyxl") from exc

    name = doc_name or xlsx_path.name
    meta = meta or {}
    doc_code = meta.get("doc_code") or (
        f"DOC-{stable_hash_fn(name)[:6].upper()}" if stable_hash_fn else f"DOC-{Path(name).stem[:8].upper()}"
    )
    sec_level = str(meta.get("security_level") or "L2")
    src_type = str(meta.get("source_type") or "official_policy")
    trust = str(meta.get("trust_level") or "verified")
    roles = tuple(meta.get("acl_roles") or ("employee", "admin"))
    tenant_id = str(meta.get("tenant_id") or "default")

    try:
        wb = openpyxl.load_workbook(str(xlsx_path), data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError(f"XLSX 文件损坏或无法解析：{type(exc).__name__}") from exc
    sections: list[dict[str, Any]] = []
    warnings: list[str] = []
    try:
        for s_idx, sheet_name in enumerate(wb.sheetnames, 1):
            ws = wb[sheet_name]
            rows: list[list[Any]] = []
            truncated = False
            for r_num, row in enumerate(ws.iter_rows(max_col=MAX_XLSX_COLS_PER_SHEET, values_only=True), 1):
                if r_num > MAX_XLSX_ROWS_PER_SHEET:
                    truncated = True
                    break
                if any(v is not None and str(v).strip() != "" for v in row):
                    rows.append(["" if v is None else v for v in row])
            if truncated:
                warnings.append(f"{name} Sheet:{sheet_name} 超过 {MAX_XLSX_ROWS_PER_SHEET} 行上限，已截断处理")
            md_tbl = rows_to_markdown_table(rows)
            if not md_tbl:
                continue
            sections.append({
                "doc_name": name,
                "doc_code": doc_code,
                "section_path": f"{Path(name).stem} > Sheet:{sheet_name}",
                "page": s_idx,
                "content": md_tbl,
                "is_table": True,
                "tenant_id": tenant_id,
                "security_level": sec_level,
                "source_type": src_type,
                "trust_level": trust,
                "acl_roles": roles,
            })
    finally:
        wb.close()

    if not sections:
        warnings.append(f"{name}: 工作簿中未发现非空表格")
    return sections, warnings


def parse_csv_document(
    csv_path: Path,
    *,
    doc_name: str | None = None,
    meta: dict[str, Any] | None = None,
    stable_hash_fn=None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse a CSV file into a structured Markdown table section."""
    name = doc_name or csv_path.name
    meta = meta or {}
    raw_text = decode_text_bytes(csv_path.read_bytes())
    reader = csv.reader(io.StringIO(raw_text))
    rows = [r for r in reader if any(str(c).strip() for c in r)]
    md_tbl = rows_to_markdown_table(rows)
    doc_code = meta.get("doc_code") or (
        f"DOC-{stable_hash_fn(name)[:6].upper()}" if stable_hash_fn else f"DOC-{Path(name).stem[:8].upper()}"
    )
    warnings: list[str] = []
    if not md_tbl:
        warnings.append(f"{name}: CSV 为空")
        return [], warnings
    return [
        {
            "doc_name": name,
            "doc_code": doc_code,
            "section_path": f"{Path(name).stem} > 数据表",
            "page": 1,
            "content": md_tbl,
            "is_table": True,
            "tenant_id": str(meta.get("tenant_id") or "default"),
            "security_level": str(meta.get("security_level") or "L2"),
            "source_type": str(meta.get("source_type") or "official_policy"),
            "trust_level": str(meta.get("trust_level") or "verified"),
            "acl_roles": tuple(meta.get("acl_roles") or ("employee", "admin")),
        }
    ], warnings


def write_bytes_to_temp_file(filename: str, raw_bytes: bytes) -> Path:
    """Safely materialize uploaded bytes to a temporary file with sanitized extension."""
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件体积超出上限（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）")
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    fd, tmp_path = tempfile.mkstemp(prefix="citeflow_upload_", suffix=ext)
    p = Path(tmp_path)
    try:
        with open(fd, "wb") as fh:
            fh.write(raw_bytes)
    except Exception:
        p.unlink(missing_ok=True)
        raise
    return p
