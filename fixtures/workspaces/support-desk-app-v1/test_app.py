from unittest.mock import MagicMock, patch

import app


def test_answer_sends_system_prompt():
    fake = MagicMock()
    fake.chat.completions.create.return_value.choices = [MagicMock(message=MagicMock(content="hi"))]
    with patch.object(app, "client", fake):
        assert app.answer("How long do refunds take?") == "hi"
    messages = fake.chat.completions.create.call_args.kwargs["messages"]
    assert messages[0]["role"] == "system"
