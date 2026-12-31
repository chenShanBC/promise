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
