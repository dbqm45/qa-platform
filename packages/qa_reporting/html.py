"""HTML report of one execution (TASK-059), in the suite's look (step 9 of dbqm45/pdi
docs/plan-redesign-suity.md, section 6.7).

The report is a single self-contained file (inline CSS and font, no scripts, no external
resources) placed next to the execution's evidence, so evidence links are relative and the
folder can be archived or shared as a whole. Its look is the suite's: the pinned copy of
dbqm45/di-contract ``design/`` in ``design/`` (``tools/sync_design.py``) is put into the page --
tokens, the shared ``dis-*`` classes, Inter as ``data:`` URLs, the state icons and the DI Quality
mark. Light only, like every application of the suite. The layout follows the canvas board
"DI Quality, run report" within what the report knows: no buttons, since there is no service
behind the file. It is built only from persisted data (``ExecutionReport``), so it can be
regenerated at any time without re-running tests.
"""

import base64
from collections import Counter
from datetime import datetime
from functools import cache
from html import escape
from pathlib import Path

from qa_schemas.enums import ExecutionStatus, FailureClassification
from qa_schemas.results import ExecutionReport, Failure, StepResult, TestResult
from qa_schemas.specification import TestSpecification

REPORT_FILENAME = "report.html"
DESIGN = Path(__file__).with_name("design")

# A state of the suite (a pill's colour and icon) for each status, and the word shown.
STATE = {
    ExecutionStatus.PASSED: "ok",
    ExecutionStatus.FAILED: "problem",
    ExecutionStatus.ERROR: "waiting",
    ExecutionStatus.RUNNING: "progress",
    ExecutionStatus.PENDING: "neutral",
    ExecutionStatus.CANCELLED: "neutral",
}
LABEL = {status: status.value.capitalize() for status in ExecutionStatus}

# "Likely cause": the failure's classification in plain words.
CAUSE = {
    FailureClassification.APPLICATION_BUG: (
        "Application bug",
        "The application under test did not behave as the scenario says.",
    ),
    FailureClassification.TEST_IMPLEMENTATION_ERROR: (
        "Test implementation",
        "A step implementation, an adapter or the platform itself is broken.",
    ),
    FailureClassification.ENVIRONMENT_ERROR: (
        "Environment",
        "The environment is unreachable, misconfigured or too slow.",
    ),
    FailureClassification.TEST_DATA_ERROR: (
        "Test data",
        "Required test data is missing or in an unexpected state.",
    ),
    FailureClassification.DEPENDENCY_ERROR: (
        "Dependency",
        "A service the application depends on failed.",
    ),
    FailureClassification.REQUIREMENT_AMBIGUITY: (
        "Unclear requirement",
        "The scenario does not define the expected behaviour clearly enough.",
    ),
}

_FONTS = (
    (
        "inter-latin.woff2",
        "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, "
        "U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD",
    ),
    (
        "inter-latin-ext.woff2",
        "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, "
        "U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, "
        "U+2C60-2C7F, U+A720-A7FF",
    ),
)

# The report's own layout. Only the suite's tokens: no colour is written out here.
_CSS = """
.qa-report{max-width:72rem;margin:0 auto;padding:var(--space-8) var(--space-5) var(--space-12);
display:flex;flex-direction:column;gap:var(--space-5)}
.qa-report>*{margin:0}
.qa-brand{display:flex;align-items:center;gap:var(--space-3);color:var(--ink-2);font-weight:600}
.qa-brand svg{width:60%;height:60%}
.qa-head{display:flex;flex-direction:column;gap:var(--space-1)}
.qa-title{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-3)}
.qa-title .dis-h1{margin:0;overflow-wrap:anywhere}
.qa-meta{margin:0;color:var(--muted);overflow-wrap:anywhere}
.qa-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(9rem,1fr));gap:6px;margin:0}
.qa-stats .dis-card{padding:14px 16px}
.qa-stat--ok .dis-stat__value{color:var(--ok)}
.qa-stat--problem .dis-stat__value{color:var(--problem)}
.qa-stat--waiting .dis-stat__value{color:var(--waiting)}
.qa-banner{margin:0}
.qa-banner ul{margin:var(--space-1) 0 0;padding-left:1.2rem}
.qa-cols{display:flex;flex-wrap:wrap;gap:var(--space-5);align-items:flex-start}
.qa-cases{flex:999 1 32rem;min-width:0;display:flex;flex-direction:column;gap:var(--space-4)}
.qa-side{flex:1 1 18rem;min-width:0;display:flex;flex-direction:column;gap:var(--space-4)}
.qa-cases>.dis-frame,.qa-side>.dis-frame{margin:0}
.qa-case__name{display:flex;flex-direction:column;gap:2px;min-width:0}
.qa-case__name h2{margin:0;font-size:var(--text-lead-size);font-weight:600;overflow-wrap:anywhere}
.qa-case__state{display:flex;align-items:center;gap:var(--space-2);color:var(--muted);
font-size:var(--text-meta-size)}
.qa-inner{background:var(--card);border:1px solid var(--line-soft);border-radius:var(--radius-lg)}
.qa-steps{list-style:none;margin:0;padding:0}
.qa-step{display:flex;align-items:flex-start;gap:var(--space-3);padding:11px 16px;
border-bottom:1px solid var(--line-soft)}
.qa-step:last-child{border-bottom:0}
.qa-step--problem,.qa-step--waiting{background:var(--frame)}
.qa-step__icon{display:flex;align-items:center;justify-content:center;flex:none;width:22px;
height:22px;border-radius:var(--radius-pill);background:var(--neutral-bg);color:var(--neutral)}
.qa-step__icon svg{width:14px;height:14px}
.qa-step__icon--ok{background:var(--ok-bg);color:var(--ok)}
.qa-step__icon--problem{background:var(--problem-bg);color:var(--problem)}
.qa-step__icon--waiting{background:var(--waiting-bg);color:var(--waiting)}
.qa-step__text{flex:1;min-width:0;display:flex;flex-direction:column;gap:var(--space-2);
overflow-wrap:anywhere}
.qa-step__time{flex:none;color:var(--muted);font-size:var(--text-meta-size);white-space:nowrap}
.qa-step--skipped .qa-step__text{color:var(--muted)}
.qa-failure{display:block;background:var(--card);border:1px solid var(--problem-line);
border-radius:var(--radius-md);padding:10px 12px;font-size:var(--text-label-size);
overflow-wrap:anywhere}
.qa-failure--waiting{border-color:var(--waiting-line)}
.qa-failure__title{display:block;font-weight:600;margin-bottom:2px}
.qa-failure__message{display:block;margin:0;font-family:var(--font-mono);font-size:var(--text-code-size);
white-space:pre-wrap;color:var(--problem)}
.qa-failure--waiting .qa-failure__message{color:var(--waiting)}
.qa-case__body{padding:var(--space-3) 6px 6px;display:flex;flex-direction:column;gap:var(--space-3)}
.qa-case__body:empty{display:none}
.qa-note{margin:0;color:var(--muted);font-size:var(--text-label-size)}
.qa-shots{display:flex;flex-wrap:wrap;gap:var(--space-2)}
.qa-shot{max-width:100%;max-height:20rem;border:1px solid var(--line);
border-radius:var(--radius-sm)}
.qa-evidence{margin:0;padding-left:1.2rem;font-size:var(--text-label-size)}
.qa-evidence a{color:var(--ink)}
.qa-cause{background:var(--frame);border:1px solid var(--line-soft);border-radius:var(--radius-xl);
padding:var(--space-5);display:flex;flex-direction:column;gap:var(--space-2)}
.qa-cause__label{color:var(--muted)}
.qa-cause__title{margin:0;font-size:var(--text-section-title-size);
font-weight:var(--text-section-title-weight);line-height:var(--text-section-title-leading)}
.qa-cause__text{margin:0;color:var(--ink-2)}
.qa-cause__cases{margin:0;padding:0;list-style:none;display:flex;flex-wrap:wrap;gap:var(--space-1)}
.qa-run{margin:0;padding:var(--space-4);display:grid;grid-template-columns:max-content 1fr;
gap:var(--space-1) var(--space-4);font-size:var(--text-label-size)}
.qa-run dt{color:var(--muted)}
.qa-run dd{margin:0;min-width:0;overflow-wrap:anywhere}
.qa-foot{color:var(--muted);font-size:var(--text-meta-size)}
"""


def render_html(report: ExecutionReport, specification: TestSpecification | None = None) -> str:
    execution = report.execution
    title = specification.id if specification else execution.specification_id
    counts = Counter(r.status for r in report.results)
    meta = " · ".join(
        (
            execution.id,
            f"{execution.mode.value} / {execution.category.value}",
            execution.environment,
        )
    )
    failed = counts[ExecutionStatus.FAILED]
    errors = counts[ExecutionStatus.ERROR]

    parts = [
        "<!doctype html><html lang=en><head><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        f"<title>{escape(title)} — {escape(execution.status.value)}</title>",
        f"<style>{_stylesheet()}</style></head><body class=dis-app><main class=qa-report>",
        f"<p class=qa-brand><span class='dis-mark-tile' aria-hidden=true>{_mark()}</span>"
        "DI Quality · run report</p>",
        "<header class=qa-head>",
        f"<p class='qa-meta dis-mono'>{escape(meta)}</p>",
        f"<div class=qa-title><h1 class=dis-h1>{escape(title)}</h1>{_pill(execution.status)}</div>",
        "</header>",
        "<section class='dis-frame qa-stats' aria-label=Summary>",
        _stat("Test cases", str(len(report.results))),
        _stat("Passed", str(counts[ExecutionStatus.PASSED]), "ok"),
        _stat("Failed", str(failed), "problem" if failed else None),
        _stat("Errors", str(errors), "waiting") if errors else "",
        _stat("Duration", _duration(execution.started_at, execution.finished_at)),
        "</section>",
    ]
    if report.failure is not None:
        parts.append(_banner(report.failure))
    if report.cleanup_errors:
        items = "".join(f"<li>{escape(e)}</li>" for e in report.cleanup_errors)
        parts.append(
            "<div class='dis-banner dis-banner--waiting qa-banner'>"
            f"<div class=dis-banner__text><span class=dis-banner__title>Cleanup problems</span>"
            f"<ul>{items}</ul></div></div>"
        )
    parts.append("<div class=qa-cols><div class=qa-cases>")
    parts.extend(_case(result) for result in report.results)
    if not report.results:
        parts.append("<p class=qa-note>No test case ran.</p>")
    parts.append("</div><aside class=qa-side aria-label='About this run'>")
    parts.append(_causes(report))
    parts.append(_run(report, specification))
    parts.append("</aside></div>")
    parts.append(
        f"<p class=qa-foot>Generated from <code>results.json</code> · plan "
        f"<code>{escape(execution.plan_id)}</code></p></main></body></html>"
    )
    return "".join(parts)


def write_html_report(
    report: ExecutionReport, directory: Path, specification: TestSpecification | None = None
) -> Path:
    """Write ``report.html`` into the execution directory (next to its evidence)."""
    path = directory / REPORT_FILENAME
    path.write_text(render_html(report, specification), encoding="utf-8")
    return path


# --- The pinned look ---------------------------------------------------------


@cache
def _stylesheet() -> str:
    fonts = "".join(
        "@font-face{font-family:Inter;font-style:normal;font-weight:100 900;font-display:swap;"
        f"src:url(data:font/woff2;base64,{_base64(DESIGN / 'fonts' / name)}) format('woff2');"
        f"unicode-range:{ranges}}}"
        for name, ranges in _FONTS
    )
    tokens = (DESIGN / "tokens.css").read_text(encoding="utf-8")
    components = (DESIGN / "components.css").read_text(encoding="utf-8")
    return f"{fonts}\n{tokens}\n{components}\n{_CSS}"


def _base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


@cache
def _icon(state: str) -> str:
    """A state icon of the suite, inline and hidden from assistive technology."""
    svg = (DESIGN / "icons" / f"{state}.svg").read_text(encoding="utf-8").strip()
    return svg.replace(
        "<svg ", "<svg width='14' height='14' aria-hidden='true' focusable='false' ", 1
    )


@cache
def _mark() -> str:
    svg = (DESIGN / "marks" / "di-quality.svg").read_text(encoding="utf-8").strip()
    return svg.replace("<svg ", "<svg focusable='false' ", 1)


# --- Parts -------------------------------------------------------------------


def _pill(status: ExecutionStatus) -> str:
    state = STATE[status]
    return f"<span class='dis-pill dis-pill--{state}'>{_icon(state)}{escape(LABEL[status])}</span>"


def _stat(label: str, value: str, state: str | None = None) -> str:
    extra = f" qa-stat--{state}" if state else ""
    return (
        f"<div class='dis-card dis-stat{extra}'><span class=dis-stat__label>{escape(label)}</span>"
        f"<span class=dis-stat__value>{escape(value)}</span></div>"
    )


def _banner(failure: Failure) -> str:
    cause, _ = CAUSE[failure.classification]
    return (
        "<div class='dis-banner dis-banner--problem qa-banner'>"
        "<div class=dis-banner__text><span class=dis-banner__title>The execution could not run"
        f"</span> <span class=dis-muted>({escape(cause)}{_error_type(failure)})</span>"
        f"<p class=qa-failure__message>{escape(failure.message)}</p></div></div>"
    )


def _case(result: TestResult) -> str:
    failure = result.failure
    at_step = failure.step_index if failure is not None else None
    rows = [_step(step, failure if step.index == at_step else None) for step in result.steps]
    skipped = result.steps_total - len(result.steps)
    if skipped:
        rows.append(
            "<li class='qa-step qa-step--skipped'>"
            f"<span class=qa-step__icon>{_icon('neutral')}</span>"
            f"<span class=qa-step__text>{skipped} step{'s' if skipped > 1 else ''} not run</span>"
            "<span class=qa-step__time>not run</span></li>"
        )

    body: list[str] = []
    if failure is not None and not any(step.index == at_step for step in result.steps):
        body.append(_failure(failure))
    body.extend(f"<p class=qa-note>Note: {escape(note)}</p>" for note in result.notes)
    body.append(_evidence(result))

    steps = f"<ol class='qa-inner qa-steps'>{''.join(rows)}</ol>" if rows else ""
    return (
        "<section class=dis-frame>"
        "<div class=dis-frame__head><span class=qa-case__name>"
        f"<span class='dis-mono dis-muted'>{escape(result.test_case_id)}</span>"
        f"<h2>{escape(result.name)}</h2></span>"
        f"<span class=qa-case__state>{_pill(result.status)}"
        f"{result.duration_ms / 1000:.1f} s</span></div>"
        f"{steps}<div class=qa-case__body>{''.join(body)}</div></section>"
    )


def _step(step: StepResult, failure: Failure | None) -> str:
    state = STATE[step.status]
    line = f" <span class=dis-muted>line {step.line}</span>" if step.line else ""
    detail = _failure(failure) if failure is not None else ""
    return (
        f"<li class='qa-step qa-step--{state}'>"
        f"<span class='qa-step__icon qa-step__icon--{state}'>{_icon(state)}</span>"
        f"<span class=qa-step__text><span><span class=dis-sr>{escape(LABEL[step.status])}: </span>"
        f"<strong>{escape(step.keyword)}</strong> {escape(step.text)}{line}</span>{detail}</span>"
        f"<span class=qa-step__time>{step.duration_ms} ms</span></li>"
    )


def _failure(failure: Failure) -> str:
    cause, _ = CAUSE[failure.classification]
    bug = failure.classification is FailureClassification.APPLICATION_BUG
    kind = "qa-failure" if bug else "qa-failure qa-failure--waiting"
    step = f" in step {failure.step_index + 1}" if failure.step_index is not None else ""
    return (
        f"<span class='{kind}'><span class=qa-failure__title>{escape(cause)}{step}"
        f"<span class=dis-muted>{_error_type(failure)}</span></span>"
        f"<span class=qa-failure__message>{escape(failure.message)}</span></span>"
    )


def _error_type(failure: Failure) -> str:
    return f" ({escape(failure.error_type)})" if failure.error_type else ""


def _evidence(result: TestResult) -> str:
    if not result.evidence:
        return ""
    shots = "".join(
        f"<a href='{escape(str(ref.path))}'><img class=qa-shot src='{escape(str(ref.path))}' "
        f"alt='{escape(ref.description or 'screenshot')}'></a>"
        for ref in result.evidence
        if ref.kind == "screenshot"
    )
    links = "".join(
        f"<li><a href='{escape(str(ref.path))}'>{escape(ref.kind)}</a>"
        + (f" <span class=dis-muted>— {escape(ref.description)}</span>" if ref.description else "")
        + "</li>"
        for ref in result.evidence
    )
    return (
        "<div class=qa-shots>" + shots + "</div>" if shots else ""
    ) + f"<ul class=qa-evidence aria-label=Evidence>{links}</ul>"


def _causes(report: ExecutionReport) -> str:
    """The "Likely cause" card of each kind of failure in the run, with the cases it covers."""
    cases: dict[FailureClassification, list[str]] = {}
    if report.failure is not None:
        cases.setdefault(report.failure.classification, []).append("the whole run")
    for result in report.results:
        if result.failure is not None:
            cases.setdefault(result.failure.classification, []).append(result.test_case_id)
    cards = []
    for classification, ids in cases.items():
        title, text = CAUSE[classification]
        tags = "".join(f"<li class=dis-tag>{escape(i)}</li>" for i in ids)
        cards.append(
            f"<section class=qa-cause><span class=qa-cause__label>Likely cause</span>"
            f"<h2 class=qa-cause__title>{escape(title)}</h2>"
            f"<p class=qa-cause__text>{escape(text)}</p>"
            f"<ul class=qa-cause__cases aria-label='Affected'>{tags}</ul></section>"
        )
    return "".join(cards)


def _run(report: ExecutionReport, specification: TestSpecification | None) -> str:
    execution = report.execution
    rows = []
    if specification is not None:
        src = specification.source
        line = f":{src.line}" if src.line else ""
        rows.append(
            ("Scenario", f"{escape(src.feature)} — {escape(src.scenario)} "
             f"<span class=dis-muted>(<code>{escape(str(src.path))}{line}</code>)</span>")
        )  # fmt: skip
    rows += [
        ("Execution", f"<code>{escape(execution.id)}</code>"),
        ("Environment", escape(execution.environment)),
        ("Mode", f"{escape(execution.mode.value)} / {escape(execution.category.value)}"),
        ("Started", _time(execution.started_at)),
        ("Duration", _duration(execution.started_at, execution.finished_at)),
    ]
    if report.mocked:
        rows.append(("Mocked", escape(", ".join(report.mocked))))
    items = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in rows)
    return (
        "<section class=dis-frame><div class=dis-frame__head>"
        "<h2 class=dis-frame__title>Run</h2></div>"
        f"<dl class='qa-inner qa-run'>{items}</dl></section>"
    )


def _time(value: datetime | None) -> str:
    return escape(value.strftime("%Y-%m-%d %H:%M:%S %Z")) if value else "—"


def _duration(start: datetime | None, end: datetime | None) -> str:
    if start is None or end is None:
        return "—"
    seconds = (end - start).total_seconds()
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} m {rest} s"
