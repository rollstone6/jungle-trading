"""Local reports must match the dates offered by the homepage picker."""
from app.services import reports


def test_report_days_and_contents(tmp_path, monkeypatch):
    monkeypatch.setattr(reports, 'REPORTS_DIR', tmp_path)
    for day in ('20261130', '20261201', '20261301', '20260229', 'no-date!'):
        (tmp_path / f'{day}_ai_report.md').write_text('# 每日报告\n- **内容**', encoding='utf-8')

    assert reports.get_available_dates() == ['2026-12-01', '2026-11-30']
    result = reports.get_report('2026-12-01')
    assert result == reports.get_report('20261201')
    assert result['updated_at']
    assert '<h3>每日报告</h3>' in result['combined']
    assert '<li><strong>内容</strong></li>' in result['combined']
    for missing in ('2026-11-29', '20261301', '2026-02-29', 'no-date!', '2026--12-01'):
        assert reports.get_report(missing) is None


def test_report_escapes_content_and_formats_web_links_only():
    html = reports.md_to_html(
        '# A < B\n> <label>\n- [引用](https://example.com/?x=1&y=2)\n'
        '- [本地](file:///example)\n\n```\n<tag>\n'
    )
    assert 'A &lt; B' in html and '&lt;label&gt;' in html
    assert 'href="https://example.com/?x=1&amp;y=2"' in html
    assert html.count('<a ') == 1
    assert '<pre><code>\n&lt;tag&gt;\n\n</code></pre>' in html
