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
