"""维护清单的引用完整性。交互行为由浏览器及各页面的业务测试另行核对。"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_each_audit_table_covers_the_current_checklist():
    source = (ROOT / "docs/ui-checklist.md").read_text()
    audit = (ROOT / "docs/ui-audit.md").read_text()
    numbers = re.findall(r"^\| (\d+) \|", source, re.M)
    assert len(numbers) == len(set(numbers)) >= 16
    sections = re.split(r"^## ", audit, flags=re.M)
    tables = [s for s in sections if "| 编号 |" in s]
    assert len(tables) >= 4
    for table in tables:
        assert re.findall(r"^\| (\d+) \|", table, re.M) == numbers, table.splitlines()[0]
    for link in re.findall(r"\]\(([^)]+)\)", source + audit):
        if not link.startswith("https://"):
            assert (ROOT / "docs" / link).is_file(), link


def test_every_workbench_template_has_a_shared_theme_and_navigation():
    templates = ROOT / "templates"
    for page in templates.glob("*.html"):
        text = page.read_text()
        if "<body" not in text:
            continue
        assert '_theme_init.html' in text and '/static/interaction.js?v=' in text, page.name
        if page.name != "_auth_base.html":
            assert text.count('id="workbench"') == text.count('href="#workbench"') == 1, page.name
            assert 'aria-current=' in text or '_research_nav.html' in text, page.name
        for path in re.findall(r'(?:href|src)="(/static/[\w/.-]+)\?v=', text):
            assert (ROOT / path.lstrip("/")).is_file(), path
