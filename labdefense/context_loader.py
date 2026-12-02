import os
import re
import json
from pathlib import Path
from typing import List, Optional

IGNORE_DIRS = {
    ".git", ".svn", ".hg", "__pycache__", "node_modules", ".vs",
    ".idea", ".vscode", "bin", "obj", "target", "dist", "build",
    ".venv", "venv", "env", ".pytest_cache", "migrations", "static", "assets"
}

ALLOWED_CODE_EXTENSIONS = {
    ".py", ".c", ".cpp", ".cc", ".h", ".hpp", ".cs", ".java",
    ".js", ".ts", ".jsx", ".tsx", ".html", ".sql", ".sh",
    ".bash", ".json", ".xml", ".yaml", ".yml", ".md", ".txt", ".r",
    ".go", ".rs", ".kt", ".swift", ".m", ".asm", ".ipynb"
}

class ContextLoader:
    def __init__(self, lab_dir: Optional[str] = None, report_path: Optional[str] = None):
        self.lab_dir = Path(lab_dir) if lab_dir and lab_dir.strip() else None
        self.report_path = Path(report_path) if report_path and report_path.strip() else None
        self.cached_context: str = ""
        self.pdf_bytes: Optional[bytes] = None
        self.file_list: List[str] = []
        self.total_lines: int = 0
        self._file_mtimes: dict[str, int] = {}

    def set_paths(self, lab_dir: Optional[str] = None, report_path: Optional[str] = None):
        self.lab_dir = Path(lab_dir) if lab_dir and lab_dir.strip() else None
        self.report_path = Path(report_path) if report_path and report_path.strip() else None
        self.reload()

    def _iter_code_files(self, report_resolved: Optional[Path]) -> List[Path]:
        """Yields eligible code files in lab_dir in deterministic order."""
        found: List[Path] = []
        if not (self.lab_dir and self.lab_dir.is_dir()):
            return found

        for root, dirs, files in os.walk(self.lab_dir):
            dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS and not d.startswith("."))
            for file in sorted(files):
                file_path = Path(root) / file
                if file.startswith("generate_report"):
                    continue
                try:
                    if report_resolved and (
                        file_path.resolve() == report_resolved
                        or (file_path.stem == report_resolved.stem and file_path.suffix.lower() in (".md", ".txt"))
                    ):
                        continue
                except Exception:
                    pass

                suffix = file_path.suffix.lower()
                if suffix not in ALLOWED_CODE_EXTENSIONS:
                    continue

                max_size = 200 * 1024 if suffix == ".ipynb" else 60 * 1024
                try:
                    if file_path.stat().st_size > max_size:
                        continue
                except OSError:
                    continue
                found.append(file_path)
        return found

    def _collect_watched_mtimes(self) -> dict[str, int]:
        mtimes: dict[str, int] = {}
        report_resolved: Optional[Path] = None
        if self.report_path and self.report_path.is_file():
            try:
                report_resolved = self.report_path.resolve()
                mtimes[str(self.report_path)] = self.report_path.stat().st_mtime_ns
            except OSError:
                report_resolved = None

        for file_path in self._iter_code_files(report_resolved):
            try:
                mtimes[str(file_path)] = file_path.stat().st_mtime_ns
            except OSError:
                pass
        return mtimes

    def refresh_if_changed(self) -> bool:
        """Checks file mtimes in <1ms and reloads context automatically if files changed on disk."""
        current = self._collect_watched_mtimes()
        if current != self._file_mtimes:
            self.reload()
            return True
        return False

    def reload(self) -> str:
        """Reads all code and report files, returns combined text optimized for fast LLM prefill."""
        sections: List[str] = []
        self.file_list = []
        self.pdf_bytes = None
        self.total_lines = 0
        new_mtimes: dict[str, int] = {}
        report_resolved = None

        # 1. Load report if present and is a valid file
        if self.report_path and self.report_path.is_file():
            try:
                report_resolved = self.report_path.resolve()
                new_mtimes[str(self.report_path)] = self.report_path.stat().st_mtime_ns
            except Exception:
                report_resolved = None

            if self.report_path.suffix.lower() == ".pdf":
                pdf_text = self._read_pdf_text(self.report_path)
                if len(pdf_text.strip()) >= 100:
                    sections.append(f"=== [REPORT PDF] {self.report_path.name} ===\n{pdf_text}\n")
                    self.file_list.append(f"[REPORT PDF] {self.report_path.name}")
                else:
                    try:
                        self.pdf_bytes = self.report_path.read_bytes()
                        self.file_list.append(f"[REPORT PDF] {self.report_path.name}")
                    except Exception as e:
                        print(f"[ContextLoader] Error reading PDF report: {e}")
            else:
                report_text = self._read_report(self.report_path)
                if report_text:
                    sections.append(f"=== [REPORT] {self.report_path.name} ===\n{report_text}\n")
                    self.file_list.append(f"[REPORT] {self.report_path.name}")

        # 2. Load code directory
        for file_path in self._iter_code_files(report_resolved):
            suffix = file_path.suffix.lower()
            rel_path = file_path.relative_to(self.lab_dir)
            try:
                new_mtimes[str(file_path)] = file_path.stat().st_mtime_ns
                if suffix == ".ipynb":
                    content = self._read_ipynb(file_path)
                else:
                    raw_content = file_path.read_text(encoding="utf-8", errors="replace")
                    content = self._format_with_line_numbers(raw_content, suffix)

                if content:
                    self.total_lines += content.count("\n") + 1
                    sections.append(f"=== [FILE] {rel_path} ===\n{content}\n")
                    self.file_list.append(str(rel_path))
            except Exception as e:
                print(f"[ContextLoader] Could not read {file_path}: {e}")

        self._file_mtimes = new_mtimes
        self.cached_context = "\n".join(sections)
        return self.cached_context

    def _format_with_line_numbers(self, raw_content: str, suffix: str) -> str:
        """Numbers every line 1..N matching IDE line numbers without stripping leading blank lines."""
        if not raw_content or not raw_content.strip():
            return ""

        text = raw_content
        omit_marker = "\x00OMIT_LINE\x00"

        if suffix == ".html":
            def _strip_tag_preserve_lines(match: re.Match) -> str:
                block = match.group(0)
                nl_count = block.count("\n")
                tag = "style" if block.lstrip().lower().startswith("<style") else "svg"
                placeholder = f"<{tag}>... [omitted] ...</{tag}>"
                if nl_count == 0:
                    return placeholder
                return placeholder + ("\n" + omit_marker) * nl_count

            text = re.sub(
                r"<style\b[^>]*>.*?</style>",
                _strip_tag_preserve_lines,
                text,
                flags=re.DOTALL | re.IGNORECASE,
            )
            text = re.sub(
                r"<svg\b[^>]*>.*?</svg>",
                _strip_tag_preserve_lines,
                text,
                flags=re.DOTALL | re.IGNORECASE,
            )

        numbered_lines: List[str] = []
        total_chars = 0
        for line_no, line in enumerate(text.splitlines(), 1):
            if line == omit_marker:
                continue
            clean_line = line.replace(omit_marker, "")
            formatted_line = f"{line_no}: {clean_line}"
            if suffix == ".html" and total_chars + len(formatted_line) > 12000:
                numbered_lines.append("... [HTML truncated]")
                break
            numbered_lines.append(formatted_line)
            total_chars += len(formatted_line) + 1

        return "\n".join(numbered_lines)

    def _read_ipynb(self, path: Path) -> str:
        """Extracts markdown and code cells from Jupyter Notebook without base64 bloat."""
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            cells_out = []
            for idx, cell in enumerate(data.get("cells", []), 1):
                cell_type = cell.get("cell_type", "")
                source = "".join(cell.get("source", []))
                if not source.strip():
                    continue
                if cell_type == "code":
                    numbered = self._format_with_line_numbers(source, ".py")
                    cells_out.append(f"--- [Code Cell #{idx}] ---\n{numbered}")
                elif cell_type == "markdown":
                    cells_out.append(f"--- [Markdown Cell #{idx}] ---\n{source}")
            return "\n\n".join(cells_out)
        except Exception as e:
            return f"Error reading notebook: {e}"

    def _read_pdf_text(self, path: Path) -> str:
        """Extracts text from PDF locally using pymupdf or pypdf so requests stay fast."""
        try:
            import fitz  # PyMuPDF
            parts = []
            with fitz.open(path) as doc:
                for page in doc:
                    txt = page.get_text("text")
                    if txt and txt.strip():
                        parts.append(txt.strip())
            if parts:
                return "\n\n".join(parts)
        except Exception:
            pass

        try:
            import pypdf
            reader = pypdf.PdfReader(str(path))
            parts = []
            for page in reader.pages:
                txt = page.extract_text()
                if txt and txt.strip():
                    parts.append(txt.strip())
            if parts:
                return "\n\n".join(parts)
        except Exception:
            pass

        return ""

    def _read_report(self, path: Path) -> str:
        suffix = path.suffix.lower()
        if suffix in [".txt", ".md"]:
            try:
                return path.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                return f"Error reading text report: {e}"
        elif suffix == ".docx":
            try:
                import docx
                doc = docx.Document(path)
                parts = []
                for p in doc.paragraphs:
                    if p.text.strip():
                        parts.append(p.text.strip())
                for t_idx, table in enumerate(doc.tables, 1):
                    table_rows = []
                    for row in table.rows:
                        row_cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                        if any(row_cells):
                            table_rows.append(" | ".join(row_cells))
                    if table_rows:
                        parts.append(f"\n[Таблиця {t_idx}]\n" + "\n".join(table_rows))
                return "\n".join(parts)
            except Exception as e:
                return f"Error reading DOCX report: {e}"
        return ""

    def get_summary(self) -> str:
        if not self.file_list:
            return "Контекст не вибрано (відкрийте Налашт.)"
        approx_tokens = len(self.cached_context) // 4
        if approx_tokens >= 1000:
            tok_str = f"~{approx_tokens / 1000:.1f}k токенів"
        elif approx_tokens > 0:
            tok_str = f"~{approx_tokens} токенів"
        else:
            tok_str = "PDF"
        return f"Контекст: {len(self.file_list)} файлів ({self.total_lines} рядків, {tok_str})."
