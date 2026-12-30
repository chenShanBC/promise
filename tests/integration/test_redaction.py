from promise_pi.utils.redaction import REDACTED, SecretRedactor
from promise_pi.component_03_tools import create_tools


def test_redactor_masks_named_fields_and_private_key_blocks():
    redact = SecretRedactor()
    text = ('{"client_secret": "fake value"}\n'
            '-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----')
    assert redact.text(text) == f'{{"client_secret": "{REDACTED}"}}\n{REDACTED}'


def test_file_tool_redacts_before_truncating_output(tmp_path, monkeypatch):
    secret = "fixture-secret-crossing-the-output-cutoff"
    monkeypatch.setenv("LLM_API_KEY", secret)
    (tmp_path / "long.txt").write_text("a" * 3985 + secret + "b" * 5000, encoding="utf-8")
    read = next(tool for tool in create_tools(tmp_path) if tool.name == "read")

    result = read.invoke({"path": "long.txt"})
    assert "output truncated" in result
    assert "fixture" not in result
