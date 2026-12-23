from pathlib import Path
from bugbot.models.gateway import ModelResponse
class FakeProvider:
    def __init__(self, settings):
        self.settings = settings
        self.i = 0
    def complete(self, prompt):
        sep = chr(10) + "---BUGBOT---" + chr(10)
        parts = Path(self.settings.fake_response_file).read_text().split(sep) if self.settings.fake_response_file else [""]
        t = parts[min(self.i, len(parts)-1)]
        self.i += 1
        return ModelResponse(content=t, prompt_tokens=len(prompt)//4, completion_tokens=len(t)//4, total_tokens=(len(prompt)+len(t))//4,model="fake",finish_reason="stop")
