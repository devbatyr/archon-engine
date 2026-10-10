from app import sanitize
from app.models import DiagramType as T


def test_strips_fences_think_and_prose():
    raw = "<think>hmm</think>Sure! Here it is:\n```mermaid\nflowchart TB\n  A[\"a\"] --> B[\"b\"]\n```\nHope it helps"
    out = sanitize.clean(raw, T.container_services)
    assert out.startswith("flowchart TB") and "Sure" not in out and "```" not in out and "Hope" not in out


def test_forces_expected_flow_direction():
    assert sanitize.clean("graph TD\n A --> B\n", T.system_context).startswith("flowchart LR")
    assert sanitize.clean("flowchart LR\n A --> B\n", T.deployment_runtime).startswith("flowchart TB")


def test_quotes_labels_with_parentheses_but_keeps_shapes():
    out = sanitize.clean('flowchart TB\n  A[Web (Browser)] --> D[(Postgres)]\n  B["ok (x)"]\n  C[/io/]\n', T.container_services)
    assert 'A["Web (Browser)"]' in out
    assert "D[(Postgres)]" in out  # cylinder untouched
    assert 'B["ok (x)"]' in out and "C[/io/]" in out


def test_removes_activation_lines_in_sequence():
    out = sanitize.clean("sequenceDiagram\n A->>B: x\n activate B\n B-->>A: y\n deactivate B\n", T.data_flow_sequence)
    assert "activate" not in out and "A->>B: x" in out


def test_validation_rules():
    assert sanitize.validate("flowchart TB\n A\n B\n", T.container_services) is not None  # no subgraph
    assert sanitize.validate("flowchart TB\n subgraph X\n A\n end\n", T.container_services) is None
    assert sanitize.validate("graph LR\n A\n B\n", T.system_context) is not None  # clean() normalises, validate() is strict
    assert sanitize.validate("flowchart LR\n A\n B\n", T.system_context) is None
    assert sanitize.validate("sequenceDiagram\n", T.data_flow_sequence) is not None
    assert sanitize.validate("flowchart LR\n A-->B\n B-->C\n", T.data_model_erd) is not None


def test_extract_json_from_noisy_output():
    assert sanitize.extract_json('Here:\n```json\n{"a": 1}\n```') == '{"a": 1}'
