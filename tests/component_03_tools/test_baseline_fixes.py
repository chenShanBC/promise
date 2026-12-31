from pathlib import Path

import pytest
from langchain_core.tools import ToolException
from pydantic import ValidationError

from promise_pi.component_03_tools import create_tools


@pytest.fixture
def tools(tmp_path):
    return {tool.name: tool for tool in create_tools(tmp_path)}


def invoke(tool, **args):
    return tool.invoke(dict(type='tool_call', name=tool.name, id='a', args=args))


@pytest.mark.parametrize('end', ['', '-----END PRIVATE KEY-----\n'])
def test_partial_key(tmp_path, tools, end):
    (tmp_path / 'x').write_text('-----BEGIN PRIVATE KEY-----\nfixture\n' + end + 'after')
    assert tools['read'].invoke(dict(path='x', start_line=2, line_count=1)).strip() == '2: [REDACTED]'
    assert ('after' in tools['read'].invoke(dict(path='x'))) == bool(end)
    for regex in (False, True):
        assert tools['grep'].invoke(dict(pattern='fixture', regex=regex)) == 'x:2:[REDACTED]'


@pytest.mark.parametrize('regex', [False, True])
def test_long_match(tmp_path, tools, regex):
    (tmp_path / 'x').write_text('中' * 600 + 'needle' + 'b' * 600, encoding='utf8')
    msg = invoke(tools['grep'], pattern='needle', regex=regex)
    assert 'needle' in msg.content and msg.artifact['truncated'] and not msg.artifact['incomplete']


def test_edit_end(tmp_path, tools):
    target = tmp_path / 'x'
    target.write_bytes(b'\xef\xbb\xbffirst\r\nabc\r\n')
    stamp = target.stat().st_mtime_ns
    with pytest.raises(ToolException):
        invoke(tools['edit'], path='x', old_text='abc\n', new_text='abc\r\n')
    assert stamp == target.stat().st_mtime_ns
    for old, new in [('abc\n', 'abc'), ('abc', 'abc\n')]:
        msg = invoke(tools['edit'], path='x', old_text=old, new_text=new)
        assert '末尾换行' in msg.content and '末尾换行' in msg.artifact['diff_preview']
        assert target.read_bytes() == b'\xef\xbb\xbffirst\r\nabc' + (b'\r\n' if new.endswith('\n') else b'')


@pytest.mark.parametrize('name,args', [
    ('read', dict(path='x')), ('list_dir', {}), ('grep', dict(pattern='x')),
    ('glob', dict(pattern='*')), ('shell', dict(command='echo ok')),
    ('write', dict(path='new', content='abc')), ('edit', dict(path='x', old_text='a', new_text='b')),
])
def test_extra_field(tmp_path, tools, name, args):
    (tmp_path / 'x').write_text('a')
    with pytest.raises((ToolException, ValidationError), match='start_lien'):
        tools[name].invoke(dict(**args, start_lien=2))
    assert not (tmp_path / 'new').exists() and (tmp_path / 'x').read_text() == 'a'


def test_huge_line(tmp_path, tools):
    (tmp_path / 'x').write_text('x' * 2_000_000 + '\nafter')
    assert tools['read'].invoke(dict(path='x', start_line=2)) == '2: after'
    assert invoke(tools['read'], path='x').artifact['truncated']


def test_shell_bounded_capture(tmp_path, tools):
    import sys
    (tmp_path / 'output.py').write_text(
        'print("START")\nprint("abc" * 512 + "\\n")\n'
        'for _ in range(1200): print("x" * 1024)\n'
        'print("-----BEGIN PRIVATE KEY-----")\nprint("fixture")\n'
        'print("-----END PRIVATE KEY-----")\nprint("42 passed")\n')
    msg = invoke(tools['shell'], command=f'"{Path(sys.executable).as_posix()}" output.py')
    assert len(msg.content) <= 8000
    assert msg.artifact['truncated'] and msg.artifact['passed'] == 42
    assert 'fixture' not in msg.content and '[REDACTED]' in msg.content
    assert 'START' in msg.content and '42 passed' in msg.content


def test_legacy_runtime_and_recovery(tmp_path):
    from unittest.mock import Mock
    from promise_pi.runtime import Runtime
    from promise_pi.component_01_agent_loop import AgentLoop
    from promise_pi.component_03_tools import ToolRegistry
    from promise_pi.core.messages import ModelResponse, ToolCall, UserInput
    from promise_pi.utils.redaction import SecretRedactor

    (tmp_path / 'x').write_text('-----BEGIN PRIVATE KEY-----\nfixture\n')
    model = Mock()
    model.handle.side_effect = [
        ModelResponse(calls=(ToolCall('1', 'read', dict(path='x', start_lien='opaque')),)),
        ModelResponse(calls=(ToolCall('2', 'read', dict(path='x', start_line=2)),)),
        ModelResponse(text='done'),
    ]
    runtime = Runtime(AgentLoop('system'), model, ToolRegistry(create_tools(tmp_path), SecretRedactor().text))
    events = []
    assert runtime.run(UserInput('read'), on_event=events.append).answer == 'done'
    history = model.handle.call_args.args[0].history
    assert 'start_lien' in history[-3].output and 'opaque' not in history[-3].output
    assert 'fixture' not in str(history) + str(events)
    assert history[-1].output.strip() == '2: [REDACTED]'


def test_split_marker_and_independent_limits(tmp_path, tools, monkeypatch):
    from promise_pi.component_03_tools import search
    from promise_pi.utils.redaction import MAX_LINE

    path = tmp_path / 'key.txt'
    path.write_text('x' * (MAX_LINE - 5) + '-----BEGIN PRIVATE KEY-----\nfixture\n')
    msg = invoke(tools['read'], path=path.name, start_line=2)
    assert 'fixture' not in msg.content and '[REDACTED]' in msg.content
    path.write_text('x' * 600 + 'match\nmatch')
    monkeypatch.setattr(search, 'MAX_GREP_MATCHES', 1)
    msg = invoke(tools['grep'], pattern='match')
    assert msg.artifact['incomplete'] and msg.artifact['truncated']
