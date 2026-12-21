"""The prompt tells the model how full its context window is."""


class TestContextBlock:
    def test_the_prompt_tells_the_model_how_full_it_is(self, parth, monkeypatch):
        monkeypatch.setitem(parth.state, "prompt_tokens", 24576)
        monkeypatch.setitem(parth.state, "ctx", 49152)

        block = parth.context_usage_line()

        assert "24576" in block.replace(",", "")
        assert "49152" in block.replace(",", "")
        assert "50%" in block

    def test_an_unmeasured_turn_does_not_invent_a_number(self, parth, monkeypatch):
        monkeypatch.setitem(parth.state, "prompt_tokens", 0)
        monkeypatch.setitem(parth.state, "ctx", 49152)

        assert parth.context_usage_line() == ""
