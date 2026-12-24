"""报告服务 - 读取本地 Markdown 报告"""
import re
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

REPORTS_DIR = Path(__file__).parent.parent.parent / "reports"


def _report_day(value: str) -> str | None:
    if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}-[0-9]{2}|[0-9]{4})", value):
        return None
    try:
        return datetime.strptime(value.replace("-", ""), "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def get_available_dates() -> list[str]:
    """获取所有有报告的日期"""
    if not REPORTS_DIR.exists():
        return []
    dates = set()
    for f in REPORTS_DIR.glob("????????_ai_report.md"):
        day = _report_day(f.name[:8])
        if day and f.is_file():
            dates.add(day)
    return sorted(dates, reverse=True)


def get_report(date_str: str) -> dict | None:
    """读取指定日期的报告"""
    day = _report_day(date_str)
    if not day:
        return None
    date_key = day.replace("-", "")
    filename = f"{date_key}_ai_report.md"
    filepath = REPORTS_DIR / filename
    if not filepath.is_file():
        return None

    content = filepath.read_text(encoding="utf-8")
    # Simple markdown to HTML conversion
    html = md_to_html(content)
    stat = filepath.stat()
    updated = datetime.fromtimestamp(stat.st_mtime, ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
    return {"combined": html, "updated_at": updated}


def md_to_html(md: str) -> str:
    """Simple markdown to HTML"""
    lines = md.split("\n")
    html_lines = []
    in_list = False
    in_code = False

    for line in lines:
        stripped = line.strip()

        if stripped.startswith("```"):
            if in_code:
                html_lines.append("</code></pre>")
                in_code = False
            else:
                html_lines.append("<pre><code>")
                in_code = True
            continue

        if in_code:
            html_lines.append(escape(line))
            continue

        if not stripped:
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append("")
            continue

        if stripped.startswith("# "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h3>{escape(stripped[2:])}</h3>")
        elif stripped.startswith("## "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h3>{escape(stripped[3:])}</h3>")
        elif stripped.startswith("### "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h4>{escape(stripped[4:])}</h4>")
        elif stripped.startswith("#### "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h4>{escape(stripped[5:])}</h4>")
        elif stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                html_lines.append("<ul>")
                in_list = True
            text = stripped[2:]
            text = format_inline(text)
            html_lines.append(f"<li>{text}</li>")
        elif stripped.startswith("> "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            text = format_inline(stripped[2:])
            html_lines.append(f'<p class="ai-callout">{text}</p>')
        else:
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            text = format_inline(stripped)
            # Detect special patterns
            if "结论" in stripped or "总原则" in stripped:
                html_lines.append(f'<p class="ai-callout">{text}</p>')
            elif stripped.startswith("风险") or stripped.startswith("禁止"):
                html_lines.append(f'<p class="ai-risk-text">{text}</p>')
            elif stripped.startswith("目标") or stripped.startswith("动作"):
                html_lines.append(f'<p class="ai-action-text">{text}</p>')
            else:
                html_lines.append(f'<p class="ai-text">{text}</p>')

    if in_list:
        html_lines.append("</ul>")
    if in_code:
        html_lines.append("</code></pre>")

    return "\n".join(html_lines)


def format_inline(text: str) -> str:
    """Format inline markdown"""
    text = escape(text)
    # Bold
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    # Code
    text = re.sub(r'`(.+?)`', r'<code>\1</code>', text)
    # Links
    text = re.sub(r'\[([^\]]+)\]\((https?://[^\s)<>]+)\)',
                  r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
                  text, flags=re.IGNORECASE)
    return text
